/*
 * Tensor descriptor: the registers.
 *
 * One operation for the tensor engine: which, on which tensors in the card's
 * memory, and where its result goes. A tensor is only an address and a length
 * in bytes: what the bytes mean is the operation's.
 *
 * Generated from regs/tensor_descriptor.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_TENSOR_DESCRIPTOR_H_
#define SOCPUPPET_REGS_TENSOR_DESCRIPTOR_H_

/* How many bytes of address space the block takes. */
#define TENSOR_DESCRIPTOR_SIZE 0x40U

/*
 * Which operation: a number the engine looks up in its table of operations,
 * which Python sets.
 */
#define TENSOR_DESCRIPTOR_OPERATION 0x00U

/*
 * How many operands it takes, 0 to 3: the first that many of
 * `OPERAND_ADDRESS` and `OPERAND_LENGTH`.
 */
#define TENSOR_DESCRIPTOR_OPERANDS 0x04U

/* Where in the card's memory the result goes. */
#define TENSOR_DESCRIPTOR_RESULT_ADDRESS 0x08U

/*
 * How many bytes the result is. An operation whose result is another length
 * has failed.
 */
#define TENSOR_DESCRIPTOR_RESULT_LENGTH 0x0CU

/* Where in the card's memory each operand is. */
#define TENSOR_DESCRIPTOR_OPERAND_ADDRESS      0x10U
#define TENSOR_DESCRIPTOR_OPERAND_ADDRESS_SIZE 0x0CU

/* How many bytes each operand is. */
#define TENSOR_DESCRIPTOR_OPERAND_LENGTH      0x1CU
#define TENSOR_DESCRIPTOR_OPERAND_LENGTH_SIZE 0x0CU

/*
 * Four numbers the engine hands the operation as they are, which it reads as
 * it likes: a matrix multiply, its three dimensions.
 */
#define TENSOR_DESCRIPTOR_PARAMETER      0x28U
#define TENSOR_DESCRIPTOR_PARAMETER_SIZE 0x10U

#endif /* SOCPUPPET_REGS_TENSOR_DESCRIPTOR_H_ */
