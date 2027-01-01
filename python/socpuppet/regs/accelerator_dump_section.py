"""Accelerator crash dump section: the registers.

What is in front of each section. Its bytes come after it, made up with zeros
to a multiple of 16, and then the next section.

Generated from regs/accelerator_dump_section.rdl by tools/regs.py. Do not
edit: change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x10

#: What it is a copy of. A reader skips a kind that it does not know.
KIND = 0x00
#: The engine's registers, read before its reset, from its first.
KIND_REGISTERS = 1
#: Steps of its list, as the engine read them, each a tensor descriptor: the
#: one it had got to, and those around it.
KIND_DESCRIPTORS = 2
#: The step's first operand.
KIND_OPERAND_0 = 3
#: Its second.
KIND_OPERAND_1 = 4
#: Its third.
KIND_OPERAND_2 = 5
#: Where its result goes, as it was: the engine may have written part of it.
KIND_RESULT = 6

#: How many bytes of it are here, without the zeros.
LENGTH = 0x04

#: Where in the card's address map they were.
ADDRESS = 0x08

#: How many bytes the whole of it was: more than `LENGTH` if only a part is
#: here. Of a list, all of its steps.
WHOLE = 0x0C
