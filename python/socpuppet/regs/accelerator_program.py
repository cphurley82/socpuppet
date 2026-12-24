"""Accelerator program: the registers.

What a program's image starts with. The image is copied whole into the card's
memory, where the program then has `MEMORY` bytes from the image's first, and
every address in its steps is counted from there.

Generated from regs/accelerator_program.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x38

#: What says this is a program at all.
MAGIC = 0x00
#: The four bytes `SPGM`, which as a little-endian number is 0x4D475053.
MAGIC_NUMBER = 1296519251

#: Which layout the image is in.
VERSION = 0x04
#: The header, then the rest of the program's image, laid out as its offsets
#: say: its steps, as tensor descriptors, and its weights.
VERSION_FIRST = 1
#: The first's, and `EXPORT_OFFSET` and `EXPORT_LENGTH`: the piece of its
#: memory the program lets other cards reach across the scale-up link.
VERSION_SECOND = 2
#: The second's, and `ENTRIES_OFFSET` and `ENTRIES`: a table of the program's
#: entries (regs/accelerator_entry.rdl), each some of its steps in a row with
#: an input and an output of its own, which an `EXECUTE` names one of. The
#: header's `INPUT_*` and `OUTPUT_*` words are not used: each entry has its
#: own.
VERSION_THIRD = 3

#: How many bytes of the card's memory the program takes: its image, and the
#: room after it for its input, its output and what it works out on the way.
#: No less than `IMAGE_LENGTH`.
MEMORY = 0x08

#: Where its steps start, counted from the image's first byte: a list of
#: tensor descriptors, each 64 bytes.
STEPS_OFFSET = 0x0C

#: How many steps it has.
STEPS = 0x10

#: Where an `EXECUTE`'s input goes, counted from the image's first byte.
INPUT_OFFSET = 0x14

#: How many bytes the input is.
INPUT_LENGTH = 0x18

#: Where its output is once its steps are done, counted from the image's first
#: byte.
OUTPUT_OFFSET = 0x1C

#: How many bytes the output is.
OUTPUT_LENGTH = 0x20

#: How many bytes the image is, this header among them: what a `LOAD` copies,
#: and the length of its buffer.
IMAGE_LENGTH = 0x24

#: Where the piece of the program's memory that other cards may reach starts,
#: counted from the image's first byte. A card's remote addresses count from
#: here. `SECOND` and after.
EXPORT_OFFSET = 0x28

#: How many bytes of it other cards may reach. 0: the program exports nothing.
#: `SECOND` and after.
EXPORT_LENGTH = 0x2C

#: Where the table of its entries starts, counted from the image's first byte:
#: each entry 24 bytes, one after another. `THIRD` and after.
ENTRIES_OFFSET = 0x30

#: How many entries the table has: at least one. `THIRD` and after. 💡 A
#: program of an earlier layout has no table, and is one entry: all its steps,
#: on the header's input and output.
ENTRIES = 0x34
#: As many entries as a card keeps of a program: a table of more is refused.
ENTRIES_MOST = 16
