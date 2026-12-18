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
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION       0x14U
/* The requests, responses, identity and program image these maps lay out. */
#define ACCELERATOR_IDENTITY_INTERFACE_VERSION_FIRST 1U

/* Which version of its firmware it runs, as the firmware numbers them. */
#define ACCELERATOR_IDENTITY_FIRMWARE_VERSION 0x18U

/*
 * Which firmware it runs: its name, in up to 16 bytes of ASCII, with zeros
 * after it if it is shorter.
 */
#define ACCELERATOR_IDENTITY_FIRMWARE_NAME      0x20U
#define ACCELERATOR_IDENTITY_FIRMWARE_NAME_SIZE 0x10U

#endif /* SOCPUPPET_REGS_ACCELERATOR_IDENTITY_H_ */
