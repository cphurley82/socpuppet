/*
 * The firmware of socpuppet's accelerator card.
 *
 * The card's hardware keeps the heads and tails of the host's two rings,
 * copies data and does the arithmetic, and the firmware makes the
 * decisions. First it says that it runs, which a host that booted the card
 * waits for. Then, for ever:
 *
 *   1. Wait for the frontend to say something has happened, and on which of
 *      the card's channels: its control channel, and each of its data
 *      channels if it has any. A channel is a pair of rings, for one user of
 *      the card.
 *   2. If the host has disabled the channel, forget every program that was
 *      loaded on it, and say so. Disabling the control channel disables the
 *      card, and every channel.
 *   3. If the host has enabled it, find out where its rings are, and say
 *      the channel is ready.
 *   4. On a card that reports its errors, see to its event ring in the same
 *      way, and look for errors (errors.c).
 *   5. Take one request from each channel that has one, in turn, do what it
 *      asks, and put a response in that channel's other ring. Go on until
 *      none has any.
 *
 * python/socpuppet/accelerator_firmware.py in socpuppet is the same
 * firmware as a Python script, which stands in for this one where there
 * is no CPU.
 */

#include <stdbool.h>

#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/drivers/scale_up_port.h>
#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_response.h>

#include "card.h"

const struct device *const card_frontend = DEVICE_DT_GET_ONE(socpuppet_accelerator_frontend);
const struct device *const card_dma = DEVICE_DT_GET_ONE(socpuppet_dma_engine);
const struct device *const card_engine = DEVICE_DT_GET_ONE(socpuppet_tensor_engine);
const struct device *const card_port = DEVICE_DT_GET_ONE(socpuppet_scale_up_port);

/* How long the firmware waits for a host to make room in a full
 * response ring before it looks again. */
#define A_MOMENT            K_USEC(1)
/* How long it sleeps at most on a card whose watchdog is on. */
#define UNTIL_THE_NEXT_FEED K_MSEC(WATCHDOG_WAITS_MS / 4)

/* What the firmware keeps of a channel. */
struct channel {
	/* Whether the frontend took the firmware's word that it is ready, as
	 * it does while the host has it enabled: only then are its rings the
	 * card's to use. The rest is only for one that is. */
	bool is_ready;
	struct accelerator_ring requests;
	struct accelerator_ring responses;
	/* Whether the request at the head of its ring has been done and its
	 * response waits for the host to make room, and that response. */
	bool has_unposted;
	struct response unposted;
};

/* Every channel a card could have, by number. */
static struct channel channels[ACCELERATOR_FRONTEND_MOST_CHANNELS];

/*
 * Takes the request in `slot` of the ring into `request`. Returns false if
 * it is out of reach.
 */
static bool take(const struct accelerator_ring *requests, uint32_t slot, struct request *request)
{
	if (dma_engine_copy_from_host(card_dma,
				      requests->base + (uint64_t)slot * ACCELERATOR_REQUEST_SIZE,
				      (void *)CARD_REQUEST_AT, ACCELERATOR_REQUEST_SIZE) != 0) {
		return false;
	}
	uintptr_t at = CARD_REQUEST_AT;

	request->opcode = word_at(at, ACCELERATOR_REQUEST_OPCODE);
	request->id = word_at(at, ACCELERATOR_REQUEST_ID);
	request->handle = word_at(at, ACCELERATOR_REQUEST_HANDLE);
	request->from_host.address = (uint64_t)word_at(at, ACCELERATOR_REQUEST_FROM_HOST_HIGH)
					     << 32 |
				     word_at(at, ACCELERATOR_REQUEST_FROM_HOST_LOW);
	request->from_host.length = word_at(at, ACCELERATOR_REQUEST_FROM_HOST_LENGTH);
	request->to_host.address = (uint64_t)word_at(at, ACCELERATOR_REQUEST_TO_HOST_HIGH) << 32 |
				   word_at(at, ACCELERATOR_REQUEST_TO_HOST_LOW);
	request->to_host.length = word_at(at, ACCELERATOR_REQUEST_TO_HOST_LENGTH);
	request->accelerator_id = word_at(at, ACCELERATOR_REQUEST_ACCELERATOR_ID);
	request->entry = word_at(at, ACCELERATOR_REQUEST_ENTRY);
	return true;
}

/*
 * Puts a response in the ring of channel `number`. Returns false if the ring
 * is full.
 */
static bool post(uint32_t number, const struct response *response)
{
	const struct accelerator_ring *responses = &channels[number].responses;
	uint32_t tail = accelerator_frontend_response_tail(card_frontend, number);
	uint32_t next = (tail + 1) % responses->slots;

	if (next == accelerator_frontend_response_head(card_frontend, number)) {
		return false;
	}
	uintptr_t at = CARD_RESPONSE_AT;

	memset((void *)at, 0, ACCELERATOR_RESPONSE_SIZE);
	put_word(at, ACCELERATOR_RESPONSE_ID, response->id);
	put_word(at, ACCELERATOR_RESPONSE_STATUS, response->status);
	put_word(at, ACCELERATOR_RESPONSE_HANDLE, response->handle);
	put_word(at, ACCELERATOR_RESPONSE_DETAIL, response->detail);
	(void)dma_engine_copy_to_host(card_dma,
				      responses->base + (uint64_t)tail * ACCELERATOR_RESPONSE_SIZE,
				      (const void *)at, ACCELERATOR_RESPONSE_SIZE);
	accelerator_frontend_set_response_tail(card_frontend, number, next);
	return true;
}

/*
 * Answers the next request of channel `number`, and returns whether it did.
 *
 * A host may leave its responses unread until their ring is full. The next
 * one is kept until there is room, and the other channels are answered
 * meanwhile.
 */
static bool answer_one_from(uint32_t number)
{
	struct channel *channel = &channels[number];

	/* A ring of no slots, or of one, can hold no requests. */
	if (!channel->is_ready || channel->requests.slots < 2 || channel->responses.slots < 2) {
		return false;
	}
	uint32_t head = accelerator_frontend_request_head(card_frontend, number);

	/* If the host disables the channel meanwhile, the next time round sees
	 * to that. */
	if (head == accelerator_frontend_request_tail(card_frontend, number) ||
	    accelerator_frontend_disabled(card_frontend, number)) {
		return false;
	}
	if (!channel->has_unposted) {
		struct request request;

		/*
		 * A request the card could not read is nobody's: there is no
		 * ID to answer it with, so it is passed over.
		 */
		if (take(&channel->requests, head, &request)) {
			channel->unposted = programs_answer(number, &request);
			channel->has_unposted = true;
		}
		if (accelerator_frontend_disabled(card_frontend, number)) {
			return false;
		}
	}
	if (channel->has_unposted) {
		if (!post(number, &channel->unposted)) {
			return false;
		}
		channel->has_unposted = false;
	}
	accelerator_frontend_set_request_head(card_frontend, number,
					      (head + 1) % channel->requests.slots);
	return true;
}

/* Forgets channel `number`, and unloads the programs it holds. */
static void let_go_of(uint32_t number)
{
	programs_forget(number);
	channels[number] = (struct channel){0};
}

static void the_host_disabled(uint32_t number)
{
	if (number == ACCELERATOR_FRONTEND_CONTROL_CHANNEL) {
		/* The card is disabled, and every channel with it, and the
		 * event ring. The one acknowledgement says that they have all
		 * been let go of. */
		for (uint32_t each = 0; each < ARRAY_SIZE(channels); each++) {
			let_go_of(each);
		}
		errors_forget_the_ring();
	} else {
		let_go_of(number);
	}
	/* Last, because it says the firmware holds nothing from before: from
	 * here on the host may use the channel's memory for something else. */
	accelerator_frontend_acknowledge(card_frontend, number,
					 ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
}

/* Lets go of every channel whose host has disabled it by now. */
static void let_go_of_the_disabled(void)
{
	uint32_t count = 1 + accelerator_frontend_channels(card_frontend);

	for (uint32_t number = 0; number < count; number++) {
		if (accelerator_frontend_disabled(card_frontend, number)) {
			the_host_disabled(number);
		}
	}
}

static void the_host_enabled(uint32_t number)
{
	struct channel *channel = &channels[number];

	accelerator_frontend_acknowledge(card_frontend, number,
					 ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
	/*
	 * A host that sees this channel ready may count on the card having let
	 * go of every one that it disabled before it enabled this.
	 *
	 * This one may be among them: the host may have disabled the card and
	 * enabled it again just before that write, which then acknowledged both
	 * enablings. No second ENABLED will come, and the next time round the
	 * disabling would let go of the card with nothing to take it as enabled
	 * again.
	 */
	let_go_of_the_disabled();
	accelerator_frontend_get_rings(card_frontend, number, &channel->requests,
				       &channel->responses);
	channel->is_ready = accelerator_frontend_say_ready(card_frontend, number);
}

/* Does what the host has done to channel `number` asks for. */
static void hear(uint32_t number)
{
	uint32_t happened = accelerator_frontend_happened(card_frontend, number);

	/* The disabling first: what the host enabled is the channel as it is
	 * after it. */
	if ((happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED) != 0) {
		the_host_disabled(number);
	}
	if ((happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED) != 0) {
		the_host_enabled(number);
	}
	if ((happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL) != 0) {
		/*
		 * Acknowledged before the requests are looked for, so that the
		 * host's next ring, while they are being answered, is heard.
		 */
		accelerator_frontend_acknowledge(card_frontend, number,
						 ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL);
	}
}

int main(void)
{
	errors_start();

	/* How long the firmware waits to be told of something: for ever, or
	 * until its watchdog is due to be fed, but while there is something it
	 * has not finished. */
	const k_timeout_t with_nothing_to_do =
		errors_are_reported() ? UNTIL_THE_NEXT_FEED : K_FOREVER;
	k_timeout_t patience = with_nothing_to_do;

	accelerator_frontend_say_running(card_frontend);
	programs_start(accelerator_frontend_memory_size(card_frontend));
	printk("socpuppet accelerator firmware: %u bytes for programs\n", programs_memory_size());
	/* The scale-up link comes up as the card does, saying which card
	 * this is. */
	scale_up_port_train(card_port, accelerator_frontend_serial_number(card_frontend));

	uint32_t count = 1 + accelerator_frontend_channels(card_frontend);

	for (;;) {
		errors_listen();

		uint32_t heard = accelerator_frontend_wait(card_frontend, patience);

		watchdog_feed();
		patience = with_nothing_to_do;
		for (uint32_t number = 0; number < count; number++) {
			if ((heard & BIT(number)) != 0) {
				hear(number);
			}
		}
		if ((heard & ACCELERATOR_FRONTEND_EVENT_RING) != 0) {
			errors_hear();
		}
		errors_look_at_the_memory();
		errors_report_the_link(NULL);

		bool answered = false;

		for (uint32_t number = 0; number < count; number++) {
			answered |= answer_one_from(number);
			/* The frontend is not asked to say that the host has
			 * made room in a full response ring, so one that was
			 * full is looked at again. */
			if (channels[number].has_unposted) {
				patience = A_MOMENT;
			}
		}
		if (answered) {
			patience = K_NO_WAIT;
		}
	}

	return 0;
}
