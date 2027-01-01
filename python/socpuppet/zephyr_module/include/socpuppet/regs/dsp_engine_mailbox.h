/*
 * DSP engine mailbox: the registers.
 *
 * What stands between the tensor engine's registers, which the card's CPU
 * has, and the firmware of the DSP core that carries its lists out.
 *
 * Generated from regs/dsp_engine_mailbox.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_DSP_ENGINE_MAILBOX_H_
#define SOCPUPPET_REGS_DSP_ENGINE_MAILBOX_H_

/* How many bytes of address space the block takes. */
#define DSP_ENGINE_MAILBOX_SIZE 0x20U

/*
 * What the card's CPU asks. The doorbell, input 0 of the core's interrupt
 * controller, rises as `LIST` is set.
 */
#define DSP_ENGINE_MAILBOX_ASKED       0x00U
/* There is a list to carry out, which has not ended. */
#define DSP_ENGINE_MAILBOX_ASKED_LIST  (1U << 0U)
/* The CPU has asked for that list to be stopped. */
#define DSP_ENGINE_MAILBOX_ASKED_ABORT (1U << 1U)

/* Where in the card's memory the list starts, as the CPU gave it. */
#define DSP_ENGINE_MAILBOX_LIST_ADDRESS 0x04U

/* How many descriptors the list has, as the CPU gave it. */
#define DSP_ENGINE_MAILBOX_LIST_LENGTH 0x08U

/*
 * Which step of the list the firmware is at, counted from 0. If the list ends
 * in a fault, it is what the CPU reads in `FAILED_AT`.
 */
#define DSP_ENGINE_MAILBOX_STEP 0x0CU

/*
 * Write how the list ended: what the CPU is to read in `FAULT`, which is 0 if
 * every step was carried out. After `TRAPPED`, which says that the firmware
 * has crashed, the engine is given no list until it is reset. Reads as zero.
 * Refused with no list to end.
 */
#define DSP_ENGINE_MAILBOX_ENDED 0x10U

/* Where the memory the engine is given starts, in the card's address map. */
#define DSP_ENGINE_MAILBOX_MEMORY_ADDRESS 0x14U

/* How many bytes of it there are. */
#define DSP_ENGINE_MAILBOX_MEMORY_LENGTH 0x18U

/*
 * Write anything to say that work on the list goes on. The `BEAT` in the
 * CPU's `PROGRESS` is how many milliseconds into the list the last write
 * came, so that it changes for as long as there are some, at most once a
 * millisecond, and no longer. Reads as zero.
 */
#define DSP_ENGINE_MAILBOX_ALIVE 0x1CU

#endif /* SOCPUPPET_REGS_DSP_ENGINE_MAILBOX_H_ */
