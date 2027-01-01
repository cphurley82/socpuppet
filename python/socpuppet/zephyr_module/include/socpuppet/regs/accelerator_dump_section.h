/*
 * Accelerator crash dump section: the registers.
 *
 * What is in front of each section. Its bytes come after it, made up with
 * zeros to a multiple of 16, and then the next section.
 *
 * Generated from regs/accelerator_dump_section.rdl by tools/regs.py. Do not
 * edit: change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_DUMP_SECTION_H_
#define SOCPUPPET_REGS_ACCELERATOR_DUMP_SECTION_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_DUMP_SECTION_SIZE 0x10U

/* What it is a copy of. A reader skips a kind that it does not know. */
#define ACCELERATOR_DUMP_SECTION_KIND             0x00U
/* The engine's registers, read before its reset, from its first. */
#define ACCELERATOR_DUMP_SECTION_KIND_REGISTERS   1U
/*
 * Steps of its list, as the engine read them, each a tensor descriptor: the
 * one it had got to, and those around it.
 */
#define ACCELERATOR_DUMP_SECTION_KIND_DESCRIPTORS 2U
/* The step's first operand. */
#define ACCELERATOR_DUMP_SECTION_KIND_OPERAND_0   3U
/* Its second. */
#define ACCELERATOR_DUMP_SECTION_KIND_OPERAND_1   4U
/* Its third. */
#define ACCELERATOR_DUMP_SECTION_KIND_OPERAND_2   5U
/*
 * Where its result goes, as it was: the engine may have written part of it.
 */
#define ACCELERATOR_DUMP_SECTION_KIND_RESULT      6U

/* How many bytes of it are here, without the zeros. */
#define ACCELERATOR_DUMP_SECTION_LENGTH 0x04U

/* Where in the card's address map they were. */
#define ACCELERATOR_DUMP_SECTION_ADDRESS 0x08U

/*
 * How many bytes the whole of it was: more than `LENGTH` if only a part is
 * here. Of a list, all of its steps.
 */
#define ACCELERATOR_DUMP_SECTION_WHOLE 0x0CU

#endif /* SOCPUPPET_REGS_ACCELERATOR_DUMP_SECTION_H_ */
