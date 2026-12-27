// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * The boot of a card that has no flash: its host hands it its programs.
 *
 * At power-on, and after every reset, such a card has the program in its
 * ROM and nothing else. The host offers the ROM a loader, a small program,
 * and the loader asks the host for the card's firmware, a piece at a time.
 * Both are files of the host's, which Linux's firmware loader finds. The
 * registers this goes by are the card's boot registers, and their rules are
 * socpuppet's docs/models/accelerator-frontend.md, "A boot from the host".
 *
 * A boot takes a while and waits for the card at every step, so it is done
 * by a kernel thread, one for each card, and a program that wants the card
 * waits for that. The card says it has done something with its interrupt,
 * the one its responses have too.
 */

#include <linux/cleanup.h>
#include <linux/dma-mapping.h>
#include <linux/firmware.h>
#include <linux/jiffies.h>
#include <linux/module.h>
#include <linux/string.h>

#include <socpuppet/regs/accelerator_rings.h>

#include "boot.h"

/* The files a card boots from, in /lib/firmware: each a boot image, as
 * `socpuppet boot-image` makes one.
 */
#define SP_LOADER_FILE		"socpuppet/accelerator_loader.img"
#define SP_FIRMWARE_FILE	"socpuppet/accelerator_firmware.img"
MODULE_FIRMWARE(SP_LOADER_FILE);
MODULE_FIRMWARE(SP_FIRMWARE_FILE);

/* How long a card may say nothing in the middle of a boot. */
#define SP_BOOT_SILENCE_MS	10000

/* What of a boot interrupts the host. */
#define SP_BOOT_NEWS \
	(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE | \
	 ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT | \
	 ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK)

/* What one boot has in hand, until it ends. */
struct sp_booting {
	struct sp_boot *boot;
	const struct firmware *loader;
	const struct firmware *firmware;
	/* What the card may be reading: a copy, in memory its DMA reaches. */
	void *lent;
	dma_addr_t lent_dma;
	size_t lent_length;
};

static u32 sp_boot_read(struct sp_boot *boot, unsigned int reg)
{
	return ioread32(boot->registers + reg);
}

static void sp_boot_write(struct sp_boot *boot, unsigned int reg, u32 value)
{
	iowrite32(value, boot->registers + reg);
}

/* Write the address @address to the pair of registers whose first is @low. */
static void sp_boot_write_address(struct sp_boot *boot, unsigned int low,
				  dma_addr_t address)
{
	sp_boot_write(boot, low, lower_32_bits(address));
	sp_boot_write(boot, low + sizeof(u32), upper_32_bits(address));
}

/* Reset the card. What it did before that is no news, and it interrupts for
 * nothing until it is told to.
 */
static void sp_boot_reset_card(struct sp_boot *boot)
{
	guard(spinlock_irqsave)(&boot->lock);
	sp_boot_write(boot, ACCELERATOR_RINGS_RESET,
		      ACCELERATOR_RINGS_RESET_CARD);
	/* A read, so that the write has reached the card. */
	sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_STAGE);
	boot->news = 0;
}

static void sp_boot_take_back(struct sp_booting *booting)
{
	if (booting->lent)
		dma_free_coherent(booting->boot->dev, booting->lent_length,
				  booting->lent, booting->lent_dma);
	booting->lent = NULL;
}

/*
 * Put the @length bytes at @data where the card can read them, in one piece,
 * and write where that is to the pair of registers whose first is @low. The
 * card is done with what it was lent before: it asks for one thing at a time.
 */
static int sp_boot_lend(struct sp_booting *booting, const void *data,
			size_t length, unsigned int low)
{
	struct sp_boot *boot = booting->boot;

	sp_boot_take_back(booting);
	booting->lent = dma_alloc_coherent(boot->dev, length,
					   &booting->lent_dma, GFP_KERNEL);
	if (!booting->lent)
		return -ENOMEM;
	booting->lent_length = length;
	memcpy(booting->lent, data, length);
	sp_boot_write_address(boot, low, booting->lent_dma);
	return 0;
}

static int sp_boot_offer_the_loader(struct sp_booting *booting)
{
	const struct firmware *loader = booting->loader;
	int ret;

	ret = sp_boot_lend(booting, loader->data, loader->size,
			   ACCELERATOR_RINGS_LOADER_ADDRESS_LOW);
	if (ret)
		return ret;
	/* The length is the offer, ordered after the loader's bytes. */
	sp_boot_write(booting->boot, ACCELERATOR_RINGS_LOADER_LENGTH,
		      loader->size);
	return 0;
}

/* Lend the card the piece of an image it asks for. Returns the answer: that
 * the piece is there, or why it is not; or a negative errno.
 */
static int sp_boot_find_the_piece(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	const struct firmware *image = booting->firmware;
	u32 offset, length;
	int ret;

	if (sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_NUMBER) !=
	    ACCELERATOR_RINGS_IMAGE_NUMBER_FIRMWARE)
		return ACCELERATOR_RINGS_IMAGE_ANSWER_NO_SUCH_IMAGE;
	offset = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_OFFSET);
	length = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_LENGTH);
	if (!length || length > image->size || offset > image->size - length)
		return ACCELERATOR_RINGS_IMAGE_ANSWER_NOT_IN_IMAGE;
	ret = sp_boot_lend(booting, image->data + offset, length,
			   ACCELERATOR_RINGS_IMAGE_ADDRESS_LOW);
	return ret ? ret : ACCELERATOR_RINGS_IMAGE_ANSWER_OK;
}

/* Answer what the card's loader asks. */
static int sp_boot_answer(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	int answer = ACCELERATOR_RINGS_IMAGE_ANSWER_OK;

	if (sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_ASK) ==
	    ACCELERATOR_RINGS_IMAGE_ASK_READ)
		answer = sp_boot_find_the_piece(booting);
	if (answer < 0)
		return answer;
	/* Ordered after the bytes it is about. */
	sp_boot_write(boot, ACCELERATOR_RINGS_IMAGE_ANSWER, answer);
	return 0;
}

/* Wait for the card to do something. Returns what: BOOT_STATUS bits, or none
 * if it did nothing for too long or the driver is letting go of it.
 */
static u32 sp_boot_wait_for_news(struct sp_boot *boot)
{
	u32 news;

	wait_event_timeout(boot->happened,
			   READ_ONCE(boot->news) || READ_ONCE(boot->stopped),
			   msecs_to_jiffies(SP_BOOT_SILENCE_MS));
	guard(spinlock_irq)(&boot->lock);
	news = boot->news;
	boot->news = 0;
	return boot->stopped ? 0 : news;
}

/* See to each thing the card does, until its firmware runs. */
static int sp_boot_see_the_card_through(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	int ret = 0;

	while (!ret) {
		u32 news = sp_boot_wait_for_news(boot);

		if (!news)
			return READ_ONCE(boot->stopped) ? -ENODEV : -ETIME;
		if (news & ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK)
			ret = sp_boot_answer(booting);
		if (!ret && (news & ACCELERATOR_RINGS_BOOT_STATUS_STAGE)) {
			switch (sp_boot_read(boot,
					     ACCELERATOR_RINGS_BOOT_STAGE)) {
			case ACCELERATOR_RINGS_BOOT_STAGE_ROM:
				ret = sp_boot_offer_the_loader(booting);
				break;
			case ACCELERATOR_RINGS_BOOT_STAGE_FIRMWARE:
				return 0;
			}
		}
	}
	return ret;
}

static int sp_boot_the_card(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	int ret;

	ret = request_firmware(&booting->loader, SP_LOADER_FILE, boot->dev);
	if (ret)
		return ret;
	ret = request_firmware(&booting->firmware, SP_FIRMWARE_FILE, boot->dev);
	if (ret)
		return ret;
	sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
		      SP_BOOT_NEWS);
	return sp_boot_see_the_card_through(booting);
}

static void sp_boot_work(struct work_struct *work)
{
	struct sp_boot *boot = container_of(work, struct sp_boot, work);
	struct sp_booting booting = { .boot = boot };
	int ret;

	/* Whatever the card was in the middle of, it starts from its ROM. */
	sp_boot_reset_card(boot);
	ret = sp_boot_the_card(&booting);
	/* A card that is given up is stopped before it loses the memory it
	 * was told of.
	 */
	if (ret)
		sp_boot_reset_card(boot);
	else
		sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE, 0);
	sp_boot_take_back(&booting);
	release_firmware(booting.firmware);
	release_firmware(booting.loader);
	scoped_guard(spinlock_irq, &boot->lock) {
		boot->error = ret;
		boot->under_way = false;
	}
	wake_up_all(&boot->happened);
}

void sp_boot_init(struct sp_boot *boot, struct device *dev,
		  void __iomem *registers)
{
	boot->dev = dev;
	boot->registers = registers;
	INIT_WORK(&boot->work, sp_boot_work);
	init_waitqueue_head(&boot->happened);
	spin_lock_init(&boot->lock);
	boot->from_host = sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_STAGE) !=
			  ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF;
}

void sp_boot_interrupt(struct sp_boot *boot)
{
	u32 news;

	if (!boot->from_host)
		return;
	scoped_guard(spinlock_irqsave, &boot->lock) {
		/* Acknowledged first, and only then looked into: the card
		 * goes on meanwhile. It lets go of the interrupt too, which a
		 * response may be waiting to raise.
		 */
		news = sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_STATUS);
		if (!news)
			return;
		sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_STATUS, news);
		boot->news |= news;
	}
	wake_up_all(&boot->happened);
}

static void sp_boot_begin_locked(struct sp_boot *boot)
{
	lockdep_assert_held(&boot->lock);
	if (boot->under_way || boot->stopped)
		return;
	boot->under_way = true;
	boot->error = 0;
	queue_work(system_unbound_wq, &boot->work);
}

void sp_boot_begin(struct sp_boot *boot)
{
	guard(spinlock_irqsave)(&boot->lock);
	sp_boot_begin_locked(boot);
}

int sp_boot_wait(struct sp_boot *boot)
{
	int ret;

	if (!boot->from_host)
		return 0;
	ret = wait_event_interruptible(boot->happened,
				       !READ_ONCE(boot->under_way) ||
				       READ_ONCE(boot->stopped));
	if (ret)
		return ret;
	return READ_ONCE(boot->stopped) ? -ENODEV : READ_ONCE(boot->error);
}

void sp_boot_stop(struct sp_boot *boot)
{
	if (!boot->from_host)
		return;
	scoped_guard(spinlock_irq, &boot->lock)
		boot->stopped = true;
	wake_up_all(&boot->happened);
	cancel_work_sync(&boot->work);
}
