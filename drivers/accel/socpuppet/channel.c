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

#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/iopoll.h>
#include <linux/jiffies.h>
#include <linux/sched/signal.h>
#include <linux/slab.h>

#include <drm/drm_drv.h>
#include <drm/drm_managed.h>

#include <socpuppet/regs/accelerator_rings.h>

#include "channel.h"

/* How many slots each ring has: one is always empty. */
#define SP_SLOTS		32
/* How long a program waits for the card's firmware to say it is ready, for room
 * in its ring, or for the answer to a request of the driver's own, and how often
 * the driver looks.
 */
#define SP_PATIENCE_MS		(10 * MSEC_PER_SEC)
#define SP_LOOK_US		1000

/* A program the card holds, by the handle it gave it. */
struct sp_program {
	struct list_head loaded;
	u32 handle;
};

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
	kfree(sent->loads);
	kfree(sent);
}

/* The program @handle of the channel's, or NULL if it has none by it. */
static struct sp_program *sp_channel_program(struct sp_channel *channel,
					     u32 handle)
{
	struct sp_program *program;

	lockdep_assert_held(&channel->programs_lock);
	list_for_each_entry(program, &channel->programs, loaded)
		if (program->handle == handle)
			return program;
	return NULL;
}

int sp_channel_look_at_program(struct sp_channel *channel, u32 opcode,
			       u32 handle, struct sp_sent *sent)
{
	if (!channel->number)
		return 0;
	switch (opcode) {
	case ACCELERATOR_REQUEST_OPCODE_LOAD:
		sent->loads = kzalloc(sizeof(*sent->loads), GFP_KERNEL);
		return sent->loads ? 0 : -ENOMEM;
	case ACCELERATOR_REQUEST_OPCODE_UNLOAD:
		sent->unloads = true;
		sent->handle = handle;
		break;
	case ACCELERATOR_REQUEST_OPCODE_EXECUTE:
		break;
	default:
		return 0;
	}
	guard(spinlock)(&channel->programs_lock);
	return sp_channel_program(channel, handle) ? 0 : -ENOENT;
}

/* Note what the card did, as @response says: loaded a program, or unloaded
 * one.
 */
static void sp_channel_note(struct sp_channel *channel, struct sp_sent *sent,
			    const __le32 *response)
{
	struct sp_program *program;

	if (!sent ||
	    le32_to_cpu(response[ACCELERATOR_RESPONSE_STATUS / sizeof(__le32)]) !=
	    ACCELERATOR_RESPONSE_STATUS_OK)
		return;
	guard(spinlock)(&channel->programs_lock);
	if (sent->loads) {
		program = sent->loads;
		sent->loads = NULL;
		program->handle = le32_to_cpu(response[ACCELERATOR_RESPONSE_HANDLE /
						       sizeof(__le32)]);
		list_add(&program->loaded, &channel->programs);
	} else if (sent->unloads) {
		program = sp_channel_program(channel, sent->handle);
		if (program) {
			list_del(&program->loaded);
			kfree(program);
		}
	}
}

void sp_channel_forget(struct sp_channel *channel)
{
	struct sp_program *program, *next;
	struct sp_sent *sent;
	unsigned long id;

	xa_for_each(&channel->unanswered, id, sent) {
		xa_erase(&channel->unanswered, id);
		sp_release_sent(sent);
	}
	guard(spinlock)(&channel->programs_lock);
	list_for_each_entry_safe(program, next, &channel->programs, loaded) {
		list_del(&program->loaded);
		kfree(program);
	}
}

int sp_channel_init(struct sp_channel *channel, struct drm_device *drm,
		    void __iomem *registers, unsigned int number,
		    bool ends_with_a_reset)
{
	int ret;

	channel->drm = drm;
	channel->number = number;
	channel->ends_with_a_reset = ends_with_a_reset;
	channel->registers = registers +
			     number * ACCELERATOR_RINGS_CHANNEL_STRIDE;
	init_waitqueue_head(&channel->answered);
	xa_init(&channel->unanswered);
	spin_lock_init(&channel->programs_lock);
	INIT_LIST_HEAD(&channel->programs);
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

void sp_channel_disable(struct sp_channel *channel)
{
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL, 0);
}

bool sp_channel_is_enabled(struct sp_channel *channel)
{
	return sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL) &
	       ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE;
}

bool sp_channel_is_ready(struct sp_channel *channel)
{
	return sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_STATUS) &
	       ACCELERATOR_RINGS_CHANNEL_STATUS_READY;
}

bool sp_channel_is_let_go(struct sp_channel *channel)
{
	return !channel->number ||
	       !(sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_STATUS) &
		 ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);
}

int sp_channel_wait_until_let_go(struct sp_channel *channel, u64 timeout_us)
{
	bool let_go;

	return read_poll_timeout(sp_channel_is_let_go, let_go, let_go,
				 SP_LOOK_US, timeout_us, false, channel);
}

/*
 * Whether the channel's user has lost it, or has not enabled it yet. A card
 * that was reset, or disabled, has disabled every one, and only a data
 * channel's own file enables that again.
 */
static bool sp_channel_is_lost(struct sp_channel *channel)
{
	return channel->ends_with_a_reset && !sp_channel_is_enabled(channel);
}

static bool sp_channel_is_ready_or_lost(struct sp_channel *channel)
{
	return sp_channel_is_ready(channel) || sp_channel_is_lost(channel);
}

/* The slot after the next request's, which is the head of a full ring. */
static u32 sp_channel_next_tail(struct sp_channel *channel)
{
	return (channel->request_tail + 1) % SP_SLOTS;
}

static bool sp_channel_has_room_or_is_lost(struct sp_channel *channel)
{
	return sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_REQUEST_HEAD) !=
		       sp_channel_next_tail(channel) ||
	       sp_channel_is_lost(channel);
}

/*
 * Wait for a program until @is_so of the channel, looking every so often:
 * -ETIMEDOUT at @deadline, -EINTR if the program is killed, and -ENODEV if the
 * driver is letting go of the card, which waits for this to end.
 */
static int sp_channel_wait(struct sp_channel *channel,
			   bool (*is_so)(struct sp_channel *channel),
			   unsigned long deadline)
{
	while (!is_so(channel)) {
		if (drm_dev_is_unplugged(channel->drm))
			return -ENODEV;
		if (fatal_signal_pending(current))
			return -EINTR;
		if (time_after(jiffies, deadline))
			return is_so(channel) ? 0 : -ETIMEDOUT;
		usleep_range(SP_LOOK_US / 2, SP_LOOK_US);
	}
	return 0;
}

int sp_channel_enable(struct sp_channel *channel)
{
	unsigned long deadline = jiffies + msecs_to_jiffies(SP_PATIENCE_MS);
	int ret;

	guard(mutex)(&channel->sending);
	guard(mutex)(&channel->receiving);
	/* Disabled first, so that enabling empties the rings even of a channel
	 * that was enabled: the card forgets what it was asked.
	 */
	sp_channel_disable(channel);
	/* The card drops the enabling of one that it has not let go of. */
	ret = sp_channel_wait(channel, sp_channel_is_let_go, deadline);
	if (ret)
		return ret;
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
	ret = sp_channel_wait(channel, sp_channel_is_ready_or_lost, deadline);
	if (!ret && sp_channel_is_lost(channel))
		ret = -EIO;
	/* Ready is the firmware's word that it holds nothing from before. */
	if (!ret)
		sp_channel_forget(channel);
	else if (channel->number)
		/* Its user is told that it has none, so it is not to have one
		 * after all when the card gets round to it.
		 */
		sp_channel_disable(channel);
	return ret;
}

/* Put @request in the ring, once the card has left room, and ring. */
static int sp_channel_ring(struct sp_channel *channel, const __le32 *request)
{
	u32 next = sp_channel_next_tail(channel);
	int ret;

	lockdep_assert_held(&channel->sending);
	ret = sp_channel_wait(channel, sp_channel_has_room_or_is_lost,
			      jiffies + msecs_to_jiffies(SP_PATIENCE_MS));
	if (ret)
		return ret;
	if (sp_channel_is_lost(channel))
		return -EIO;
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
	struct sp_sent *sent;
	u32 tail, head, id;

	guard(mutex)(&channel->receiving);
	if (sp_channel_is_lost(channel))
		return -EIO;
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
	sent = xa_erase(&channel->unanswered, id);
	sp_channel_note(channel, sent, response);
	sp_release_sent(sent);
	return 0;
}

/* Whether there is a response to take, or the channel is lost. */
static bool sp_channel_has_news(struct sp_channel *channel)
{
	return sp_channel_read(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL) !=
		       READ_ONCE(channel->response_head) ||
	       sp_channel_is_lost(channel);
}

/*
 * Whether there is that, or never will be a response to the last request: the
 * channel was lost, and has been enabled again since, which forgot what it had
 * been asked.
 */
static bool sp_channel_has_news_of_the_last(struct sp_channel *channel)
{
	return sp_channel_has_news(channel) ||
	       !xa_load(&channel->unanswered, channel->last_id);
}

int sp_channel_ask(struct sp_channel *channel, __le32 *request,
		   __le32 *response)
{
	unsigned long deadline = jiffies + msecs_to_jiffies(SP_PATIENCE_MS);
	struct sp_sent *sent = kzalloc(sizeof(*sent), GFP_KERNEL);
	__le32 id = cpu_to_le32(channel->last_id + 1);
	int ret;

	if (!sent)
		return -ENOMEM;
	request[ACCELERATOR_REQUEST_ID / sizeof(__le32)] = id;
	ret = sp_channel_send(channel, request, le32_to_cpu(id), sent);
	if (ret) {
		sp_release_sent(sent);
		return ret;
	}
	/* The first to come may be to a request that was given up on. */
	do {
		ret = sp_channel_wait(channel, sp_channel_has_news_of_the_last,
				      deadline);
		if (!ret)
			ret = sp_channel_receive(channel, response);
	} while (!ret &&
		 response[ACCELERATOR_RESPONSE_ID / sizeof(__le32)] != id);
	return ret == -EAGAIN ? -EIO : ret;
}

int sp_channel_abort(struct sp_channel *channel, u32 id)
{
	if (sp_channel_is_lost(channel))
		return -EIO;
	sp_channel_write(channel, ACCELERATOR_RINGS_CHANNEL_ABORT, id);
	return 0;
}

bool sp_channel_has_answered(struct sp_channel *channel)
{
	bool answered = true;
	int idx;

	if (drm_dev_enter(channel->drm, &idx)) {
		answered = sp_channel_has_news(channel);
		drm_dev_exit(idx);
	}
	return answered;
}
