// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * socpuppet's accelerator card, as a compute accelerator device.
 *
 * The card is a PCIe function with one BAR of registers and an MSI-X
 * vector, and a second if it is joined to its neighbours: its forwarder's,
 * which links.c hands to a fabric manager. Its host keeps two rings in its
 * own memory, one of requests and one of responses; the registers say where
 * the rings are and hold the slot at each end of them, and the card
 * interrupts when the response ring goes from empty to not. The card's
 * firmware copies each request in, and each response and buffer across, with
 * its own DMA. The layouts are the card's register maps, as socpuppet
 * generates them for C.
 *
 * This driver owns what a host's kernel owns: the BAR, the vectors, the
 * rings and the memory the card's DMA reaches, the card's enable and its
 * reset, and the waits for its answers, which sleep until it interrupts.
 * The messages are the program's: it sends a request and receives the
 * response, and the driver checks each request before the card sees it,
 * putting the DMA address of each buffer it names in its place. The user
 * API is uapi/drm/socpuppet_accel.h.
 */

#include <linux/dma-mapping.h>
#include <linux/interrupt.h>
#include <linux/module.h>
#include <linux/pci.h>
#include <linux/poll.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/wait.h>

#include <drm/drm_accel.h>
#include <drm/drm_drv.h>
#include <drm/drm_file.h>
#include <drm/drm_gem.h>
#include <drm/drm_ioctl.h>
#include <drm/drm_vma_manager.h>

#include <socpuppet/regs/accelerator_request.h>
#include <socpuppet/regs/accelerator_rings.h>

#include "boot.h"
#include "channel.h"
#include "socpuppet.h"
#include "uapi/drm/socpuppet_accel.h"

/* The card's device ID, as socpuppet.boards.accelerator_card. */
#define SP_DEVICE_ID		0xacc0

/* The card's MSI-X vectors: its response ring's, and its forwarder's. */
#define SP_ANSWERED_VECTOR	0
#define SP_LINKS_VECTOR		1
#define SP_MOST_VECTORS		2

/* How long a file that closes waits for the runs it aborted to end. */
#define SP_CLOSE_TIMEOUT_MS	1000

struct sp_card {
	struct drm_device drm;
	void __iomem *registers;
	struct sp_boot boot;
	/* Its rings, of requests and of responses. */
	struct sp_channel channel;
	/* Whether a file has the card: one at a time. */
	atomic_t taken;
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

/*
 * Enable the card once its firmware is there to answer, or with @reset,
 * reset it first, as at power-on. A card that boots from its host is reset
 * by its boot, which this waits for.
 */
static int sp_start(struct sp_card *card, bool reset)
{
	int ret;

	if (reset && card->boot.from_host)
		sp_boot_begin(&card->boot);
	ret = sp_boot_wait(&card->boot);
	if (ret)
		return ret;
	mutex_lock(&card->channel.sending);
	mutex_lock(&card->channel.receiving);
	if (reset && !card->boot.from_host)
		sp_write(card, ACCELERATOR_RINGS_RESET,
			 ACCELERATOR_RINGS_RESET_CARD);
	ret = sp_channel_enable(&card->channel);
	mutex_unlock(&card->channel.receiving);
	mutex_unlock(&card->channel.sending);
	return ret;
}

static int sp_enable_ioctl(struct drm_device *drm, void *data,
			   struct drm_file *file)
{
	int idx, ret;

	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	ret = sp_start(to_sp_card(drm), false);
	drm_dev_exit(idx);
	return ret;
}

static int sp_state_ioctl(struct drm_device *drm, void *data,
			  struct drm_file *file)
{
	struct drm_socpuppet_state *args = data;
	struct sp_card *card = to_sp_card(drm);
	struct sp_boot_end end = sp_boot_last(&card->boot);
	int idx;

	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	*args = (struct drm_socpuppet_state){
		.boot_error = -end.error,
		.boot_image = end.image,
		.boot_result = end.result,
		.boot_stage = end.stage,
	};
	if (sp_channel_is_enabled(&card->channel))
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
		return true;
	default:
		return false;
	}
}

static int sp_send_ioctl(struct drm_device *drm, void *data,
			 struct drm_file *file)
{
	struct drm_socpuppet_send *args = data;
	struct sp_card *card = to_sp_card(drm);
	__le32 request[SP_REQUEST_WORDS];
	struct sp_sent *sent;
	int idx, ret;
	u32 id;

	if (args->length != ACCELERATOR_REQUEST_SIZE || args->pad)
		return -EINVAL;
	if (copy_from_user(request, u64_to_user_ptr(args->request),
			   sizeof(request)))
		return -EFAULT;
	if (!sp_known_opcode(le32_to_cpu(request[ACCELERATOR_REQUEST_OPCODE /
						 sizeof(__le32)])))
		return -EINVAL;
	sent = kzalloc(sizeof(*sent), GFP_KERNEL);
	if (!sent)
		return -ENOMEM;
	ret = sp_translate(drm, file, request, ACCELERATOR_REQUEST_FROM_HOST_LOW,
			   ACCELERATOR_REQUEST_FROM_HOST_HIGH,
			   ACCELERATOR_REQUEST_FROM_HOST_LENGTH, &sent->bos[0]);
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
	ret = sp_channel_send(&card->channel, request, id, sent);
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
	struct sp_channel *channel = &to_sp_card(drm)->channel;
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
	int idx;

	if (args->pad)
		return -EINVAL;
	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	sp_channel_abort(&to_sp_card(drm)->channel, args->id);
	drm_dev_exit(idx);
	return 0;
}

static int sp_reset_ioctl(struct drm_device *drm, void *data,
			  struct drm_file *file)
{
	int idx, ret;

	if (!drm_dev_enter(drm, &idx))
		return -ENODEV;
	ret = sp_start(to_sp_card(drm), true);
	drm_dev_exit(idx);
	return ret;
}

static int sp_open(struct drm_device *drm, struct drm_file *file)
{
	return atomic_cmpxchg(&to_sp_card(drm)->taken, 0, 1) ? -EBUSY : 0;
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
 * The file that had the card has closed: stop its runs, wait a moment for the
 * card to answer what it was asked, and disable it. What the card still has
 * not answered keeps its BOs until the card is enabled again, by which time
 * its firmware has let go of them.
 */
static void sp_postclose(struct drm_device *drm, struct drm_file *file)
{
	struct sp_card *card = to_sp_card(drm);
	struct sp_channel *channel = &card->channel;
	unsigned long deadline = jiffies + msecs_to_jiffies(SP_CLOSE_TIMEOUT_MS);
	int idx;

	if (drm_dev_enter(drm, &idx)) {
		if (!xa_empty(&channel->unanswered))
			sp_channel_abort(channel, channel->last_id);
		while (!sp_drained(channel)) {
			long left = (long)(deadline - jiffies);

			if (left <= 0)
				break;
			wait_event_timeout(channel->answered,
					   sp_channel_has_answered(channel),
					   left);
		}
		sp_channel_disable(channel);
		drm_dev_exit(idx);
	}
	atomic_set(&card->taken, 0);
}

static __poll_t sp_poll(struct file *filp, poll_table *wait)
{
	struct drm_file *file = filp->private_data;
	struct sp_channel *channel = &to_sp_card(file->minor->dev)->channel;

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

static irqreturn_t sp_interrupt(int irq, void *data)
{
	struct sp_card *card = data;

	/* The vector is the responses' and a boot's: see to both. */
	sp_boot_interrupt(&card->boot);
	wake_up_all(&card->channel.answered);
	return IRQ_HANDLED;
}

static int sp_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	struct device *dev = &pdev->dev;
	struct sp_card *card;
	int vectors, ret;

	card = devm_drm_dev_alloc(dev, &sp_driver, struct sp_card, drm);
	if (IS_ERR(card))
		return PTR_ERR(card);
	ret = pcim_enable_device(pdev);
	if (ret)
		return ret;
	pci_set_master(pdev);
	ret = dma_set_mask_and_coherent(dev, DMA_BIT_MASK(64));
	if (ret)
		return ret;
	card->registers = pcim_iomap_region(pdev, 0, KBUILD_MODNAME);
	if (IS_ERR(card->registers))
		return PTR_ERR(card->registers);
	sp_boot_init(&card->boot, dev, card->registers,
		     card->drm.debugfs_root);
	ret = sp_channel_init(&card->channel, &card->drm, card->registers);
	if (ret)
		return ret;

	/* One vector, or two, for a card joined to its neighbours. */
	vectors = pci_alloc_irq_vectors(pdev, 1, SP_MOST_VECTORS, PCI_IRQ_MSIX);
	if (vectors < 0)
		return vectors;
	ret = devm_request_irq(dev, pci_irq_vector(pdev, SP_ANSWERED_VECTOR),
			       sp_interrupt, 0, dev_name(dev), card);
	if (ret)
		return ret;
	if (vectors > SP_LINKS_VECTOR) {
		ret = devm_sp_links_register(pdev, SP_LINKS_VECTOR);
		if (ret)
			return ret;
	}

	pci_set_drvdata(pdev, card);
	ret = drm_dev_register(&card->drm, 0);
	if (ret)
		return ret;
	sp_boot_take_over(&card->boot);
	return 0;
}

static void sp_remove(struct pci_dev *pdev)
{
	struct sp_card *card = pci_get_drvdata(pdev);

	/* First, or the unplugging would wait for a program that waits for a
	 * boot.
	 */
	sp_boot_stop(&card->boot);
	drm_dev_unplug(&card->drm);
	/* A program waiting for the card hears that it has gone. */
	wake_up_all(&card->channel.answered);
	sp_channel_disable(&card->channel);
	/* No DMA of the card's reaches the BOs it was given after this. */
	pci_clear_master(pdev);
	sp_channel_forget(&card->channel);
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
