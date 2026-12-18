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

#: Which card it is: no other card on the host says the same number.
SERIAL_NUMBER = 0x10

#: Which version of the host interface it speaks: of its requests, responses,
#: identity and program image.
INTERFACE_VERSION = 0x14
#: The requests, responses, identity and program image these maps lay out.
INTERFACE_VERSION_FIRST = 1

#: Which version of its firmware it runs, as the firmware numbers them.
FIRMWARE_VERSION = 0x18

#: Which firmware it runs: its name, in up to 16 bytes of ASCII, with zeros
#: after it if it is shorter.
FIRMWARE_NAME = 0x20
FIRMWARE_NAME_SIZE = 0x10
