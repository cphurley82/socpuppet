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
 *   5. If a run is under way, look at how it goes. Answer it if it has ended,
 *      and have the tensor engine stop it if there is a reason to.
 *   6. Take one request from each channel that has one, in turn, do what it
 *      asks, and put a response in that channel's other ring. A run is only
 *      started, if the engine is free.
 *
 * That is one loop, and nothing in it waits for a run, which may take as long
 * as other cards make it. So whatever one user runs, the card hears the others.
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
/* The first of the engines that the board has. A card has it, whichever of the
 * others it has not got. */
const struct device *const card_engine = DEVICE_DT_GET(DT_NODELABEL(card_engine));
const struct device *const card_port = DEVICE_DT_GET_ONE(socpuppet_scale_up_port);

/* How long it sleeps at most while it waits for what nothing interrupts it for:
 * a host that makes room in a full response ring or that aborts a run, a run
 * that ends, and on a card that does not report its errors a link that goes
 * down under one. The kernel makes at least a tick of it. */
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
	/* Whether the firmware has read the request at the head of its ring,
	 * and that request. */
	bool has_taken;
	struct request taken;
	/* Whether that has been done and its response waits for the host to
	 * make room, and that response. */
	bool has_unposted;
	struct response unposted;
};

/* Every channel a card could have, by number. */
static struct channel channels[ACCELERATOR_FRONTEND_MOST_CHANNELS];
/* Those the host has enabled that it has not been told are ready, a bit for
 * each. */
static uint32_t enabled;
/* The first channel whose turn it is to be answered. */
static uint32_t first_in_turn;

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

/* Gives the slot at the head of the ring of channel `number` back. */
static void pass(uint32_t number)
{
	uint32_t head = accelerator_frontend_request_head(card_frontend, number);

	accelerator_frontend_set_request_head(card_frontend, number,
					      (head + 1) % channels[number].requests.slots);
}

/*
 * Answers the request at the head of the ring of channel `number`, which has
 * been done. Returns false if the host has left no room for the response, or
 * has disabled the channel: the next time round sees to that.
 */
static bool hand_over(uint32_t number)
{
	struct channel *channel = &channels[number];

	if (accelerator_frontend_disabled(card_frontend, number) ||
	    !post(number, &channel->unposted)) {
		return false;
	}
	channel->has_taken = false;
	channel->has_unposted = false;
	pass(number);
	return true;
}

/* Whether the run that is under way is channel `number`'s. */
static bool has_the_engine(uint32_t number)
{
	const struct work *run = programs_running();

	return run != NULL && run->channel == number;
}

/*
 * Does the next request of channel `number`, and answers it. Returns whether
 * it got on.
 *
 * A channel is held up, and no other is, while a run of its own is under way or
 * waits for the engine, and while its host leaves its responses unread until
 * their ring is full: the next is then kept until there is room.
 */
static bool get_on_with(uint32_t number)
{
	struct channel *channel = &channels[number];

	/* A ring of no slots, or of one, can hold no requests. */
	if (!channel->is_ready || channel->requests.slots < 2 || channel->responses.slots < 2 ||
	    has_the_engine(number)) {
		return false;
	}
	uint32_t head = accelerator_frontend_request_head(card_frontend, number);

	/* If the host disables the channel meanwhile, the next time round sees
	 * to that. */
	if (head == accelerator_frontend_request_tail(card_frontend, number) ||
	    accelerator_frontend_disabled(card_frontend, number)) {
		return false;
	}
	if (!channel->has_taken) {
		if (!take(&channel->requests, head, &channel->taken)) {
			/* A request the card could not read is nobody's: there
			 * is no ID to answer it with, so it is passed over. */
			pass(number);
			return true;
		}
		channel->has_taken = true;
	}
	if (!channel->has_unposted) {
		channel->has_unposted =
			programs_answer(number, &channel->taken, &channel->unposted);
	}
	return channel->has_unposted ? hand_over(number) : has_the_engine(number);
}

/* Looks at the run that is under way, if one is, and answers it if it has
 * ended. Returns whether it has. */
static bool look_at_the_run(void)
{
	const struct work *run = programs_running();

	if (run == NULL) {
		return false;
	}
	uint32_t number = run->channel;
	struct channel *channel = &channels[number];

	if (!programs_look_at_the_run(&channel->unposted)) {
		return false;
	}
	channel->has_unposted = true;
	(void)hand_over(number);
	/* The turn goes to the channel after the one that had the engine last,
	 * so that of several with runs waiting for it none waits for ever. */
	first_in_turn = number + 1;
	return true;
}

/* Forgets channel `number`, and unloads the programs it holds. */
static void let_go_of(uint32_t number)
{
	programs_forget(number);
	channels[number] = (struct channel){0};
}

/*
 * Lets go of channel `number`, and says so. Returns false if that has to wait
 * for a run of its own to stop, which look_at_the_run() has the engine do.
 * Until then the frontend goes on saying that the channel was disabled, so the
 * next time round hears it again.
 */
static bool the_host_disabled(uint32_t number)
{
	if (has_the_engine(number) ||
	    (number == ACCELERATOR_FRONTEND_CONTROL_CHANNEL && programs_running() != NULL)) {
		return false;
	}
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
	return true;
}

/* Lets go of every channel whose host has disabled it by now. Returns whether
 * each could be yet. */
static bool let_go_of_the_disabled(void)
{
	uint32_t count = 1 + accelerator_frontend_channels(card_frontend);
	bool all_are = true;

	for (uint32_t number = 0; number < count; number++) {
		if (accelerator_frontend_disabled(card_frontend, number)) {
			all_are &= the_host_disabled(number);
		}
	}
	return all_are;
}

/*
 * Says that each channel the host has enabled is ready, if it may be.
 *
 * A host that sees one ready may count on the card having let go of every one
 * that it disabled before it enabled this.
 *
 * This one may be among them: the host may have disabled the card and enabled
 * it again just before the ENABLED was acknowledged, which then acknowledged
 * both enablings. No second ENABLED will come, so the channel stays noted until
 * it can be opened.
 */
static void open_the_enabled(void)
{
	if (enabled == 0 || !let_go_of_the_disabled()) {
		return;
	}
	for (; enabled != 0; enabled &= enabled - 1) {
		uint32_t number = find_lsb_set(enabled) - 1;
		struct channel *channel = &channels[number];

		accelerator_frontend_get_rings(card_frontend, number, &channel->requests,
					       &channel->responses);
		channel->is_ready = accelerator_frontend_say_ready(card_frontend, number);
	}
}

/* Does what the host has done to channel `number` asks for. */
static void hear(uint32_t number)
{
	uint32_t happened = accelerator_frontend_happened(card_frontend, number);

	/* The disabling first: what the host enabled is the channel as it is
	 * after it. */
	if ((happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED) != 0) {
		(void)the_host_disabled(number);
	}
	if ((happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED) != 0) {
		accelerator_frontend_acknowledge(card_frontend, number,
						 ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
		enabled |= BIT(number);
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
		open_the_enabled();
		if ((heard & ACCELERATOR_FRONTEND_EVENT_RING) != 0) {
			errors_hear();
		}
		errors_look_at_the_memory();
		if (programs_running() == NULL) {
			errors_report_the_link(NULL);
		}

		bool got_on = look_at_the_run();

		for (uint32_t turn = 0; turn < count; turn++) {
			uint32_t number = (first_in_turn + turn) % count;

			got_on |= get_on_with(number);
			if (channels[number].has_unposted) {
				patience = A_MOMENT;
			}
		}
		if (programs_running() != NULL) {
			patience = A_MOMENT;
		}
		if (got_on) {
			patience = K_NO_WAIT;
		}
	}

	return 0;
}
