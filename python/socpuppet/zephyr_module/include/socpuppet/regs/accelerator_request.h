/*
 * Accelerator request: the registers.
 *
 * One request from the host, 64 bytes in a slot of the request ring. The
 * words a request does not use are zero.
 *
 * Generated from regs/accelerator_request.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_REQUEST_H_
#define SOCPUPPET_REGS_ACCELERATOR_REQUEST_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_REQUEST_SIZE 0x40U

/* What the host asks for. */
#define ACCELERATOR_REQUEST_OPCODE            0x00U
/*
 * Write the card's identity (regs/accelerator_identity.rdl) into the buffer
 * `TO_HOST` says.
 */
#define ACCELERATOR_REQUEST_OPCODE_IDENTIFY   1U
/*
 * Copy the program in the buffer `FROM_HOST` says into the card's memory, and
 * answer with a handle for it.
 */
#define ACCELERATOR_REQUEST_OPCODE_LOAD       2U
/*
 * Forget the program `HANDLE` names, and give its memory back. One that is
 * activated is refused, until it is deactivated.
 */
#define ACCELERATOR_REQUEST_OPCODE_UNLOAD     3U
/*
 * Run the program `HANDLE` names, or the one it names an activation of, once,
 * from its entry `ENTRY`, on the input in the buffer `FROM_HOST` says, and
 * put its output in the buffer `TO_HOST` says.
 */
#define ACCELERATOR_REQUEST_OPCODE_EXECUTE    4U
/*
 * Give the card the accelerator ID `ACCELERATOR_ID` says, which it is known
 * by on the scale-up link from now on: the host's fabric manager sends it.
 * The control channel's alone.
 */
#define ACCELERATOR_REQUEST_OPCODE_ASSIGN_ID  5U
/*
 * Set an idle engine aside for the program `HANDLE` names, and answer with a
 * handle for that activation. Or, if `HANDLE` names an activation that has
 * crashed, restart it: it takes runs again, and the answer has the same
 * handle.
 */
#define ACCELERATOR_REQUEST_OPCODE_ACTIVATE   6U
/*
 * Give back the engine of the activation `HANDLE` names, once the runs sent
 * before this are over. Its program stays loaded.
 */
#define ACCELERATOR_REQUEST_OPCODE_DEACTIVATE 7U

/*
 * The host's own number for the request, which the response to it has too.
 * Each channel has its own count.
 */
#define ACCELERATOR_REQUEST_ID 0x04U

/*
 * Which program, or which activation of one: the handle the card answered a
 * `LOAD` or an `ACTIVATE` with, on this channel.
 */
#define ACCELERATOR_REQUEST_HANDLE 0x08U

/* An `ASSIGN_ID`'s accelerator ID, ten bits. */
#define ACCELERATOR_REQUEST_ACCELERATOR_ID 0x0CU

/*
 * Where in the host's memory the buffer the card reads is, the low 32 bits: a
 * `LOAD`'s program, an `EXECUTE`'s input.
 */
#define ACCELERATOR_REQUEST_FROM_HOST_LOW 0x10U

/* The high 32 bits of where it is. */
#define ACCELERATOR_REQUEST_FROM_HOST_HIGH 0x14U

/* How many bytes the buffer the card reads is. */
#define ACCELERATOR_REQUEST_FROM_HOST_LENGTH 0x18U

/*
 * Which of the program's entries an `EXECUTE` runs, counted from 0. A request
 * that says nothing of entries says 0, and a program with no table of entries
 * has that one.
 */
#define ACCELERATOR_REQUEST_ENTRY 0x1CU

/*
 * Where in the host's memory the buffer the card writes is, the low 32 bits:
 * an `EXECUTE`'s output, an `IDENTIFY`'s identity.
 */
#define ACCELERATOR_REQUEST_TO_HOST_LOW 0x20U

/* The high 32 bits of where it is. */
#define ACCELERATOR_REQUEST_TO_HOST_HIGH 0x24U

/* How many bytes the buffer the card writes is. */
#define ACCELERATOR_REQUEST_TO_HOST_LENGTH 0x28U

#endif /* SOCPUPPET_REGS_ACCELERATOR_REQUEST_H_ */
