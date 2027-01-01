/*
 * The requests the card answers, and the programs it holds.
 *
 * A program's image is a header (regs/accelerator_program.rdl), its steps
 * as the tensor engine's descriptors (regs/tensor_descriptor.rdl), and its
 * constants. A LOAD copies the image whole into a piece of the card's
 * memory as big as the header's MEMORY says, and makes each step's
 * addresses the card's: in the image they are counted from its first
 * byte. An EXECUTE has the tensor engine carry them out, which is runs.c's to
 * see to.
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
#include <socpuppet/regs/accelerator_entry.h>
#include <socpuppet/regs/accelerator_identity.h>
#include <socpuppet/regs/accelerator_program.h>
#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_response.h>
#include <socpuppet/regs/tensor_descriptor.h>

#include "card.h"

BUILD_ASSERT(sizeof(FIRMWARE_NAME) - 1 <= ACCELERATOR_IDENTITY_FIRMWARE_NAME_SIZE,
	     "the firmware's name is longer than an identity has room for");

/* The most programs the card holds at once. */
#define MOST_PROGRAMS 16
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

/* How many bytes of memory there are for programs: what the straps say,
 * less what the firmware keeps. */
static uint32_t arena_size;
static struct program programs[MOST_PROGRAMS];
static uint32_t last_handle;
/* The handle of the program whose export the port's window is: 0 for
 * none. */
static uint32_t exporter;

void programs_start(uint32_t memory_size)
{
	arena_size = memory_size > CARD_OWN ? memory_size - CARD_OWN : 0;
}

uint32_t programs_memory_size(void)
{
	return arena_size;
}

uint32_t programs_next_handle(void)
{
	/* They go from 1, and 0 is never one. */
	last_handle = last_handle % UINT32_MAX + 1;
	return last_handle;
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
		/* The port's window is still its, until it is unloaded, but
		 * shut: no other card is to read what is bad. */
		programs_shut_the_window_of(program);
		const struct work *work = runs_work_on(program);

		*hit = work != NULL ? *work : (struct work){.channel = program->channel};
		return true;
	}
	return false;
}

uint32_t programs_why_refuse(const struct program *program)
{
	if (program->is_condemned) {
		return ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR;
	}
	return program->is_out_of_step ? ACCELERATOR_RESPONSE_STATUS_CRASHED
				       : ACCELERATOR_RESPONSE_STATUS_OK;
}

void programs_shut_the_window_of(const struct program *program)
{
	if (program->handle == exporter) {
		scale_up_port_close_window(card_port);
	}
}

void programs_note_the_crash_of(const struct program *program)
{
	/* The caller is not to write to a program, and this file is. */
	programs[program - programs].is_out_of_step = program->export_length != 0;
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

struct program *programs_find(uint32_t channel, uint32_t handle)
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
		 ACCELERATOR_IDENTITY_INTERFACE_VERSION_SEVENTH);
	if (link.assigned) {
		put_word(at, ACCELERATOR_IDENTITY_ACCELERATOR_ID,
			 link.accelerator_id | ACCELERATOR_IDENTITY_ACCELERATOR_ID_ASSIGNED);
	}
	put_word(at, ACCELERATOR_IDENTITY_LINK, link.up ? ACCELERATOR_IDENTITY_LINK_UP : 0);
	put_word(at, ACCELERATOR_IDENTITY_SWITCH_PORT, link.far_end);
	put_word(at, ACCELERATOR_IDENTITY_FIRMWARE_VERSION, FIRMWARE_VERSION);
	put_word(at, ACCELERATOR_IDENTITY_ENGINES,
		 runs_engines() << ACCELERATOR_IDENTITY_ENGINES_COUNT_SHIFT |
			 runs_idle_engines() << ACCELERATOR_IDENTITY_ENGINES_IDLE_SHIFT |
			 runs_retired_engines() << ACCELERATOR_IDENTITY_ENGINES_RETIRED_SHIFT);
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

/* Whether the step at `step`, of so many `operands`, waits, which is for another
 * card, or has a tensor in another card's memory. */
static bool reaches_other_cards(uintptr_t step, uint32_t operands)
{
	uint32_t tensors = TENSOR_DESCRIPTOR_REMOTE_RESULT |
			   BIT_MASK(operands) << TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT;

	return word_at(step, TENSOR_DESCRIPTOR_OPERATION) == TENSOR_DESCRIPTOR_OPERATION_WAIT ||
	       (word_at(step, TENSOR_DESCRIPTOR_REMOTE) & tensors) != 0;
}

/*
 * Makes each step's addresses the card's, from the image's, but for a
 * tensor in another card's memory. Returns false if a step names memory
 * outside the program's own. Notes on the way whether the program uses the
 * card's link.
 */
static bool relocate(struct program *program)
{
	program->uses_the_link = program->export_length != 0;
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
		if (reaches_other_cards(step, operands)) {
			program->uses_the_link = true;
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
		if (entries_in_table == 0 || entries_in_table > ACCELERATOR_PROGRAM_ENTRIES_MOST) {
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
	program.handle = programs_next_handle();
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
	struct program *program = programs_find(channel, handle);

	if (program == NULL) {
		return ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE;
	}
	if (runs_have_activated(program)) {
		return ACCELERATOR_RESPONSE_STATUS_ACTIVATED;
	}
	forget(program);
	return ACCELERATOR_RESPONSE_STATUS_OK;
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

enum answer programs_answer(uint32_t channel, const struct request *request,
			    struct response *response)
{
	*response = (struct response){.id = request->id};
	/* What is found now was there before the request: the firmware may have
	 * been long at another channel's. */
	errors_look_at_the_memory();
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
		return runs_execute(channel, request, response);
	case ACCELERATOR_REQUEST_OPCODE_ACTIVATE:
		return runs_activate(channel, request, response);
	case ACCELERATOR_REQUEST_OPCODE_DEACTIVATE:
		return runs_deactivate(channel, request->handle, response);
	case ACCELERATOR_REQUEST_OPCODE_ASSIGN_ID:
		response->status = assign_id(channel, request->accelerator_id);
		break;
	default:
		response->status = ACCELERATOR_RESPONSE_STATUS_UNKNOWN_OPCODE;
	}
	return ANSWERED;
}
