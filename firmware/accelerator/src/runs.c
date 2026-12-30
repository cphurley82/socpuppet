/*
 * The runs: an EXECUTE, from when it is asked for until it is answered.
 *
 * To start one its input is copied in, and the tensor engine is told where the
 * steps are. When the engine has carried them out the output is copied back.
 *
 * Nothing here waits for an engine, which takes as long as other cards make
 * it. A run that is under way is a note of its engine's, and the loop in main.c
 * has it looked at each time round. A run borrows an idle engine, so there are
 * as many under way at once as the card has engines.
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
	/* Why the firmware has told the engine to stop it, as the status to
	 * answer with, or OK if it has not. */
	uint32_t stopped_for;
	/* Whether the card's link has gone down since it began. It may be up
	 * again. */
	bool link_went_down;
};

/* One of the card's tensor engines, and the run that it has. */
struct engine {
	const struct device *device;
	struct run run;
};

/* The most engines a card has. The board has them all, and a card may have
 * fewer: none is touched that this one has not got. */
#define MOST_ENGINES DT_NUM_INST_STATUS_OKAY(socpuppet_tensor_engine)
/* Engine n + 1, by its label. The first is card_engine, with no number. */
#define ENGINE_AFTER(n, _)                                                                         \
	{                                                                                          \
		.device = DEVICE_DT_GET(DT_NODELABEL(UTIL_CAT(card_engine, UTIL_INC(n)))),         \
	}

/* The engines, by number, and how many of them the card has. */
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
	default:
		return ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT;
	}
}

/*
 * Has `engine` stop its run, if there is a reason to. A later look finds it
 * stopped.
 *
 * A step that waits waits as long as its peers take, so the firmware has
 * no patience of its own. The reasons are that the host asks, by aborting the
 * channel's runs or by disabling the channel, that the card's link goes down
 * meanwhile, and that the program's memory has an error that could not be put
 * right. A channel that was disabled has its run aborted, and nobody reads
 * the answer.
 */
static void stop_the_run_if_it_is_to(struct engine *engine)
{
	struct run *run = &engine->run;
	const struct work *work = &run->work;

	if (run->stopped_for != ACCELERATOR_RESPONSE_STATUS_OK) {
		return;
	}
	if (accelerator_frontend_disabled(card_frontend, work->channel) ||
	    accelerator_frontend_aborts(card_frontend, work->channel, work->request)) {
		run->stopped_for = ACCELERATOR_RESPONSE_STATUS_ABORTED;
	} else if (!errors_watch_the_link() && run->link_went_down) {
		run->stopped_for = ACCELERATOR_RESPONSE_STATUS_LINK_DOWN;
	} else if (run->program->is_condemned) {
		run->stopped_for = ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	} else {
		return;
	}
	tensor_engine_abort(engine->device);
}

/*
 * Forgets the run of `engine`, which ended with `status`, at step `failed_at`
 * if a step failed. Returns the response to it.
 *
 * What went wrong inside the card is reported first, so that the host never
 * knows less than the user of the run does.
 */
static struct response end_the_run(struct engine *engine, uint32_t status, uint32_t failed_at)
{
	struct run *run = &engine->run;
	const struct work *work = &run->work;

	errors_look_at_the_memory();
	errors_report_the_link(status == ACCELERATOR_RESPONSE_STATUS_LINK_DOWN ? work : NULL);
	if (status == ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT) {
		errors_report_the_engine(failed_at, work);
	}
	if (run->program->is_condemned) {
		status = ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	}
	run->program = NULL;
	return (struct response){.id = work->request, .status = status, .detail = failed_at};
}

bool runs_are_under_way(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (engines[i].run.program != NULL) {
			return true;
		}
	}
	return false;
}

bool runs_include_one_of(uint32_t channel)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (engines[i].run.program != NULL && engines[i].run.work.channel == channel) {
			return true;
		}
	}
	return false;
}

uint32_t runs_request_on(const struct program *program)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (engines[i].run.program == program) {
			return engines[i].run.work.request;
		}
	}
	return 0;
}

void runs_note_that_the_link_went_down(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		engines[i].run.link_went_down = true;
	}
}

bool runs_look(uint32_t number, uint32_t *channel, struct response *response)
{
	struct engine *engine = &engines[number];
	const struct run *run = &engine->run;
	uint32_t failed_at = 0;
	uint32_t status = ACCELERATOR_RESPONSE_STATUS_OK;

	if (run->program == NULL) {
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
	default: {
		uint32_t fault = tensor_engine_fault(engine->device);

		status = fault == TENSOR_ENGINE_FAULT_ABORTED &&
					 run->stopped_for != ACCELERATOR_RESPONSE_STATUS_OK
				 ? run->stopped_for
				 : status_of_fault(fault);
	}
	}
	*channel = run->work.channel;
	*response = end_the_run(engine, status, failed_at);
	return true;
}

/* The first engine that has no run, or NULL if each has one. */
static struct engine *an_idle_engine(void)
{
	for (uint32_t i = 0; i < engine_count; i++) {
		if (engines[i].run.program == NULL) {
			return &engines[i];
		}
	}
	return NULL;
}

/* Why the run that `request` of channel `channel` asks for, of `program` or of
 * NULL if there is no such program, is not to be, as the status to answer with,
 * or OK. */
static uint32_t why_refuse(uint32_t channel, const struct request *request,
			   const struct program *program)
{
	if (accelerator_frontend_aborts(card_frontend, channel, request->id)) {
		return ACCELERATOR_RESPONSE_STATUS_ABORTED;
	}
	if (program == NULL) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
	}
	/* The firmware may have been long at another channel's request. */
	errors_look_at_the_memory();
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
	errors_report_the_link(NULL);
	engine->run.link_went_down = false;
	tensor_engine_start(engine->device,
			    (const void *)(program->at + program->steps_offset +
					   (uintptr_t)entry->first_step * TENSOR_DESCRIPTOR_SIZE),
			    entry->steps);
	return UNDER_WAY;
}

enum answer runs_execute(uint32_t channel, const struct request *request, struct response *response)
{
	const struct program *program = programs_find(channel, request->handle);

	response->status = why_refuse(channel, request, program);
	if (response->status != ACCELERATOR_RESPONSE_STATUS_OK) {
		return ANSWERED;
	}
	struct engine *engine = an_idle_engine();

	if (engine == NULL) {
		return HAS_TO_WAIT;
	}
	const struct run run = {
		.program = program,
		.entry = &program->entry[request->entry],
		.work = {.channel = channel, .request = request->id},
		.to_host = request->to_host,
	};

	return begin(engine, &run, &request->from_host, response);
}
