/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * The errors a card has had, as it reports them (errors.c), for the card's
 * driver (card.c).
 */

#ifndef SOCPUPPET_ERRORS_H_
#define SOCPUPPET_ERRORS_H_

#include <linux/device.h>
#include <linux/io.h>
#include <linux/mutex.h>
#include <linux/ratelimit_types.h>
#include <linux/sysfs.h>
#include <linux/types.h>

#include <drm/drm_device.h>

#include <socpuppet/regs/accelerator_event.h>

struct sp_telemetry;

/* How bad an error is, in the order the card counts them by. */
enum sp_severity {
	SP_CORRECTED,
	SP_CONTAINED,
	SP_FATAL,
	SP_SEVERITIES,
};

/* What a card died of: an error it could not go on from. */
struct sp_death {
	/* The card's own FATAL, which is not 0, or 0 for no death. */
	u32 source;
	/* And its FATAL_WHERE. */
	u32 where;
};

/* The card has a count for each severity of each source. SENSOR is the last. */
#define SP_ERROR_COUNTS		(ACCELERATOR_EVENT_SOURCE_SENSOR * SP_SEVERITIES)

/*
 * What the driver knows of a card's errors. All of it is errors.c's, but for the
 * lock, which card.c holds as it resets the card, and @death and @given_up,
 * which it reads then. Of a card that does not report them nothing but @reported
 * is ever looked at: every function here does nothing then.
 */
struct sp_errors {
	struct device *dev;
	void __iomem *registers;
	/* What the card's sensors say, for the errors that they make. */
	struct sp_telemetry *telemetry;
	/* Whether the card reports its errors, and interrupts for them. */
	bool reported;
	/* The event ring, where the card writes a record of each. */
	__le32 *ring;
	dma_addr_t ring_dma;
	/* Whether there is room behind the ring for a crash dump. There is none
	 * if the kernel has no collector to hand one to, or had no memory for it.
	 */
	bool has_room;
	/* Guards what follows, and the card's reset. */
	struct mutex lock;
	/* Whether the card has been told where the ring is, and not been reset
	 * since. The ring may be disabled all the same.
	 */
	bool set_up;
	/* Whether the card has been given that room, since the ring was enabled.
	 * Then it is the card's, or has a dump in it whose record is to be read.
	 */
	bool has_given_room;
	/* The slot of the next record. */
	u32 head;
	/* The card has the tail where the ring has no slot, and the log says so. */
	bool has_a_bad_tail;
	/* The number of the last error there is a record of. */
	u32 last;
	/* How many errors since the reset are seen to: their records are read, or
	 * were somebody else's to read. And how many have none, as last read.
	 */
	u32 seen_to;
	u32 lost;
	/* The counts since the reset, as last read, and those of before it. */
	u32 counts[SP_ERROR_COUNTS];
	u64 before[SP_ERROR_COUNTS];
	/* Keep a card that has errors by the thousand from filling the kernel's
	 * log. One a severity: the many do not hide the few.
	 */
	struct ratelimit_state logged[SP_SEVERITIES];
	/* The card's last death, how many times it has died with no request
	 * answered in between, and how many it had answered by then.
	 */
	struct sp_death death;
	unsigned int deaths;
	unsigned long answers;
	/* It has died so too often: it is not brought up any more. */
	bool given_up;
};

/* Get ready for the errors of the card whose registers are at @registers, if
 * it reports any. Nothing is asked of the card yet. Its @telemetry is ready.
 */
int sp_errors_init(struct sp_errors *errors, struct drm_device *drm,
		   void __iomem *registers, struct sp_telemetry *telemetry);

/* The number of the card's vector for its errors, if it reports them. */
unsigned int sp_errors_vector(struct sp_errors *errors);

/* Do without the errors of a card whose interrupt for them is not to be had. */
void sp_errors_do_without(struct sp_errors *errors);

/* Have the card write a record of each error in the ring from now on, once its
 * firmware is ready. It is no matter if it does already. A card that does not
 * take to the ring is said so of in the log, and counts its errors all the
 * same.
 */
void sp_errors_enable(struct sp_errors *errors);

/* Whether there is room for the card to write a crash dump in. */
bool sp_errors_has_room(struct sp_errors *errors);

/*
 * Give the card that room, if its event ring is enabled, for the dump of each
 * crash from now on. It is no matter if it has it already. ⚠️ Its firmware has to
 * know of crash dumps.
 */
void sp_errors_give_room(struct sp_errors *errors);

/* Read the last records, and have the card write no more. */
void sp_errors_disable(struct sp_errors *errors);

/* Disable the ring, and wait for the card to let go of its memory: false if
 * it does not, and then only a reset has it.
 */
bool sp_errors_let_go(struct sp_errors *errors);

/* Log the errors that there are records of, and hand the kernel's collector the
 * crash dump of each that has one. Returns whether more have come
 * meanwhile, which the card does not interrupt for. Called with the lock held.
 */
bool sp_errors_read_records(struct sp_errors *errors);

/*
 * Whether the card has died, and is worth a reset: @errors->death says what it
 * died of then, and the log. The card has answered @answers requests in all.
 * After too many deaths with none in between it is given up, for which it is
 * worth one more, and none after that. Called with the lock held.
 */
bool sp_errors_find_a_death(struct sp_errors *errors, unsigned long answers);

/*
 * Forget @death, a channel's, which is about to be enabled again. The channel
 * of a card that was given up is not to be: -ENOTRECOVERABLE, and @death is the
 * card's last.
 */
int sp_errors_forget_a_death(struct sp_errors *errors, struct sp_death *death);

/* Try a card that was given up again: somebody asks for it. */
void sp_errors_hope_again(struct sp_errors *errors);

/* Read what a reset of the card wipes. Called with the lock held, which is not
 * let go of until the card has been reset.
 */
void sp_errors_keep(struct sp_errors *errors);

/* The files in sysfs that have the counts. */
extern const struct attribute_group *sp_errors_groups[];

/* The errors of the card that is @dev: card.c's to say. */
struct sp_errors *sp_errors_of(struct device *dev);

#endif /* SOCPUPPET_ERRORS_H_ */
