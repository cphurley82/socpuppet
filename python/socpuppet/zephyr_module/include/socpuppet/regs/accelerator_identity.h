/*
 * Accelerator identity: the registers.
 *
 * What the card has. The words it does not use are zero.
 *
 * Generated from regs/accelerator_identity.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_IDENTITY_H_
#define SOCPUPPET_REGS_ACCELERATOR_IDENTITY_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_IDENTITY_SIZE 0x40U

/* How many bytes of memory the card has for programs. */
#define ACCELERATOR_IDENTITY_MEMORY_SIZE 0x00U

/* How many of those bytes no program has. */
#define ACCELERATOR_IDENTITY_MEMORY_FREE 0x04U

/* How many programs the card holds. */
#define ACCELERATOR_IDENTITY_PROGRAMS 0x08U

/* The most programs it can hold at once. */
#define ACCELERATOR_IDENTITY_MOST_PROGRAMS 0x0CU

/* Which card it is: no other card on the host says the same number. */
#define ACCELERATOR_IDENTITY_SERIAL_NUMBER 0x10U

/*
 * Which version of the host interface it speaks: of its requests, responses,
 * identity and program image.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION         0x14U
/*
 * The requests, responses, identity and program image these maps lay out,
 * before the scale-up link.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_FIRST   1U
/*
 * The first's, and the scale-up link: `ASSIGN_ID`, the identity's
 * `ACCELERATOR_ID`, `LINK` and `SWITCH_PORT`, a program's export, and the
 * link's three refusals.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_SECOND  2U
/*
 * The second's, and what a fault in the middle of a job needs: a program's
 * step that waits (`WAIT`), the host's `ABORT` and `RESET`, the status
 * `ABORTED`, and an export that starts as zeros.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_THIRD   3U
/*
 * The third's, and a program's entries: the image's third layout with its
 * table of them, an `EXECUTE`'s `ENTRY`, and the status `BAD_ENTRY`.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_FOURTH  4U
/*
 * The fourth's, and data channels: the firmware answers on each that the card
 * has, a program belongs to the channel it was loaded on, and the status
 * `CONTROL_CHANNEL_ONLY`.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_FIFTH   5U
/*
 * The fifth's, and errors: on a card whose `STATUS.ERRORS` is set the
 * firmware reports each error it has and writes a record of it in the event
 * ring, and the status `MEMORY_ERROR`.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_SIXTH   6U
/*
 * The sixth's, on every card, with errors or without, which `STATUS.ERRORS`
 * alone says; and activations: `ACTIVATE`, `DEACTIVATE`, a response's
 * `ENGINES`, the identity's `ENGINES`, the `ENGINE` of an error's record, and
 * the statuses `NO_ENGINE` and `ACTIVATED`.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_SEVENTH 7U
/*
 * The seventh's, on every card, and crashes: an engine that fails is reset by
 * itself, the status `CRASHED`, an `ACTIVATE` that restarts an activation,
 * the identity's `RETIRED`, and, of an error's record, `CRASH` and `DUMP`,
 * with the dump they tell of.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_EIGHTH  8U
/*
 * The eighth's, on every card, and telemetry: on a card whose `TELEMETRY` is
 * not 0 the firmware looks at its sensors and keeps the telemetry page, the
 * status `TOO_HOT`, and, of an error's record, the source `SENSOR` and its
 * `READING`.
 */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_NINTH   9U

/* Which version of its firmware it runs, as the firmware numbers them. */
#define ACCELERATOR_IDENTITY_FIRMWARE_VERSION 0x18U

/*
 * Which firmware it runs: its name, in up to 16 bytes of ASCII, with zeros
 * after it if it is shorter.
 */
#define ACCELERATOR_IDENTITY_FIRMWARE_NAME      0x20U
#define ACCELERATOR_IDENTITY_FIRMWARE_NAME_SIZE 0x10U

/* The card's accelerator ID on the scale-up link, as its port has it. */
#define ACCELERATOR_IDENTITY_ACCELERATOR_ID          0x30U
/* The ID, ten bits. */
#define ACCELERATOR_IDENTITY_ACCELERATOR_ID_ID_MASK  0x000003FFU
#define ACCELERATOR_IDENTITY_ACCELERATOR_ID_ID_SHIFT 0U
/* The host has given the card an ID: until then it has none. */
#define ACCELERATOR_IDENTITY_ACCELERATOR_ID_ASSIGNED (1U << 31U)

/* How the card's scale-up link is. */
#define ACCELERATOR_IDENTITY_LINK    0x34U
/* It is up. */
#define ACCELERATOR_IDENTITY_LINK_UP (1U << 0U)

/* Which of the switch's ports the card's link is on, while it is up. */
#define ACCELERATOR_IDENTITY_SWITCH_PORT 0x38U

/*
 * The card's engines. Zero from firmware that speaks an interface version
 * before `SEVENTH`.
 */
#define ACCELERATOR_IDENTITY_ENGINES               0x3CU
/* How many it has. */
#define ACCELERATOR_IDENTITY_ENGINES_COUNT_MASK    0x000000FFU
#define ACCELERATOR_IDENTITY_ENGINES_COUNT_SHIFT   0U
/*
 * How many of them were idle when the card looked: no activation has them,
 * and no run is on them.
 */
#define ACCELERATOR_IDENTITY_ENGINES_IDLE_MASK     0x0000FF00U
#define ACCELERATOR_IDENTITY_ENGINES_IDLE_SHIFT    8U
/*
 * How many of them are not used any more, since they did not come back from a
 * crash. 0 from firmware before `EIGHTH`.
 */
#define ACCELERATOR_IDENTITY_ENGINES_RETIRED_MASK  0x00FF0000U
#define ACCELERATOR_IDENTITY_ENGINES_RETIRED_SHIFT 16U

#endif /* SOCPUPPET_REGS_ACCELERATOR_IDENTITY_H_ */
