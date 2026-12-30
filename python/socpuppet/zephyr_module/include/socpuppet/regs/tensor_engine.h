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
#define TENSOR_ENGINE_SIZE 0x40U

/*
 * Write a command to have the list the other registers say carried out, or
 * stopped. Reads as zero.
 */
#define TENSOR_ENGINE_COMMAND       0x00U
/*
 * Carry out the list of descriptors that `LIST_ADDRESS` and `LIST_LENGTH`
 * say, one after the other.
 */
#define TENSOR_ENGINE_COMMAND_RUN   1U
/*
 * Stop the list being carried out: a step that waits stops waiting, and the
 * list ends there with `ERROR`, its `FAULT` `ABORTED`. One that does not wait
 * may end first, and then the list ends at the next. Taken while `BUSY`,
 * unlike `RUN`. With no list being carried out it does nothing, so that it
 * cannot stop the next.
 */
#define TENSOR_ENGINE_COMMAND_ABORT 2U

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

/*
 * Why the descriptor `FAILED_AT` names could not be carried out, when
 * `STATUS` says `ERROR`: a refusal across the scale-up link says which.
 * `NONE` otherwise.
 */
#define TENSOR_ENGINE_FAULT                0x18U
/* Nothing failed: the last list was carried out whole. */
#define TENSOR_ENGINE_FAULT_NONE           0U
/*
 * The step itself could not be carried out: its descriptor, its operation, or
 * the card's own memory.
 */
#define TENSOR_ENGINE_FAULT_STEP           1U
/*
 * A peer refused the step's access across the scale-up link: it reached
 * outside the window the peer opened, or the peer's window is closed.
 */
#define TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW 2U
/*
 * The scale-up link has no route to the peer the step named, or this card has
 * no accelerator ID yet.
 */
#define TENSOR_ENGINE_FAULT_NO_ROUTE       3U
/* A link on the way to the peer is down. */
#define TENSOR_ENGINE_FAULT_LINK_DOWN      4U
/* The CPU stopped the list at this step, with the command `ABORT`. */
#define TENSOR_ENGINE_FAULT_ABORTED        5U
/*
 * The engine itself has crashed, at this step, and takes nothing more until
 * it is reset.
 */
#define TENSOR_ENGINE_FAULT_TRAPPED        6U

/*
 * That the engine is alive, while it has a list: one of the two fields
 * changes at least every 10 ms, whether a step works or waits. 0 with no
 * list.
 */
#define TENSOR_ENGINE_PROGRESS            0x1CU
/* The step it is at, counted from 0. */
#define TENSOR_ENGINE_PROGRESS_STEP_MASK  0x00FFFFFFU
#define TENSOR_ENGINE_PROGRESS_STEP_SHIFT 0U
/*
 * The engine's sign of life within a step: a number that changes, and takes
 * at least 200 ms to come round to where it was.
 */
#define TENSOR_ENGINE_PROGRESS_BEAT_MASK  0xFF000000U
#define TENSOR_ENGINE_PROGRESS_BEAT_SHIFT 24U

/*
 * Resets this engine and no other part of the card. It is no part of what it
 * resets, so an engine that hears nothing else obeys it.
 */
#define TENSOR_ENGINE_RESET      0x20U
/*
 * The engine is held in reset: every other register reads as at power-on, and
 * a write to one is refused. A list it was carrying out has stopped, saying
 * nothing of how it went. Write a zero to let the engine go. The card's own
 * reset clears it.
 */
#define TENSOR_ENGINE_RESET_HELD (1U << 0U)

#endif /* SOCPUPPET_REGS_TENSOR_ENGINE_H_ */
