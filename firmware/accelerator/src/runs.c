/*
 * The runs, and who has each tensor engine.
 *
 * A run is an EXECUTE, from when it is asked for until it is answered.
 * To start one its input is copied in, and the tensor engine is told where the
 * steps are. When the engine has carried them out the output is copied back.
 *
 * Nothing here waits for an engine, which takes as long as other cards make
 * it. A run that is under way is a note of its engine's, and the loop in main.c
 * has it looked at each time round. So there may be as many under way at once
 * as the card has engines.
 *
 * An activation is a loaded program with an engine set aside for it, until its
 * host gives that back. It has a handle of its own, and an EXECUTE that names it
 * runs there. One that names a program borrows an engine that is idle: that no
 * activation has, and no run is on.
 */

#include <errno.h>
#include <stdbool.h>

#include <zephyr/devicetree.h>
#include <zephyr/sys/util.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/accelerator_response.h>
#include <socpuppet/regs/tensor_descriptor.h>
#include <socpuppet/regs/tensor_engine.h>

#include "card.h"

/* A run that is under way. */
struct run {
	/* The program it is of, or NULL if there is no run, and which of its
	 * entries. */
	const struct program *program;
	const struct entry *entry;
	struct work work;
	/* Where its output goes. */
	struct host_buffer to_host;
	/* Whether the engine has been told to start on it, and to stop. */
	bool has_started;
	bool is_to_stop;
	/* Whether the card's link went down under it. It fails by that, though
	 * the link may be up again. */
	bool is_cut_off;
};

/* A program with an engine set aside for it. It is the program's channel's. */
struct activation {
	/* The handle that the host knows it by. */
	uint32_t handle;
	/* The program, or NULL if there is no activation. */
	const struct program *program;
};

/* One of the card's tensor engines, and who has it. */
struct engine {
	const struct device *device;
	/* The activation it is set aside for, if it is. A run on an engine that
	 * is not has borrowed it. */
	struct activation activation;
	/* The run that is under way on it, if one is. */
	struct run run;
};

/* Engine n + 1, by its label. The first is card_engine, with no number. */
#define ENGINE_AFTER(n, _)                                                                         \
	{                                                                                          \
		.device = DEVICE_DT_GET(DT_NODELABEL(UTIL_CAT(card_engine, UTIL_INC(n)))),         \
	}

/* The engines, by number, and how many of them the card has. None is touched
 * that it has not got. */
static struct engine engines[MOST_ENGINES] = {
	{.device = DEVICE_DT_GET(DT_NODELABEL(card_engine))},
	LISTIFY(UTIL_DEC(MOST_ENGINES), ENGINE_AFTER, (, )),
};
static uint32_t engine_count;

void runs_start(uint32_t count)
{
	engine_count = MIN(count, MOST_ENGINES);
}

uint32_t runs_engines(void)
{
	return engine_count;
}

/* Whether an activation has `engine`, and whether a run is on it. */
static bool is_set_aside(const struct engine *engine)
{
	return engine->activation.program != NULL;
}

static bool has_a_run(const struct engine *engine)
{
	return engine->run.program != NULL;
}

static bool is_idle(const struct engine *engine)
{
	return !is_set_aside(engine) && !has_a_run(engine);
}

/* The first idle engine, or NULL if there is none. */
static struct engine *an_idle_engine(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (is_idle(&engines[i])) {
			return &engines[i];
		}
	}
	return NULL;
}

uint32_t runs_idle_engines(void)
{
	uint32_t idle = 0;

	for (uint32_t i = 0; i < engine_count; i++) {
		idle += is_idle(&engines[i]);
	}
	return idle;
}

/* The engine of the activation `handle` names on channel `channel`, or NULL if
 * it names none there. */
static struct engine *engine_of(uint32_t channel, uint32_t handle)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		const struct activation *activation = &engines[i].activation;

		if (is_set_aside(&engines[i]) && activation->handle == handle &&
		    activation->program->channel == channel) {
			return &engines[i];
		}
	}
	return NULL;
}

bool runs_have_activated(const struct program *program)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (engines[i].activation.program == program) {
			return true;
		}
	}
	return false;
}

/* Whether activations have every engine. */
static bool all_are_activated(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (!is_set_aside(&engines[i])) {
			return false;
		}
	}
	return true;
}

void runs_activate(uint32_t channel, const struct request *request, struct response *response)
{
	const struct program *program = programs_find(channel, request->handle);

	if (program == NULL) {
		response->status = ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
		return;
	}
	if (runs_have_activated(program)) {
		response->status = ACCELERATOR_RESPONSE_STATUS_ACTIVATED;
		return;
	}
	if (program->is_condemned) {
		response->status = ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
		return;
	}
	struct engine *engine = an_idle_engine();

	/* Never kept waiting for one: whoever has the last may never give it
	 * back, and only the host knows whom to ask. */
	if (engine == NULL) {
		response->status = ACCELERATOR_RESPONSE_STATUS_NO_ENGINE;
		return;
	}
	engine->activation = (struct activation){
		.handle = programs_next_handle(),
		.program = program,
	};
	response->status = ACCELERATOR_RESPONSE_STATUS_OK;
	response->handle = engine->activation.handle;
	response->engines = BIT(engine - engines);
}

enum answer runs_deactivate(uint32_t channel, uint32_t handle, struct response *response)
{
	struct engine *engine = engine_of(channel, handle);

	if (engine == NULL) {
		response->status = ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
		return ANSWERED;
	}
	if (has_a_run(engine)) {
		return HAS_TO_WAIT;
	}
	engine->activation.program = NULL;
	response->status = ACCELERATOR_RESPONSE_STATUS_OK;
	return ANSWERED;
}

void runs_forget_activations(uint32_t channel)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (is_set_aside(&engines[i]) &&
		    engines[i].activation.program->channel == channel) {
			engines[i].activation.program = NULL;
		}
	}
}

/* What the engine's fault says, as the status the host is answered with. */
static uint32_t status_of_fault(uint32_t fault)
{
	switch (fault) {
	case TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW:
		return ACCELERATOR_RESPONSE_STATUS_OUTSIDE_WINDOW;
	case TENSOR_ENGINE_FAULT_NO_ROUTE:
		return ACCELERATOR_RESPONSE_STATUS_NO_ROUTE;
	case TENSOR_ENGINE_FAULT_LINK_DOWN:
		return ACCELERATOR_RESPONSE_STATUS_LINK_DOWN;
	case TENSOR_ENGINE_FAULT_ABORTED:
		return ACCELERATOR_RESPONSE_STATUS_ABORTED;
	default:
		return ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT;
	}
}

/* What went wrong in the card under `run`, as the status to answer it with, or
 * OK if nothing did. Of two it is the first that the contract has. */
static uint32_t what_hit(const struct run *run)
{
	if (run->program->is_condemned) {
		return ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	}
	if (run->is_cut_off) {
		return ACCELERATOR_RESPONSE_STATUS_LINK_DOWN;
	}
	return ACCELERATOR_RESPONSE_STATUS_OK;
}

/*
 * Has `engine` stop its run, if there is a reason to. A later look finds it
 * stopped.
 *
 * A step that waits waits as long as its peers take, so the firmware has
 * no patience of its own. The reasons are that the program's memory has an
 * error that could not be put right, that the card's link goes down meanwhile
 * and the program uses it, and that the host asks, by aborting the channel's
 * runs or by disabling the channel. A channel that was disabled has its run
 * aborted, and nobody reads the answer.
 */
static void stop_the_run_if_it_is_to(struct engine *engine)
{
	struct run *run = &engine->run;
	const struct work *work = &run->work;

	if (run->is_to_stop) {
		return;
	}
	run->is_to_stop = what_hit(run) != ACCELERATOR_RESPONSE_STATUS_OK ||
			  accelerator_frontend_disabled(card_frontend, work->channel) ||
			  accelerator_frontend_aborts(card_frontend, work->channel, work->request);
	if (run->is_to_stop) {
		tensor_engine_abort(engine->device);
	}
}

/*
 * Forgets the run of `engine`, which ended with `status`, at step `failed_at`
 * if a step failed. Returns the response to it.
 *
 * What went wrong inside the card is reported first, so that the host never
 * knows less than the user of the run does. If it hit the run, that is what the
 * run ended with, however the engine stopped.
 */
static struct response end_the_run(struct engine *engine, uint32_t status, uint32_t failed_at)
{
	struct run *run = &engine->run;
	const struct work *work = &run->work;

	errors_look_at_the_memory();
	errors_look_at_the_link();
	if (status == ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT) {
		errors_report_the_engine(failed_at, work);
	}
	uint32_t hit_by = what_hit(run);

	if (hit_by != ACCELERATOR_RESPONSE_STATUS_OK) {
		status = hit_by;
	}
	run->program = NULL;
	return (struct response){.id = work->request, .status = status, .detail = failed_at};
}

bool runs_are_under_way(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (has_a_run(&engines[i])) {
			return true;
		}
	}
	return false;
}

bool runs_include_one_of(uint32_t channel)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (has_a_run(&engines[i]) && engines[i].run.work.channel == channel) {
			return true;
		}
	}
	return false;
}

bool runs_have_borrowed_for(uint32_t channel)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (!is_set_aside(&engines[i]) && has_a_run(&engines[i]) &&
		    engines[i].run.work.channel == channel) {
			return true;
		}
	}
	return false;
}

const struct work *runs_work_on(const struct program *program)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (engines[i].run.program == program) {
			return &engines[i].run.work;
		}
	}
	return NULL;
}

/* Whether the run of `engine` fails by the card's link, which has gone down and
 * `is_up` again or not. It does if the link refused a step of it, and if it is
 * still on its steps with the link down, and its program uses the link. */
static bool fails_by_the_link(const struct engine *engine, bool is_up)
{
	uint32_t failed_at;

	if (tensor_engine_finished(engine->device, &failed_at) == -EBUSY) {
		return !is_up && engine->run.program->uses_the_link;
	}
	return tensor_engine_fault(engine->device) == TENSOR_ENGINE_FAULT_LINK_DOWN;
}

const struct work *runs_cut_off(bool is_up)
{
	const struct work *lowest = NULL;

	for (uint32_t i = 0; i < engine_count; i++) {
		struct run *run = &engines[i].run;

		if (!has_a_run(&engines[i]) || !run->has_started ||
		    !fails_by_the_link(&engines[i], is_up)) {
			continue;
		}
		run->is_cut_off = true;
		if (lowest == NULL) {
			lowest = &run->work;
		}
	}
	return lowest;
}

bool runs_look(uint32_t number, uint32_t *channel, struct response *response)
{
	struct engine *engine = &engines[number];
	const struct run *run = &engine->run;
	uint32_t failed_at = 0;
	uint32_t status = ACCELERATOR_RESPONSE_STATUS_OK;

	if (!has_a_run(engine)) {
		return false;
	}
	switch (tensor_engine_finished(engine->device, &failed_at)) {
	case -EBUSY:
		stop_the_run_if_it_is_to(engine);
		return false;
	case 0:
		if (dma_engine_copy_to_host(
			    card_dma, run->to_host.address,
			    (const void *)(run->program->at + run->entry->output_offset),
			    run->entry->output_length) != 0) {
			status = ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY;
		}
		break;
	default:
		status = status_of_fault(tensor_engine_fault(engine->device));
	}
	*channel = run->work.channel;
	*response = end_the_run(engine, status, failed_at);
	return true;
}

/* Why the run that `request` of channel `channel` asks for, of `program` or of
 * NULL if there is no such program, is not to be, as the status to answer with,
 * or OK. `its_own` is the engine of the activation that it names, or NULL if it
 * names a program. */
static uint32_t why_refuse(uint32_t channel, const struct request *request,
			   const struct engine *its_own, const struct program *program)
{
	if (accelerator_frontend_aborts(card_frontend, channel, request->id)) {
		return ACCELERATOR_RESPONSE_STATUS_ABORTED;
	}
	if (program == NULL) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
	}
	if (its_own == NULL && runs_have_activated(program)) {
		return ACCELERATOR_RESPONSE_STATUS_ACTIVATED;
	}
	if (program->is_condemned) {
		return ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	}
	if (request->entry >= program->entries) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_ENTRY;
	}
	const struct entry *entry = &program->entry[request->entry];

	if (request->from_host.length != entry->input_length ||
	    request->to_host.length != entry->output_length) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_LENGTH;
	}
	return ACCELERATOR_RESPONSE_STATUS_OK;
}

/* Copies the input of `run` in, and has `engine` start on its steps. */
static enum answer begin(struct engine *engine, const struct run *run,
			 const struct host_buffer *input, struct response *response)
{
	const struct program *program = run->program;
	const struct entry *entry = run->entry;

	engine->run = *run;
	if (dma_engine_copy_from_host(card_dma, input->address,
				      (void *)(program->at + entry->input_offset),
				      entry->input_length) != 0) {
		*response = end_the_run(engine, ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY, 0);
		return ANSWERED;
	}
	/* What the link did before the run is not the run's, though it may be that
	 * of others that are under way. */
	errors_look_at_the_link();
	engine->run.has_started = true;
	tensor_engine_start(engine->device,
			    (const void *)(program->at + program->steps_offset +
					   (uintptr_t)entry->first_step * TENSOR_DESCRIPTOR_SIZE),
			    entry->steps);
	return UNDER_WAY;
}

enum answer runs_execute(uint32_t channel, const struct request *request, struct response *response)
{
	struct engine *its_own = engine_of(channel, request->handle);
	const struct program *program = its_own != NULL ? its_own->activation.program
							: programs_find(channel, request->handle);

	response->status = why_refuse(channel, request, its_own, program);
	if (response->status != ACCELERATOR_RESPONSE_STATUS_OK) {
		return ANSWERED;
	}
	struct engine *engine = its_own != NULL ? its_own : an_idle_engine();

	if (engine == NULL && all_are_activated()) {
		/* It would wait for something that may never come. */
		response->status = ACCELERATOR_RESPONSE_STATUS_NO_ENGINE;
		return ANSWERED;
	}
	if (engine == NULL || has_a_run(engine)) {
		return HAS_TO_WAIT;
	}
	const struct run run = {
		.program = program,
		.entry = &program->entry[request->entry],
		.work = {.channel = channel, .request = request->id, .engine = engine - engines},
		.to_host = request->to_host,
	};

	return begin(engine, &run, &request->from_host, response);
}
