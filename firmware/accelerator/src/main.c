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
 *   2. If the host has disabled the channel, forget its activations and every
 *      program that was loaded on it, and say so. Disabling the control channel disables the
 *      card, and every channel.
 *   3. On a card with sensors, take what they say, and hold it against their
 *      limits (sensors.c). The host may ask for a limit before it enables a
 *      channel, and it is in force once that is ready.
 *   4. If the host has enabled it, find out where its rings are, and say
 *      the channel is ready.
 *   5. On a card that reports its errors, see to its event ring in the same
 *      way, and look for errors. Look at the scale-up link on any (errors.c).
 *   6. Look at how each run that is under way goes. Answer it if it has ended,
 *      and have its tensor engine stop it if there is a reason to. If the engine
 *      has crashed, have it work again, and tell the host (crashes.c).
 *   7. Take one request from each channel that has one, in turn, do what it
 *      asks, and put a response in that channel's other ring. A run is only
 *      started, if the engine it is to have is free.
 *
 * That is one loop, and nothing in it waits for a run, which may take as long
 * as other cards make it. So whatever one user runs, the card hears the others.
 * Nor does it wait for a sensor: a thread of its own asks those, while the loop
 * sleeps.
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
const struct device *const card_port = DEVICE_DT_GET_ONE(socpuppet_scale_up_port);

/* How long it sleeps at most while it waits for what nothing interrupts it for:
 * a host that makes room in a full response ring or that aborts a run, a run
 * that ends, an engine that is being mended, and on a card that does not report its errors a link
 * that goes down under one. The kernel makes at least a tick of it. */
#define A_MOMENT            K_USEC(1)
/* How long it sleeps at most on a card whose watchdog is on. */
#define UNTIL_THE_NEXT_FEED K_MSEC(UNTIL_THE_NEXT_FEED_MS)

/* The most responses a channel can be owed that have no room in its ring. While
 * there are any no request of its is begun, so they are of the runs that were
 * under way by then, one on each engine at most, and of the one request that was
 * answered last. */
#define MOST_KEPT (MOST_ENGINES + 1)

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
	/* The responses that the host has left no room for yet: how many, the
	 * place of the oldest, and the others after it, round and round. */
	uint32_t kept_count;
	uint32_t oldest_kept;
	struct response kept[MOST_KEPT];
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
	put_word(at, ACCELERATOR_RESPONSE_ENGINES, response->engines);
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
 * Puts the responses that channel `number` is owed in its ring, oldest first.
 * Returns whether it put any: the host may have left no room, or have disabled
 * the channel, which the next time round sees to.
 */
static bool post_what_there_is_room_for(uint32_t number)
{
	struct channel *channel = &channels[number];
	bool posted = false;

	while (channel->kept_count != 0 && !accelerator_frontend_disabled(card_frontend, number) &&
	       post(number, &channel->kept[channel->oldest_kept])) {
		channel->oldest_kept = (channel->oldest_kept + 1) % MOST_KEPT;
		channel->kept_count--;
		posted = true;
	}
	return posted;
}

/* Answers a request of channel `number`: now, or once there is room. */
static void respond(uint32_t number, const struct response *response)
{
	struct channel *channel = &channels[number];

	channel->kept[(channel->oldest_kept + channel->kept_count) % MOST_KEPT] = *response;
	channel->kept_count++;
	(void)post_what_there_is_room_for(number);
}

/*
 * Does the next request of channel `number`, and answers it. Returns whether
 * it got on.
 *
 * A channel is held up, and no other is, while a run of its own that borrowed
 * its engine is under way, while its next request needs what a run still has,
 * and while its host leaves its responses unread until their ring is full: the
 * next are then kept until there is room.
 */
static bool get_on_with(uint32_t number)
{
	struct channel *channel = &channels[number];

	if (channel->kept_count != 0) {
		return post_what_there_is_room_for(number);
	}
	/* A ring of no slots, or of one, can hold no requests. */
	if (!channel->is_ready || channel->requests.slots < 2 || channel->responses.slots < 2 ||
	    runs_have_borrowed_for(number)) {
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
	struct response response;
	enum answer outcome = programs_answer(number, &channel->taken, &response);

	if (outcome == HAS_TO_WAIT) {
		return false;
	}
	if (runs_have_borrowed_for(number)) {
		/* None had above, so this is that request's run. The turn goes to the channel after
		 * the one that was lent an engine last, so that of several with runs waiting for
		 * one none waits for ever. */
		first_in_turn = number + 1;
	}
	channel->has_taken = false;
	if (accelerator_frontend_disabled(card_frontend, number)) {
		return false;
	}
	/* The request is done, or begun, and its slot is the host's again. */
	pass(number);
	if (outcome == ANSWERED) {
		respond(number, &response);
	}
	return true;
}

/* Looks at each engine, and answers the runs that have ended. Returns whether it
 * got on with any. */
static bool look_at_the_engines(void)
{
	uint32_t number;
	struct response response;
	bool got_on = false;

	for (uint32_t engine = 0; engine < runs_engines(); engine++) {
		enum look outcome = runs_look(engine, &number, &response);

		if (outcome == ENDED) {
			respond(number, &response);
		}
		got_on |= outcome != NOTHING_TO_DO;
	}
	return got_on;
}

/*
 * Forgets channel `number`, its activations, and the programs it holds.
 *
 * The host waits for this, for every channel at once if it has disabled the
 * card. So one that was not ready is passed over, since it holds nothing, and
 * responses that nobody will read are left where they are.
 */
static void let_go_of(uint32_t number)
{
	struct channel *channel = &channels[number];

	if (!channel->is_ready) {
		return;
	}
	runs_forget_activations(number);
	programs_forget(number);
	channel->is_ready = false;
	channel->has_taken = false;
	channel->kept_count = 0;
}

/*
 * Lets go of channel `number`, and says so. Returns false if that has to wait
 * for a run of its own to stop, which look_at_the_engines() has its engine do.
 * Until then the frontend goes on saying that the channel was disabled, so the
 * next time round hears it again.
 */
static bool the_host_disabled(uint32_t number)
{
	if (runs_include_one_of(number) ||
	    (number == ACCELERATOR_FRONTEND_CONTROL_CHANNEL && runs_are_under_way())) {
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

/* Sleeps until the frontend has something to say, or for `patience`. Returns what
 * accelerator_frontend_wait() does. */
static uint32_t sleep_until_something_happens(k_timeout_t patience)
{
	static int64_t woke;

	if (!sensors_are_there()) {
		return accelerator_frontend_wait(card_frontend, patience);
	}
	int64_t since = k_uptime_ticks();

	/* A host that asks for more all the time would end a wait at once, so this is
	 * a sleep that nothing ends. */
	if (K_TIMEOUT_EQ(patience, K_NO_WAIT)) {
		k_sleep(K_TICKS(sensors_need(since - woke)));
	}
	uint32_t heard = accelerator_frontend_wait(card_frontend, patience);

	woke = k_uptime_ticks();
	sensors_were_given(woke - since);
	return heard;
}

/* How long the loop sleeps at most with nothing to do: for ever, or until its
 * watchdog is due to be fed or its sensors to be looked at, which is sooner. */
static k_timeout_t with_nothing_to_do(void)
{
	if (sensors_are_there()) {
		return K_TICKS(MAX(sensors_can_wait(), 0));
	}
	return errors_are_reported() ? UNTIL_THE_NEXT_FEED : K_FOREVER;
}

int main(void)
{
	errors_start();

	accelerator_frontend_say_running(card_frontend);
	programs_start(accelerator_frontend_memory_size(card_frontend));
	runs_start(accelerator_frontend_engines(card_frontend));
	printk("socpuppet accelerator firmware: %u bytes for programs\n", programs_memory_size());
	/* The scale-up link comes up as the card does, saying which card
	 * this is. */
	scale_up_port_train(card_port, accelerator_frontend_serial_number(card_frontend));

	sensors_start();

	uint32_t count = 1 + accelerator_frontend_channels(card_frontend);
	/* How long the firmware waits to be told of something. */
	k_timeout_t patience = with_nothing_to_do();

	for (;;) {
		errors_listen();

		uint32_t heard = sleep_until_something_happens(patience);

		watchdog_feed();
		for (uint32_t number = 0; number < count; number++) {
			if ((heard & BIT(number)) != 0) {
				hear(number);
			}
		}
		/* Before a channel is ready: the host may have asked for its limits
		 * before it enabled that. */
		sensors_look();
		open_the_enabled();
		if ((heard & ACCELERATOR_FRONTEND_EVENT_RING) != 0) {
			errors_hear();
		}
		errors_look_at_the_memory();
		errors_look_at_the_link();

		patience = with_nothing_to_do();

		bool got_on = look_at_the_engines();
		/* It moves as engines are given out, and each channel has one
		 * turn a round. */
		uint32_t first = first_in_turn;

		for (uint32_t turn = 0; turn < count; turn++) {
			uint32_t number = (first + turn) % count;

			got_on |= get_on_with(number);
			/* Nothing interrupts it for room in a ring, nor for the
			 * abort of a request that has to wait. */
			if (channels[number].kept_count != 0 || channels[number].has_taken) {
				patience = A_MOMENT;
			}
		}
		if (runs_need_a_look()) {
			patience = A_MOMENT;
		}
		if (got_on) {
			patience = K_NO_WAIT;
		}
	}

	return 0;
}
