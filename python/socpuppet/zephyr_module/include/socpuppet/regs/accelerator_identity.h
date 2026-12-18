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

#endif /* SOCPUPPET_REGS_ACCELERATOR_IDENTITY_H_ */
