"""Accelerator identity: the registers.

What the card has. The words it does not use are zero.

Generated from regs/accelerator_identity.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: How many bytes of memory the card has for programs.
MEMORY_SIZE = 0x00

#: How many of those bytes no program has.
MEMORY_FREE = 0x04

#: How many programs the card holds.
PROGRAMS = 0x08

#: The most programs it can hold at once.
MOST_PROGRAMS = 0x0C
