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

#include <socpuppet/regs/accelerator_program.h>

/*
 * The devices: the frontend, which keeps the host's rings, the DMA engine,
 * which copies to and from the host's memory, and the scale-up port, which joins
 * the card to other cards' memory. runs.c has the tensor engines, and errors.c
 * and watchdog.c each have one more that nobody else uses.
 */
extern const struct device *const card_frontend;
extern const struct device *const card_dma;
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
	/* The engines that an activation has, a bit for each. */
	uint32_t engines;
};

/* One way into a program, as regs/accelerator_entry.rdl lays it out. */
struct entry {
	uint32_t first_step;
	uint32_t steps;
	uint32_t input_offset;
	uint32_t input_length;
	uint32_t output_offset;
	uint32_t output_length;
};

struct program {
	/* The handle the host knows it by: 0 for a slot with no program. */
	uint32_t handle;
	/* The channel its LOAD came by: nobody else's to name. */
	uint32_t channel;
	/* Where its image is, and how much memory it has from there: the
	 * header's MEMORY, and that rounded up to the next program's start. */
	uintptr_t at;
	uint32_t memory;
	uint32_t allocated;
	uint32_t steps_offset;
	uint32_t steps;
	/* Its entries: one, all its steps, unless its image has a table. */
	uint32_t entries;
	struct entry entry[ACCELERATOR_PROGRAM_ENTRIES_MOST];
	/* The piece of its memory other cards may reach: none if 0 long. */
	uint32_t export_offset;
	uint32_t export_length;
	/* Whether it uses the card's link: it exports memory, or a step of it
	 * waits or has a tensor in another card's memory. */
	bool uses_the_link;
	/* Whether its memory has an error that could not be put right. */
	bool is_condemned;
};

/* How the card answers a request. */
enum answer {
	/* It is done, or refused, and there is a response. */
	ANSWERED,
	/* It is a run, and it is under way. The response comes when it ends. */
	UNDER_WAY,
	/* It needs what a run still has. It is to be asked for again. */
	HAS_TO_WAIT,
};

/* Whose work an error hit: a channel's, and its request that failed by it,
 * with the number of the engine that one was on, or 0 and 0 if none was
 * running. */
struct work {
	uint32_t channel;
	uint32_t request;
	uint32_t engine;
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
/* Does what `request` asks, which came by channel `channel`. Only if it is
 * ANSWERED is `response` the answer. */
enum answer programs_answer(uint32_t channel, const struct request *request,
			    struct response *response);
/* A handle for a program or an activation. They are counted together, so that
 * no handle is ever both. */
uint32_t programs_next_handle(void);
/* The program `handle` names on channel `channel`, or NULL if none does: one
 * loaded on another channel is no program on this one. */
struct program *programs_find(uint32_t channel, uint32_t handle);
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

/* runs.c: the programs' runs, and who has each tensor engine. */
/* The most engines a card has: the board has them all. */
#define MOST_ENGINES DT_NUM_INST_STATUS_OKAY(socpuppet_tensor_engine)
/* Sets the runs up on a card of `count` tensor engines. */
void runs_start(uint32_t count);
/* How many engines the card has, and how many of them are idle. */
uint32_t runs_engines(void);
uint32_t runs_idle_engines(void);
/* Sets an idle engine aside for the program that `request` of channel `channel`
 * names, unless there is a reason not to. */
void runs_activate(uint32_t channel, const struct request *request, struct response *response);
/* Gives the engine of the activation `handle` of channel `channel` back, once
 * the run on it is over. */
enum answer runs_deactivate(uint32_t channel, uint32_t handle, struct response *response);
/* Whether `program` is activated. */
bool runs_have_activated(const struct program *program);
/* Gives back every engine that an activation of channel `channel` has. No run of
 * the channel is under way. */
void runs_forget_activations(uint32_t channel);
/* Starts the run that `request` of channel `channel` asks for, unless it is not
 * to be or has to wait. It goes to the engine of the activation the request
 * names, and if that names a program to an idle one, which it borrows. */
enum answer runs_execute(uint32_t channel, const struct request *request,
			 struct response *response);
/* Whether any run is under way, and whether one of channel `channel`'s is. */
bool runs_are_under_way(void);
bool runs_include_one_of(uint32_t channel);
/* Whether a run of channel `channel` that borrowed its engine is under way. */
bool runs_have_borrowed_for(uint32_t channel);
/* Whose work the run of `program` that is under way is, or NULL if none is. It
 * is good until that run ends. */
const struct work *runs_work_on(const struct program *program);
/* The card's link has gone down, and `is_up` again or not. A run fails by it if a
 * step of it was refused, or if the link is still down and its program uses the
 * link. Returns whose work the one on the engine with the lowest number is, or
 * NULL if none fails. It is good until that run ends. */
const struct work *runs_cut_off(bool is_up);
/* Looks at the run on engine `number`, if it has one, and has it stopped if
 * there is a reason to. Returns whether it has ended, and then `response` is the
 * answer to it, for channel `channel`. */
bool runs_look(uint32_t number, uint32_t *channel, struct response *response);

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
/* Looks at what the scale-up link has done since the last look. If it went down
 * that is reported, though it may be up again, and runs that are under way may
 * fail by it, on every card. */
void errors_look_at_the_link(void);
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
