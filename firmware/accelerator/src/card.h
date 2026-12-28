/*
 * The accelerator card's hardware, as its firmware reaches it, and the
 * parts of the firmware as they call each other.
 */

#ifndef FIRMWARE_ACCELERATOR_CARD_H_
#define FIRMWARE_ACCELERATOR_CARD_H_

#include <stdint.h>
#include <string.h>

#include <zephyr/device.h>
#include <zephyr/devicetree.h>

/*
 * The four devices: the frontend, which keeps the host's rings, the DMA
 * engine, which copies to and from the host's memory, the tensor engine,
 * which carries out a program's steps, and the scale-up port, which joins
 * the card to other cards' memory.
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
 * header and the card's identity, in that order. The programs have the
 * rest.
 */
#define CARD_MEMORY_BASE ((uintptr_t)DT_REG_ADDR(DT_NODELABEL(card_memory)))
#define CARD_OWN         0x1000U
#define CARD_REQUEST_AT  (CARD_MEMORY_BASE + 0x000U)
#define CARD_RESPONSE_AT (CARD_MEMORY_BASE + 0x040U)
#define CARD_HEADER_AT   (CARD_MEMORY_BASE + 0x080U)
#define CARD_IDENTITY_AT (CARD_MEMORY_BASE + 0x0C0U)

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
/* What the card does with `request`, which came by channel `channel`. */
struct response programs_answer(uint32_t channel, const struct request *request);
/* The host has disabled channel `channel`: every program loaded on it is
 * gone, and their memory is free. */
void programs_forget(uint32_t channel);
/* How many bytes of memory there are for programs. */
uint32_t programs_memory_size(void);

#endif /* FIRMWARE_ACCELERATOR_CARD_H_ */
