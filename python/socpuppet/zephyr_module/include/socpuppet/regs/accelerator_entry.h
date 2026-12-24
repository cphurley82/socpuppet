/*
 * Accelerator program entry: the registers.
 *
 * One way into a program: some of its steps, in a row, with an input and an
 * output of their own. A program's entries share everything else it has: its
 * weights, what it keeps from run to run, and what it exports.
 *
 * Generated from regs/accelerator_entry.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_ENTRY_H_
#define SOCPUPPET_REGS_ACCELERATOR_ENTRY_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_ENTRY_SIZE 0x18U

/*
 * Which of the program's steps is the entry's first, counted from 0 among
 * them all.
 */
#define ACCELERATOR_ENTRY_FIRST_STEP 0x00U

/*
 * How many steps the entry is, from that one on: at least one, and none past
 * the program's last.
 */
#define ACCELERATOR_ENTRY_STEPS 0x04U

/*
 * Where an `EXECUTE` of the entry puts its input, counted from the image's
 * first byte.
 */
#define ACCELERATOR_ENTRY_INPUT_OFFSET 0x08U

/* How many bytes the entry's input is. */
#define ACCELERATOR_ENTRY_INPUT_LENGTH 0x0CU

/*
 * Where the entry's output is once its steps are done, counted from the
 * image's first byte.
 */
#define ACCELERATOR_ENTRY_OUTPUT_OFFSET 0x10U

/* How many bytes the entry's output is. */
#define ACCELERATOR_ENTRY_OUTPUT_LENGTH 0x14U

#endif /* SOCPUPPET_REGS_ACCELERATOR_ENTRY_H_ */
