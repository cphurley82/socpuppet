/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * A channel of the card: a pair of rings and all that works them (channel.c),
 * for the card's driver (card.c).
 */

#ifndef SOCPUPPET_CHANNEL_H_
#define SOCPUPPET_CHANNEL_H_

#include <linux/io.h>
#include <linux/list.h>
#include <linux/mutex.h>
#include <linux/spinlock.h>
#include <linux/types.h>
#include <linux/wait.h>
#include <linux/workqueue.h>
#include <linux/xarray.h>

#include <drm/drm_device.h>
#include <drm/drm_gem.h>

#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_response.h>

#include "errors.h"

/* Words of a request and of a response. */
#define SP_REQUEST_WORDS	(ACCELERATOR_REQUEST_SIZE / sizeof(__le32))
#define SP_RESPONSE_WORDS	(ACCELERATOR_RESPONSE_SIZE / sizeof(__le32))

/* Whose a channel is. The control channel of a card with data channels is
 * nobody's but the driver's own, and this says nothing of it.
 */
enum sp_channel_user {
	/* Nobody's: the next file to be opened may have it. */
	SP_CHANNEL_FREE,
	/* A file's. */
	SP_CHANNEL_TAKEN,
	/* Nobody's, and the card has not let go of it. */
	SP_CHANNEL_LEFT,
};

struct sp_channel {
	struct drm_device *drm;
	/* 0 is the control channel, and the data channels go from 1. */
	unsigned int number;
	/* The channel's own block of the card's registers. */
	void __iomem *registers;
	/* Whether it is over for whoever uses it once a reset has disabled it,
	 * as every channel is of a card with data channels. The control channel
	 * of a card with none is not: a wait on it goes on until its timeout.
	 */
	bool ends_with_a_reset;
	/* What the card died of, if that is why the channel is lost, which it is
	 * then whatever its registers say, until it is enabled again. card.c's,
	 * under the lock of the card's errors.
	 */
	struct sp_death death;
	/* How many times it has been enabled: what the card said before the last
	 * may be otherwise now, since a reset may have brought other firmware.
	 */
	unsigned long enablings;
	/* How many requests of a program's the card has answered here. What the
	 * driver asks for itself says nothing of whether the card is of any use.
	 */
	unsigned long answers;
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
	/* The programs loaded by the channel, and their activations, by the
	 * handles the card gave them, and what guards those.
	 */
	spinlock_t handles_lock;
	struct list_head handles;
	/* Whose it is, which card.c keeps, and the work that looks whether the
	 * card has let go of one that was left.
	 */
	enum sp_channel_user user;
	struct delayed_work letting_go;
};

struct sp_handle;

/* What a request holds until the card has answered it: the BOs it names, and
 * for a LOAD or an ACTIVATE, room to note the handle it is answered with.
 */
struct sp_sent {
	struct drm_gem_object *bos[2];
	struct sp_handle *gets;
	/* Whether it is an UNLOAD or a DEACTIVATE, and of which handle. */
	bool gives_back;
	u32 handle;
};

/* Let go of what a request held. */
void sp_release_sent(struct sp_sent *sent);

/* Get channel @number ready, of the card whose registers are at @registers,
 * with rings of its own, which it keeps until the driver lets go of the card.
 * @ends_with_a_reset is the field's.
 */
int sp_channel_init(struct sp_channel *channel, struct drm_device *drm,
		    void __iomem *registers, unsigned int number,
		    bool ends_with_a_reset);

/*
 * Set the channel's rings up, both empty, enable it, and wait for the card to
 * say it is ready: -ETIMEDOUT if it does not in time, as when its firmware has
 * hung. No run of another channel's is in the way. A data channel can be
 * enabled only while the control channel is ready, and it is -EIO if the card
 * is reset meanwhile. A program that is killed waits no longer, and nor does
 * one whose card has gone.
 */
int sp_channel_enable(struct sp_channel *channel);

/* Disable the channel, and wait for nobody. */
void sp_channel_disable(struct sp_channel *channel);

/* Whether the host has the channel enabled: a reset of the card disables it. */
bool sp_channel_is_enabled(struct sp_channel *channel);

/*
 * Whether the channel's user has lost it, or has not enabled it yet. A card
 * that was reset, or disabled, has disabled every one, and only a data
 * channel's own file enables that again. One that died has lost its user every
 * channel, the control channel of a card with no others too.
 */
bool sp_channel_is_lost(struct sp_channel *channel);

/* Whether the card takes requests from the channel. */
bool sp_channel_is_ready(struct sp_channel *channel);

/*
 * Whether the card has let go of a data channel that is disabled: until then
 * it may read and write the channel's rings, and the BOs of its requests. The
 * control channel has no such word: nothing but a reset says the card has let
 * go of that one, or its being ready again.
 */
bool sp_channel_is_let_go(struct sp_channel *channel);

/* Wait for that, up to @timeout_us, which is not 0: -ETIMEDOUT if it is not. */
int sp_channel_wait_until_let_go(struct sp_channel *channel, u64 timeout_us);

/*
 * Put @request, whose ID is @id, in the ring, once the card has left room, and
 * ring. The channel keeps @sent until the card has answered, unless this fails.
 *
 * This fails with -EIO on a channel that is not enabled, as after a reset of
 * the card, if it is one that ends with a reset, and on any once the card has
 * died. So do sp_channel_receive(),
 * sp_channel_ask() and sp_channel_abort().
 */
int sp_channel_send(struct sp_channel *channel, const __le32 *request, u32 id,
		    struct sp_sent *sent);

/*
 * Take the next response from the ring into @response, giving its slot
 * back, which acknowledges the interrupt. Returns -EAGAIN if there is none.
 */
int sp_channel_receive(struct sp_channel *channel, __le32 *response);

/*
 * Send @request, whose ID this gives it, and wait for its answer, @response.
 * For a channel that nobody else sends on or receives from meanwhile.
 *
 * It is -ETIMEDOUT if the card does not answer in time, and -EINTR if the
 * program is killed. The card has the request still, and may do as it says
 * later: the answer to that is dropped by the next call, or forgotten when the
 * channel is enabled again.
 */
int sp_channel_ask(struct sp_channel *channel, __le32 *request,
		   __le32 *response);

/*
 * Look at the handle that a request of a data channel's is about, before it is
 * sent with @sent: a LOAD and an ACTIVATE need room to note the one they get,
 * and all but a LOAD name one, @handle, which has to be one the channel was
 * given and has not given back. Any other is -ENOENT, whether it is another
 * file's or nobody's: the card would refuse it, but the driver keeps its files
 * apart by itself, whatever firmware the card runs, and does not say which it
 * was. Whether it is a program's or an activation's, and which of the two it
 * should be, is for the card to say. The control channel's go to the card as
 * they are, for its file has the card alone.
 */
int sp_channel_look_at_handle(struct sp_channel *channel, u32 opcode,
			      u32 handle, struct sp_sent *sent);

/* Stop the run of request @id, and those before it. */
int sp_channel_abort(struct sp_channel *channel, u32 id);

/*
 * Whether the card has a response for the host, or never will, having gone or
 * lost the channel: either way a wait for it is over.
 */
bool sp_channel_has_answered(struct sp_channel *channel);

/* Let go of what every unanswered request holds, and of every handle: the
 * card has forgotten them. Called with both rings' locks held, or once no ioctl can be in it.
 */
void sp_channel_forget(struct sp_channel *channel);

#endif /* SOCPUPPET_CHANNEL_H_ */
