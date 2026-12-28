"""Memory error log: the registers.

The errors a memory's error detection has found and the CPU has not taken yet,
oldest first.

Generated from regs/memory_error_log.rdl by tools/regs.py. Do not edit: change
the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x20

#: What there is for the CPU to see to.
STATUS = 0x00
#: The log has an error in it: `KIND` and `ADDRESS` say which.
STATUS_PENDING = 1 << 0
#: Errors were found while the log was full, and are nowhere but in
#: `LOST_CORRECTED` and `LOST_UNCORRECTED`. Write the one back first, and then
#: read those.
STATUS_LOST = 1 << 1

#: Which bits of `STATUS` raise `irq` while they are set.
INTERRUPT_ENABLE = 0x04
INTERRUPT_ENABLE_PENDING = 1 << 0
INTERRUPT_ENABLE_LOST = 1 << 1

#: What the oldest error in the log is.
KIND = 0x08
#: The log is empty.
KIND_NONE = 0
#: The memory put the error right: the bytes there are good.
KIND_CORRECTED = 1
#: It could not: what the bytes there were is lost.
KIND_UNCORRECTED = 2

#: Where in the memory it is, in bytes from the memory's start. Zero while the
#: log is empty.
ADDRESS = 0x0C

#: Takes the oldest error out of the log. Reads as zero.
TAKE = 0x10
#: Write a one once `KIND` and `ADDRESS` have been read: they are then the
#: next error's.
TAKE_OLDEST = 1 << 0

#: How many corrected errors were found while the log was full, since power-on
#: or a reset.
LOST_CORRECTED = 0x14

#: How many errors that were not corrected were found while the log was full,
#: since power-on or a reset. Where they are is not known.
LOST_UNCORRECTED = 0x18
