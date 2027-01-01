/*
 * Accelerator crash dump: the registers.
 *
 * What a crash dump starts with: which crash it is of, and how much follows.
 * The sections come after it, one after the other.
 *
 * Generated from regs/accelerator_dump.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_DUMP_H_
#define SOCPUPPET_REGS_ACCELERATOR_DUMP_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_DUMP_SIZE 0x40U

/* What says this is a dump at all. */
#define ACCELERATOR_DUMP_MAGIC        0x00U
/* The four bytes `SOCK`, which as a little-endian number is 0x4B434F53. */
#define ACCELERATOR_DUMP_MAGIC_NUMBER 1262702419U

/* Which layout the dump is in. */
#define ACCELERATOR_DUMP_VERSION       0x04U
/*
 * These 64 bytes, and then the sections. A new kind of section does not
 * change it, and a reader skips those it does not know.
 */
#define ACCELERATOR_DUMP_VERSION_FIRST 1U

/*
 * How many bytes the dump has, with these. The error's record says the same.
 */
#define ACCELERATOR_DUMP_LENGTH      0x08U
/* As much as there is room for: 64 KiB. */
#define ACCELERATOR_DUMP_LENGTH_MOST 65536U

/* How many sections follow. */
#define ACCELERATOR_DUMP_SECTIONS 0x0CU

/*
 * How the engine crashed. A dump is of a crash, so it is never `NONE` or
 * `RETIRED`.
 */
#define ACCELERATOR_DUMP_REASON          0x10U
/* No crash: the engine refused a step, and is well. */
#define ACCELERATOR_DUMP_REASON_NONE     0U
/* It stopped: its `PROGRESS` did not change for 100 ms. */
#define ACCELERATOR_DUMP_REASON_HUNG     1U
/* It went on, 100 ms after it was told to stop. */
#define ACCELERATOR_DUMP_REASON_DEAF     2U
/* It said so itself: its `FAULT` was `TRAPPED`. */
#define ACCELERATOR_DUMP_REASON_TRAPPED  3U
/* Its registers said what cannot be. */
#define ACCELERATOR_DUMP_REASON_NONSENSE 4U
/*
 * It did not come back from its reset, and is used no more. An error of its
 * own, after that of the crash.
 */
#define ACCELERATOR_DUMP_REASON_RETIRED  5U

/* Which engine, counted from 0. */
#define ACCELERATOR_DUMP_ENGINE 0x14U

/* The step it had got to, counted from 0 among those of its list. */
#define ACCELERATOR_DUMP_STEP         0x18U
/* The engine could not say. */
#define ACCELERATOR_DUMP_STEP_UNKNOWN 4294967295U

/* How many steps its list had. */
#define ACCELERATOR_DUMP_STEPS 0x1CU

/* The channel the run came by. */
#define ACCELERATOR_DUMP_CHANNEL 0x20U

/* The run's `ID` there. */
#define ACCELERATOR_DUMP_REQUEST 0x24U

/* The handle of the program. */
#define ACCELERATOR_DUMP_PROGRAM 0x28U

/*
 * The handle of the activation, or 0 if the run had none and the engine was
 * borrowed.
 */
#define ACCELERATOR_DUMP_ACTIVATION 0x2CU

/*
 * The number of the error that this is the dump of, as its record's
 * `SEQUENCE`.
 */
#define ACCELERATOR_DUMP_ERROR 0x30U

/*
 * How many crashes since the last dump, or since the card's firmware started,
 * had none.
 */
#define ACCELERATOR_DUMP_MISSED 0x34U

/* When, in microseconds since the card's CPU started, the low 32 bits. */
#define ACCELERATOR_DUMP_TIME_LOW 0x38U

/* The high 32 bits. */
#define ACCELERATOR_DUMP_TIME_HIGH 0x3CU

#endif /* SOCPUPPET_REGS_ACCELERATOR_DUMP_H_ */
