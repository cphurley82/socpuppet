/*
 * The runs: an EXECUTE, from when it is asked for until it is answered.
 *
 * To start one its input is copied in, and the tensor engine is told where the
 * steps are. When the engine has carried them out the output is copied back.
 *
 * Nothing here waits for the engine, which takes as long as other cards make
 * it. The run that is under way is a note, and the loop in main.c has it
 * looked at each time round.
 */

#include <errno.h>
#include <stdbool.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/accelerator_response.h>
#include <socpuppet/regs/tensor_descriptor.h>
#include <socpuppet/regs/tensor_engine.h>

#include "card.h"

/* The run that is under way. */
static struct {
	/* The program it is of, or NULL if there is none, and which of its
	 * entries. */
	const struct program *program;
	const struct entry *entry;
	struct work work;
	/* Where its output goes. */
	struct host_buffer to_host;
	/* Why the firmware has told the engine to stop it, as the status to
	 * answer with, or OK if it has not. */
	uint32_t stopped_for;
} running;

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
 * Has the engine stop the run that is under way, if there is a reason to. A
 * later look finds it stopped.
 *
 * A step that waits waits as long as its peers take, so the firmware has
 * no patience of its own. The reasons are that the host asks, by aborting the
 * channel's runs or by disabling the channel, that the card's link goes down
 * meanwhile, and that the program's memory has an error that could not be put
 * right. A channel that was disabled has its run aborted, and nobody reads
 * the answer.
 */
static void stop_the_run_if_it_is_to(void)
{
	const struct work *work = &running.work;

	if (running.stopped_for != ACCELERATOR_RESPONSE_STATUS_OK) {
		return;
	}
	if (accelerator_frontend_disabled(card_frontend, work->channel) ||
	    accelerator_frontend_aborts(card_frontend, work->channel, work->request)) {
		running.stopped_for = ACCELERATOR_RESPONSE_STATUS_ABORTED;
	} else if (errors_watch_the_link()) {
		running.stopped_for = ACCELERATOR_RESPONSE_STATUS_LINK_DOWN;
	} else if (running.program->is_condemned) {
		running.stopped_for = ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	} else {
		return;
	}
	tensor_engine_abort(card_engine);
}

/*
 * Forgets the run that was under way, which ended with `status`, at step
 * `failed_at` if a step failed. Returns the response to it.
 *
 * What went wrong inside the card is reported first, so that the host never
 * knows less than the user of the run does.
 */
static struct response end_the_run(uint32_t status, uint32_t failed_at)
{
	const struct work *work = &running.work;

	errors_look_at_the_memory();
	errors_report_the_link(status == ACCELERATOR_RESPONSE_STATUS_LINK_DOWN ? work : NULL);
	if (status == ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT) {
		errors_report_the_engine(failed_at, work);
	}
	if (running.program->is_condemned) {
		status = ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	}
	running.program = NULL;
	return (struct response){.id = work->request, .status = status, .detail = failed_at};
}

const struct work *runs_under_way(void)
{
	return running.program != NULL ? &running.work : NULL;
}

uint32_t runs_request_on(const struct program *program)
{
	return program == running.program ? running.work.request : 0;
}

bool runs_look(struct response *response)
{
	uint32_t failed_at = 0;
	uint32_t status = ACCELERATOR_RESPONSE_STATUS_OK;

	switch (tensor_engine_finished(card_engine, &failed_at)) {
	case -EBUSY:
		stop_the_run_if_it_is_to();
		return false;
	case 0:
		if (dma_engine_copy_to_host(
			    card_dma, running.to_host.address,
			    (const void *)(running.program->at + running.entry->output_offset),
			    running.entry->output_length) != 0) {
			status = ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY;
		}
		break;
	default: {
		uint32_t fault = tensor_engine_fault(card_engine);

		status = fault == TENSOR_ENGINE_FAULT_ABORTED &&
					 running.stopped_for != ACCELERATOR_RESPONSE_STATUS_OK
				 ? running.stopped_for
				 : status_of_fault(fault);
	}
	}
	*response = end_the_run(status, failed_at);
	return true;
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

bool runs_execute(uint32_t channel, const struct request *request, struct response *response)
{
	const struct program *program = programs_find(channel, request->handle);

	*response = (struct response){.id = request->id,
				      .status = why_refuse(channel, request, program)};
	if (response->status != ACCELERATOR_RESPONSE_STATUS_OK) {
		return true;
	}
	if (running.program != NULL) {
		return false;
	}
	const struct entry *entry = &program->entry[request->entry];

	running.program = program;
	running.entry = entry;
	running.work = (struct work){.channel = channel, .request = request->id};
	running.to_host = request->to_host;
	running.stopped_for = ACCELERATOR_RESPONSE_STATUS_OK;
	if (dma_engine_copy_from_host(card_dma, request->from_host.address,
				      (void *)(program->at + entry->input_offset),
				      entry->input_length) != 0) {
		*response = end_the_run(ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY, 0);
		return true;
	}
	/* What the link did before the run is not the run's. */
	errors_report_the_link(NULL);
	tensor_engine_start(card_engine,
			    (const void *)(program->at + program->steps_offset +
					   (uintptr_t)entry->first_step * TENSOR_DESCRIPTOR_SIZE),
			    entry->steps);
	return false;
}
