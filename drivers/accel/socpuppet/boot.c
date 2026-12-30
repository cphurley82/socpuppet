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
#include <linux/debugfs.h>
#include <linux/dma-mapping.h>
#include <linux/firmware.h>
#include <linux/jiffies.h>
#include <linux/module.h>
#include <linux/seq_file.h>
#include <linux/string.h>

#include <socpuppet/regs/accelerator_rings.h>

#include "boot.h"
#include "uapi/drm/socpuppet_accel.h"

/* The files a card boots from, in /lib/firmware: each a boot image, as
 * `socpuppet boot-image` makes one.
 */
#define SP_LOADER_FILE		"socpuppet/accelerator_loader.img"
#define SP_FIRMWARE_FILE	"socpuppet/accelerator_firmware.img"
MODULE_FIRMWARE(SP_LOADER_FILE);
MODULE_FIRMWARE(SP_FIRMWARE_FILE);

/* What each image is called, and its file. */
static const struct {
	const char *name;
	const char *file;
} sp_images[] = {
	[DRM_SOCPUPPET_BOOT_LOADER] = { "loader", SP_LOADER_FILE },
	[DRM_SOCPUPPET_BOOT_FIRMWARE] = { "firmware", SP_FIRMWARE_FILE },
};

/* How long a card may say nothing in the middle of a boot. */
#define SP_BOOT_SILENCE_MS	10000

/* What of a boot interrupts the host. */
#define SP_BOOT_NEWS \
	(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE | \
	 ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT | \
	 ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK | \
	 ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOG)

/* Why a card refuses an image, by its own names. The loader's results have
 * the same numbers as the other images'.
 */
static const char * const sp_results[] = {
	[ACCELERATOR_RINGS_IMAGE_RESULT_NOT_AN_IMAGE] = "NOT_AN_IMAGE",
	[ACCELERATOR_RINGS_IMAGE_RESULT_WRONG_WIDTH] = "WRONG_WIDTH",
	[ACCELERATOR_RINGS_IMAGE_RESULT_BAD_CRC] = "BAD_CRC",
	[ACCELERATOR_RINGS_IMAGE_RESULT_TOO_BIG] = "TOO_BIG",
	[ACCELERATOR_RINGS_IMAGE_RESULT_CUT_SHORT] = "CUT_SHORT",
	[ACCELERATOR_RINGS_IMAGE_RESULT_HOST_MEMORY] = "HOST_MEMORY",
	[ACCELERATOR_RINGS_IMAGE_RESULT_MISSING] = "MISSING",
};

/* How far a card has got, by its own names. */
static const char * const sp_stages[] = {
	[ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF] = "BOOTS_ITSELF",
	[ACCELERATOR_RINGS_BOOT_STAGE_STARTING] = "STARTING",
	[ACCELERATOR_RINGS_BOOT_STAGE_ROM] = "ROM",
	[ACCELERATOR_RINGS_BOOT_STAGE_LOADER] = "LOADER",
	[ACCELERATOR_RINGS_BOOT_STAGE_FIRMWARE] = "FIRMWARE",
};

/* What one boot has in hand, until it ends. */
struct sp_booting {
	struct sp_boot *boot;
	struct sp_boot_end end;
	/* The images' files, by their numbers. */
	const struct firmware *files[ARRAY_SIZE(sp_images)];
	/* What the card may be reading: a copy, in memory its DMA reaches. */
	void *lent;
	dma_addr_t lent_dma;
	size_t lent_length;
	/* The card is offered one loader a boot. */
	bool loader_offered;
	/* Where the card writes its boot log, if there was memory for it, and
	 * how much of the log the kernel's own has been given.
	 */
	char *log_room;
	dma_addr_t log_dma;
	size_t log_passed_on;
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

static void sp_boot_begin_locked(struct sp_boot *boot)
{
	lockdep_assert_held(&boot->lock);
	if (boot->under_way || boot->stopped)
		return;
	boot->under_way = true;
	boot->end = (struct sp_boot_end){ };
	queue_work(system_unbound_wq, &boot->work);
}

/* Whether the firmware of a card that boots from its host runs. */
static bool sp_boot_firmware_runs(struct sp_boot *boot)
{
	return sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_STAGE) ==
	       ACCELERATOR_RINGS_BOOT_STAGE_FIRMWARE;
}

/* Boot a card that has started again since its last boot, which is @who's
 * doing. One whose last boot failed is left at that: a reset by its driver is
 * what tries again.
 */
static void sp_boot_again_locked(struct sp_boot *boot, const char *who)
{
	lockdep_assert_held(&boot->lock);
	if (boot->under_way || boot->stopped || boot->left_down ||
	    boot->end.error ||
	    sp_boot_firmware_runs(boot))
		return;
	dev_warn(boot->dev, "the card started again by %s: booting it\n", who);
	sp_boot_begin_locked(boot);
}

/* Have the card interrupt for one thing: that it has started again. */
static void sp_boot_listen_for_a_restart(struct sp_boot *boot)
{
	sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
		      ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE);
}

void sp_boot_reset_card(struct sp_boot *boot)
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

/* Say where the card's boot log is to go. A log is worth having, and not
 * worth failing for: with no memory for one, the card is told of none.
 */
static void sp_boot_make_room_for_the_log(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;

	booting->log_room = dma_alloc_coherent(boot->dev, SP_BOOT_LOG_SIZE,
					       &booting->log_dma, GFP_KERNEL);
	if (!booting->log_room)
		return;
	sp_boot_write_address(boot, ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_LOW,
			      booting->log_dma);
	sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_LOG_SIZE, SP_BOOT_LOG_SIZE);
}

static void sp_boot_take_the_logs_room_back(struct sp_booting *booting)
{
	if (booting->log_room)
		dma_free_coherent(booting->boot->dev, SP_BOOT_LOG_SIZE,
				  booting->log_room, booting->log_dma);
}

/* Keep what the card has added to its log, and pass each line it has
 * finished on to the kernel's.
 */
static void sp_boot_read_the_log(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	size_t length = min(sp_boot_read(boot,
					 ACCELERATOR_RINGS_BOOT_LOG_LENGTH),
			    SP_BOOT_LOG_SIZE);
	const char *line, *end;

	guard(mutex)(&boot->log_lock);
	if (!booting->log_room || length <= boot->log_length)
		return;
	memcpy(boot->log + boot->log_length,
	       booting->log_room + boot->log_length,
	       length - boot->log_length);
	boot->log_length = length;
	line = boot->log + booting->log_passed_on;
	while ((end = memchr(line, '\n', boot->log + length - line))) {
		dev_info(boot->dev, "the card says: %.*s\n", (int)(end - line),
			 line);
		line = end + 1;
	}
	booting->log_passed_on = line - boot->log;
}

/* Give the kernel's log the last line the card said, beside why its boot
 * failed: the lines as they came are at a level a console may leave out.
 */
static void sp_boot_repeat_its_last_words(struct sp_boot *boot)
{
	const char *start, *end;

	guard(mutex)(&boot->log_lock);
	end = boot->log + boot->log_length;
	if (end > boot->log && end[-1] == '\n')
		end--;
	for (start = end; start > boot->log && start[-1] != '\n'; start--)
		;
	if (start < end)
		dev_err(boot->dev, "its last words were: %.*s\n",
			(int)(end - start), start);
}

static int sp_boot_log_show(struct seq_file *file, void *unused)
{
	struct sp_boot *boot = file->private;

	guard(mutex)(&boot->log_lock);
	seq_write(file, boot->log, boot->log_length);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(sp_boot_log);

static int sp_boot_offer_the_loader(struct sp_booting *booting)
{
	const struct firmware *loader = booting->files[DRM_SOCPUPPET_BOOT_LOADER];
	int ret;

	/* It would go on for ever with a loader, or firmware, that has it
	 * start again each time.
	 */
	if (booting->loader_offered) {
		booting->end.stage = ACCELERATOR_RINGS_BOOT_STAGE_ROM;
		dev_err(booting->boot->dev,
			"cannot boot the card: it started again by itself in the middle of its boot\n");
		return -ECONNRESET;
	}
	booting->loader_offered = true;
	ret = sp_boot_lend(booting, loader->data, loader->size,
			   ACCELERATOR_RINGS_LOADER_ADDRESS_LOW);
	if (ret)
		return ret;
	/* The length is the offer, ordered after the loader's bytes. */
	sp_boot_write(booting->boot, ACCELERATOR_RINGS_LOADER_LENGTH,
		      loader->size);
	return 0;
}

/* Lend the card the piece it asks for of image @number. Returns the answer: that
 * the piece is there, or why it is not; or a negative errno.
 */
static int sp_boot_find_the_piece(struct sp_booting *booting, u32 number)
{
	struct sp_boot *boot = booting->boot;
	const struct firmware *image =
		booting->files[DRM_SOCPUPPET_BOOT_FIRMWARE];
	u32 offset, length;
	int ret;

	if (number != ACCELERATOR_RINGS_IMAGE_NUMBER_FIRMWARE)
		return ACCELERATOR_RINGS_IMAGE_ANSWER_NO_SUCH_IMAGE;
	offset = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_OFFSET);
	length = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_LENGTH);
	if (length > image->size || offset > image->size - length)
		return ACCELERATOR_RINGS_IMAGE_ANSWER_NOT_IN_IMAGE;
	/* The image has all of no bytes, and there is nothing to lend. */
	if (!length)
		return ACCELERATOR_RINGS_IMAGE_ANSWER_OK;
	ret = sp_boot_lend(booting, image->data + offset, length,
			   ACCELERATOR_RINGS_IMAGE_ADDRESS_LOW);
	return ret ? ret : ACCELERATOR_RINGS_IMAGE_ANSWER_OK;
}

/* See what the card made of @image: -ENOEXEC unless it accepted it. */
static int sp_boot_check(struct sp_booting *booting, u32 image, u32 result)
{
	const char *why = NULL;

	if (result == ACCELERATOR_RINGS_IMAGE_RESULT_ACCEPTED)
		return 0;
	if (result < ARRAY_SIZE(sp_results))
		why = sp_results[result];
	booting->end.image = image;
	booting->end.result = result;
	if (image < ARRAY_SIZE(sp_images))
		dev_err(booting->boot->dev,
			"cannot boot the card: it refused its %s, %s: %s\n",
			sp_images[image].name, sp_images[image].file,
			why ?: "for no reason this driver knows");
	else
		dev_err(booting->boot->dev,
			"cannot boot the card: it wants an image %u, which this driver has no file for\n",
			image);
	return -ENOEXEC;
}

/* Answer what the card's loader asks. */
static int sp_boot_answer(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	u32 ask = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_ASK);
	/* Read before the answer, after which the loader may ask about
	 * another image.
	 */
	u32 image = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_NUMBER);
	u32 result = sp_boot_read(boot, ACCELERATOR_RINGS_IMAGE_RESULT);
	int answer = ACCELERATOR_RINGS_IMAGE_ANSWER_OK;

	if (ask == ACCELERATOR_RINGS_IMAGE_ASK_READ)
		answer = sp_boot_find_the_piece(booting, image);
	if (answer < 0)
		return answer;
	/* Ordered after the bytes it is about. */
	sp_boot_write(boot, ACCELERATOR_RINGS_IMAGE_ANSWER, answer);
	if (ask == ACCELERATOR_RINGS_IMAGE_ASK_END)
		return sp_boot_check(booting, image, result);
	return 0;
}

/* Wait for the card to do something. Returns what: BOOT_STATUS bits, or none
 * if it did nothing for too long, or died, or the driver is letting go of it.
 */
static u32 sp_boot_wait_for_news(struct sp_boot *boot)
{
	u32 news;

	wait_event_timeout(boot->happened,
			   READ_ONCE(boot->news) || READ_ONCE(boot->stopped) ||
			   READ_ONCE(boot->cut_short),
			   msecs_to_jiffies(SP_BOOT_SILENCE_MS));
	guard(spinlock_irq)(&boot->lock);
	news = boot->news;
	boot->news = 0;
	return boot->stopped || boot->cut_short ? 0 : news;
}

/* Say where a card that says nothing stopped. */
static int sp_boot_give_up(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	u32 stage = sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_STAGE);

	booting->end.stage = stage;
	dev_err(boot->dev, "cannot boot the card: it has said nothing for %d s, at its stage %s\n",
		SP_BOOT_SILENCE_MS / 1000,
		stage < ARRAY_SIZE(sp_stages) ? sp_stages[stage] : "unknown");
	return -ETIME;
}

/* See to each thing the card does, until its firmware runs. */
static int sp_boot_see_the_card_through(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	int ret = 0;

	while (!ret) {
		u32 news = sp_boot_wait_for_news(boot);

		if (READ_ONCE(boot->stopped))
			return -ENODEV;
		if (READ_ONCE(boot->cut_short))
			return -ECANCELED;
		if (!news)
			return sp_boot_give_up(booting);
		/* The log first: what explains the rest is in it by now. */
		if (news & ACCELERATOR_RINGS_BOOT_STATUS_LOG)
			sp_boot_read_the_log(booting);
		if (news & ACCELERATOR_RINGS_BOOT_STATUS_LOADER_RESULT)
			ret = sp_boot_check(booting, DRM_SOCPUPPET_BOOT_LOADER,
					    sp_boot_read(boot,
							 ACCELERATOR_RINGS_LOADER_RESULT));
		if (!ret && (news & ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK))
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

/* Read the images' files, which are read at every boot: a reset is all it
 * takes to have the card run a new one.
 */
static int sp_boot_read_the_files(struct sp_booting *booting)
{
	struct device *dev = booting->boot->dev;
	unsigned int i;
	int ret;

	for (i = 0; i < ARRAY_SIZE(sp_images); i++) {
		ret = firmware_request_nowarn(&booting->files[i],
					      sp_images[i].file, dev);
		if (ret) {
			dev_err(dev, "cannot boot the card: its %s, %s, could not be read from /lib/firmware: %pe\n",
				sp_images[i].name, sp_images[i].file,
				ERR_PTR(ret));
			booting->end.image = i;
			return ret;
		}
	}
	return 0;
}

static int sp_boot_the_card(struct sp_booting *booting)
{
	struct sp_boot *boot = booting->boot;
	int ret;

	ret = sp_boot_read_the_files(booting);
	if (ret)
		return ret;
	sp_boot_make_room_for_the_log(booting);
	sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
		      SP_BOOT_NEWS);
	return sp_boot_see_the_card_through(booting);
}

/* Say how the boot ended, unless the card is to be booted once more: whether it
 * is.
 */
static bool sp_boot_end_locked(struct sp_boot *boot, struct sp_boot_end end)
{
	lockdep_assert_held(&boot->lock);
	/* A card that died has not failed to boot. */
	if (boot->cut_short) {
		if (!boot->left_down && !boot->stopped) {
			queue_work(system_unbound_wq, &boot->work);
			return true;
		}
		end = (struct sp_boot_end){ };
	}
	boot->end = end;
	boot->under_way = false;
	/* It may have started again as this boot ended, which was no news. */
	sp_boot_again_locked(boot, "itself");
	return boot->under_way;
}

static void sp_boot_work(struct work_struct *work)
{
	struct sp_boot *boot = container_of(work, struct sp_boot, work);
	struct sp_booting booting = { .boot = boot };
	unsigned int i;
	bool again;

	/* Whatever the card was in the middle of, it starts from its ROM. */
	boot->reset(boot);
	/* What it died of before that is over. */
	scoped_guard(spinlock_irq, &boot->lock)
		boot->cut_short = false;
	scoped_guard(mutex, &boot->log_lock)
		boot->log_length = 0;
	booting.end.error = sp_boot_the_card(&booting);
	/* A card that is given up is stopped before it loses the memory it
	 * was told of.
	 */
	if (booting.end.error) {
		sp_boot_repeat_its_last_words(boot);
		boot->reset(boot);
	} else {
		sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_LOG_SIZE, 0);
		sp_boot_listen_for_a_restart(boot);
		/* A read, so that the card has been told. */
		sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_LOG_SIZE);
	}
	sp_boot_take_back(&booting);
	sp_boot_take_the_logs_room_back(&booting);
	for (i = 0; i < ARRAY_SIZE(booting.files); i++)
		release_firmware(booting.files[i]);
	scoped_guard(spinlock_irq, &boot->lock)
		again = sp_boot_end_locked(boot, booting.end);
	if (!again)
		wake_up_all(&boot->happened);
}

void sp_boot_init(struct sp_boot *boot, struct device *dev,
		  void __iomem *registers, struct dentry *debugfs,
		  void (*reset)(struct sp_boot *boot))
{
	boot->reset = reset;
	boot->dev = dev;
	boot->registers = registers;
	INIT_WORK(&boot->work, sp_boot_work);
	init_waitqueue_head(&boot->happened);
	spin_lock_init(&boot->lock);
	boot->from_host = sp_boot_read(boot, ACCELERATOR_RINGS_BOOT_STAGE) !=
			  ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF;
	mutex_init(&boot->log_lock);
	if (boot->from_host)
		debugfs_create_file("boot_log", 0400, debugfs, boot,
				    &sp_boot_log_fops);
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
		sp_boot_again_locked(boot, "itself");
	}
	wake_up_all(&boot->happened);
}

void sp_boot_take_over(struct sp_boot *boot)
{
	if (!boot->from_host)
		return;
	guard(spinlock_irqsave)(&boot->lock);
	if (sp_boot_firmware_runs(boot))
		sp_boot_listen_for_a_restart(boot);
	else
		sp_boot_begin_locked(boot);
}

void sp_boot_begin(struct sp_boot *boot)
{
	guard(spinlock_irqsave)(&boot->lock);
	boot->left_down = false;
	sp_boot_begin_locked(boot);
}

void sp_boot_after_a_death(struct sp_boot *boot, bool again)
{
	if (!boot->from_host)
		return;
	scoped_guard(spinlock_irqsave, &boot->lock) {
		boot->left_down = !again;
		if (boot->under_way)
			boot->cut_short = true;
		else if (again)
			sp_boot_begin_locked(boot);
	}
	wake_up_all(&boot->happened);
}

int sp_boot_wait(struct sp_boot *boot)
{
	int ret;

	if (!boot->from_host)
		return 0;
	/* A card that was reset by others than its driver says nothing of it:
	 * a reset has it interrupt for nothing.
	 */
	scoped_guard(spinlock_irq, &boot->lock)
		sp_boot_again_locked(boot, "a reset that was not its driver's");
	ret = wait_event_interruptible(boot->happened,
				       !READ_ONCE(boot->under_way) ||
				       READ_ONCE(boot->stopped));
	if (ret)
		return ret;
	return READ_ONCE(boot->stopped) ? -ENODEV : sp_boot_last(boot).error;
}

struct sp_boot_end sp_boot_last(struct sp_boot *boot)
{
	guard(spinlock_irqsave)(&boot->lock);
	return boot->end;
}

void sp_boot_stop(struct sp_boot *boot)
{
	if (!boot->from_host)
		return;
	scoped_guard(spinlock_irq, &boot->lock)
		boot->stopped = true;
	wake_up_all(&boot->happened);
	cancel_work_sync(&boot->work);
	sp_boot_write(boot, ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE, 0);
}
