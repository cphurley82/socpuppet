/*
 * Tensor engine: the registers.
 *
 * Carries out a list of operations on tensors in the card's memory, one list
 * for each command.
 *
 * Generated from regs/tensor_engine.rdl by tools/regs.py. Do not edit: change
 * the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_TENSOR_ENGINE_H_
#define SOCPUPPET_REGS_TENSOR_ENGINE_H_

/* How many bytes of address space the block takes. */
#define TENSOR_ENGINE_SIZE 0x20U

/*
 * Write a command to have the list the other registers say carried out. Reads
 * as zero.
 */
#define TENSOR_ENGINE_COMMAND     0x00U
/*
 * Carry out the list of descriptors that `LIST_ADDRESS` and `LIST_LENGTH`
 * say, one after the other.
 */
#define TENSOR_ENGINE_COMMAND_RUN 1U

/* How the last command went. Giving the next command forgets it. */
#define TENSOR_ENGINE_STATUS       0x04U
/* The command was carried out. */
#define TENSOR_ENGINE_STATUS_DONE  (1U << 0U)
/* The command was not carried out, or not all of it. */
#define TENSOR_ENGINE_STATUS_ERROR (1U << 1U)
/*
 * A command has been given and is not yet carried out. No other is taken
 * meanwhile.
 */
#define TENSOR_ENGINE_STATUS_BUSY  (1U << 2U)

/* Which bits of `STATUS` raise the interrupt line while they are set. */
#define TENSOR_ENGINE_INTERRUPT_ENABLE       0x08U
#define TENSOR_ENGINE_INTERRUPT_ENABLE_DONE  (1U << 0U)
#define TENSOR_ENGINE_INTERRUPT_ENABLE_ERROR (1U << 1U)

/*
 * Where in the card's memory the list of descriptors starts. Each is 64
 * bytes, laid out as `tensor_descriptor` says, and the next follows at once.
 */
#define TENSOR_ENGINE_LIST_ADDRESS 0x0CU

/* How many descriptors the list has. */
#define TENSOR_ENGINE_LIST_LENGTH 0x10U

/*
 * Which descriptor of the last list could not be carried out, counted from 0,
 * when `STATUS` says `ERROR`. The ones before it were. 0 for an empty list,
 * which is an error too.
 */
#define TENSOR_ENGINE_FAILED_AT 0x14U

#endif /* SOCPUPPET_REGS_TENSOR_ENGINE_H_ */
