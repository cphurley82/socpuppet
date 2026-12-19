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
 * which Python sets, or one of the engine's own, at the top of the numbers:
 * its atomics, and its wait.
 */
#define TENSOR_DESCRIPTOR_OPERATION                  0x00U
/*
 * The engine's own, not its table's: adds `PARAMETER[0]` to the 32-bit word
 * that is operand 0, in one go, and its result is the word's old value.
 * `OPERANDS` is 1, and operand 0 and the result are each 4 bytes.
 */
#define TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD       4294967041U
/*
 * The engine's own: makes the 32-bit word that is operand 0 `PARAMETER[0]` if
 * it was `PARAMETER[1]`, in one go, and its result is the word's old value.
 * `OPERANDS` is 1, and operand 0 and the result are each 4 bytes.
 */
#define TENSOR_DESCRIPTOR_OPERATION_COMPARE_AND_SWAP 4294967042U
/*
 * The engine's own: waits until the 32-bit word that is operand 0, in the
 * card's own memory, is at least `PARAMETER[0]`, and its result is the word's
 * value then. Other cards add to the word across the scale-up link meanwhile:
 * it is how one card's program waits for another's. `OPERANDS` is 1, and
 * operand 0 and the result are each 4 bytes.
 */
#define TENSOR_DESCRIPTOR_OPERATION_WAIT             4294967043U

/*
 * How many operands it takes, 0 to 3: the first that many of
 * `OPERAND_ADDRESS` and `OPERAND_LENGTH`.
 */
#define TENSOR_DESCRIPTOR_OPERANDS 0x04U

/*
 * Where in the card's memory the result goes, or in the peer's window if
 * `REMOTE` says so.
 */
#define TENSOR_DESCRIPTOR_RESULT_ADDRESS 0x08U

/*
 * How many bytes the result is. An operation whose result is another length
 * has failed.
 */
#define TENSOR_DESCRIPTOR_RESULT_LENGTH 0x0CU

/*
 * Where in the card's memory each operand is, or in the peer's window if
 * `REMOTE` says so.
 */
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

/*
 * Which of the step's tensors are in another card's memory, across the scale-
 * up link, and which card's. Each such address counts from the start of the
 * window that card opened. 0: every tensor is in this card's memory.
 */
#define TENSOR_DESCRIPTOR_REMOTE                0x38U
/* The other card's accelerator ID. */
#define TENSOR_DESCRIPTOR_REMOTE_PEER_MASK      0x000003FFU
#define TENSOR_DESCRIPTOR_REMOTE_PEER_SHIFT     0U
/* One bit for each operand, operand 0 lowest: it is in the peer's window. */
#define TENSOR_DESCRIPTOR_REMOTE_OPERANDS_MASK  0x00070000U
#define TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT 16U
/* The result goes to the peer's window. */
#define TENSOR_DESCRIPTOR_REMOTE_RESULT         (1U << 24U)

#endif /* SOCPUPPET_REGS_TENSOR_DESCRIPTOR_H_ */
