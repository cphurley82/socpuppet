"""Accelerator response: the registers.

One response from the card, 32 bytes in a slot of the response ring. The words
a response does not use are zero.

Generated from regs/accelerator_response.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x20

#: The `ID` of the request this answers.
ID = 0x00

#: How the request went.
STATUS = 0x04
#: Done as asked.
STATUS_OK = 0
#: The request's opcode is not one the card knows.
STATUS_UNKNOWN_OPCODE = 1
#: No program the card holds has the request's handle.
STATUS_BAD_HANDLE = 2
#: A buffer is not the length the request needs: a `LOAD`'s is its image's
#: `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its program
#: says, and an `IDENTIFY`'s has room for the card's identity.
STATUS_BAD_LENGTH = 3
#: What a `LOAD` was given is not a program the card can run: its header is
#: not one, or it names memory outside its own.
STATUS_BAD_PROGRAM = 4
#: The card has no room for the program: not enough of its memory is free, or
#: it holds as many programs as it can.
STATUS_NO_ROOM = 5
#: The card could not read or write a buffer in the host's memory.
STATUS_HOST_MEMORY = 6
#: The tensor engine could not carry out a step of the program. `DETAIL` says
#: which, counted from 0.
STATUS_ENGINE_FAULT = 7

#: A `LOAD`'s answer: the handle the program is known by from now on. Never 0.
HANDLE = 0x08

#: More about a failure, where `STATUS` says what.
DETAIL = 0x0C
