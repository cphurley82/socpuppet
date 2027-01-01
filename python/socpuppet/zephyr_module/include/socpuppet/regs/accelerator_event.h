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
/*
 * One of the card's sensors: what it measures is past a limit, or it does not
 * answer.
 */
#define ACCELERATOR_EVENT_SOURCE_SENSOR   5U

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
 * For `ENGINE`, the step that failed or that the engine had got to, counted
 * from 0. For `FIRMWARE`, a number of the firmware's own that is not 0. For
 * `SENSOR`, the sensor's number.
 */
#define ACCELERATOR_EVENT_WHERE         0x0CU
/*
 * It is not known where, as for an error the memory's log had no room for, or
 * an engine that could not say its step.
 */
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
#define ACCELERATOR_EVENT_ENGINE                0x18U
/* The engine, counted from 0. */
#define ACCELERATOR_EVENT_ENGINE_NUMBER_MASK    0x000000FFU
#define ACCELERATOR_EVENT_ENGINE_NUMBER_SHIFT   0U
/* Of an error whose `SOURCE` is `ENGINE`, whether the engine crashed. */
#define ACCELERATOR_EVENT_ENGINE_CRASH_MASK     0x0000FF00U
#define ACCELERATOR_EVENT_ENGINE_CRASH_SHIFT    8U
/* No crash: the engine refused a step, and is well. */
#define ACCELERATOR_EVENT_ENGINE_CRASH_NONE     0U
/* It stopped: its `PROGRESS` did not change for 100 ms. */
#define ACCELERATOR_EVENT_ENGINE_CRASH_HUNG     1U
/* It went on, 100 ms after it was told to stop. */
#define ACCELERATOR_EVENT_ENGINE_CRASH_DEAF     2U
/* It said so itself: its `FAULT` was `TRAPPED`. */
#define ACCELERATOR_EVENT_ENGINE_CRASH_TRAPPED  3U
/* Its registers said what cannot be. */
#define ACCELERATOR_EVENT_ENGINE_CRASH_NONSENSE 4U
/*
 * It did not come back from its reset, and is used no more. An error of its
 * own, after that of the crash.
 */
#define ACCELERATOR_EVENT_ENGINE_CRASH_RETIRED  5U

/*
 * Of an error whose `SOURCE` is `ENGINE`, how many bytes of crash dump
 * (regs/accelerator_dump.rdl) the card wrote for it, after the ring's last
 * slot, or 0 for none.
 */
#define ACCELERATOR_EVENT_DUMP 0x1CU

/*
 * Of an error whose `SOURCE` is `SENSOR`, what the sensor said, a signed
 * number in the units of its `KIND`.
 */
#define ACCELERATOR_EVENT_READING      0x1CU
/* It said nothing, which is the error: it does not answer. */
#define ACCELERATOR_EVENT_READING_NONE 2147483648U

#endif /* SOCPUPPET_REGS_ACCELERATOR_EVENT_H_ */
