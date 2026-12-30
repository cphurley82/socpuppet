/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * The boot of a card that has no flash, which its host hands its programs
 * (boot.c), for the card's driver (card.c).
 */

#ifndef SOCPUPPET_BOOT_H_
#define SOCPUPPET_BOOT_H_

#include <linux/device.h>
#include <linux/io.h>
#include <linux/mutex.h>
#include <linux/spinlock.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

struct dentry;

/* How much a card may say as it boots: two short lines, for ours. */
#define SP_BOOT_LOG_SIZE	4096

/* How a boot ended, as the user API's struct drm_socpuppet_state says it. */
struct sp_boot_end {
	/* 0, or the negative errno it failed with. */
	int error;
	/* Which image was the matter: DRM_SOCPUPPET_BOOT_*. */
	u32 image;
	/* What the card made of it, if it refused it. */
	u32 result;
	/* The stage it stopped at, if it stopped. */
	u32 stage;
};

/*
 * A card's boots. All of it is boot.c's. A card that boots itself is only ever
 * reset here, and has none.
 */
struct sp_boot {
	struct device *dev;
	void __iomem *registers;
	/* Whether the card has no flash, and boots from its host. */
	bool from_host;
	/* Resets the card, which is more than this file knows of: card.c's. */
	void (*reset)(struct sp_boot *boot);
	/* A boot, which sleeps, and so is a kernel thread's. */
	struct work_struct work;
	/* Woken by the card's news, by the end of a boot, and by the last
	 * one there will be.
	 */
	wait_queue_head_t happened;
	/* Guards what follows, and every look at the card's BOOT_STATUS. */
	spinlock_t lock;
	/* What the card has done that no boot has seen to: BOOT_STATUS bits. */
	u32 news;
	/* Whether a boot is under way, or about to be. */
	bool under_way;
	/* The card died in the middle of it, and has been reset. */
	bool cut_short;
	/* The card is not to be booted until somebody asks for that. */
	bool left_down;
	/* The driver is letting go of the card: no more boots. */
	bool stopped;
	/* How the last boot ended. */
	struct sp_boot_end end;
	/* What the card said in its last boot, kept for whoever asks. */
	struct mutex log_lock;
	size_t log_length;
	char log[SP_BOOT_LOG_SIZE];
};

/* Get ready to boot the card whose registers are at @registers, if it is
 * one that boots from its host, and have what it says read in the debugfs
 * directory @debugfs, as `boot_log`. Nothing is asked of the card yet. A
 * boot has the card reset by @reset, which may sleep, and which does it with
 * sp_boot_reset_card().
 */
void sp_boot_init(struct sp_boot *boot, struct device *dev,
		  void __iomem *registers, struct dentry *debugfs,
		  void (*reset)(struct sp_boot *boot));

/* Reset the card. What it did before that is no news, and it interrupts for
 * nothing until it is told to.
 */
void sp_boot_reset_card(struct sp_boot *boot);

/* Take what the card's interrupt says of a boot: for its handler. */
void sp_boot_interrupt(struct sp_boot *boot);

/* Boot the card if its firmware does not run yet, as the driver takes it over,
 * and hear of it from then on if it starts again by itself.
 */
void sp_boot_take_over(struct sp_boot *boot);

/* Boot the card from the start, unless that is under way already. */
void sp_boot_begin(struct sp_boot *boot);

/* The card has died and been reset: boot it @again, from the start if it was in
 * the middle of a boot, or leave it down until sp_boot_begin().
 */
void sp_boot_after_a_death(struct sp_boot *boot, bool again);

/* Wait until the card's firmware runs, booting the card if nothing has since
 * it was reset. Returns 0, or why its last boot failed, or -ERESTARTSYS.
 */
int sp_boot_wait(struct sp_boot *boot);

/* How the card's last boot ended. */
struct sp_boot_end sp_boot_last(struct sp_boot *boot);

/* End the boot under way, if there is one, and start no more. */
void sp_boot_stop(struct sp_boot *boot);

#endif /* SOCPUPPET_BOOT_H_ */
