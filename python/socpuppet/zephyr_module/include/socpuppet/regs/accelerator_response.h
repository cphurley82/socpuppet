/*
 * Accelerator response: the registers.
 *
 * One response from the card, 32 bytes in a slot of the response ring. The
 * words a response does not use are zero.
 *
 * Generated from regs/accelerator_response.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_RESPONSE_H_
#define SOCPUPPET_REGS_ACCELERATOR_RESPONSE_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_RESPONSE_SIZE 0x20U

/* The `ID` of the request this answers. */
#define ACCELERATOR_RESPONSE_ID 0x00U

/* How the request went. */
#define ACCELERATOR_RESPONSE_STATUS                0x04U
/* Done as asked. */
#define ACCELERATOR_RESPONSE_STATUS_OK             0U
/* The request's opcode is not one the card knows. */
#define ACCELERATOR_RESPONSE_STATUS_UNKNOWN_OPCODE 1U
/* No program the card holds has the request's handle. */
#define ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE     2U
/*
 * A buffer is not the length the request needs: a `LOAD`'s is its image's
 * `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its program
 * says, and an `IDENTIFY`'s has room for the card's identity.
 */
#define ACCELERATOR_RESPONSE_STATUS_BAD_LENGTH     3U
/*
 * What a `LOAD` was given is not a program the card can run: its header is
 * not one, or it names memory outside its own.
 */
#define ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM    4U
/*
 * The card has no room for the program: not enough of its memory is free, or
 * it holds as many programs as it can.
 */
#define ACCELERATOR_RESPONSE_STATUS_NO_ROOM        5U
/* The card could not read or write a buffer in the host's memory. */
#define ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY    6U
/*
 * The tensor engine could not carry out a step of the program. `DETAIL` says
 * which, counted from 0.
 */
#define ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT   7U

/*
 * A `LOAD`'s answer: the handle the program is known by from now on. Never 0.
 */
#define ACCELERATOR_RESPONSE_HANDLE 0x08U

/* More about a failure, where `STATUS` says what. */
#define ACCELERATOR_RESPONSE_DETAIL 0x0CU

#endif /* SOCPUPPET_REGS_ACCELERATOR_RESPONSE_H_ */
