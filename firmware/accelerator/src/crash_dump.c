/*
 * What is saved of a tensor engine's crash, for whoever wants to know why.
 *
 * A crash dump goes straight into the host's memory, by DMA. It is made for one
 * question, what the engine was doing. So it has the engine's registers, the
 * steps around the one that it crashed at, and the start of each tensor of that
 * step, each a section of its own (regs/accelerator_dump_section.rdl). Before
 * them goes a head that says what the whole is (regs/accelerator_dump.rdl). It is
 * written last, since the crash's error has to have a number by then.
 *
 * It goes a piece at a time, none of more than 4 KiB, so that the loop in main.c
 * sees to everybody else in between. Nothing of it is copied by the CPU but what
 * is in no other place in the card: the registers from before the engine's
 * reset, and what the dump says of itself.
 */

#include <stdbool.h>

#include <zephyr/sys/util.h>
#include <zephyr/toolchain.h>

#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/regs/accelerator_dump.h>
#include <socpuppet/regs/accelerator_dump_section.h>
#include <socpuppet/regs/accelerator_event.h>
#include <socpuppet/regs/tensor_descriptor.h>

#include "card.h"

/* One number says in each that the step is not known. */
BUILD_ASSERT(ACCELERATOR_DUMP_STEP_UNKNOWN == ACCELERATOR_EVENT_WHERE_UNKNOWN);

/* How many steps go in a dump, at most, before the one that the engine had got
 * to, and from that one on. */
#define STEPS_BEFORE     8U
#define STEPS_FROM_IT    8U
/* The most that goes in of a tensor, which is also the longest piece. */
#define MOST_OF_A_TENSOR 4096U
/* What each section is made up to a multiple of. */
#define ALIGNMENT        16U
#define MOST_OPERANDS    (TENSOR_DESCRIPTOR_OPERAND_ADDRESS_SIZE / sizeof(uint32_t))
#define REGISTERS_SIZE   (TENSOR_ENGINE_REGISTERS * sizeof(uint32_t))
/* The registers, the steps, and the step's operands and its result. */
#define MOST_SECTIONS    (2 + MOST_OPERANDS + 1)

/* The most that passes through CARD_DUMP_AT: two sections' heads with the
 * registers in between, or the dump's own head. */
BUILD_ASSERT(CARD_DUMP_AT + 2 * ACCELERATOR_DUMP_SECTION_SIZE +
		     ROUND_UP(REGISTERS_SIZE, ALIGNMENT) <=
	     CARD_MEMORY_BASE + CARD_OWN);
BUILD_ASSERT(CARD_DUMP_AT + ACCELERATOR_DUMP_SIZE <= CARD_MEMORY_BASE + CARD_OWN);

/* A copy of something in the card. */
struct section {
	uint32_t kind;
	uint32_t length;
	uint32_t address;
	uint32_t whole;
};

/* The dump that is under way, which the host's room for one is taken by. */
static struct {
	/* The crash that it is of, or NULL if there is none. */
	const struct crash *crash;
	uint64_t into;
	struct section sections[MOST_SECTIONS];
	uint32_t section_count;
	/* How long it is so far, its head included. */
	uint32_t length;
	/* Which section is copied next from where it is, and whether its head is
	 * written. The first, the registers, is not: it goes before the next. Past
	 * section_count all of them are. */
	uint32_t next;
	bool is_headed;
} dump;
/* How many crashes had none since the last dump that the host has. */
static uint32_t missed;

static void add(uint32_t kind, uint32_t address, uint32_t length, uint32_t whole)
{
	dump.sections[dump.section_count++] = (struct section){
		.kind = kind,
		.length = length,
		.address = address,
		.whole = whole,
	};
}

/* Adds the steps around the one that the engine had got to, or the first ones if
 * it could not say which that was. */
static void add_the_steps(const struct crash *crash)
{
	uint32_t step = crash->step == ACCELERATOR_EVENT_WHERE_UNKNOWN ? STEPS_BEFORE : crash->step;
	uint32_t first = step - MIN(step, STEPS_BEFORE);
	uint32_t count = MIN(crash->steps, step + STEPS_FROM_IT) - first;

	add(ACCELERATOR_DUMP_SECTION_KIND_DESCRIPTORS,
	    (uint32_t)crash->list + first * TENSOR_DESCRIPTOR_SIZE, count * TENSOR_DESCRIPTOR_SIZE,
	    crash->steps * TENSOR_DESCRIPTOR_SIZE);
}

/*
 * Adds the start of the tensor at `address`, if that is in the program's own
 * memory, whole. It was when the program was loaded, but an engine that has
 * crashed may have written over its steps.
 */
static void add_a_tensor(const struct program *program, uint32_t kind, uint32_t address,
			 uint32_t length)
{
	if (length != 0 && address >= program->at &&
	    (uint64_t)address + length <= (uint64_t)program->at + program->memory) {
		add(kind, address, MIN(length, MOST_OF_A_TENSOR), length);
	}
}

/* Adds each tensor of the step that the engine had got to, but for one on
 * another card. */
static void add_the_tensors(const struct crash *crash)
{
	if (crash->step == ACCELERATOR_EVENT_WHERE_UNKNOWN) {
		return;
	}
	uintptr_t step = crash->list + crash->step * TENSOR_DESCRIPTOR_SIZE;
	uint32_t remote = word_at(step, TENSOR_DESCRIPTOR_REMOTE);
	uint32_t operands = MIN(word_at(step, TENSOR_DESCRIPTOR_OPERANDS), MOST_OPERANDS);

	for (uint32_t i = 0; i < operands; i++) {
		if ((remote & BIT(TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT + i)) == 0) {
			add_a_tensor(crash->program, ACCELERATOR_DUMP_SECTION_KIND_OPERAND_0 + i,
				     word_at(step, TENSOR_DESCRIPTOR_OPERAND_ADDRESS +
							   i * sizeof(uint32_t)),
				     word_at(step, TENSOR_DESCRIPTOR_OPERAND_LENGTH +
							   i * sizeof(uint32_t)));
		}
	}
	if ((remote & TENSOR_DESCRIPTOR_REMOTE_RESULT) == 0) {
		add_a_tensor(crash->program, ACCELERATOR_DUMP_SECTION_KIND_RESULT,
			     word_at(step, TENSOR_DESCRIPTOR_RESULT_ADDRESS),
			     word_at(step, TENSOR_DESCRIPTOR_RESULT_LENGTH));
	}
}

void dump_start(const struct crash *crash, uint64_t into)
{
	if (dump.crash != NULL) {
		return;
	}
	dump.crash = crash;
	dump.into = into;
	dump.section_count = 0;
	dump.length = ACCELERATOR_DUMP_SIZE;
	dump.next = 1;
	dump.is_headed = false;
	add(ACCELERATOR_DUMP_SECTION_KIND_REGISTERS, crash->registers_at, REGISTERS_SIZE,
	    REGISTERS_SIZE);
	add_the_steps(crash);
	add_the_tensors(crash);
}

/* Copies `length` bytes at `at` to where the dump has got to. If the host's
 * memory does not take them there is no dump. */
static void append(uintptr_t at, uint32_t length)
{
	if (dma_engine_copy_to_host(card_dma, dump.into + dump.length, (const void *)at, length) !=
	    0) {
		dump.crash = NULL;
	}
	dump.length += length;
}

/* Puts the head of `section` at `at`. Returns where it ends. */
static uintptr_t put_head(uintptr_t at, const struct section *section)
{
	put_word(at, ACCELERATOR_DUMP_SECTION_KIND, section->kind);
	put_word(at, ACCELERATOR_DUMP_SECTION_LENGTH, section->length);
	put_word(at, ACCELERATOR_DUMP_SECTION_ADDRESS, section->address);
	put_word(at, ACCELERATOR_DUMP_SECTION_WHOLE, section->whole);
	return at + ACCELERATOR_DUMP_SECTION_SIZE;
}

/* Puts `length` zeros at `at`. Returns where they end. */
static uintptr_t put_zeros(uintptr_t at, uint32_t length)
{
	memset((void *)at, 0, length);
	return at + length;
}

/*
 * Writes what goes before the next section that is copied from where it is: the
 * zeros that make up the one before it, and its own head. With the first go the
 * registers, which are no longer where they were. After the last there are only
 * zeros.
 */
static void write_what_goes_before_the_next(void)
{
	const struct section *last = &dump.sections[dump.next - 1];
	uintptr_t at = CARD_DUMP_AT;

	if (last->kind == ACCELERATOR_DUMP_SECTION_KIND_REGISTERS) {
		at = put_head(at, last);
		memcpy((void *)at, dump.crash->registers, REGISTERS_SIZE);
		at += REGISTERS_SIZE;
	}
	at = put_zeros(at, ROUND_UP(last->length, ALIGNMENT) - last->length);
	if (dump.next < dump.section_count) {
		at = put_head(at, &dump.sections[dump.next]);
	}
	if (at != CARD_DUMP_AT) {
		append(CARD_DUMP_AT, at - CARD_DUMP_AT);
	}
}

bool dump_write_a_piece(const struct crash *crash)
{
	if (dump.crash != crash || dump.next > dump.section_count) {
		return false;
	}
	if (dump.is_headed) {
		const struct section *next = &dump.sections[dump.next];

		dump.is_headed = false;
		dump.next++;
		append(next->address, next->length);
	} else {
		write_what_goes_before_the_next();
		if (dump.next < dump.section_count) {
			dump.is_headed = true;
		} else {
			/* Past the last: that was the end. */
			dump.next++;
		}
	}
	return true;
}

uint32_t dump_finish(const struct crash *crash, uint32_t error)
{
	uintptr_t at = CARD_DUMP_AT;

	if (dump.crash != crash) {
		return 0;
	}
	put_word(at, ACCELERATOR_DUMP_MAGIC, ACCELERATOR_DUMP_MAGIC_NUMBER);
	put_word(at, ACCELERATOR_DUMP_VERSION, ACCELERATOR_DUMP_VERSION_FIRST);
	put_word(at, ACCELERATOR_DUMP_LENGTH, dump.length);
	put_word(at, ACCELERATOR_DUMP_SECTIONS, dump.section_count);
	put_word(at, ACCELERATOR_DUMP_REASON, crash->reason);
	put_word(at, ACCELERATOR_DUMP_ENGINE, crash->work.engine);
	put_word(at, ACCELERATOR_DUMP_STEP, crash->step);
	put_word(at, ACCELERATOR_DUMP_STEPS, crash->steps);
	put_word(at, ACCELERATOR_DUMP_CHANNEL, crash->work.channel);
	put_word(at, ACCELERATOR_DUMP_REQUEST, crash->work.request);
	put_word(at, ACCELERATOR_DUMP_PROGRAM, crash->program->handle);
	put_word(at, ACCELERATOR_DUMP_ACTIVATION, crash->activation);
	put_word(at, ACCELERATOR_DUMP_ERROR, error);
	put_word(at, ACCELERATOR_DUMP_MISSED, missed);
	put_word(at, ACCELERATOR_DUMP_TIME_LOW, (uint32_t)crash->time);
	put_word(at, ACCELERATOR_DUMP_TIME_HIGH, (uint32_t)(crash->time >> 32));
	return dma_engine_copy_to_host(card_dma, dump.into, (const void *)at,
				       ACCELERATOR_DUMP_SIZE) == 0
		       ? dump.length
		       : 0;
}

void dump_over(const struct crash *crash, bool is_the_hosts)
{
	if (dump.crash == crash) {
		dump.crash = NULL;
	}
	missed = is_the_hosts ? 0 : missed + 1;
}

void dump_abandon(void)
{
	dump.crash = NULL;
}
