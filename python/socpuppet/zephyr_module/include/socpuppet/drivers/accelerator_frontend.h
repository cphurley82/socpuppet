/*
 * The frontend of socpuppet's accelerator card, as the card's firmware
 * uses it.
 *
 * The frontend is the hardware between the host and the firmware. The
 * host keeps two rings in its own memory, one of requests and one of
 * responses, and says where they are in the frontend's registers. The
 * firmware reads the requests and writes the responses itself, with the
 * card's DMA engine. The frontend keeps each ring's head and tail, tells
 * the firmware when the host rings the doorbell, and interrupts the host
 * when its response ring goes from empty to not.
 *
 * What a firmware does with it, once and then for ever:
 * (`channel` is ACCELERATOR_FRONTEND_CONTROL_CHANNEL, which it waits for)
 *
 *	accelerator_frontend_say_running(dev);
 *
 *	uint32_t happened = accelerator_frontend_wait(dev);
 *
 *	if (happened & ACCELERATOR_FRONTEND_STATUS_DISABLED) {
 *		... forget everything from before ...
 *		accelerator_frontend_acknowledge(dev, channel,
 * ACCELERATOR_FRONTEND_STATUS_DISABLED);
 *	}
 *	if (happened & ACCELERATOR_FRONTEND_STATUS_ENABLED) {
 *		accelerator_frontend_acknowledge(dev, channel, ACCELERATOR_FRONTEND_STATUS_ENABLED);
 *		accelerator_frontend_get_rings(dev, channel, &requests, &responses);
 *		accelerator_frontend_say_ready(dev, channel);
 *	}
 *	if (happened & ACCELERATOR_FRONTEND_STATUS_DOORBELL) {
 *		accelerator_frontend_acknowledge(dev, channel,
 * ACCELERATOR_FRONTEND_STATUS_DOORBELL);
 *		... take each request from the head to the tail, and answer it ...
 *	}
 *
 * See docs/models/accelerator-frontend.md in socpuppet.
 */

#ifndef SOCPUPPET_DRIVERS_ACCELERATOR_FRONTEND_H_
#define SOCPUPPET_DRIVERS_ACCELERATOR_FRONTEND_H_

#include <stdbool.h>
#include <stdint.h>

#include <zephyr/device.h>

/*
 * The frontend's registers, generated from its register map. The bits of
 * the status register are what accelerator_frontend_wait() reports, under
 * the register map's own names for them.
 */
#include <socpuppet/regs/accelerator_frontend.h>

/*
 * A card has a pair of rings for each of its channels. The control channel,
 * which every card has, is number 0, and a card may have data channels
 * beside it, from 1 up. What is about a pair of rings takes the number of
 * the channel whose rings they are.
 */
#define ACCELERATOR_FRONTEND_CONTROL_CHANNEL 0U

/* One of the host's rings: where it is in the host's memory, and how many
 * slots it has. */
struct accelerator_ring {
	uint64_t base;
	uint32_t slots;
};

/*
 * Says that the firmware runs, which is the last stage of a boot from the
 * host. A card that boots from a flash has no stages, and drops it.
 */
void accelerator_frontend_say_running(const struct device *dev);

/*
 * Sleeps until the host has enabled or disabled the card, or rung the
 * doorbell, and returns which, as ACCELERATOR_FRONTEND_STATUS_* bits. It
 * returns at once if one already has.
 */
uint32_t accelerator_frontend_wait(const struct device *dev);

/*
 * Says that the firmware has seen to what it was told of a channel.
 * Acknowledging a disable is a promise that the firmware holds nothing of
 * the channel's from before it: until then the frontend drops what the
 * firmware says of its rings. The control channel's is the whole card's.
 */
void accelerator_frontend_acknowledge(const struct device *dev, uint32_t channel,
				      uint32_t happened);

/* Whether the host has disabled the channel since the firmware last
 * acknowledged it. */
bool accelerator_frontend_disabled(const struct device *dev, uint32_t channel);

/* Where the channel's two rings are, as the host said when it enabled it. */
void accelerator_frontend_get_rings(const struct device *dev, uint32_t channel,
				    struct accelerator_ring *requests,
				    struct accelerator_ring *responses);

/* The card's straps, which the board sets when the card is made: its
 * serial number, which no other card on the host shares, and how many
 * bytes of memory it has, from where its devicetree says it starts. */
uint32_t accelerator_frontend_serial_number(const struct device *dev);
uint32_t accelerator_frontend_memory_size(const struct device *dev);

/*
 * Whether the host has asked for the run of the channel's request `id` to
 * be stopped: the channel's ABORT names it, or a request sent after it.
 */
bool accelerator_frontend_aborts(const struct device *dev, uint32_t channel, uint32_t id);

/* Says that the firmware takes requests from the channel. The host waits for
 * this. */
void accelerator_frontend_say_ready(const struct device *dev, uint32_t channel);

/* The request ring's head, which the firmware moves on as it takes each
 * request, and its tail, which the host moves on as it puts one in. */
uint32_t accelerator_frontend_request_head(const struct device *dev, uint32_t channel);
uint32_t accelerator_frontend_request_tail(const struct device *dev, uint32_t channel);
void accelerator_frontend_set_request_head(const struct device *dev, uint32_t channel,
					   uint32_t head);

/*
 * The response ring's head, which the host moves on as it reads, and its
 * tail, which the firmware moves on as it writes each response. Moving the
 * tail on from the head interrupts the host.
 */
uint32_t accelerator_frontend_response_head(const struct device *dev, uint32_t channel);
uint32_t accelerator_frontend_response_tail(const struct device *dev, uint32_t channel);
void accelerator_frontend_set_response_tail(const struct device *dev, uint32_t channel,
					    uint32_t tail);

#endif /* SOCPUPPET_DRIVERS_ACCELERATOR_FRONTEND_H_ */
