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
 *
 * An engine may crash on a run. That is the end of the run and of nothing else:
 * the activation stays, and takes no more until its user has it activated again,
 * and the engine is mended meanwhile (crashes.c). The host is told of the crash
 * before the user is.
 */

#include <stdbool.h>

#include <zephyr/devicetree.h>
#include <zephyr/sys/util.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/accelerator_event.h>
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
	/* Whether the engine has been told to start on it. */
	bool has_started;
	/* Whether the card's link went down under it. It fails by that, though
	 * the link may be up again. */
	bool is_cut_off;
	/* Whether the card got too hot under it. It fails by that, though the
	 * card may have cooled since. */
	bool is_too_hot;
	/* What was seen of the engine since. */
	struct watch watch;
};

/* A program with an engine set aside for it. It is the program's channel's. */
struct activation {
	/* The handle that the host knows it by. */
	uint32_t handle;
	/* The program, or NULL if there is no activation. */
	const struct program *program;
	/* Whether its engine crashed on a run of it. */
	bool has_crashed;
};

/* One of the card's tensor engines, and who has it. */
struct engine {
	const struct device *device;
	/* The activation it is set aside for, if it is. A run on an engine that
	 * is not has borrowed it. */
	struct activation activation;
	/* The run that is under way on it, if one is. */
	struct run run;
	/* How that run ends, if the engine has crashed on it. The run is under
	 * way until the host has been told. */
	struct crash crash;
	struct mending mending;
	/* Whether it crashed and did not come back: it is used no more. */
	bool is_retired;
};

/* Engine n + 1, by its label. The first is card_engine, with no number. */
#define ENGINE_AFTER(n, _) DEVICE_DT_GET(DT_NODELABEL(UTIL_CAT(card_engine, UTIL_INC(n))))

/* The engines that a card may have, by number. */
static const struct device *const devices[MOST_ENGINES] = {
	DEVICE_DT_GET(DT_NODELABEL(card_engine)),
	LISTIFY(UTIL_DEC(MOST_ENGINES), ENGINE_AFTER, (, )),
};

/* And what is known of each, and how many of them the card has. None is touched
 * that it has not got. They are apart from `devices` so that they start as
 * zeros, which take no room in the firmware's image: its loader goes through
 * that byte by byte. */
static struct engine engines[MOST_ENGINES];
static uint32_t engine_count;

void runs_start(uint32_t count)
{
	engine_count = MIN(count, MOST_ENGINES);
	for (uint32_t i = 0; i < engine_count; i++) {
		engines[i].device = devices[i];
	}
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
	return !is_set_aside(engine) && !has_a_run(engine) &&
	       !crashes_are_mending(&engine->mending) && !engine->is_retired;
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

uint32_t runs_retired_engines(void)
{
	uint32_t retired = 0;

	for (uint32_t i = 0; i < engine_count; i++) {
		retired += engines[i].is_retired;
	}
	return retired;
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

/* Whether activations have every engine that is not retired. */
static bool all_are_activated(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (!is_set_aside(&engines[i]) && !engines[i].is_retired) {
			return false;
		}
	}
	return true;
}

/* Refuses a request with `status`. */
static void refuse(struct response *response, uint32_t status)
{
	response->status = status;
	if (status == ACCELERATOR_RESPONSE_STATUS_CRASHED ||
	    status == ACCELERATOR_RESPONSE_STATUS_TOO_HOT) {
		/* No step: a run that ended so at step 0 would look the same. */
		response->detail = ACCELERATOR_RESPONSE_DETAIL_NOT_STARTED;
	}
}

/* Has the activation of `engine` take runs again, if it has crashed. */
static enum answer restart(struct engine *engine, struct response *response)
{
	if (crashes_are_mending(&engine->mending)) {
		return HAS_TO_WAIT;
	}
	if (!engine->activation.has_crashed) {
		refuse(response, ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE);
		return ANSWERED;
	}
	uint32_t reason = programs_why_refuse(engine->activation.program);

	if (reason != ACCELERATOR_RESPONSE_STATUS_OK) {
		refuse(response, reason);
		return ANSWERED;
	}
	if (engine->is_retired) {
		struct engine *another = an_idle_engine();

		if (another == NULL) {
			refuse(response, ACCELERATOR_RESPONSE_STATUS_NO_ENGINE);
			return ANSWERED;
		}
		another->activation = engine->activation;
		engine->activation.program = NULL;
		engine = another;
	}
	engine->activation.has_crashed = false;
	response->status = ACCELERATOR_RESPONSE_STATUS_OK;
	response->handle = engine->activation.handle;
	response->engines = BIT(engine - engines);
	return ANSWERED;
}

/* Sets an idle engine aside for the program that `request` of channel `channel`
 * names. */
static void activate(uint32_t channel, const struct request *request, struct response *response)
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
	uint32_t reason = programs_why_refuse(program);

	if (reason != ACCELERATOR_RESPONSE_STATUS_OK) {
		refuse(response, reason);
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

enum answer runs_activate(uint32_t channel, const struct request *request,
			  struct response *response)
{
	struct engine *engine = engine_of(channel, request->handle);

	if (engine != NULL) {
		return restart(engine, response);
	}
	activate(channel, request, response);
	return ANSWERED;
}

enum answer runs_deactivate(uint32_t channel, uint32_t handle, struct response *response)
{
	struct engine *engine = engine_of(channel, handle);

	if (engine == NULL) {
		response->status = ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
		return ANSWERED;
	}
	if (has_a_run(engine) || crashes_are_mending(&engine->mending)) {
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

/* Where the steps of `run` are in the card's memory. */
static uintptr_t where_it_starts(const struct run *run)
{
	return run->program->at + run->program->steps_offset +
	       (uintptr_t)run->entry->first_step * TENSOR_DESCRIPTOR_SIZE;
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
	if (run->is_too_hot) {
		return ACCELERATOR_RESPONSE_STATUS_TOO_HOT;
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
 * and the program uses it, that the card gets too hot, and that the host asks, by aborting the
 * channel's runs or by disabling the channel. A channel that was disabled has its run aborted, and
 * nobody reads the answer.
 */
static void stop_the_run_if_it_is_to(struct engine *engine)
{
	struct run *run = &engine->run;
	const struct work *work = &run->work;

	if (run->watch.is_to_stop) {
		return;
	}
	if (what_hit(run) != ACCELERATOR_RESPONSE_STATUS_OK ||
	    accelerator_frontend_disabled(card_frontend, work->channel) ||
	    accelerator_frontend_aborts(card_frontend, work->channel, work->request)) {
		crashes_tell_to_stop(engine->device, &run->watch);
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

bool runs_need_a_look(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (has_a_run(&engines[i]) || crashes_are_mending(&engines[i].mending)) {
			return true;
		}
	}
	return false;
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
	struct tensor_engine_word word;

	tensor_engine_ask(engine->device, &word);
	if ((word.status & TENSOR_ENGINE_STATUS_BUSY) != 0) {
		return !is_up && engine->run.program->uses_the_link;
	}
	return word.fault == TENSOR_ENGINE_FAULT_LINK_DOWN;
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

const struct work *runs_fail_by_the_heat(void)
{
	const struct work *lowest = NULL;

	for (uint32_t i = 0; i < engine_count; i++) {
		struct run *run = &engines[i].run;
		struct tensor_engine_word word;

		if (!has_a_run(&engines[i])) {
			continue;
		}
		/* One that its engine has finished is well. */
		tensor_engine_ask(engines[i].device, &word);
		if ((word.status & TENSOR_ENGINE_STATUS_BUSY) == 0) {
			continue;
		}
		run->is_too_hot = true;
		if (lowest == NULL) {
			lowest = &run->work;
		}
	}
	return lowest;
}

/* Whether a crash ends the run of `engine`. */
static bool has_crashed_on_its_run(const struct engine *engine)
{
	return engine->crash.reason != ACCELERATOR_EVENT_ENGINE_CRASH_NONE;
}

/*
 * Stops the workload whose `engine` has crashed, for `reason`, and has the engine
 * mended.
 *
 * The run stays where it is until its host has been told, so nothing more is begun
 * on the engine, and the program's memory holds still.
 */
static void contain(struct engine *engine, uint32_t reason)
{
	const struct run *run = &engine->run;
	const struct program *program = run->program;
	struct crash *crash = &engine->crash;

	programs_shut_the_window_of(program);
	*crash = (struct crash){
		.reason = reason,
		.work = run->work,
		.program = program,
		.activation = is_set_aside(engine) ? engine->activation.handle : 0,
		.list = where_it_starts(run),
		.steps = run->entry->steps,
	};
	/* What the reset wipes is read first. */
	crashes_examine(engine->device, crash);
	crashes_start_mending(engine->device, &engine->mending);
	errors_start_saving(crash);
}

/* Tells the host of the crash on the run of `engine`, and ends that run. Returns
 * the response to it. An engine has crashed whatever else has hit the run, and
 * that is what it ends with: its activation takes no more. */
static struct response end_the_crashed_run(struct engine *engine)
{
	struct crash *crash = &engine->crash;

	errors_report_the_crash(crash);
	crash->reason = ACCELERATOR_EVENT_ENGINE_CRASH_NONE;
	engine->run.program = NULL;
	/* Not before: whoever is refused for the crash hears of it after this. */
	if (is_set_aside(engine)) {
		engine->activation.has_crashed = true;
	}
	programs_note_the_crash_of(crash->program);
	return (struct response){
		.id = crash->work.request,
		.status = ACCELERATOR_RESPONSE_STATUS_CRASHED,
		.detail = crash->step,
	};
}

/* Sees whether `engine`, which has crashed, is well by now. If it does not come
 * back it is used no more, and the host is told. The card dies with its last. */
static void look_at_the_mending(struct engine *engine)
{
	if (crashes_mend(engine->device, &engine->mending)) {
		return;
	}
	engine->is_retired = true;
	errors_report_a_retirement(engine - engines, runs_retired_engines() == engine_count);
}

enum look runs_look(uint32_t number, uint32_t *channel, struct response *response)
{
	struct engine *engine = &engines[number];
	struct run *run = &engine->run;
	struct tensor_engine_word word;
	uint32_t status = ACCELERATOR_RESPONSE_STATUS_OK;

	if (!has_a_run(engine)) {
		/* Only now that its host has been told of the crash: what comes of
		 * the engine is the next thing that it hears. */
		if (crashes_are_mending(&engine->mending)) {
			look_at_the_mending(engine);
		}
		return NOTHING_TO_DO;
	}
	if (has_crashed_on_its_run(engine)) {
		if (errors_save_more_of(&engine->crash)) {
			return MORE_TO_DO;
		}
		*channel = run->work.channel;
		*response = end_the_crashed_run(engine);
		return ENDED;
	}
	uint32_t reason = crashes_look(engine->device, &run->watch, run->entry->steps, &word);

	if (reason != ACCELERATOR_EVENT_ENGINE_CRASH_NONE) {
		contain(engine, reason);
		return MORE_TO_DO;
	}
	switch (word.status) {
	case TENSOR_ENGINE_STATUS_BUSY:
		stop_the_run_if_it_is_to(engine);
		return NOTHING_TO_DO;
	case TENSOR_ENGINE_STATUS_DONE:
		if (dma_engine_copy_to_host(
			    card_dma, run->to_host.address,
			    (const void *)(run->program->at + run->entry->output_offset),
			    run->entry->output_length) != 0) {
			status = ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY;
		}
		break;
	default:
		status = status_of_fault(word.fault);
	}
	*channel = run->work.channel;
	*response = end_the_run(engine, status, word.failed_at);
	return ENDED;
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
	uint32_t reason = programs_why_refuse(program);

	if (reason != ACCELERATOR_RESPONSE_STATUS_OK) {
		return reason;
	}
	if (its_own != NULL && its_own->activation.has_crashed) {
		return ACCELERATOR_RESPONSE_STATUS_CRASHED;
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
	tensor_engine_start(engine->device, (const void *)where_it_starts(run), entry->steps);
	return UNDER_WAY;
}

enum answer runs_execute(uint32_t channel, const struct request *request, struct response *response)
{
	struct engine *its_own = engine_of(channel, request->handle);
	const struct program *program = its_own != NULL ? its_own->activation.program
							: programs_find(channel, request->handle);

	uint32_t reason = why_refuse(channel, request, its_own, program);

	if (reason != ACCELERATOR_RESPONSE_STATUS_OK) {
		refuse(response, reason);
		return ANSWERED;
	}
	struct engine *engine = its_own != NULL ? its_own : an_idle_engine();

	if (engine == NULL && all_are_activated()) {
		/* It would wait for something that may never come. */
		response->status = ACCELERATOR_RESPONSE_STATUS_NO_ENGINE;
		return ANSWERED;
	}
	if (!sensors_have_looked()) {
		/* It may have been reset while it was too hot. */
		return HAS_TO_WAIT;
	}
	if (sensors_say_it_is_too_hot()) {
		refuse(response, ACCELERATOR_RESPONSE_STATUS_TOO_HOT);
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
