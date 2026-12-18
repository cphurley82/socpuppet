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
#: which Python sets.
OPERATION = 0x00

#: How many operands it takes, 0 to 3: the first that many of
#: `OPERAND_ADDRESS` and `OPERAND_LENGTH`.
OPERANDS = 0x04

#: Where in the card's memory the result goes.
RESULT_ADDRESS = 0x08

#: How many bytes the result is. An operation whose result is another length
#: has failed.
RESULT_LENGTH = 0x0C

#: Where in the card's memory each operand is.
OPERAND_ADDRESS = 0x10
OPERAND_ADDRESS_SIZE = 0x0C

#: How many bytes each operand is.
OPERAND_LENGTH = 0x1C
OPERAND_LENGTH_SIZE = 0x0C

#: Four numbers the engine hands the operation as they are, which it reads as
#: it likes: a matrix multiply, its three dimensions.
PARAMETER = 0x28
PARAMETER_SIZE = 0x10
