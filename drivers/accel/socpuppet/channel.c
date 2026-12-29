// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * A channel of the card: a pair of rings in the host's memory, one of
 * requests and one of responses, and the registers that say where they are
 * and hold the slot at each end of them.
 *
 * What goes in a request is card.c's to check, and a program's to say. Here
 * it is put in the ring, and what it holds is kept until the card has
 * answered it.
 */

#include <linux/dma-mapping.h>
#include <linux/iopoll.h>
#include <linux/slab.h>

#include <drm/drm_drv.h>
#include <drm/drm_managed.h>

#include <socpuppet/regs/accelerator_rings.h>

#include "channel.h"

/* How many slots each ring has: one is always empty. */
#define SP_SLOTS		32
/* How long the card's firmware may take to say it is ready, and how often
 * the driver looks; how long a request may wait for room in its ring.
 */
#define SP_READY_TIMEOUT_US	(10 * USEC_PER_SEC)
#define SP_LOOK_US		1000
#define SP_ROOM_TIMEOUT_US	(10 * USEC_PER_SEC)

static u32 sp_channel_read(struct sp_channel *channel, unsigned int reg)
{
	return ioread32(channel->registers + reg);
}

static void sp_channel_write(struct sp_channel *channel, unsigned int reg,
			     u32 value)
{
	iowrite32(value, channel->registers + reg);
}

/* Write the address @address to the pair of registers whose first is @low. */
static void sp_channel_write_address(struct sp_channel *channel,
				     unsigned int low, dma_addr_t address)
{
	sp_channel_write(channel, low, lower_32_bits(address));
	sp_channel_write(channel, low + sizeof(u32), upper_32_bits(address));
}

void sp_release_sent(struct sp_sent *sent)
{
	unsigned int i;

	if (!sent)
		return;
	for (i = 0; i < ARRAY_SIZE(sent->bos); i++)
		if (sent->bos[i])
			drm_gem_object_put(sent->bos[i]);
	kfree(sent);
}

void sp_channel_forget(struct sp_channel *channel)
{
	struct sp_sent *sent;
	unsigned long id;

	xa_for_each(&channel->unanswered, id, sent) {
		xa_erase(&channel->unanswered, id);
		sp_release_sent(sent);
	}
}

int sp_channel_init(struct sp_channel *channel, struct drm_device *drm,
		    void __iomem *registers)
{
	int ret;

	channel->drm = drm;
	channel->registers = registers;
	init_waitqueue_head(&channel->answered);
	xa_init(&channel->unanswered);
	ret = drmm_mutex_init(drm, &channel->sending);
	if (!ret)
		ret = drmm_mutex_init(drm, &channel->receiving);
	if (ret)
		return ret;
	channel->requests = dmam_alloc_coherent(drm->dev,
						SP_SLOTS * ACCELERATOR_REQUEST_SIZE,
						&channel->requests_dma,
						GFP_KERNEL);
	channel->responses = dmam_alloc_coherent(drm->dev,
						 SP_SLOTS * ACCELERATOR_RESPONSE_SIZE,
						 &channel->responses_dma,
						 GFP_KERNEL);
	return channel->requests && channel->responses ? 0 : -ENOMEM;
}

int sp_channel_enable(struct sp_channel *channel)
{
	u32 status;
	int ret;

	lockdep_assert_held(&channel->sending);
	lockdep_assert_held(&channel->receiving);
	/* Disabled first, so that enabling empties the rings even of a card
	 * that was enabled: the card forgets what it was asked.
	 */
	sp_channel_disable(channel);
	sp_channel_write_address(channel,
				 ACCELERATOR_RINGS_CHANNEL_REQUEST_BASE_LOW,
				 channel->requests_dma);
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_REQUEST_SLOTS,
			 SP_SLOTS);
	sp_channel_write_address(channel,
				 ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_LOW,
				 channel->responses_dma);
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_SLOTS,
			 SP_SLOTS);
	channel->request_tail = 0;
	WRITE_ONCE(channel->response_head, 0);
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL,
			 ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE);
	ret = read_poll_timeout(sp_channel_read, status,
				status & ACCELERATOR_RINGS_CHANNEL_STATUS_READY,
				SP_LOOK_US, SP_READY_TIMEOUT_US, false, channel,
				ACCELERATOR_RINGS_CHANNEL_STATUS);
	/* Ready is the firmware's word that it holds nothing from before. */
	if (!ret)
		sp_channel_forget(channel);
	return ret;
}

void sp_channel_disable(struct sp_channel *channel)
{
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL, 0);
}

bool sp_channel_is_enabled(struct sp_channel *channel)
{
	return sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL) &
	       ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE;
}

/* Put @request in the ring, once the card has left room, and ring. */
static int sp_channel_ring(struct sp_channel *channel, const __le32 *request)
{
	u32 next = (channel->request_tail + 1) % SP_SLOTS;
	u32 head;
	int ret;

	lockdep_assert_held(&channel->sending);
	ret = read_poll_timeout(sp_channel_read, head, head != next, SP_LOOK_US,
				SP_ROOM_TIMEOUT_US, false, channel,
				ACCELERATOR_RINGS_CHANNEL_REQUEST_HEAD);
	if (ret)
		return ret;
	memcpy(channel->requests + channel->request_tail * SP_REQUEST_WORDS,
	       request, ACCELERATOR_REQUEST_SIZE);
	channel->request_tail = next;
	/* The doorbell: ordered after the request, which the card reads. */
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL, next);
	return 0;
}

int sp_channel_send(struct sp_channel *channel, const __le32 *request, u32 id,
		    struct sp_sent *sent)
{
	int ret;

	guard(mutex)(&channel->sending);
	/* An ID the card has not answered yet would answer for two. */
	ret = xa_insert(&channel->unanswered, id, sent, GFP_KERNEL);
	if (ret)
		return ret;
	ret = sp_channel_ring(channel, request);
	if (ret)
		xa_erase(&channel->unanswered, id);
	else
		channel->last_id = id;
	return ret;
}

int sp_channel_receive(struct sp_channel *channel, __le32 *response)
{
	u32 tail, head, id;

	guard(mutex)(&channel->receiving);
	tail = sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL);
	head = channel->response_head;
	if (tail == head)
		return -EAGAIN;
	/* A card reset behind the driver's back has rings of nothing. */
	if (tail >= SP_SLOTS || !sp_channel_is_enabled(channel))
		return -EIO;
	memcpy(response, channel->responses + head * SP_RESPONSE_WORDS,
	       ACCELERATOR_RESPONSE_SIZE);
	WRITE_ONCE(channel->response_head, (head + 1) % SP_SLOTS);
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_HEAD,
			 channel->response_head);
	id = le32_to_cpu(response[ACCELERATOR_RESPONSE_ID / sizeof(__le32)]);
	sp_release_sent(xa_erase(&channel->unanswered, id));
	return 0;
}

void sp_channel_abort(struct sp_channel *channel, u32 id)
{
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_ABORT, id);
}

bool sp_channel_has_answered(struct sp_channel *channel)
{
	bool answered = true;
	int idx;

	if (drm_dev_enter(channel->drm, &idx)) {
		answered = sp_channel_read(channel,
					   ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL) !=
			   READ_ONCE(channel->response_head);
		drm_dev_exit(idx);
	}
	return answered;
}
