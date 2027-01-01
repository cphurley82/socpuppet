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
#define ACCELERATOR_RESPONSE_STATUS                      0x04U
/* Done as asked. */
#define ACCELERATOR_RESPONSE_STATUS_OK                   0U
/* The request's opcode is not one the card knows. */
#define ACCELERATOR_RESPONSE_STATUS_UNKNOWN_OPCODE       1U
/*
 * No program the card holds has the request's handle, or the one that has it
 * was loaded on another channel: a program belongs to the channel its `LOAD`
 * came by. An activation is no program, and a program no activation: only an
 * `EXECUTE` takes either.
 */
#define ACCELERATOR_RESPONSE_STATUS_BAD_HANDLE           2U
/*
 * A buffer is not the length the request needs: a `LOAD`'s is its image's
 * `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its
 * program's entry says, and an `IDENTIFY`'s has room for the card's identity.
 */
#define ACCELERATOR_RESPONSE_STATUS_BAD_LENGTH           3U
/*
 * What a `LOAD` was given is not a program the card can run: its header is
 * not one, or it names memory outside its own.
 */
#define ACCELERATOR_RESPONSE_STATUS_BAD_PROGRAM          4U
/*
 * The card has no room for the program: not enough of its memory is free, it
 * holds as many programs as it can, or the program exports memory while
 * another program it holds does: the scale-up port has one window. `DETAIL`
 * says which.
 */
#define ACCELERATOR_RESPONSE_STATUS_NO_ROOM              5U
/* The card could not read or write a buffer in the host's memory. */
#define ACCELERATOR_RESPONSE_STATUS_HOST_MEMORY          6U
/*
 * The tensor engine could not carry out a step of the program. `DETAIL` says
 * which, counted from 0.
 */
#define ACCELERATOR_RESPONSE_STATUS_ENGINE_FAULT         7U
/*
 * Another card refused a step's access across the scale-up link: it reached
 * outside the window that card's program exported, or that card exports none.
 * `DETAIL` says which step.
 */
#define ACCELERATOR_RESPONSE_STATUS_OUTSIDE_WINDOW       8U
/*
 * The scale-up link has no route to the card a step named, or this card has
 * no accelerator ID yet. `DETAIL` says which step.
 */
#define ACCELERATOR_RESPONSE_STATUS_NO_ROUTE             9U
/*
 * A link on the way to the card a step named is down, or this card's own
 * scale-up link went down while a step waited. `DETAIL` says which step.
 */
#define ACCELERATOR_RESPONSE_STATUS_LINK_DOWN            10U
/* An `ASSIGN_ID`'s ID does not fit in ten bits. */
#define ACCELERATOR_RESPONSE_STATUS_BAD_ID               11U
/*
 * An `EXECUTE` was stopped before it was done: the host asked, with its
 * `ABORT` register. `DETAIL` says the step it stopped at, or 0 if none had
 * started.
 */
#define ACCELERATOR_RESPONSE_STATUS_ABORTED              12U
/*
 * An `EXECUTE`'s `ENTRY` is not one of its program's: the program has fewer
 * entries, or no table of them and so only entry 0.
 */
#define ACCELERATOR_RESPONSE_STATUS_BAD_ENTRY            13U
/*
 * The request is about the whole card, as an `ASSIGN_ID` is, and it came by a
 * data channel. The card takes it on its control channel.
 */
#define ACCELERATOR_RESPONSE_STATUS_CONTROL_CHANNEL_ONLY 14U
/*
 * The card's memory had an error it could not correct in the memory of the
 * program an `EXECUTE` or an `ACTIVATE` names, before the request or during
 * the run. No run of that program will do better: `UNLOAD` it, and `LOAD` it
 * again.
 */
#define ACCELERATOR_RESPONSE_STATUS_MEMORY_ERROR         15U
/*
 * An `ACTIVATE` found no idle engine, or an `EXECUTE` named a program that is
 * not activated and every engine belongs to an activation. The card keeps
 * neither waiting.
 */
#define ACCELERATOR_RESPONSE_STATUS_NO_ENGINE            16U
/*
 * The request named a program that is activated. Runs go to its activation,
 * and it is unloaded or activated again once that is deactivated.
 */
#define ACCELERATOR_RESPONSE_STATUS_ACTIVATED            17U
/*
 * The workload has crashed: an engine that failed so that it could no longer
 * be believed was on it. An `EXECUTE` that was running ends so, and `DETAIL`
 * is the step it had got to. Any later one that names the activation is
 * refused so, until an `ACTIVATE` that names it restarts it; and one that
 * names a program which exports memory and has crashed, until that is
 * unloaded. `DETAIL` is then `NOT_STARTED`.
 */
#define ACCELERATOR_RESPONSE_STATUS_CRASHED              18U
/*
 * The card is past a critical limit of one of its sensors, and does no runs
 * until it has cooled. An `EXECUTE` that was running ends so, and `DETAIL` is
 * the step it had got to, or 0 if none had started. One that comes meanwhile
 * is refused so, and `DETAIL` is then `NOT_STARTED`. Nothing it needs is
 * lost: wait, and send it again.
 */
#define ACCELERATOR_RESPONSE_STATUS_TOO_HOT              19U

/*
 * A `LOAD`'s answer, or an `ACTIVATE`'s: the handle the program, or the
 * activation, is known by from now on. Never 0, and never that of another of
 * either.
 */
#define ACCELERATOR_RESPONSE_HANDLE 0x08U

/*
 * More about a failure, where `STATUS` says what: the number of a step, or
 * one of these. Firmware from before a `NO_ROOM` had reasons says 0.
 */
#define ACCELERATOR_RESPONSE_DETAIL                      0x0CU
/*
 * Of a `NO_ROOM`: the card has no free piece of its memory as big as the
 * program needs.
 */
#define ACCELERATOR_RESPONSE_DETAIL_NO_ROOM_IN_MEMORY    1U
/* Of a `NO_ROOM`: the card holds as many programs as it can. */
#define ACCELERATOR_RESPONSE_DETAIL_NO_ROOM_FOR_PROGRAMS 2U
/*
 * Of a `NO_ROOM`: the program exports memory, and the scale-up port's one
 * window is another program's.
 */
#define ACCELERATOR_RESPONSE_DETAIL_NO_ROOM_IN_WINDOW    3U
/*
 * Of a `CRASHED`, for a crash before it, or a `TOO_HOT`: the request was
 * refused, and nothing of it was done.
 */
#define ACCELERATOR_RESPONSE_DETAIL_NOT_STARTED          4294967294U
/* Of a `CRASHED`: the engine could not say which step it had got to. */
#define ACCELERATOR_RESPONSE_DETAIL_UNKNOWN_STEP         4294967295U

/*
 * An `ACTIVATE`'s answer: which engines the activation has, a bit for each,
 * engine 0 lowest.
 */
#define ACCELERATOR_RESPONSE_ENGINES 0x10U

#endif /* SOCPUPPET_REGS_ACCELERATOR_RESPONSE_H_ */
