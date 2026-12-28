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
#: No program the card holds has the request's handle, or the one that has it
#: was loaded on another channel: a program belongs to the channel its `LOAD`
#: came by.
STATUS_BAD_HANDLE = 2
#: A buffer is not the length the request needs: a `LOAD`'s is its image's
#: `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its
#: program's entry says, and an `IDENTIFY`'s has room for the card's identity.
STATUS_BAD_LENGTH = 3
#: What a `LOAD` was given is not a program the card can run: its header is
#: not one, or it names memory outside its own.
STATUS_BAD_PROGRAM = 4
#: The card has no room for the program: not enough of its memory is free, it
#: holds as many programs as it can, or the program exports memory while
#: another program it holds does: the scale-up port has one window.
STATUS_NO_ROOM = 5
#: The card could not read or write a buffer in the host's memory.
STATUS_HOST_MEMORY = 6
#: The tensor engine could not carry out a step of the program. `DETAIL` says
#: which, counted from 0.
STATUS_ENGINE_FAULT = 7
#: Another card refused a step's access across the scale-up link: it reached
#: outside the window that card's program exported, or that card exports none.
#: `DETAIL` says which step.
STATUS_OUTSIDE_WINDOW = 8
#: The scale-up link has no route to the card a step named, or this card has
#: no accelerator ID yet. `DETAIL` says which step.
STATUS_NO_ROUTE = 9
#: A link on the way to the card a step named is down, or this card's own
#: scale-up link went down while a step waited. `DETAIL` says which step.
STATUS_LINK_DOWN = 10
#: An `ASSIGN_ID`'s ID does not fit in ten bits.
STATUS_BAD_ID = 11
#: An `EXECUTE` was stopped before it was done: the host asked, with its
#: `ABORT` register. `DETAIL` says the step it stopped at, or 0 if none had
#: started.
STATUS_ABORTED = 12
#: An `EXECUTE`'s `ENTRY` is not one of its program's: the program has fewer
#: entries, or no table of them and so only entry 0.
STATUS_BAD_ENTRY = 13
#: The request is about the whole card, as an `ASSIGN_ID` is, and it came by a
#: data channel. The card takes it on its control channel.
STATUS_CONTROL_CHANNEL_ONLY = 14
#: The card's memory had an error it could not correct in the memory of the
#: program an `EXECUTE` names, before the run or during it. No run of that
#: program will do better: `UNLOAD` it, and `LOAD` it again.
STATUS_MEMORY_ERROR = 15

#: A `LOAD`'s answer: the handle the program is known by from now on. Never 0.
HANDLE = 0x08

#: More about a failure, where `STATUS` says what.
DETAIL = 0x0C
