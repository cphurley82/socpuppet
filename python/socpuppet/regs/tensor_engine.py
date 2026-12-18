"""Tensor engine: the registers.

Carries out a list of operations on tensors in the card's memory, one list for
each command.

Generated from regs/tensor_engine.rdl by tools/regs.py. Do not edit: change
the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x20

#: Write a command to have the list the other registers say carried out. Reads
#: as zero.
COMMAND = 0x00
#: Carry out the list of descriptors that `LIST_ADDRESS` and `LIST_LENGTH`
#: say, one after the other.
COMMAND_RUN = 1

#: How the last command went. Giving the next command forgets it.
STATUS = 0x04
#: The command was carried out.
STATUS_DONE = 1 << 0
#: The command was not carried out, or not all of it.
STATUS_ERROR = 1 << 1
#: A command has been given and is not yet carried out. No other is taken
#: meanwhile.
STATUS_BUSY = 1 << 2

#: Which bits of `STATUS` raise the interrupt line while they are set.
INTERRUPT_ENABLE = 0x08
INTERRUPT_ENABLE_DONE = 1 << 0
INTERRUPT_ENABLE_ERROR = 1 << 1

#: Where in the card's memory the list of descriptors starts. Each is 64
#: bytes, laid out as `tensor_descriptor` says, and the next follows at once.
LIST_ADDRESS = 0x0C

#: How many descriptors the list has.
LIST_LENGTH = 0x10

#: Which descriptor of the last list could not be carried out, counted from 0,
#: when `STATUS` says `ERROR`. The ones before it were. 0 for an empty list,
#: which is an error too.
FAILED_AT = 0x14
