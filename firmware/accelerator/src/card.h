/*
 * The accelerator card's hardware, as its firmware reaches it, and the
 * parts of the firmware as they call each other.
 */

#ifndef FIRMWARE_ACCELERATOR_CARD_H_
#define FIRMWARE_ACCELERATOR_CARD_H_

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include <zephyr/device.h>
#include <zephyr/devicetree.h>

/*
 * The devices: the frontend, which keeps the host's rings, the DMA engine,
 * which copies to and from the host's memory, the tensor engine, which
 * carries out a program's steps, the scale-up port, which joins the card to
 * other cards' memory. errors.c and watchdog.c each have one more that nobody
 * else uses.
 */
extern const struct device *const card_frontend;
extern const struct device *const card_dma;
extern const struct device *const card_engine;
extern const struct device *const card_port;

/*
 * The card's memory, for its programs, their weights and their tensors.
 * It starts where the devicetree says, and is as big as the frontend's
 * straps say: one image runs on a card of any size. The firmware keeps
 * the first part of it for itself, for what passes through on its way
 * between the host and the card: a request, a response, a program's
 * header, the card's identity and the record of an error, in that order. The
 * programs have the rest.
 */
#define CARD_MEMORY_BASE ((uintptr_t)DT_REG_ADDR(DT_NODELABEL(card_memory)))
#define CARD_OWN         0x1000U
#define CARD_REQUEST_AT  (CARD_MEMORY_BASE + 0x000U)
#define CARD_RESPONSE_AT (CARD_MEMORY_BASE + 0x040U)
#define CARD_HEADER_AT   (CARD_MEMORY_BASE + 0x080U)
#define CARD_IDENTITY_AT (CARD_MEMORY_BASE + 0x0C0U)
#define CARD_EVENT_AT    (CARD_MEMORY_BASE + 0x100U)

/* A buffer in the host's memory, as a request names it. */
struct host_buffer {
	uint64_t address;
	uint32_t length;
};

/* A request, as regs/accelerator_request.rdl lays it out. */
struct request {
	uint32_t opcode;
	uint32_t id;
	uint32_t handle;
	struct host_buffer from_host;
	struct host_buffer to_host;
	uint32_t accelerator_id;
	/* Which of its program's entries an EXECUTE runs. */
	uint32_t entry;
};

/* A response, as regs/accelerator_response.rdl lays it out. */
struct response {
	uint32_t id;
	uint32_t status;
	uint32_t handle;
	uint32_t detail;
};

/* Whose work an error hit: a channel's, and its request that failed by it,
 * or 0 if none was running. */
struct work {
	uint32_t channel;
	uint32_t request;
};

/* The 32-bit word at `offset` of a message, a header or a descriptor in
 * the card's memory, and the other way. Both ends are little-endian. */
static inline uint32_t word_at(uintptr_t at, uint32_t offset)
{
	uint32_t value;

	memcpy(&value, (const void *)(at + offset), sizeof(value));
	return value;
}

static inline void put_word(uintptr_t at, uint32_t offset, uint32_t value)
{
	memcpy((void *)(at + offset), &value, sizeof(value));
}

/* What the firmware says it is, in the card's identity. */
#define FIRMWARE_NAME    "socpuppet zephyr"
#define FIRMWARE_VERSION 1

/* programs.c: the requests, and the programs the card holds. */
/* Sets the programs' memory up on a card of `memory_size` bytes. */
void programs_start(uint32_t memory_size);
/*
 * Does what `request` asks, which came by channel `channel`. Returns whether
 * there is a `response` already. If not it is a run: either it is under way
 * now, and programs_look_at_the_run() has its response one day, or another is,
 * and it is to be asked for again.
 */
bool programs_answer(uint32_t channel, const struct request *request, struct response *response);
/* Whose the run is that is under way, or NULL if there is none. */
const struct work *programs_running(void);
/* Looks at the run that is under way, and has it stopped if there is a reason
 * to. Returns whether it has ended, and then `response` is the answer to it. */
bool programs_look_at_the_run(struct response *response);
/* The host has disabled channel `channel`, and no run of it is under way: every
 * program loaded on it is gone, and their memory is free. */
void programs_forget(uint32_t channel);
/* How many bytes of memory there are for programs. */
uint32_t programs_memory_size(void);
/*
 * What was at `address`, counted from the start of the card's memory, is
 * lost. If that is in a program's memory, no run of the program goes well
 * from now on, no other card can reach what it exports, `hit` says whose work
 * it is, and this returns true.
 */
bool programs_condemn(uint32_t address, struct work *hit);

/* errors.c: what goes wrong inside the card, and telling the host. */
/* Finds out whether this card reports its errors, and if it does, starts its
 * watchdog. On one that does not, the functions below report nothing. Does not
 * return if the card has died: its watchdog starts the CPU again, and only the
 * host's reset the card. */
void errors_start(void);
bool errors_are_reported(void);
/* Has accelerator_frontend_wait() return when there may be an error to look
 * for. It is asked for again after each look. */
void errors_listen(void);
/* Does what the host has done to the event ring asks for. */
void errors_hear(void);
/* The host has taken the event ring back: nothing is written to it again. */
void errors_forget_the_ring(void);
/* Reports every error that the card's memory has had since the last look.
 * Returns only if the card can go on. */
void errors_look_at_the_memory(void);
/* Whether the scale-up link is down, and has gone down since
 * errors_report_the_link() was last called. This works on every card. */
bool errors_watch_the_link(void);
/* Reports the link if it has gone down since this was last called, though it
 * may be up again. `failed` is the run that failed by it, or NULL if none
 * did. */
void errors_report_the_link(const struct work *failed);
/* Reports that the tensor engine could not do step `step` of the run
 * `failed`. */
void errors_report_the_engine(uint32_t step, const struct work *failed);

/* watchdog.c: the end of a card whose firmware hangs. */
/* How long the watchdog waits to be fed. It is long beside anything the
 * firmware does without feeding it, and short beside a host's patience. */
#define WATCHDOG_WAITS_MS 1000
/* Starts it, on a card that reports its errors. */
void watchdog_start(void);
/* Says that the firmware gets on with its work. Does nothing if the watchdog
 * was not started. */
void watchdog_feed(void);
/* For a firmware that is about to stop, on purpose. */
void watchdog_stop(void);

#endif /* FIRMWARE_ACCELERATOR_CARD_H_ */
