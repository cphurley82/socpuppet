"""DSP engine mailbox: the registers.

What stands between the tensor engine's registers, which the card's CPU has,
and the firmware of the DSP core that carries its lists out.

Generated from regs/dsp_engine_mailbox.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x20

#: What the card's CPU asks. The doorbell, input 0 of the core's interrupt
#: controller, rises as `LIST` is set.
ASKED = 0x00
#: There is a list to carry out, which has not ended.
ASKED_LIST = 1 << 0
#: The CPU has asked for that list to be stopped.
ASKED_ABORT = 1 << 1

#: Where in the card's memory the list starts, as the CPU gave it.
LIST_ADDRESS = 0x04

#: How many descriptors the list has, as the CPU gave it.
LIST_LENGTH = 0x08

#: Which step of the list the firmware is at, counted from 0. If the list ends
#: in a fault, it is what the CPU reads in `FAILED_AT`.
STEP = 0x0C

#: Write how the list ended: what the CPU is to read in `FAULT`, which is 0 if
#: every step was carried out. After `TRAPPED`, which says that the firmware
#: has crashed, the engine is given no list until it is reset. Reads as zero.
#: Refused with no list to end.
ENDED = 0x10

#: Where the memory the engine is given starts, in the card's address map.
MEMORY_ADDRESS = 0x14

#: How many bytes of it there are.
MEMORY_LENGTH = 0x18

#: Write anything to say that work on the list goes on. The `BEAT` in the
#: CPU's `PROGRESS` is how many milliseconds into the list the last write
#: came, so that it changes for as long as there are some, at most once a
#: millisecond, and no longer. Reads as zero.
ALIVE = 0x1C
