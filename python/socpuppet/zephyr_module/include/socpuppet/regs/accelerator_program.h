/*
 * Accelerator program: the registers.
 *
 * What a program's image starts with. The image is copied whole into the
 * card's memory, where the program then has `MEMORY` bytes from the image's
 * first, and every address in its steps is counted from there.
 *
 * Generated from regs/accelerator_program.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_PROGRAM_H_
#define SOCPUPPET_REGS_ACCELERATOR_PROGRAM_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_PROGRAM_SIZE 0x38U

/* What says this is a program at all. */
#define ACCELERATOR_PROGRAM_MAGIC        0x00U
/* The four bytes `SPGM`, which as a little-endian number is 0x4D475053. */
#define ACCELERATOR_PROGRAM_MAGIC_NUMBER 1296519251U

/* Which layout the image is in. */
#define ACCELERATOR_PROGRAM_VERSION        0x04U
/*
 * The header, then the rest of the program's image, laid out as its offsets
 * say: its steps, as tensor descriptors, and its weights.
 */
#define ACCELERATOR_PROGRAM_VERSION_FIRST  1U
/*
 * The first's, and `EXPORT_OFFSET` and `EXPORT_LENGTH`: the piece of its
 * memory the program lets other cards reach across the scale-up link.
 */
#define ACCELERATOR_PROGRAM_VERSION_SECOND 2U
/*
 * The second's, and `ENTRIES_OFFSET` and `ENTRIES`: a table of the program's
 * entries (regs/accelerator_entry.rdl), each some of its steps in a row with
 * an input and an output of its own, which an `EXECUTE` names one of. The
 * header's `INPUT_*` and `OUTPUT_*` words are not used: each entry has its
 * own.
 */
#define ACCELERATOR_PROGRAM_VERSION_THIRD  3U

/*
 * How many bytes of the card's memory the program takes: its image, and the
 * room after it for its input, its output and what it works out on the way.
 * No less than `IMAGE_LENGTH`.
 */
#define ACCELERATOR_PROGRAM_MEMORY 0x08U

/*
 * Where its steps start, counted from the image's first byte: a list of
 * tensor descriptors, each 64 bytes.
 */
#define ACCELERATOR_PROGRAM_STEPS_OFFSET 0x0CU

/* How many steps it has. */
#define ACCELERATOR_PROGRAM_STEPS 0x10U

/* Where an `EXECUTE`'s input goes, counted from the image's first byte. */
#define ACCELERATOR_PROGRAM_INPUT_OFFSET 0x14U

/* How many bytes the input is. */
#define ACCELERATOR_PROGRAM_INPUT_LENGTH 0x18U

/*
 * Where its output is once its steps are done, counted from the image's first
 * byte.
 */
#define ACCELERATOR_PROGRAM_OUTPUT_OFFSET 0x1CU

/* How many bytes the output is. */
#define ACCELERATOR_PROGRAM_OUTPUT_LENGTH 0x20U

/*
 * How many bytes the image is, this header among them: what a `LOAD` copies,
 * and the length of its buffer.
 */
#define ACCELERATOR_PROGRAM_IMAGE_LENGTH 0x24U

/*
 * Where the piece of the program's memory that other cards may reach starts,
 * counted from the image's first byte. A card's remote addresses count from
 * here. `SECOND` and after.
 */
#define ACCELERATOR_PROGRAM_EXPORT_OFFSET 0x28U

/*
 * How many bytes of it other cards may reach. 0: the program exports nothing.
 * `SECOND` and after.
 */
#define ACCELERATOR_PROGRAM_EXPORT_LENGTH 0x2CU

/*
 * Where the table of its entries starts, counted from the image's first byte:
 * each entry 24 bytes, one after another. `THIRD` and after.
 */
#define ACCELERATOR_PROGRAM_ENTRIES_OFFSET 0x30U

/*
 * How many entries the table has: at least one. `THIRD` and after. 💡 A
 * program of an earlier layout has no table, and is one entry: all its steps,
 * on the header's input and output.
 */
#define ACCELERATOR_PROGRAM_ENTRIES      0x34U
/*
 * As many entries as a card keeps of a program: a table of more is refused.
 */
#define ACCELERATOR_PROGRAM_ENTRIES_MOST 16U

#endif /* SOCPUPPET_REGS_ACCELERATOR_PROGRAM_H_ */
