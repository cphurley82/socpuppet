/*
 * The DSP engine's firmware. It sleeps until the doorbell rings, carries
 * out the list of steps that the mailbox names, one after the other, and
 * says in the mailbox how that went, which is what the card's CPU reads in
 * the engine's registers.
 *
 * docs/models/dsp-engine.md goes through it step by step.
 */
#include "alive.h"
#include "dsp.h"
#include "mailbox.h"
#include "memory.h"
#include "socpuppet/regs/tensor_engine.h"
#include "step.h"

/* The input of the core's interrupt controller that the doorbell is on. */
#define DOORBELL 0

static void wait_for_a_list(void)
{
	/*
	 * Armed first, and looked at second: a ring after the look then
	 * interrupts the sleep. The look is what counts, so nothing rests on
	 * which rings outlive a reset.
	 */
	dsp_arm_interrupt(DOORBELL);
	while (!(mailbox_read(DSP_ENGINE_MAILBOX_ASKED) & DSP_ENGINE_MAILBOX_ASKED_LIST)) {
		dsp_wait_for_interrupt(DOORBELL);
		dsp_arm_interrupt(DOORBELL);
	}
}

/* Carries out step `index` of the list at `list`. Returns its FAULT. */
static uint32_t carry_out_step(uint64_t list, uint32_t index)
{
	const uint64_t address = list + (uint64_t)index * sizeof(struct step);

	if (address % sizeof(uint32_t) != 0 ||
	    !is_in_the_cards_memory(address, sizeof(struct step))) {
		return TENSOR_ENGINE_FAULT_STEP;
	}
	/* A copy, since the step's own result may go where the list is. */
	const struct step step = *(const struct step *)(uint32_t)address;

	return carry_out(&step);
}

/* Returns what the CPU is to read in FAULT. */
static uint32_t carry_out_the_list(void)
{
	const uint32_t list = mailbox_read(DSP_ENGINE_MAILBOX_LIST_ADDRESS);
	const uint32_t length = mailbox_read(DSP_ENGINE_MAILBOX_LIST_LENGTH);

	if (length == 0) {
		return TENSOR_ENGINE_FAULT_STEP;
	}
	put_off_the_next_sign();
	for (uint32_t index = 0; index < length; ++index) {
		mailbox_write(DSP_ENGINE_MAILBOX_STEP, index);
		if (mailbox_read(DSP_ENGINE_MAILBOX_ASKED) & DSP_ENGINE_MAILBOX_ASKED_ABORT) {
			return TENSOR_ENGINE_FAULT_ABORTED;
		}
		const uint32_t fault = carry_out_step(list, index);

		if (fault != TENSOR_ENGINE_FAULT_NONE) {
			return fault;
		}
	}
	return TENSOR_ENGINE_FAULT_NONE;
}

/*
 * The firmware went where it may not. The step it was at has failed, which
 * is all the CPU can be told, and the firmware starts afresh, as after a
 * reset: whatever went wrong, what it had in its memory is not to be
 * trusted.
 */
void dsp_fault(uint32_t cause, uint32_t at, uint32_t address)
{
	(void)cause;
	(void)at;
	(void)address;
	mailbox_write(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_STEP);
	dsp_restart();
}

void dsp_main(void)
{
	map_what_may_be_touched();
	for (;;) {
		wait_for_a_list();
		mailbox_write(DSP_ENGINE_MAILBOX_ENDED, carry_out_the_list());
	}
}
