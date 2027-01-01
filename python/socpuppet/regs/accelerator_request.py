"""Accelerator request: the registers.

One request from the host, 64 bytes in a slot of the request ring. The words a
request does not use are zero.

Generated from regs/accelerator_request.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: What the host asks for.
OPCODE = 0x00
#: Write the card's identity (regs/accelerator_identity.rdl) into the buffer
#: `TO_HOST` says.
OPCODE_IDENTIFY = 1
#: Copy the program in the buffer `FROM_HOST` says into the card's memory, and
#: answer with a handle for it.
OPCODE_LOAD = 2
#: Forget the program `HANDLE` names, and give its memory back. One that is
#: activated is refused, until it is deactivated.
OPCODE_UNLOAD = 3
#: Run the program `HANDLE` names, or the one it names an activation of, once,
#: from its entry `ENTRY`, on the input in the buffer `FROM_HOST` says, and
#: put its output in the buffer `TO_HOST` says.
OPCODE_EXECUTE = 4
#: Give the card the accelerator ID `ACCELERATOR_ID` says, which it is known
#: by on the scale-up link from now on: the host's fabric manager sends it.
#: The control channel's alone.
OPCODE_ASSIGN_ID = 5
#: Set an idle engine aside for the program `HANDLE` names, and answer with a
#: handle for that activation. Or, if `HANDLE` names an activation that has
#: crashed, restart it: it takes runs again, and the answer has the same
#: handle.
OPCODE_ACTIVATE = 6
#: Give back the engine of the activation `HANDLE` names, once the runs sent
#: before this are over. Its program stays loaded.
OPCODE_DEACTIVATE = 7

#: The host's own number for the request, which the response to it has too.
#: Each channel has its own count.
ID = 0x04

#: Which program, or which activation of one: the handle the card answered a
#: `LOAD` or an `ACTIVATE` with, on this channel.
HANDLE = 0x08

#: An `ASSIGN_ID`'s accelerator ID, ten bits.
ACCELERATOR_ID = 0x0C

#: Where in the host's memory the buffer the card reads is, the low 32 bits: a
#: `LOAD`'s program, an `EXECUTE`'s input.
FROM_HOST_LOW = 0x10

#: The high 32 bits of where it is.
FROM_HOST_HIGH = 0x14

#: How many bytes the buffer the card reads is.
FROM_HOST_LENGTH = 0x18

#: Which of the program's entries an `EXECUTE` runs, counted from 0. A request
#: that says nothing of entries says 0, and a program with no table of entries
#: has that one.
ENTRY = 0x1C

#: Where in the host's memory the buffer the card writes is, the low 32 bits:
#: an `EXECUTE`'s output, an `IDENTIFY`'s identity.
TO_HOST_LOW = 0x20

#: The high 32 bits of where it is.
TO_HOST_HIGH = 0x24

#: How many bytes the buffer the card writes is.
TO_HOST_LENGTH = 0x28
