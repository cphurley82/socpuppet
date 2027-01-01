"""Accelerator crash dump: the registers.

What a crash dump starts with: which crash it is of, and how much follows. The
sections come after it, one after the other.

Generated from regs/accelerator_dump.rdl by tools/regs.py. Do not edit: change
the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: What says this is a dump at all.
MAGIC = 0x00
#: The four bytes `SOCK`, which as a little-endian number is 0x4B434F53.
MAGIC_NUMBER = 1262702419

#: Which layout the dump is in.
VERSION = 0x04
#: These 64 bytes, and then the sections. A new kind of section does not
#: change it, and a reader skips those it does not know.
VERSION_FIRST = 1

#: How many bytes the dump has, with these. The error's record says the same.
LENGTH = 0x08
#: As much as there is room for: 64 KiB.
LENGTH_MOST = 65536

#: How many sections follow.
SECTIONS = 0x0C

#: How the engine crashed. A dump is of a crash, so it is never `NONE` or
#: `RETIRED`.
REASON = 0x10
#: No crash: the engine refused a step, and is well.
REASON_NONE = 0
#: It stopped: its `PROGRESS` did not change for 100 ms.
REASON_HUNG = 1
#: It went on, 100 ms after it was told to stop.
REASON_DEAF = 2
#: It said so itself: its `FAULT` was `TRAPPED`.
REASON_TRAPPED = 3
#: Its registers said what cannot be.
REASON_NONSENSE = 4
#: It did not come back from its reset, and is used no more. An error of its
#: own, after that of the crash.
REASON_RETIRED = 5

#: Which engine, counted from 0.
ENGINE = 0x14

#: The step it had got to, counted from 0 among those of its list.
STEP = 0x18
#: The engine could not say.
STEP_UNKNOWN = 4294967295

#: How many steps its list had.
STEPS = 0x1C

#: The channel the run came by.
CHANNEL = 0x20

#: The run's `ID` there.
REQUEST = 0x24

#: The handle of the program.
PROGRAM = 0x28

#: The handle of the activation, or 0 if the run had none and the engine was
#: borrowed.
ACTIVATION = 0x2C

#: The number of the error that this is the dump of, as its record's
#: `SEQUENCE`.
ERROR = 0x30

#: How many crashes since the last dump, or since the card's firmware started,
#: had none.
MISSED = 0x34

#: When, in microseconds since the card's CPU started, the low 32 bits.
TIME_LOW = 0x38

#: The high 32 bits.
TIME_HIGH = 0x3C
