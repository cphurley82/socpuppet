"""Tensor descriptor: the registers.

One operation for the tensor engine: which, on which tensors in the card's
memory, and where its result goes. A tensor is only an address and a length in
bytes: what the bytes mean is the operation's.

Generated from regs/tensor_descriptor.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: Which operation: a number the engine looks up in its table of operations,
#: which Python sets, or one of the engine's own, at the top of the numbers:
#: its atomics, and its wait.
OPERATION = 0x00
#: The engine's own, not its table's: adds `PARAMETER[0]` to the 32-bit word
#: that is operand 0, in one go, and its result is the word's old value.
#: `OPERANDS` is 1, and operand 0 and the result are each 4 bytes.
OPERATION_ATOMIC_ADD = 4294967041
#: The engine's own: makes the 32-bit word that is operand 0 `PARAMETER[0]` if
#: it was `PARAMETER[1]`, in one go, and its result is the word's old value.
#: `OPERANDS` is 1, and operand 0 and the result are each 4 bytes.
OPERATION_COMPARE_AND_SWAP = 4294967042
#: The engine's own: waits until the 32-bit word that is operand 0, in the
#: card's own memory, is at least `PARAMETER[0]`, and its result is the word's
#: value then. Other cards add to the word across the scale-up link meanwhile:
#: it is how one card's program waits for another's. `OPERANDS` is 1, and
#: operand 0 and the result are each 4 bytes.
OPERATION_WAIT = 4294967043

#: How many operands it takes, 0 to 3: the first that many of
#: `OPERAND_ADDRESS` and `OPERAND_LENGTH`.
OPERANDS = 0x04

#: Where in the card's memory the result goes, or in the peer's window if
#: `REMOTE` says so.
RESULT_ADDRESS = 0x08

#: How many bytes the result is. An operation whose result is another length
#: has failed.
RESULT_LENGTH = 0x0C

#: Where in the card's memory each operand is, or in the peer's window if
#: `REMOTE` says so.
OPERAND_ADDRESS = 0x10
OPERAND_ADDRESS_SIZE = 0x0C

#: How many bytes each operand is.
OPERAND_LENGTH = 0x1C
OPERAND_LENGTH_SIZE = 0x0C

#: Four numbers the engine hands the operation as they are, which it reads as
#: it likes: a matrix multiply, its three dimensions.
PARAMETER = 0x28
PARAMETER_SIZE = 0x10

#: Which of the step's tensors are in another card's memory, across the scale-
#: up link, and which card's. Each such address counts from the start of the
#: window that card opened. 0: every tensor is in this card's memory.
REMOTE = 0x38
#: The other card's accelerator ID.
REMOTE_PEER_MASK = 0x000003FF
REMOTE_PEER_SHIFT = 0
#: One bit for each operand, operand 0 lowest: it is in the peer's window.
REMOTE_OPERANDS_MASK = 0x00070000
REMOTE_OPERANDS_SHIFT = 16
#: The result goes to the peer's window.
REMOTE_RESULT = 1 << 24
