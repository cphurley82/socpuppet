/*
 * Memory error log: the registers.
 *
 * The errors a memory's error detection has found and the CPU has not taken
 * yet, oldest first.
 *
 * Generated from regs/memory_error_log.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_MEMORY_ERROR_LOG_H_
#define SOCPUPPET_REGS_MEMORY_ERROR_LOG_H_

/* How many bytes of address space the block takes. */
#define MEMORY_ERROR_LOG_SIZE 0x20U

/* What there is for the CPU to see to. */
#define MEMORY_ERROR_LOG_STATUS         0x00U
/* The log has an error in it: `KIND` and `ADDRESS` say which. */
#define MEMORY_ERROR_LOG_STATUS_PENDING (1U << 0U)
/*
 * Errors were found while the log was full, and are nowhere but in
 * `LOST_CORRECTED` and `LOST_UNCORRECTED`. Write the one back first, and then
 * read those.
 */
#define MEMORY_ERROR_LOG_STATUS_LOST    (1U << 1U)

/* Which bits of `STATUS` raise `irq` while they are set. */
#define MEMORY_ERROR_LOG_INTERRUPT_ENABLE         0x04U
#define MEMORY_ERROR_LOG_INTERRUPT_ENABLE_PENDING (1U << 0U)
#define MEMORY_ERROR_LOG_INTERRUPT_ENABLE_LOST    (1U << 1U)

/* What the oldest error in the log is. */
#define MEMORY_ERROR_LOG_KIND             0x08U
/* The log is empty. */
#define MEMORY_ERROR_LOG_KIND_NONE        0U
/* The memory put the error right: the bytes there are good. */
#define MEMORY_ERROR_LOG_KIND_CORRECTED   1U
/* It could not: what the bytes there were is lost. */
#define MEMORY_ERROR_LOG_KIND_UNCORRECTED 2U

/*
 * Where in the memory it is, in bytes from the memory's start. Zero while the
 * log is empty.
 */
#define MEMORY_ERROR_LOG_ADDRESS 0x0CU

/* Takes the oldest error out of the log. Reads as zero. */
#define MEMORY_ERROR_LOG_TAKE        0x10U
/*
 * Write a one once `KIND` and `ADDRESS` have been read: they are then the
 * next error's.
 */
#define MEMORY_ERROR_LOG_TAKE_OLDEST (1U << 0U)

/*
 * How many corrected errors were found while the log was full, since power-on
 * or a reset.
 */
#define MEMORY_ERROR_LOG_LOST_CORRECTED 0x14U

/*
 * How many errors that were not corrected were found while the log was full,
 * since power-on or a reset. Where they are is not known.
 */
#define MEMORY_ERROR_LOG_LOST_UNCORRECTED 0x18U

#endif /* SOCPUPPET_REGS_MEMORY_ERROR_LOG_H_ */
