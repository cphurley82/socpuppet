// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * socpuppet's accelerator card, as a compute accelerator device.
 *
 * The card is a PCIe function with one BAR of registers. Its host keeps
 * pairs of rings in its own memory, each a ring of requests and one of
 * responses, and the registers say where they are and hold the slot at each
 * end. The card's firmware copies each request in, and each response and
 * buffer across, with its own DMA. A pair is a channel. Every card has its
 * control channel, and a card made for several users has data channels
 * beside it. The layouts are the card's register maps, as socpuppet
 * generates them for C.
 *
 * Each channel has an MSI-X vector, which the card interrupts on when the
 * channel's response ring goes from empty to not. After those is the vector
 * of the card's forwarder, if it is joined to its neighbours, which links.c
 * hands to a fabric manager. The last is for the errors of a card that reports
 * them, which errors.c logs and has the counts of. How hot a card is that has
 * sensors, telemetry.c tells the kernel's hwmon.
 *
 * This driver owns what a host's kernel owns: the BAR, the vectors, the
 * rings and the memory the card's DMA reaches, the card's enable and its
 * reset, and the waits for its answers, which sleep until it interrupts.
 * The messages are the program's: it sends a request and receives the
 * response, and the driver checks each request before the card sees it,
 * putting the DMA address of each buffer it names in its place.
 *
 * Whoever opens the device has a channel until it is closed. On a card with
 * data channels that is one of them, and the control channel, whose
 * disabling disables them all, is the driver's own. On a card with none it
 * is the control channel, so one file at a time is open. The rings are
 * channel.c's, and the user API is uapi/drm/socpuppet_accel.h.
 *
 * What is the whole card's to be asked no file of a card with data channels
 * can send, so the driver sends it, on the control channel. That is the card's
 * accelerator ID, which a fabric manager writes to a file in sysfs. The driver
 * has a question of its own there too: whether the firmware can activate a
 * program.
 */

#include <linux/bitfield.h>
#include <linux/capability.h>
#include <linux/dma-mapping.h>
#include <linux/interrupt.h>
#include <linux/kstrtox.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/pci.h>
#include <linux/poll.h>
#include <linux/slab.h>
#include <linux/sysfs.h>
#include <linux/uaccess.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include <drm/drm_accel.h>
#include <drm/drm_drv.h>
#include <drm/drm_file.h>
#include <drm/drm_gem.h>
#include <drm/drm_ioctl.h>
#include <drm/drm_managed.h>
#include <drm/drm_print.h>
#include <drm/drm_vma_manager.h>

#include <socpuppet/regs/accelerator_identity.h>
#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_response.h>
#include <socpuppet/regs/accelerator_rings.h>

#include "boot.h"
#include "channel.h"
#include "errors.h"
#include "socpuppet.h"
#include "telemetry.h"
#include "uapi/drm/socpuppet_accel.h"

/* The card's device ID, as socpuppet.boards.accelerator_card. */
#define SP_DEVICE_ID		0xacc0

/* The control channel's number, and its vector's: each channel's vector has
 * its number.
 */
#define SP_CONTROL_CHANNEL	0

/* How long a file that closes waits for its runs to end and the card to let go
 * of its channel, and how often the driver looks after that.
 */
#define SP_CLOSE_TIMEOUT_MS	1000
#define SP_LOOK_AGAIN_MS	100

/* How long the driver waits for a card's firmware to look at its sensors, and how
 * often it asks. A card that boots by itself says nothing of when its firmware is
 * up, and firmware from before there were sensors never looks.
 */
#define SP_SENSORS_LOOKS	50
#define SP_SENSORS_LOOK_MS	100

struct sp_card {
	struct drm_device drm;
	void __iomem *registers;
	struct sp_boot boot;
	struct sp_errors errors;
	struct sp_telemetry telemetry;
	/* Waits for its firmware to look at its sensors, so many times more. */
	struct delayed_work watching;
	atomic_t sensors_looks;
	/* Held while the card itself is enabled, or reset for a program. A boot,
	 * and a death, reset it whoever holds this.
	 */
	struct mutex starting;
	/* Held while the driver has a question of its own for the card, on the
	 * control channel: one is asked at a time.
	 */
	struct mutex asking;
	/* Where the card says what it is, if the driver has to ask: it has data
	 * channels, or there is room for its crash dumps. The version of the
	 * host interface that its firmware speaks is kept, with how many times
	 * the control channel had been enabled when it said so. @asking guards
	 * them.
	 */
	__le32 *identity;
	dma_addr_t identity_dma;
	u32 speaks;
	unsigned long spoke_at;
	/* Its channels, by number: the control channel, and @data_channels
	 * after it.
	 */
	struct sp_channel channels[1 + ACCELERATOR_RINGS_CHANNEL_COUNT];
	unsigned int data_channels;
	/* Guards whose each channel is. */
	struct mutex giving;
};

/* A buffer object: memory the card's DMA reaches, in one piece. */
struct sp_bo {
	struct drm_gem_object base;
	void *memory;
	dma_addr_t dma;
};

static struct sp_card *to_sp_card(struct drm_device *drm)
{
	return container_of(drm, struct sp_card, drm);
}

static struct sp_bo *to_sp_bo(struct drm_gem_object *obj)
{
	return container_of(obj, struct sp_bo, base);
}

/* The channel the program has that opened the card as @file. */
static struct sp_channel *sp_channel_of(struct drm_file *file)
{
	return file->driver_priv;
}

static u32 sp_read(struct sp_card *card, unsigned int reg)
{
	return ioread32(card->registers + reg);
}

static void sp_write(struct sp_card *card, unsigned int reg, u32 value)
{
	iowrite32(value, card->registers + reg);
}

static void sp_bo_free(struct drm_gem_object *obj)
{
	struct sp_bo *bo = to_sp_bo(obj);

	if (bo->memory)
		dma_free_coherent(obj->dev->dev, obj->size, bo->memory, bo->dma);
	drm_gem_object_release(obj);
	kfree(bo);
}

static int sp_bo_mmap(struct drm_gem_object *obj, struct vm_area_struct *vma)
{
	struct sp_bo *bo = to_sp_bo(obj);

	/* The offset was where the BO is in the file: map it from its start. */
	vma->vm_pgoff -= drm_vma_node_start(&obj->vma_node);
	vm_flags_set(vma, VM_DONTEXPAND | VM_DONTDUMP);
	return dma_mmap_coherent(obj->dev->dev, vma, bo->memory, bo->dma,
				 vma->vm_end - vma->vm_start);
}

static const struct vm_operations_struct sp_bo_vm_ops = {
	.open = drm_gem_vm_open,
	.close = drm_gem_vm_close,
};

static const struct drm_gem_object_funcs sp_bo_funcs = {
	.free = sp_bo_free,
	.mmap = sp_bo_mmap,
	.vm_ops = &sp_bo_vm_ops,
};

static int sp_create_bo_ioctl(struct drm_device *drm, void *data,
			      struct drm_file *file)
{
	struct drm_socpuppet_create_bo *args = data;
	struct sp_bo *bo;
	size_t size;
	int ret;

	if (args->pad || !args->size || args->size > U32_MAX - PAGE_SIZE)
		return -EINVAL;
	size = PAGE_ALIGN(args->size);
	bo = kzalloc(sizeof(*bo), GFP_KERNEL);
	if (!bo)
		return -ENOMEM;
	bo->base.funcs = &sp_bo_funcs;
	drm_gem_private_object_init(drm, &bo->base, size);
	bo->memory = dma_alloc_coherent(drm->dev, size, &bo->dma, GFP_KERNEL);
	if (!bo->memory) {
		ret = -ENOMEM;
		goto put;
	}
	ret = drm_gem_create_mmap_offset(&bo->base);
	if (ret)
		goto put;
	ret = drm_gem_handle_create(file, &bo->base, &args->handle);
	if (ret)
		goto put;
	args->address = drm_vma_node_offset_addr(&bo->base.vma_node);
put:
	/* The handle holds the BO now, if there is one. */
	drm_gem_object_put(&bo->base);
	return ret;
}

/* Wake whoever waits on any channel, to look again. */
static void sp_wake_everyone(struct sp_card *card)
{
	unsigned int i;

	for (i = 0; i <= card->data_channels; i++)
		wake_up_all(&card->channels[i].answered);
}

/*
 * Have the card's sensors watched, once its firmware is up: nobody has to use a
 * card for it to get hot.
 */
static void sp_watch(struct sp_card *card)
{
	if (!sp_telemetry_is_there(&card->telemetry))
		return;
	atomic_set(&card->sensors_looks, SP_SENSORS_LOOKS);
	queue_delayed_work(system_unbound_wq, &card->watching,
			   msecs_to_jiffies(SP_SENSORS_LOOK_MS));
}

/* Reset the card, as at power-on, once what that wipes has been read, and before
 * anything else have it told of the limits that it has forgotten.
 */
static void sp_reset_held(struct sp_card *card)
{
	lockdep_assert_held(&card->errors.lock);
	sp_errors_keep(&card->errors);
	sp_boot_reset_card(&card->boot);
	sp_telemetry_set_the_limits(&card->telemetry);
	sp_watch(card);
}

/*
 * Reset the card if it has died, and tell the user of each channel what of. It
 * is reset at once, and not when somebody next needs it: what its requests hold
 * is let go of once their files are enabled again, and the card must not reach
 * it any more. Returns whether it had died.
 */
static bool sp_bury_the_dead(struct sp_card *card)
{
	unsigned long answers = 0;
	unsigned int i;

	lockdep_assert_held(&card->errors.lock);
	for (i = 0; i <= card->data_channels; i++)
		answers += READ_ONCE(card->channels[i].answers);
	if (!sp_errors_find_a_death(&card->errors, answers))
		return false;
	/* First, so that whoever finds their channel disabled finds out why. */
	for (i = 0; i <= card->data_channels; i++) {
		card->channels[i].death.where = card->errors.death.where;
		/* Whether there is one is looked at without the lock. */
		WRITE_ONCE(card->channels[i].death.source,
			   card->errors.death.source);
	}
	sp_reset_held(card);
	sp_boot_after_a_death(&card->boot, !card->errors.given_up);
	return true;
}

/* See to what the card says of its errors, until it has no more to say. */
static void sp_see_to_the_errors(struct sp_card *card)
{
	bool more, died;

	do {
		scoped_guard(mutex, &card->errors.lock) {
			more = sp_errors_read_records(&card->errors);
			died = sp_bury_the_dead(card);
		}
		if (died)
			sp_wake_everyone(card);
		/* A storm of them is not to have the CPU to itself. */
		cond_resched();
	} while (more);
}

/* Reset the card, which has not died. */
static void sp_reset_now(struct sp_card *card)
{
	scoped_guard(mutex, &card->errors.lock)
		sp_reset_held(card);
	/* Every channel has gone, and nothing else tells their files. */
	sp_wake_everyone(card);
}

static void sp_reset_for_a_boot(struct sp_boot *boot)
{
	sp_reset_now(container_of(boot, struct sp_card, boot));
}

/* Reset a card that boots itself, once no program is in the middle of enabling it. */
static int sp_reset_the_card(struct sp_card *card)
{
	int ret = mutex_lock_killable(&card->starting);

	if (ret)
		return ret;
	sp_reset_now(card);
	mutex_unlock(&card->starting);
	return 0;
}

/*
 * Have the card's control channel enabled, which every data channel needs. If
 * it is already, nobody's channel is disturbed.
 */
static int sp_enable_control(struct sp_card *card)
{
	struct sp_channel *control = &card->channels[SP_CONTROL_CHANNEL];
	int ret = mutex_lock_killable(&card->starting);

	if (ret)
		return ret;
	/* A death in the middle of the last enabling can have left it ready, by
	 * half of what it was told.
	 */
	if (!sp_channel_is_ready(control) || control->death.source) {
		ret = sp_errors_forget_a_death(&card->errors, &control->death);
		if (!ret)
			ret = sp_channel_enable(control);
	}
	if (!ret)
		sp_errors_enable(&card->errors);
	mutex_unlock(&card->starting);
	return ret;
}

static void sp_watching(struct work_struct *work)
{
	struct sp_card *card = container_of(to_delayed_work(work),
					    struct sp_card, watching);
	int ret;

	/* A card that cannot be booted has nobody to look at its sensors, until
	 * a reset starts it after all.
	 */
	if (sp_boot_wait(&card->boot))
		return;
	if (!sp_telemetry_find_the_sensors(&card->telemetry)) {
		if (atomic_dec_return(&card->sensors_looks) > 0)
			queue_delayed_work(system_unbound_wq, &card->watching,
					   msecs_to_jiffies(SP_SENSORS_LOOK_MS));
		return;
	}
	/* The card says what is wrong once its control channel is enabled. That
	 * is a program's to do if the card has no other.
	 */
	if (!card->data_channels)
		return;
	ret = sp_enable_control(card);
	/* Of a card that is left down the log has it already. */
	if (ret && ret != -ENOTRECOVERABLE)
		drm_warn(&card->drm,
			 "the card is not ready (%pe): until a program uses it, nobody hears of an alarm\n",
			 ERR_PTR(ret));
}

/*
 * Ask the card which version of the host interface its firmware speaks, on the
 * control channel, unless it has said since that was last enabled.
 */
static int sp_ask_what_it_speaks(struct sp_card *card)
{
	struct sp_channel *control = &card->channels[SP_CONTROL_CHANNEL];
	__le32 request[SP_REQUEST_WORDS] = {
		[ACCELERATOR_REQUEST_OPCODE / sizeof(__le32)] =
			cpu_to_le32(ACCELERATOR_REQUEST_OPCODE_IDENTIFY),
		[ACCELERATOR_REQUEST_TO_HOST_LOW / sizeof(__le32)] =
			cpu_to_le32(lower_32_bits(card->identity_dma)),
		[ACCELERATOR_REQUEST_TO_HOST_HIGH / sizeof(__le32)] =
			cpu_to_le32(upper_32_bits(card->identity_dma)),
		[ACCELERATOR_REQUEST_TO_HOST_LENGTH / sizeof(__le32)] =
			cpu_to_le32(ACCELERATOR_IDENTITY_SIZE),
	};
	__le32 response[SP_RESPONSE_WORDS];
	unsigned long enablings;
	int ret;

	lockdep_assert_held(&card->asking);
	/* Before it is asked: it may be reset, and enabled, once it has said. */
	enablings = READ_ONCE(control->enablings);
	if (card->spoke_at == enablings)
		return 0;
	ret = sp_channel_ask(control, request, response);
	if (ret)
		return ret;
	if (le32_to_cpu(response[ACCELERATOR_RESPONSE_STATUS /
				 sizeof(__le32)]) !=
	    ACCELERATOR_RESPONSE_STATUS_OK)
		return -EREMOTEIO;
	card->speaks = le32_to_cpu(card->identity[ACCELERATOR_IDENTITY_INTERFACE_VERSION /
						  sizeof(__le32)]);
	card->spoke_at = enablings;
	return 0;
}

/*
 * Have the card write a crash dump of each workload that crashes, if there is room
 * for one and its firmware knows of them. The control channel is ready. On a card
 * that has no other it is a program's, which has not been told so yet: the question
 * is in nobody's way, unless another thread of that program's sends or receives
 * before its ENABLE is over. A card that will not say what it speaks gets no
 * room, and that is no failure.
 */
static int sp_give_room_for_dumps(struct sp_card *card)
{
	int ret;

	if (!sp_errors_has_room(&card->errors))
		return 0;
	ret = mutex_lock_killable(&card->asking);
	if (ret)
		return ret;
	ret = sp_ask_what_it_speaks(card);
	if (!ret && card->speaks >= ACCELERATOR_IDENTITY_INTERFACE_VERSION_EIGHTH)
		sp_errors_give_room(&card->errors);
	mutex_unlock(&card->asking);
	return ret == -EREMOTEIO ? 0 : ret;
}

/*
 * Enable @channel, once the card's firmware is there to answer. Every other
 * channel goes on as it was, unless with @reset: then the card is reset before
 * that, and with it every channel. A card that boots from its host is reset by
 * its boot, which this waits for. One that was given up, having died too often,
 * is tried again with @reset alone.
 */
static int sp_start(struct sp_channel *channel, bool reset)
{
	struct sp_card *card = to_sp_card(channel->drm);
	int ret;

	if (reset)
		sp_errors_hope_again(&card->errors);
	if (reset && card->boot.from_host)
		sp_boot_begin(&card->boot);
	ret = sp_boot_wait(&card->boot);
	if (!ret && reset && !card->boot.from_host)
		ret = sp_reset_the_card(card);
	if (!ret)
		ret = sp_errors_forget_a_death(&card->errors, &channel->death);
	/* Somebody else may have reset it, which nobody tells the driver. */
	if (!ret)
		sp_telemetry_set_the_limits(&card->telemetry);
	if (!ret && channel->number) {
		ret = sp_enable_control(card);
		/* Nobody is refused a channel for want of dumps. */
		if (!ret)
			sp_give_room_for_dumps(card);
	}
	/* Not under the card's lock: it waits for the card's firmware, and if
	 * that has hung it is a reset, which takes the lock, that mends it.
	 */
	if (!ret)
		ret = sp_channel_enable(channel);
	/* The card's own channel was enabled by this, and not above. */
	if (!ret && !channel->number) {
		sp_errors_enable(&card->errors);
		/* An answer that is late would be taken for one of the file's. */
		ret = sp_give_room_for_dumps(card);
	}
	/* If it is a death that took the channel, the program is to find that
	 * out from STATE, and the card's interrupt may not have been seen to.
	 */
	if (ret == -EIO)
		sp_see_to_the_errors(card);
	return ret;
}

static int sp_enable_ioctl(struct drm_device *drm, void *data,
			   struct drm_file *file)
{
	int idx, ret;

	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	ret = sp_start(sp_channel_of(file), false);
	drm_dev_exit(idx);
	return ret;
}

static int sp_state_ioctl(struct drm_device *drm, void *data,
			  struct drm_file *file)
{
	struct drm_socpuppet_state *args = data;
	struct sp_card *card = to_sp_card(drm);
	struct sp_boot_end end = sp_boot_last(&card->boot);
	struct sp_death death;
	int idx;

	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	scoped_guard(mutex, &card->errors.lock)
		death = sp_channel_of(file)->death;
	*args = (struct drm_socpuppet_state){
		.boot_error = -end.error,
		.boot_image = end.image,
		.boot_result = end.result,
		.boot_stage = end.stage,
		.channels = card->data_channels,
		.fatal = death.source,
		.fatal_where = death.where,
	};
	if (!death.source && sp_channel_is_enabled(sp_channel_of(file)))
		args->flags |= DRM_SOCPUPPET_STATE_ENABLED;
	if (card->boot.from_host)
		args->flags |= DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST;
	drm_dev_exit(idx);
	return 0;
}

/*
 * Put the DMA address of the buffer a request names at @low and @high in
 * place of the address the program named it by, and take a reference to the
 * BO it is in, which @bo is given. A request that names no buffer there has
 * an address and a length of zero, and is left as it is.
 */
static int sp_translate(struct drm_device *drm, struct drm_file *file,
			__le32 *request, unsigned int low, unsigned int high,
			unsigned int length, struct drm_gem_object **bo)
{
	u64 address = le32_to_cpu(request[low / sizeof(__le32)]) |
		      (u64)le32_to_cpu(request[high / sizeof(__le32)]) << 32;
	u32 bytes = le32_to_cpu(request[length / sizeof(__le32)]);
	struct drm_gem_object *obj = NULL;
	struct drm_vma_offset_node *node;
	dma_addr_t dma;
	u64 offset;

	if (!address && !bytes)
		return 0;
	drm_vma_offset_lock_lookup(drm->vma_offset_manager);
	node = drm_vma_offset_lookup_locked(drm->vma_offset_manager,
					    address >> PAGE_SHIFT, 1);
	if (node) {
		obj = container_of(node, struct drm_gem_object, vma_node);
		/* A BO whose last reference has gone is on its way out. */
		if (!kref_get_unless_zero(&obj->refcount))
			obj = NULL;
	}
	drm_vma_offset_unlock_lookup(drm->vma_offset_manager);
	if (!obj)
		return -EINVAL;
	if (!drm_vma_node_is_allowed(node, file)) {
		drm_gem_object_put(obj);
		return -EACCES;
	}
	offset = address - drm_vma_node_offset_addr(node);
	if (bytes > obj->size - offset) {
		drm_gem_object_put(obj);
		return -EINVAL;
	}
	dma = to_sp_bo(obj)->dma + offset;
	request[low / sizeof(__le32)] = cpu_to_le32(lower_32_bits(dma));
	request[high / sizeof(__le32)] = cpu_to_le32(upper_32_bits(dma));
	*bo = obj;
	return 0;
}

static bool sp_known_opcode(u32 opcode)
{
	switch (opcode) {
	case ACCELERATOR_REQUEST_OPCODE_IDENTIFY:
	case ACCELERATOR_REQUEST_OPCODE_LOAD:
	case ACCELERATOR_REQUEST_OPCODE_UNLOAD:
	case ACCELERATOR_REQUEST_OPCODE_EXECUTE:
	case ACCELERATOR_REQUEST_OPCODE_ASSIGN_ID:
	case ACCELERATOR_REQUEST_OPCODE_ACTIVATE:
	case ACCELERATOR_REQUEST_OPCODE_DEACTIVATE:
		return true;
	default:
		return false;
	}
}

/*
 * Whether the request is about the whole card, and so not for a user of one
 * of its data channels to make. The card would refuse it there.
 */
static bool sp_is_the_whole_cards(u32 opcode)
{
	return opcode == ACCELERATOR_REQUEST_OPCODE_ASSIGN_ID;
}

/* Whether the request is one that not every card's firmware knows. */
static bool sp_is_of_activations(u32 opcode)
{
	return opcode == ACCELERATOR_REQUEST_OPCODE_ACTIVATE ||
	       opcode == ACCELERATOR_REQUEST_OPCODE_DEACTIVATE;
}

/*
 * Whether the card's firmware knows of activations, for a file whose channel is
 * @channel to ask for one: -EINVAL, as for any opcode that is not known, if it
 * is from before there were any. A card with no data channels is not asked,
 * because its one pair of rings is the file's: what the file sends goes to it,
 * and it answers for itself.
 */
static int sp_look_for_activations(struct sp_channel *channel)
{
	struct sp_card *card = to_sp_card(channel->drm);
	int idx, ret;

	if (!channel->number)
		return 0;
	ret = mutex_lock_killable(&card->asking);
	if (ret)
		return ret;
	if (!drm_dev_enter(&card->drm, &idx)) {
		ret = -ENODEV;
		goto unlock;
	}
	/* A channel that is not lost has the control channel enabled. */
	ret = sp_channel_is_lost(channel) ? -EIO : sp_ask_what_it_speaks(card);
	if (!ret && card->speaks < ACCELERATOR_IDENTITY_INTERFACE_VERSION_SEVENTH)
		ret = -EINVAL;
	drm_dev_exit(idx);
unlock:
	mutex_unlock(&card->asking);
	return ret;
}

static int sp_send_ioctl(struct drm_device *drm, void *data,
			 struct drm_file *file)
{
	struct drm_socpuppet_send *args = data;
	__le32 request[SP_REQUEST_WORDS];
	struct sp_sent *sent;
	u32 handle, id, opcode;
	int idx, ret;

	if (args->length != ACCELERATOR_REQUEST_SIZE || args->pad)
		return -EINVAL;
	if (copy_from_user(request, u64_to_user_ptr(args->request),
			   sizeof(request)))
		return -EFAULT;
	opcode = le32_to_cpu(request[ACCELERATOR_REQUEST_OPCODE /
				     sizeof(__le32)]);
	if (!sp_known_opcode(opcode))
		return -EINVAL;
	if (sp_channel_of(file)->number && sp_is_the_whole_cards(opcode))
		return -EPERM;
	if (sp_is_of_activations(opcode)) {
		ret = sp_look_for_activations(sp_channel_of(file));
		if (ret)
			return ret;
	}
	sent = kzalloc(sizeof(*sent), GFP_KERNEL);
	if (!sent)
		return -ENOMEM;
	handle = le32_to_cpu(request[ACCELERATOR_REQUEST_HANDLE /
				     sizeof(__le32)]);
	ret = sp_channel_look_at_handle(sp_channel_of(file), opcode, handle,
					sent);
	if (!ret)
		ret = sp_translate(drm, file, request,
				   ACCELERATOR_REQUEST_FROM_HOST_LOW,
				   ACCELERATOR_REQUEST_FROM_HOST_HIGH,
				   ACCELERATOR_REQUEST_FROM_HOST_LENGTH,
				   &sent->bos[0]);
	if (!ret)
		ret = sp_translate(drm, file, request,
				   ACCELERATOR_REQUEST_TO_HOST_LOW,
				   ACCELERATOR_REQUEST_TO_HOST_HIGH,
				   ACCELERATOR_REQUEST_TO_HOST_LENGTH,
				   &sent->bos[1]);
	if (ret)
		goto release;
	if (!drm_dev_enter(drm, &idx)) {
		ret = -ENODEV;
		goto release;
	}
	id = le32_to_cpu(request[ACCELERATOR_REQUEST_ID / sizeof(__le32)]);
	ret = sp_channel_send(sp_channel_of(file), request, id, sent);
	drm_dev_exit(idx);
	if (!ret)
		return 0;
release:
	sp_release_sent(sent);
	return ret;
}

static int sp_receive_ioctl(struct drm_device *drm, void *data,
			    struct drm_file *file)
{
	struct drm_socpuppet_receive *args = data;
	struct sp_channel *channel = sp_channel_of(file);
	__le32 response[SP_RESPONSE_WORDS];
	long waited;
	int idx, ret;

	if (args->length != ACCELERATOR_RESPONSE_SIZE)
		return -EINVAL;
	waited = wait_event_interruptible_timeout(channel->answered,
						  sp_channel_has_answered(channel),
						  msecs_to_jiffies(args->timeout_ms));
	if (waited < 0)
		return waited;
	if (!waited)
		return args->timeout_ms ? -ETIMEDOUT : -EAGAIN;
	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	ret = sp_channel_receive(channel, response);
	drm_dev_exit(idx);
	if (ret)
		return ret;
	if (copy_to_user(u64_to_user_ptr(args->response), response,
			 sizeof(response)))
		return -EFAULT;
	return 0;
}

static int sp_abort_ioctl(struct drm_device *drm, void *data,
			  struct drm_file *file)
{
	struct drm_socpuppet_abort *args = data;
	int idx, ret;

	if (args->pad)
		return -EINVAL;
	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	ret = sp_channel_abort(sp_channel_of(file), args->id);
	drm_dev_exit(idx);
	return ret;
}

static int sp_reset_ioctl(struct drm_device *drm, void *data,
			  struct drm_file *file)
{
	int idx, ret;

	/* It would take every other user's channel away. */
	if (sp_channel_of(file)->number && !capable(CAP_SYS_ADMIN))
		return -EPERM;
	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	ret = sp_start(sp_channel_of(file), true);
	drm_dev_exit(idx);
	return ret;
}

/*
 * Take a channel back that was left, if the card has let go of it by now, and
 * with it the memory the card may have been using until then.
 */
static void sp_take_back(struct sp_channel *channel)
{
	lockdep_assert_held(&to_sp_card(channel->drm)->giving);
	if (channel->user != SP_CHANNEL_LEFT ||
	    !sp_channel_is_let_go(channel))
		return;
	sp_channel_forget(channel);
	channel->user = SP_CHANNEL_FREE;
	drm_info(channel->drm, "the card has let go of channel %u\n",
		 channel->number);
}

static void sp_letting_go(struct work_struct *work)
{
	struct sp_channel *channel = container_of(to_delayed_work(work),
						  struct sp_channel,
						  letting_go);
	int idx;

	if (!drm_dev_enter(channel->drm, &idx))
		return;
	scoped_guard(mutex, &to_sp_card(channel->drm)->giving) {
		sp_take_back(channel);
		if (channel->user == SP_CHANNEL_LEFT)
			schedule_delayed_work(&channel->letting_go,
					      msecs_to_jiffies(SP_LOOK_AGAIN_MS));
	}
	drm_dev_exit(idx);
}

/*
 * Give the file the lowest channel that is free: a data channel, or the
 * control channel of a card that has no others.
 */
static int sp_open(struct drm_device *drm, struct drm_file *file)
{
	struct sp_card *card = to_sp_card(drm);
	int idx, ret = -EBUSY;
	unsigned int i;

	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	scoped_guard(mutex, &card->giving) {
		for (i = !!card->data_channels; i <= card->data_channels; i++) {
			struct sp_channel *channel = &card->channels[i];

			sp_take_back(channel);
			if (channel->user != SP_CHANNEL_FREE)
				continue;
			channel->user = SP_CHANNEL_TAKEN;
			/* What was before is no news to this file. */
			sp_errors_forget_a_death(&card->errors,
						 &channel->death);
			file->driver_priv = channel;
			ret = 0;
			break;
		}
	}
	drm_dev_exit(idx);
	return ret;
}

/*
 * Whether every request the card had not answered has been: each response
 * the ring holds is taken, and dropped.
 */
static bool sp_drained(struct sp_channel *channel)
{
	__le32 response[SP_RESPONSE_WORDS];

	while (!sp_channel_receive(channel, response))
		;
	return xa_empty(&channel->unanswered);
}

/*
 * Disable the control channel, which the file that had the card has closed:
 * stop its runs, and wait a moment for the card to answer what it was asked.
 * What the card still has not answered keeps its BOs until the card is enabled
 * again, by which time its firmware has let go of them.
 */
static enum sp_channel_user sp_leave_the_card(struct sp_channel *channel)
{
	unsigned long deadline = jiffies + msecs_to_jiffies(SP_CLOSE_TIMEOUT_MS);

	if (!xa_empty(&channel->unanswered))
		sp_channel_abort(channel, channel->last_id);
	while (!sp_drained(channel) && !sp_channel_is_lost(channel)) {
		long left = (long)(deadline - jiffies);

		if (left <= 0)
			break;
		wait_event_timeout(channel->answered,
				   sp_channel_has_answered(channel), left);
	}
	/* The card's event ring goes with it. */
	sp_errors_disable(&to_sp_card(channel->drm)->errors);
	sp_channel_disable(channel);
	return SP_CHANNEL_FREE;
}

/*
 * Disable a data channel, whose file has closed. The card stops its runs and
 * unloads its programs, once it hears of it. That is soon, whatever another
 * user runs. If it is not, the firmware may have hung: then the channel is
 * nobody's for now, and what the card may still read or write stays where it
 * is.
 */
static enum sp_channel_user sp_leave_a_channel(struct sp_channel *channel)
{
	sp_channel_disable(channel);
	if (sp_channel_wait_until_let_go(channel,
					 SP_CLOSE_TIMEOUT_MS * USEC_PER_MSEC)) {
		drm_warn(channel->drm,
			 "the card has not let go of channel %u in %d ms: its memory is kept until it has, or is reset\n",
			 channel->number, SP_CLOSE_TIMEOUT_MS);
		return SP_CHANNEL_LEFT;
	}
	sp_channel_forget(channel);
	return SP_CHANNEL_FREE;
}

static void sp_postclose(struct drm_device *drm, struct drm_file *file)
{
	struct sp_channel *channel = sp_channel_of(file);
	enum sp_channel_user user;
	int idx;

	/* A card that has gone took its channels with it. */
	if (!drm_dev_enter(drm, &idx))
		return;
	user = channel->number ? sp_leave_a_channel(channel) :
				 sp_leave_the_card(channel);
	scoped_guard(mutex, &to_sp_card(drm)->giving) {
		channel->user = user;
		if (user == SP_CHANNEL_LEFT)
			schedule_delayed_work(&channel->letting_go,
					      msecs_to_jiffies(SP_LOOK_AGAIN_MS));
	}
	drm_dev_exit(idx);
}

static __poll_t sp_poll(struct file *filp, poll_table *wait)
{
	struct drm_file *file = filp->private_data;
	struct sp_channel *channel = sp_channel_of(file);

	poll_wait(filp, &channel->answered, wait);
	return sp_channel_has_answered(channel) ? EPOLLIN | EPOLLRDNORM : 0;
}

static const struct file_operations sp_fops = {
	.owner = THIS_MODULE,
	.open = accel_open,
	.release = drm_release,
	.unlocked_ioctl = drm_ioctl,
	.compat_ioctl = drm_compat_ioctl,
	.poll = sp_poll,
	.llseek = noop_llseek,
	.mmap = drm_gem_mmap,
	.fop_flags = FOP_UNSIGNED_OFFSET,
};

static const struct drm_ioctl_desc sp_ioctls[] = {
	DRM_IOCTL_DEF_DRV(SOCPUPPET_CREATE_BO, sp_create_bo_ioctl, 0),
	DRM_IOCTL_DEF_DRV(SOCPUPPET_ENABLE, sp_enable_ioctl, 0),
	DRM_IOCTL_DEF_DRV(SOCPUPPET_STATE, sp_state_ioctl, 0),
	DRM_IOCTL_DEF_DRV(SOCPUPPET_SEND, sp_send_ioctl, 0),
	DRM_IOCTL_DEF_DRV(SOCPUPPET_RECEIVE, sp_receive_ioctl, 0),
	DRM_IOCTL_DEF_DRV(SOCPUPPET_ABORT, sp_abort_ioctl, 0),
	DRM_IOCTL_DEF_DRV(SOCPUPPET_RESET, sp_reset_ioctl, 0),
};

static const struct drm_driver sp_driver = {
	.driver_features = DRIVER_GEM | DRIVER_COMPUTE_ACCEL,
	.name = "socpuppet_accel",
	.desc = "socpuppet's accelerator card",
	.open = sp_open,
	.postclose = sp_postclose,
	.fops = &sp_fops,
	.ioctls = sp_ioctls,
	.num_ioctls = ARRAY_SIZE(sp_ioctls),
};

/*
 * Give the card its accelerator ID, on the control channel. The card is brought
 * up first if it is not, as for a file that enables it.
 */
static int sp_assign_id(struct sp_card *card, u32 id)
{
	__le32 request[SP_REQUEST_WORDS] = {
		[ACCELERATOR_REQUEST_OPCODE / sizeof(__le32)] =
			cpu_to_le32(ACCELERATOR_REQUEST_OPCODE_ASSIGN_ID),
		[ACCELERATOR_REQUEST_ACCELERATOR_ID / sizeof(__le32)] =
			cpu_to_le32(id),
	};
	__le32 response[SP_RESPONSE_WORDS];
	int ret;

	lockdep_assert_held(&card->asking);
	ret = sp_boot_wait(&card->boot);
	if (!ret)
		ret = sp_enable_control(card);
	if (!ret)
		ret = sp_channel_ask(&card->channels[SP_CONTROL_CHANNEL],
				     request, response);
	if (ret)
		return ret;
	switch (le32_to_cpu(response[ACCELERATOR_RESPONSE_STATUS /
				     sizeof(__le32)])) {
	case ACCELERATOR_RESPONSE_STATUS_OK:
		return 0;
	case ACCELERATOR_RESPONSE_STATUS_BAD_ID:
		return -EINVAL;
	default:
		return -EREMOTEIO;
	}
}

/*
 * The card's file for its accelerator ID, which only root may write unless root
 * says otherwise. It is there on a card with data channels alone: on any other,
 * the control channel is a file's, which sends the request itself.
 */
static ssize_t accelerator_id_store(struct device *dev,
				    struct device_attribute *attr,
				    const char *buf, size_t count)
{
	struct sp_card *card = dev_get_drvdata(dev);
	int idx, ret;
	u32 id;

	ret = kstrtou32(buf, 0, &id);
	if (ret)
		return ret;
	ret = mutex_lock_killable(&card->asking);
	if (ret)
		return ret;
	if (drm_dev_enter(&card->drm, &idx)) {
		ret = sp_assign_id(card, id);
		drm_dev_exit(idx);
	} else {
		ret = -ENODEV;
	}
	mutex_unlock(&card->asking);
	return ret ? ret : count;
}
static DEVICE_ATTR_WO(accelerator_id);

static irqreturn_t sp_interrupt(int irq, void *data)
{
	struct sp_card *card = data;

	/* The vector is the control channel's responses' and a boot's: see to
	 * both. A boot is news for every channel: the card was reset.
	 */
	sp_boot_interrupt(&card->boot);
	sp_wake_everyone(card);
	return IRQ_HANDLED;
}

static irqreturn_t sp_channel_interrupt(int irq, void *data)
{
	struct sp_channel *channel = data;

	wake_up_all(&channel->answered);
	return IRQ_HANDLED;
}

struct sp_errors *sp_errors_of(struct device *dev)
{
	struct sp_card *card = dev_get_drvdata(dev);

	return &card->errors;
}

/* The card's events have a vector, and the handler, which waits, a thread. */
static irqreturn_t sp_errors_interrupt(int irq, void *data)
{
	struct sp_card *card = data;
	int idx;

	if (drm_dev_enter(&card->drm, &idx)) {
		sp_see_to_the_errors(card);
		drm_dev_exit(idx);
	}
	return IRQ_HANDLED;
}

/*
 * Take the card's vectors: one for each channel, by its number, the next for
 * its forwarder's links, if it has a forwarder, and the last for its errors,
 * if it reports them. A card that has more keeps them to itself.
 */
static int sp_take_the_vectors(struct sp_card *card, struct pci_dev *pdev)
{
	unsigned int links = 1 + card->data_channels;
	struct device *dev = &pdev->dev;
	bool has_links = sp_read(card, ACCELERATOR_RINGS_FORWARDER);
	unsigned int wanted = links + has_links;
	const char *name;
	unsigned int events, i;
	int vectors, ret;

	if (card->errors.reported) {
		events = sp_errors_vector(&card->errors);
		wanted = max(wanted, events + 1);
	}
	vectors = pci_alloc_irq_vectors(pdev, links, wanted, PCI_IRQ_MSIX);
	if (vectors < 0)
		return vectors;
	ret = devm_request_irq(dev, pci_irq_vector(pdev, SP_CONTROL_CHANNEL),
			       sp_interrupt, 0, dev_name(dev), card);
	if (ret)
		return ret;
	for (i = 1; i <= card->data_channels; i++) {
		name = devm_kasprintf(dev, GFP_KERNEL, "%s-channel%u",
				      dev_name(dev), i);
		if (!name)
			return -ENOMEM;
		ret = devm_request_irq(dev, pci_irq_vector(pdev, i),
				       sp_channel_interrupt, 0, name,
				       &card->channels[i]);
		if (ret)
			return ret;
	}
	if (has_links && vectors > links) {
		ret = devm_sp_links_register(pdev, links);
		if (ret)
			return ret;
	}
	if (!card->errors.reported)
		return 0;
	if (vectors <= events) {
		sp_errors_do_without(&card->errors);
		return 0;
	}
	name = devm_kasprintf(dev, GFP_KERNEL, "%s-errors", dev_name(dev));
	if (!name)
		return -ENOMEM;
	return devm_request_threaded_irq(dev, pci_irq_vector(pdev, events),
					 NULL, sp_errors_interrupt,
					 IRQF_ONESHOT, name, card);
}

/*
 * Reset a card that is enabled before this driver has enabled it. Whoever had
 * it went without a word, as a host that was killed does, and it goes on with
 * their runs, on rings and buffers that are not theirs any more. Disabling it
 * would end that too, but only a reset says that the card has let go of its
 * control channel's rings. It costs the card its accelerator ID and its link,
 * which are to be given again by whoever gives them on this host. One that has
 * died does nothing more, and is reset once what it died of has been logged.
 */
static void sp_reset_what_was_left_enabled(struct sp_card *card)
{
	if (!sp_channel_is_enabled(&card->channels[SP_CONTROL_CHANNEL]))
		return;
	if (card->errors.reported && sp_read(card, ACCELERATOR_RINGS_FATAL))
		return;
	drm_info(&card->drm,
		 "the card was left enabled by whoever had it before: it is reset\n");
	sp_reset_now(card);
}

static int sp_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	struct device *dev = &pdev->dev;
	struct sp_card *card;
	unsigned int i;
	int ret;

	card = devm_drm_dev_alloc(dev, &sp_driver, struct sp_card, drm);
	if (IS_ERR(card))
		return PTR_ERR(card);
	ret = drmm_mutex_init(&card->drm, &card->starting);
	if (!ret)
		ret = drmm_mutex_init(&card->drm, &card->giving);
	if (!ret)
		ret = drmm_mutex_init(&card->drm, &card->asking);
	if (ret)
		return ret;

	ret = pcim_enable_device(pdev);
	if (ret)
		return ret;
	ret = dma_set_mask_and_coherent(dev, DMA_BIT_MASK(64));
	if (ret)
		return ret;
	card->registers = pcim_iomap_region(pdev, 0, KBUILD_MODNAME);
	if (IS_ERR(card->registers))
		return PTR_ERR(card->registers);
	sp_boot_init(&card->boot, dev, card->registers,
		     card->drm.debugfs_root, sp_reset_for_a_boot);
	INIT_DELAYED_WORK(&card->watching, sp_watching);
	/* A reset has the card watched, and here there may be one before there is
	 * all that the watching needs, or that is never to be.
	 */
	disable_delayed_work(&card->watching);
	ret = sp_telemetry_init(&card->telemetry, &card->drm, card->registers);
	if (ret)
		return ret;
	ret = sp_errors_init(&card->errors, &card->drm, card->registers,
			     &card->telemetry);
	if (ret)
		return ret;
	card->data_channels = FIELD_GET(ACCELERATOR_RINGS_STATUS_CHANNELS_MASK,
					sp_read(card, ACCELERATOR_RINGS_STATUS));
	for (i = 0; i <= card->data_channels; i++) {
		ret = sp_channel_init(&card->channels[i], &card->drm,
				      card->registers, i,
				      card->data_channels);
		if (ret)
			return ret;
		INIT_DELAYED_WORK(&card->channels[i].letting_go, sp_letting_go);
	}
	/* Before its DMA is let through, which may be to what was another's. */
	sp_reset_what_was_left_enabled(card);
	pci_set_master(pdev);
	if (card->data_channels || sp_errors_has_room(&card->errors)) {
		card->identity = dmam_alloc_coherent(dev,
						     ACCELERATOR_IDENTITY_SIZE,
						     &card->identity_dma,
						     GFP_KERNEL);
		if (!card->identity)
			return -ENOMEM;
	}
	ret = sp_take_the_vectors(card, pdev);
	if (ret)
		return ret;

	pci_set_drvdata(pdev, card);
	ret = drm_dev_register(&card->drm, 0);
	if (ret)
		return ret;
	sp_boot_take_over(&card->boot);
	/* It may have died with nobody there to hear its interrupt. */
	sp_see_to_the_errors(card);
	enable_delayed_work(&card->watching);
	sp_watch(card);
	/* Its users can do without. */
	if (card->data_channels &&
	    device_create_file(dev, &dev_attr_accelerator_id))
		drm_warn(&card->drm,
			 "there is no file to give the card its accelerator ID by\n");
	return 0;
}

static void sp_remove(struct pci_dev *pdev)
{
	struct sp_card *card = pci_get_drvdata(pdev);
	unsigned int i;

	/* First, or the unplugging would wait for a program that waits for a
	 * boot.
	 */
	sp_boot_stop(&card->boot);
	drm_dev_unplug(&card->drm);
	/* A program waiting for the card hears that it has gone. */
	sp_wake_everyone(card);
	/* Not among the driver's dev_groups, which go before this is called:
	 * that would wait for a program that waits for the card.
	 */
	if (card->data_channels)
		device_remove_file(&pdev->dev, &dev_attr_accelerator_id);
	for (i = 0; i <= card->data_channels; i++)
		cancel_delayed_work_sync(&card->channels[i].letting_go);
	cancel_delayed_work_sync(&card->watching);
	sp_telemetry_let_go(&card->telemetry);
	/*
	 * Only a reset says that the card has let go of its control channel's
	 * rings, which are freed after this. A card that has answered all it
	 * was asked, and has no other channels, has nothing under way to touch
	 * them with, and its firmware goes on running for the next driver. Its
	 * event ring it says it has let go of.
	 */
	if (!sp_errors_let_go(&card->errors) || card->data_channels ||
	    !xa_empty(&card->channels[SP_CONTROL_CHANNEL].unanswered))
		sp_write(card, ACCELERATOR_RINGS_RESET,
			 ACCELERATOR_RINGS_RESET_CARD);
	else
		sp_channel_disable(&card->channels[SP_CONTROL_CHANNEL]);
	/* No DMA of the card's reaches the BOs it was given after this. */
	pci_clear_master(pdev);
	for (i = 0; i <= card->data_channels; i++)
		sp_channel_forget(&card->channels[i]);
}

static const struct pci_device_id sp_ids[] = {
	{ PCI_DEVICE(SP_VENDOR_ID, SP_DEVICE_ID) },
	{ }
};
MODULE_DEVICE_TABLE(pci, sp_ids);

static struct pci_driver sp_card_driver = {
	.name = KBUILD_MODNAME,
	.id_table = sp_ids,
	.probe = sp_probe,
	.remove = sp_remove,
	.dev_groups = sp_errors_groups,
};

static int __init sp_init(void)
{
	int ret;

	ret = pci_register_driver(&sp_card_driver);
	if (ret)
		return ret;
	ret = pci_register_driver(&sp_switch_driver);
	if (ret)
		pci_unregister_driver(&sp_card_driver);
	return ret;
}
module_init(sp_init);

static void __exit sp_exit(void)
{
	pci_unregister_driver(&sp_switch_driver);
	pci_unregister_driver(&sp_card_driver);
}
module_exit(sp_exit);

MODULE_DESCRIPTION("socpuppet's accelerator card and scale-up switch");
MODULE_LICENSE("Dual MIT/GPL");
