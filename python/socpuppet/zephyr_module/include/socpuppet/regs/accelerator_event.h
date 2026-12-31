/*
 * Accelerator event: the registers.
 *
 * One record of an error, 32 bytes in a slot of the event ring. The words it
 * does not use are zero.
 *
 * Generated from regs/accelerator_event.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_EVENT_H_
#define SOCPUPPET_REGS_ACCELERATOR_EVENT_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_EVENT_SIZE 0x20U

/*
 * The error's number, as `ERROR_SEQUENCE` was when it was counted. The first
 * since power-on or a reset is 1. One that is more than the last record's and
 * 1 says that the errors between have no record.
 */
#define ACCELERATOR_EVENT_SEQUENCE 0x00U

/* Where in the card it arose. */
#define ACCELERATOR_EVENT_SOURCE          0x04U
/* Nowhere: there is no error. */
#define ACCELERATOR_EVENT_SOURCE_NONE     0U
/* The card's memory. */
#define ACCELERATOR_EVENT_SOURCE_MEMORY   1U
/* The card's scale-up link. */
#define ACCELERATOR_EVENT_SOURCE_LINK     2U
/* The card's tensor engine. */
#define ACCELERATOR_EVENT_SOURCE_ENGINE   3U
/* The firmware itself. */
#define ACCELERATOR_EVENT_SOURCE_FIRMWARE 4U

/* How bad it is. */
#define ACCELERATOR_EVENT_SEVERITY           0x08U
/* The card put it right and went on: nobody lost anything. */
#define ACCELERATOR_EVENT_SEVERITY_CORRECTED 1U
/*
 * The card could not put it right and can go on: what it hit is lost, and
 * nothing else.
 */
#define ACCELERATOR_EVENT_SEVERITY_CONTAINED 2U
/* The card cannot go on. Only the host's reset brings it back. */
#define ACCELERATOR_EVENT_SEVERITY_FATAL     3U

/*
 * Where exactly, in the source's own terms. For `MEMORY`, bytes from the
 * start of the card's memory. For `LINK`, the switch's port the link was on.
 * For `ENGINE`, the step that failed, counted from 0. For `FIRMWARE`, a
 * number of the firmware's own that is not 0.
 */
#define ACCELERATOR_EVENT_WHERE         0x0CU
/* It is not known where, as for an error the memory's log had no room for. */
#define ACCELERATOR_EVENT_WHERE_UNKNOWN 4294967295U

/* Whose work it hit, if it hit anybody's. */
#define ACCELERATOR_EVENT_CHANNEL              0x10U
/* The channel, 0 for the control channel. */
#define ACCELERATOR_EVENT_CHANNEL_NUMBER_MASK  0x0000000FU
#define ACCELERATOR_EVENT_CHANNEL_NUMBER_SHIFT 0U
/*
 * It hit the work of a channel: a run, or a program it had loaded. Clear if
 * it was nobody's.
 */
#define ACCELERATOR_EVENT_CHANNEL_HIT          (1U << 31U)

/*
 * The `ID`, on that channel, of the request that failed by it, or 0 if none
 * was running.
 */
#define ACCELERATOR_EVENT_REQUEST 0x14U

/*
 * Which of the card's engines it has to do with. It says something only if
 * `SOURCE` is `ENGINE`, and then it is the engine the error arose in, or if
 * `REQUEST` is not 0, and then it is the engine that request's run was on.
 */
#define ACCELERATOR_EVENT_ENGINE              0x18U
/* The engine, counted from 0. */
#define ACCELERATOR_EVENT_ENGINE_NUMBER_MASK  0x000000FFU
#define ACCELERATOR_EVENT_ENGINE_NUMBER_SHIFT 0U

#endif /* SOCPUPPET_REGS_ACCELERATOR_EVENT_H_ */
