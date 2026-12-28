/*
 * The firmware of socpuppet's accelerator card.
 *
 * The card's hardware keeps the heads and tails of the host's two rings,
 * copies data and does the arithmetic, and the firmware makes the
 * decisions. First it says that it runs, which a host that booted the card
 * waits for. Then, for ever:
 *
 *   1. Wait for the frontend to say something has happened.
 *   2. If the host has disabled the card, forget every program, and say so.
 *   3. If the host has enabled it, find out where its rings are, and say
 *      the card is ready.
 *   4. If the host has rung the doorbell, take each request in turn, do
 *      what it asks, and put a response in the other ring.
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

/* How long the firmware waits for the host to make room in a full
 * response ring before it looks again. */
#define A_MOMENT K_USEC(1)

static struct accelerator_ring requests;
static struct accelerator_ring responses;

/*
 * Takes the request in `slot` of the ring into `request`. Returns false if
 * it is out of reach.
 */
static bool take(uint32_t slot, struct request *request)
{
	if (dma_engine_copy_from_host(card_dma,
				      requests.base + (uint64_t)slot * ACCELERATOR_REQUEST_SIZE,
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
 * Puts a response in the host's ring, once there is room. Returns false if
 * the host disabled the card while the firmware waited.
 */
static bool post(const struct response *response)
{
	uint32_t tail = accelerator_frontend_response_tail(card_frontend,
							   ACCELERATOR_FRONTEND_CONTROL_CHANNEL);
	uint32_t next = (tail + 1) % responses.slots;

	while (next == accelerator_frontend_response_head(card_frontend,
							  ACCELERATOR_FRONTEND_CONTROL_CHANNEL)) {
		if (accelerator_frontend_disabled(card_frontend,
						  ACCELERATOR_FRONTEND_CONTROL_CHANNEL)) {
			return false;
		}
		k_sleep(A_MOMENT);
	}
	uintptr_t at = CARD_RESPONSE_AT;

	memset((void *)at, 0, ACCELERATOR_RESPONSE_SIZE);
	put_word(at, ACCELERATOR_RESPONSE_ID, response->id);
	put_word(at, ACCELERATOR_RESPONSE_STATUS, response->status);
	put_word(at, ACCELERATOR_RESPONSE_HANDLE, response->handle);
	put_word(at, ACCELERATOR_RESPONSE_DETAIL, response->detail);
	(void)dma_engine_copy_to_host(card_dma,
				      responses.base + (uint64_t)tail * ACCELERATOR_RESPONSE_SIZE,
				      (const void *)at, ACCELERATOR_RESPONSE_SIZE);
	accelerator_frontend_set_response_tail(card_frontend, ACCELERATOR_FRONTEND_CONTROL_CHANNEL,
					       next);
	return true;
}

static void the_host_rang_the_doorbell(void)
{
	/*
	 * Acknowledged first, so that the host's next ring, while these are
	 * being answered, is heard.
	 */
	accelerator_frontend_acknowledge(card_frontend, ACCELERATOR_FRONTEND_CONTROL_CHANNEL,
					 ACCELERATOR_FRONTEND_STATUS_DOORBELL);
	/* A ring of no slots, or of one, can hold no requests. */
	if (requests.slots < 2 || responses.slots < 2) {
		return;
	}
	uint32_t head = accelerator_frontend_request_head(card_frontend,
							  ACCELERATOR_FRONTEND_CONTROL_CHANNEL);

	while (head != accelerator_frontend_request_tail(card_frontend,
							 ACCELERATOR_FRONTEND_CONTROL_CHANNEL)) {
		/* If the host disables the card meanwhile, the next time
		 * round sees to that. */
		if (accelerator_frontend_disabled(card_frontend,
						  ACCELERATOR_FRONTEND_CONTROL_CHANNEL)) {
			return;
		}
		struct request request;

		/*
		 * A request the card could not read is nobody's: there is no
		 * ID to answer it with, so it is passed over.
		 */
		if (take(head, &request)) {
			struct response response = programs_answer(&request);

			if (!post(&response)) {
				return;
			}
		}
		head = (head + 1) % requests.slots;
		accelerator_frontend_set_request_head(card_frontend,
						      ACCELERATOR_FRONTEND_CONTROL_CHANNEL, head);
	}
}

int main(void)
{
	accelerator_frontend_say_running(card_frontend);
	programs_start(accelerator_frontend_memory_size(card_frontend));
	printk("socpuppet accelerator firmware: %u bytes for programs\n", programs_memory_size());
	/* The scale-up link comes up as the card does, saying which card
	 * this is. */
	scale_up_port_train(card_port, accelerator_frontend_serial_number(card_frontend));

	for (;;) {
		uint32_t happened = accelerator_frontend_wait(card_frontend);

		/*
		 * The disable first: what the host enabled is the card as it
		 * is after it. The acknowledgement comes last, because it
		 * says the firmware has let go of everything from before.
		 */
		if ((happened & ACCELERATOR_FRONTEND_STATUS_DISABLED) != 0) {
			programs_forget();
			requests = (struct accelerator_ring){0};
			responses = (struct accelerator_ring){0};
			accelerator_frontend_acknowledge(card_frontend,
							 ACCELERATOR_FRONTEND_CONTROL_CHANNEL,
							 ACCELERATOR_FRONTEND_STATUS_DISABLED);
		}
		if ((happened & ACCELERATOR_FRONTEND_STATUS_ENABLED) != 0) {
			accelerator_frontend_acknowledge(card_frontend,
							 ACCELERATOR_FRONTEND_CONTROL_CHANNEL,
							 ACCELERATOR_FRONTEND_STATUS_ENABLED);
			accelerator_frontend_get_rings(card_frontend,
						       ACCELERATOR_FRONTEND_CONTROL_CHANNEL,
						       &requests, &responses);
			accelerator_frontend_say_ready(card_frontend,
						       ACCELERATOR_FRONTEND_CONTROL_CHANNEL);
		}
		if ((happened & ACCELERATOR_FRONTEND_STATUS_DOORBELL) != 0) {
			the_host_rang_the_doorbell();
		}
	}

	return 0;
}
