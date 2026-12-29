/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * A channel of the card: a pair of rings and all that works them (channel.c),
 * for the card's driver (card.c).
 */

#ifndef SOCPUPPET_CHANNEL_H_
#define SOCPUPPET_CHANNEL_H_

#include <linux/io.h>
#include <linux/mutex.h>
#include <linux/types.h>
#include <linux/wait.h>
#include <linux/xarray.h>

#include <drm/drm_device.h>
#include <drm/drm_gem.h>

#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_response.h>

/* Words of a request and of a response. */
#define SP_REQUEST_WORDS	(ACCELERATOR_REQUEST_SIZE / sizeof(__le32))
#define SP_RESPONSE_WORDS	(ACCELERATOR_RESPONSE_SIZE / sizeof(__le32))

struct sp_channel {
	struct drm_device *drm;
	/* The channel's own block of the card's registers. */
	void __iomem *registers;
	/* Woken by the card's interrupt, and when the card goes away. */
	wait_queue_head_t answered;
	/* The request ring, its tail, and the last request's ID. */
	struct mutex sending;
	__le32 *requests;
	dma_addr_t requests_dma;
	u32 request_tail;
	u32 last_id;
	/* The response ring, and its head. */
	struct mutex receiving;
	__le32 *responses;
	dma_addr_t responses_dma;
	u32 response_head;
	/* What each request the card has not answered holds, by its ID. */
	struct xarray unanswered;
};

/* The BOs a request names, kept until the card has answered it. */
struct sp_sent {
	struct drm_gem_object *bos[2];
};

/* Let go of what a request held. */
void sp_release_sent(struct sp_sent *sent);

/* Get the channel ready whose registers are at @registers, with rings of its
 * own, which it keeps until the driver lets go of the card.
 */
int sp_channel_init(struct sp_channel *channel, struct drm_device *drm,
		    void __iomem *registers);

/* Set the channel's rings up, both empty, enable it, and wait for the card to
 * say it is ready. Called with both rings' locks held.
 */
int sp_channel_enable(struct sp_channel *channel);

/* Disable the channel, and wait for nobody. */
void sp_channel_disable(struct sp_channel *channel);

/* Whether the host has the channel enabled: a reset of the card disables it. */
bool sp_channel_is_enabled(struct sp_channel *channel);

/*
 * Put @request, whose ID is @id, in the ring, once the card has left room, and
 * ring. The channel keeps @sent until the card has answered, unless this fails.
 */
int sp_channel_send(struct sp_channel *channel, const __le32 *request, u32 id,
		    struct sp_sent *sent);

/*
 * Take the next response from the ring into @response, giving its slot
 * back, which acknowledges the interrupt. Returns -EAGAIN if there is none.
 */
int sp_channel_receive(struct sp_channel *channel, __le32 *response);

/* Stop the run of request @id, and those before it. */
void sp_channel_abort(struct sp_channel *channel, u32 id);

/*
 * Whether the card has a response for the host, or has gone: either way a
 * wait for it is over.
 */
bool sp_channel_has_answered(struct sp_channel *channel);

/* Let go of what every unanswered request holds: the card has forgotten
 * them. Called with both rings' locks held, or once the card has gone and
 * no ioctl is left in it.
 */
void sp_channel_forget(struct sp_channel *channel);

#endif /* SOCPUPPET_CHANNEL_H_ */
