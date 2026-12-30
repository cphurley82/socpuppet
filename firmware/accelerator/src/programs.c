/*
 * The requests the card answers, and the programs it holds.
 *
 * A program's image is a header (regs/accelerator_program.rdl), its steps
 * as the tensor engine's descriptors (regs/tensor_descriptor.rdl), and its
 * constants. A LOAD copies the image whole into a piece of the card's
 * memory as big as the header's MEMORY says, and makes each step's
 * addresses the card's: in the image they are counted from its first
 * byte. An EXECUTE copies the input in and starts the tensor engine on the
 * steps. When the engine has carried them out the output is copied back.
 *
 * Nothing here waits for the engine, which takes as long as other cards make
 * it. The run that is under way is a note, and the loop in main.c has it
 * looked at each time round.
 *
 * A program of the third layout has a table of entries
 * (regs/accelerator_entry.rdl): each is some of its steps in a row, with
 * an input and an output of its own, and an EXECUTE says which it runs.
 * A program with no table is one entry, all its steps on the header's
 * input and output. The entries share the rest: a LOAD checks every step
 * whichever entry it is in, and keeps the table.
 *
 * A program of the second layout may also export a piece of its memory:
 * other cards on the scale-up link may reach it while it is loaded. The
 * scale-up port has one window, so one program at a time may export, and
 * its unload closes the window. A step's tensor in another card's memory
 * is left as it is: what that card exports is that card's to know.
 *
 * A program belongs to the channel its LOAD came by. On any other channel
 * there is no such program, and it goes when its own channel does.
 */

#include <errno.h>
#include <stdbool.h>

#include <zephyr/sys/util.h>
#include <zephyr/toolchain.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/drivers/scale_up_port.h>
#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/accelerator_entry.h>
#include <socpuppet/regs/accelerator_identity.h>
#include <socpuppet/regs/accelerator_program.h>
#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_response.h>
#include <socpuppet/regs/tensor_descriptor.h>
#include <socpuppet/regs/tensor_engine.h>

#include "card.h"

BUILD_ASSERT(sizeof(FIRMWARE_NAME) - 1 <= ACCELERATOR_IDENTITY_FIRMWARE_NAME_SIZE,
	     "the firmware's name is longer than an identity has room for");

/* The most programs the card holds at once. */
#define MOST_PROGRAMS 16
/* The most entries of a program the card keeps. */
#define MOST_ENTRIES  ACCELERATOR_PROGRAM_ENTRIES_MOST
/* A header passes through CARD_HEADER_AT, which the identity's place ends. */
BUILD_ASSERT(ACCELERATOR_PROGRAM_SIZE <= CARD_IDENTITY_AT - CARD_HEADER_AT,
	     "A program's header is bigger than the firmware's room for one.");
/* The most operands a step has, as many as a descriptor has room for. */
#define MOST_OPERANDS       (TENSOR_DESCRIPTOR_OPERAND_ADDRESS_SIZE / sizeof(uint32_t))
/* Where each program starts: at a multiple of this, so that a tensor of
 * floats in it is aligned however it is read. */
#define ALIGNMENT           16U
/* The memory for programs: all the card's but what the firmware keeps. */
#define ARENA_BASE          (CARD_MEMORY_BASE + CARD_OWN)
/* How much of the long work of loading a program is done between two feeds of
 * the watchdog: each is tens of milliseconds of the card's time. */
#define STEPS_BETWEEN_FEEDS 1024U
#define BYTES_BETWEEN_FEEDS MB(1)

/* One way into a program, as regs/accelerator_entry.rdl lays it out. */
struct entry {
	uint32_t first_step;
	uint32_t steps;
	uint32_t input_offset;
	uint32_t input_length;
	uint32_t output_offset;
	uint32_t output_length;
};

struct program {
	/* The handle the host knows it by: 0 for a slot with no program. */
	uint32_t handle;
	/* The channel its LOAD came by: nobody else's to name. */
	uint32_t channel;
	/* Where its image is, and how much memory it has from there: the
	 * header's MEMORY, and that rounded up to the next program's start. */
	uintptr_t at;
	uint32_t memory;
	uint32_t allocated;
	uint32_t steps_offset;
	uint32_t steps;
	/* Its entries: one, all its steps, unless its image has a table. */
	uint32_t entries;
	struct entry entry[MOST_ENTRIES];
	/* The piece of its memory other cards may reach: none if 0 long. */
	uint32_t export_offset;
	uint32_t export_length;
	/* Whether its memory has an error that could not be put right. */
	bool is_condemned;
};

/* How many bytes of memory there are for programs: what the straps say,
 * less what the firmware keeps. */
static uint32_t arena_size;
static struct program programs[MOST_PROGRAMS];
static uint32_t last_handle;
/* The handle of the program whose export the port's window is: 0 for
 * none. */
static uint32_t exporter;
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

void programs_start(uint32_t memory_size)
{
	arena_size = memory_size > CARD_OWN ? memory_size - CARD_OWN : 0;
}

uint32_t programs_memory_size(void)
{
	return arena_size;
}

/* Unloads `program`: its memory is free, and its slot. */
static void forget(struct program *program)
{
	if (program->handle == exporter) {
		/* Its memory is no longer its: no other card may reach it. */
		scale_up_port_close_window(card_port);
		exporter = 0;
	}
	program->handle = 0;
}

void programs_forget(uint32_t channel)
{
	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		if (programs[i].handle != 0 && programs[i].channel == channel) {
			forget(&programs[i]);
		}
	}
}

bool programs_condemn(uint32_t address, struct work *hit)
{
	uintptr_t at = CARD_MEMORY_BASE + address;

	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		struct program *program = &programs[i];

		if (program->handle == 0 || at < program->at ||
		    at - program->at >= program->allocated) {
			continue;
		}
		program->is_condemned = true;
		if (program->handle == exporter) {
			/* The port's window is still its, until it is unloaded,
			 * but shut: no other card is to read what is bad. */
			scale_up_port_close_window(card_port);
		}
		*hit = (struct work){
			.channel = program->channel,
			.request = program == running.program ? running.work.request : 0,
		};
		return true;
	}
	return false;
}

static uint32_t held(void)
{
	uint32_t count = 0;

	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		count += programs[i].handle != 0;
	}
	return count;
}

static uint32_t memory_free(void)
{
	uint32_t free = arena_size;

	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		if (programs[i].handle != 0) {
			free -= programs[i].allocated;
		}
	}
	return free;
}

/* The program `handle` names on channel `channel`, or NULL if none does: one
 * loaded on another channel is no program on this one. */
static struct program *find(uint32_t channel, uint32_t handle)
{
	/* 0 is the handle of a slot with no program, never a program's. */
	if (handle == 0) {
		return NULL;
	}
	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		if (programs[i].handle == handle && programs[i].channel == channel) {
			return &programs[i];
		}
	}
	return NULL;
}

/* Whether `length` bytes from `offset` are within `size` bytes. */
static bool inside(uint32_t offset, uint64_t length, uint32_t size)
{
	return (uint64_t)offset + length <= size;
}

/*
 * Whether `length` bytes at `at` are in the arena, and overlap no
 * program's.
 */
static bool fits(uintptr_t at, uint64_t length)
{
	if (at + length > (uint64_t)ARENA_BASE + arena_size) {
		return false;
	}
	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		const struct program *other = &programs[i];

		if (other->handle != 0 && at < other->at + other->allocated &&
		    other->at < at + length) {
			return false;
		}
	}
	return true;
}

/*
 * Where `length` bytes fit: the lowest of the arena's start and the ends of
 * the programs it holds that has room, or 0 if none has. It is first fit,
 * the simplest way there is.
 */
static uintptr_t room_for(uint64_t length)
{
	uintptr_t lowest = fits(ARENA_BASE, length) ? ARENA_BASE : 0;

	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		uintptr_t end = programs[i].at + programs[i].allocated;

		if (programs[i].handle != 0 && (lowest == 0 || end < lowest) && fits(end, length)) {
			lowest = end;
		}
	}
	return lowest;
}

static struct program *a_free_slot(void)
{
	for (size_t i = 0; i < MOST_PROGRAMS; i++) {
		if (programs[i].handle == 0) {
			return &programs[i];
		}
	}
	return NULL;
}

static uint32_t identify(const struct host_buffer *into)
{
	if (into->length < ACCELERATOR_IDENTITY_SIZE) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_LENGTH;
	}
	uintptr_t at = CARD_IDENTITY_AT;
	struct scale_up_port_state link;

	scale_up_port_state(card_port, &link);
	memset((void *)at, 0, ACCELERATOR_IDENTITY_SIZE);
	put_word(at, ACCELERATOR_IDENTITY_MEMORY_SIZE, arena_size);
	put_word(at, ACCELERATOR_IDENTITY_MEMORY_FREE, memory_free());
	put_word(at, ACCELERATOR_IDENTITY_PROGRAMS, held());
	put_word(at, ACCELERATOR_IDENTITY_MOST_PROGRAMS, MOST_PROGRAMS);
	put_word(at, ACCELERATOR_IDENTITY_SERIAL_NUMBER,
		 accelerator_frontend_serial_number(card_frontend));
	put_word(at, ACCELERATOR_IDENTITY_INTERFACE_VERSION,
		 errors_are_reported() ? ACCELERATOR_IDENTITY_INTERFACE_VERSION_SIXTH
				       : ACCELERATOR_IDENTITY_INTERFACE_VERSION_FIFTH);
	if (link.assigned) {
		put_word(at, ACCELERATOR_IDENTITY_ACCELERATOR_ID,
			 link.accelerator_id | ACCELERATOR_IDENTITY_ACCELERATOR_ID_ASSIGNED);
	}
	put_word(at, ACCELERATOR_IDENTITY_LINK, link.up ? ACCELERATOR_IDENTITY_LINK_UP : 0);
	put_word(at, ACCELERATOR_IDENTITY_SWITCH_PORT, link.far_end);
	put_word(at, ACCELERATOR_IDENTITY_FIRMWARE_VERSION, FIRMWARE_VERSION);
	/* Without its terminating zero: the name may fill its 16 bytes, and
	 * the zeros after a shorter one are there already. */
	memcpy((void *)(at + ACCELERATOR_IDENTITY_FIRMWARE_NAME), FIRMWARE_NAME,
	       sizeof(FIRMWARE_NAME) - 1);
	if (dma_engine_copy_to_host(card_dma, into->address, (const void *)at,
				    ACCELERATOR_IDENTITY_SIZE) != 0) {
		return ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY;
	}
	return ACCELERATOR_RESPONSE_STATUS_OK;
}

/* Zeros `length` bytes of the programs' memory. */
static void clear(uintptr_t at, uint32_t length)
{
	while (length != 0) {
		uint32_t piece = MIN(length, BYTES_BETWEEN_FEEDS);

		watchdog_feed();
		memset((void *)at, 0, piece);
		at += piece;
		length -= piece;
	}
}

/*
 * Makes the address of one tensor of a step the card's, from the image's.
 * Returns false if the tensor is outside the program's memory.
 */
static bool relocate_tensor(const struct program *program, uintptr_t step, uint32_t address,
			    uint32_t length)
{
	uint32_t offset = word_at(step, address);

	if (!inside(offset, word_at(step, length), program->memory)) {
		return false;
	}
	put_word(step, address, (uint32_t)(program->at + offset));
	return true;
}

/*
 * Makes each step's addresses the card's, from the image's, but for a
 * tensor in another card's memory. Returns false if a step names memory
 * outside the program's own.
 */
static bool relocate(const struct program *program)
{
	for (uint32_t index = 0; index < program->steps; index++) {
		if (index % STEPS_BETWEEN_FEEDS == 0) {
			watchdog_feed();
		}
		uintptr_t step =
			program->at + program->steps_offset + index * TENSOR_DESCRIPTOR_SIZE;
		uint32_t operands = word_at(step, TENSOR_DESCRIPTOR_OPERANDS);

		if (operands > MOST_OPERANDS) {
			return false;
		}
		uint32_t remote = word_at(step, TENSOR_DESCRIPTOR_REMOTE);

		for (uint32_t i = 0; i < operands; i++) {
			if ((remote & BIT(TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT + i)) != 0) {
				continue;
			}
			if (!relocate_tensor(
				    program, step,
				    TENSOR_DESCRIPTOR_OPERAND_ADDRESS + i * sizeof(uint32_t),
				    TENSOR_DESCRIPTOR_OPERAND_LENGTH + i * sizeof(uint32_t))) {
				return false;
			}
		}
		if ((remote & TENSOR_DESCRIPTOR_REMOTE_RESULT) == 0 &&
		    !relocate_tensor(program, step, TENSOR_DESCRIPTOR_RESULT_ADDRESS,
				     TENSOR_DESCRIPTOR_RESULT_LENGTH)) {
			return false;
		}
	}
	return true;
}

/*
 * Whether an entry is one the program can have: its steps are the
 * program's, at least one of them, and its input and its output are within
 * the program's memory.
 */
static bool entry_is_within(const struct entry *entry, const struct program *program)
{
	return entry->steps != 0 && (uint64_t)entry->first_step + entry->steps <= program->steps &&
	       inside(entry->input_offset, entry->input_length, program->memory) &&
	       inside(entry->output_offset, entry->output_length, program->memory);
}

/*
 * Takes the program's entries from the table at `table` of its image, now
 * in the card's memory.
 */
static void keep_the_entries(struct program *program, uintptr_t table)
{
	for (uint32_t number = 0; number < program->entries; number++) {
		uintptr_t at = table + number * ACCELERATOR_ENTRY_SIZE;

		program->entry[number] = (struct entry){
			.first_step = word_at(at, ACCELERATOR_ENTRY_FIRST_STEP),
			.steps = word_at(at, ACCELERATOR_ENTRY_STEPS),
			.input_offset = word_at(at, ACCELERATOR_ENTRY_INPUT_OFFSET),
			.input_length = word_at(at, ACCELERATOR_ENTRY_INPUT_LENGTH),
			.output_offset = word_at(at, ACCELERATOR_ENTRY_OUTPUT_OFFSET),
			.output_length = word_at(at, ACCELERATOR_ENTRY_OUTPUT_LENGTH),
		};
	}
}

static struct response load(uint32_t channel, const struct request *request)
{
	struct response response = {.id = request->id};
	const struct host_buffer *image = &request->from_host;
	uintptr_t header = CARD_HEADER_AT;

	if (image->length < ACCELERATOR_PROGRAM_SIZE) {
		response.status = ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM;
		return response;
	}
	if (dma_engine_copy_from_host(card_dma, image->address, (void *)header,
				      ACCELERATOR_PROGRAM_SIZE) != 0) {
		response.status = ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY;
		return response;
	}
	uint32_t version = word_at(header, ACCELERATOR_PROGRAM_VERSION);

	if (word_at(header, ACCELERATOR_PROGRAM_MAGIC) != ACCELERATOR_PROGRAM_MAGIC_NUMBER ||
	    (version != ACCELERATOR_PROGRAM_VERSION_FIRST &&
	     version != ACCELERATOR_PROGRAM_VERSION_SECOND &&
	     version != ACCELERATOR_PROGRAM_VERSION_THIRD)) {
		response.status = ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM;
		return response;
	}
	if (word_at(header, ACCELERATOR_PROGRAM_IMAGE_LENGTH) != image->length) {
		response.status = ACCELERATOR_RESPONSE_STATUS_BAD_LENGTH;
		return response;
	}
	/* The program while it is worked out, before it has a slot. It is
	 * kept off the stack: with its entries it is some 400 bytes, and the
	 * thread that answers has only two kilobytes of stack. */
	static struct program program;

	memset(&program, 0, sizeof(program));
	program.channel = channel;
	program.memory = word_at(header, ACCELERATOR_PROGRAM_MEMORY);
	program.steps_offset = word_at(header, ACCELERATOR_PROGRAM_STEPS_OFFSET);
	program.steps = word_at(header, ACCELERATOR_PROGRAM_STEPS);
	/* Where the image's table of entries is: nowhere, for a program of
	 * the layouts before the third. */
	uint32_t entries_offset = 0;
	uint32_t entries_in_table = 0;

	/* The first layout has no export: those words are not its. */
	if (version != ACCELERATOR_PROGRAM_VERSION_FIRST) {
		program.export_offset = word_at(header, ACCELERATOR_PROGRAM_EXPORT_OFFSET);
		program.export_length = word_at(header, ACCELERATOR_PROGRAM_EXPORT_LENGTH);
	}
	if (version == ACCELERATOR_PROGRAM_VERSION_THIRD) {
		entries_offset = word_at(header, ACCELERATOR_PROGRAM_ENTRIES_OFFSET);
		entries_in_table = word_at(header, ACCELERATOR_PROGRAM_ENTRIES);
		program.entries = entries_in_table;
		if (entries_in_table == 0 || entries_in_table > MOST_ENTRIES) {
			response.status = ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM;
			return response;
		}
	} else {
		/* A program with no table of entries is one entry: all its
		 * steps, on the header's input and output. */
		program.entries = 1;
		program.entry[0] = (struct entry){
			.first_step = 0,
			.steps = program.steps,
			.input_offset = word_at(header, ACCELERATOR_PROGRAM_INPUT_OFFSET),
			.input_length = word_at(header, ACCELERATOR_PROGRAM_INPUT_LENGTH),
			.output_offset = word_at(header, ACCELERATOR_PROGRAM_OUTPUT_OFFSET),
			.output_length = word_at(header, ACCELERATOR_PROGRAM_OUTPUT_LENGTH),
		};
	}

	if (program.memory < image->length || program.steps == 0 ||
	    !inside(program.steps_offset, (uint64_t)program.steps * TENSOR_DESCRIPTOR_SIZE,
		    image->length) ||
	    !inside(entries_offset, (uint64_t)entries_in_table * ACCELERATOR_ENTRY_SIZE,
		    image->length) ||
	    !inside(program.export_offset, program.export_length, program.memory) ||
	    /* The entry a header gives is checked here, as it always was:
	     * before the program is given room. */
	    (entries_in_table == 0 && !entry_is_within(&program.entry[0], &program))) {
		response.status = ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM;
		return response;
	}
	if (program.export_length != 0 && exporter != 0) {
		/* The port has one window, and another program's memory is in it. */
		response.status = ACCELERATOR_RESPONSE_STATUS_NO_ROOM;
		response.detail = ACCELERATOR_RESPONSE_DETAIL_NO_ROOM_IN_WINDOW;
		return response;
	}
	struct program *slot = a_free_slot();

	if (slot == NULL) {
		response.status = ACCELERATOR_RESPONSE_STATUS_NO_ROOM;
		response.detail = ACCELERATOR_RESPONSE_DETAIL_NO_ROOM_FOR_PROGRAMS;
		return response;
	}
	uint64_t rounded = ((uint64_t)program.memory + ALIGNMENT - 1) / ALIGNMENT * ALIGNMENT;

	program.at = room_for(rounded);
	if (program.at == 0) {
		response.status = ACCELERATOR_RESPONSE_STATUS_NO_ROOM;
		response.detail = ACCELERATOR_RESPONSE_DETAIL_NO_ROOM_IN_MEMORY;
		return response;
	}
	if (dma_engine_copy_from_host(card_dma, image->address, (void *)program.at,
				      image->length) != 0) {
		response.status = ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY;
		return response;
	}
	if (entries_in_table != 0) {
		keep_the_entries(&program, program.at + entries_offset);
		for (uint32_t number = 0; number < program.entries; number++) {
			if (!entry_is_within(&program.entry[number], &program)) {
				response.status = ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM;
				return response;
			}
		}
	}
	if (!relocate(&program)) {
		response.status = ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM;
		return response;
	}
	/* Handles go from 1, and 0 is never one. */
	last_handle = last_handle % UINT32_MAX + 1;
	program.handle = last_handle;
	program.allocated = (uint32_t)rounded;
	*slot = program;
	if (program.export_length != 0) {
		/* What another card may reach starts as zeros, not as whatever
		 * the memory held before: a program's flags start unset. */
		clear(program.at + program.export_offset, program.export_length);
		scale_up_port_open_window(card_port, (uint32_t)(program.at + program.export_offset),
					  program.export_length);
		exporter = program.handle;
	}
	response.status = ACCELERATOR_RESPONSE_STATUS_OK;
	response.handle = program.handle;
	return response;
}

static uint32_t unload(uint32_t channel, uint32_t handle)
{
	struct program *program = find(channel, handle);

	if (program == NULL) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
	}
	forget(program);
	return ACCELERATOR_RESPONSE_STATUS_OK;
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

const struct work *programs_running(void)
{
	return running.program != NULL ? &running.work : NULL;
}

bool programs_look_at_the_run(struct response *response)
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

/* Starts the run that `request` asks for, unless it is not to be or the engine
 * has another. Returns whether there is a response already. */
static bool execute(uint32_t channel, const struct request *request, struct response *response)
{
	const struct program *program = find(channel, request->handle);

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

static uint32_t assign_id(uint32_t channel, uint32_t accelerator_id)
{
	if (channel != ACCELERATOR_FRONTEND_CONTROL_CHANNEL) {
		/* The ID is the whole card's, and not one user's to change. */
		return ACCELERATOR_RESPONSE_STATUS_CONTROL_CHANNEL_ONLY;
	}
	if (scale_up_port_assign_id(card_port, accelerator_id) != 0) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_ID;
	}
	return ACCELERATOR_RESPONSE_STATUS_OK;
}

bool programs_answer(uint32_t channel, const struct request *request, struct response *response)
{
	*response = (struct response){.id = request->id};
	switch (request->opcode) {
	case ACCELERATOR_REQUEST_OPCODE_IDENTIFY:
		response->status = identify(&request->to_host);
		break;
	case ACCELERATOR_REQUEST_OPCODE_LOAD:
		*response = load(channel, request);
		break;
	case ACCELERATOR_REQUEST_OPCODE_UNLOAD:
		response->status = unload(channel, request->handle);
		break;
	case ACCELERATOR_REQUEST_OPCODE_EXECUTE:
		return execute(channel, request, response);
	case ACCELERATOR_REQUEST_OPCODE_ASSIGN_ID:
		response->status = assign_id(channel, request->accelerator_id);
		break;
	default:
		response->status = ACCELERATOR_RESPONSE_STATUS_UNKNOWN_OPCODE;
	}
	return true;
}
