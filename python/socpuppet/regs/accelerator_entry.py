"""Accelerator program entry: the registers.

One way into a program: some of its steps, in a row, with an input and an
output of their own. A program's entries share everything else it has: its
weights, what it keeps from run to run, and what it exports.

Generated from regs/accelerator_entry.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x18

#: Which of the program's steps is the entry's first, counted from 0 among
#: them all.
FIRST_STEP = 0x00

#: How many steps the entry is, from that one on: at least one, and none past
#: the program's last.
STEPS = 0x04

#: Where an `EXECUTE` of the entry puts its input, counted from the image's
#: first byte.
INPUT_OFFSET = 0x08

#: How many bytes the entry's input is.
INPUT_LENGTH = 0x0C

#: Where the entry's output is once its steps are done, counted from the
#: image's first byte.
OUTPUT_OFFSET = 0x10

#: How many bytes the entry's output is.
OUTPUT_LENGTH = 0x14
