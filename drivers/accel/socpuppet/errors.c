// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * The errors of a card that reports them: something went wrong inside it, and
 * it noticed.
 *
 * The card counts each error in its registers, by its source, the part of the
 * card it arose in, and by how bad it was. It writes a record of each too, in
 * a ring in the host's memory, the event ring, and interrupts. The driver
 * says each record in the kernel's log, and has the counts in sysfs. The rules
 * are socpuppet's docs/models/card-errors.md, "What the host's driver has to
 * do".
 *
 * The count is the truth, and the record is the story: a card that has more
 * errors than the ring has room for goes on, and counts those it has no record
 * of. So nothing here is ever counted by adding records up.
 *
 * The record of an engine's crash may have a dump with it, which the card writes
 * behind the ring, and which goes to the kernel's collector: see
 * docs/models/card-crashes.md, "What the host's driver has to do".
 *
 * All that waits here waits for the card, so the interrupt's handler is a
 * thread, and what it shares with the others is guarded by a mutex.
 */

#include <linux/bitfield.h>
#include <linux/build_bug.h>
#include <linux/cleanup.h>
#include <linux/devcoredump.h>
#include <linux/dma-mapping.h>
#include <linux/iopoll.h>
#include <linux/kernel.h>
#include <linux/ratelimit.h>
#include <linux/vmalloc.h>

#include <drm/drm_managed.h>

#include <socpuppet/regs/accelerator_dump.h>
#include <socpuppet/regs/accelerator_event.h>
#include <socpuppet/regs/accelerator_rings.h>

#include "errors.h"
#include "telemetry.h"

/* How many records the ring has slots for: one is always empty. */
#define SP_EVENT_SLOTS		32
#define SP_EVENT_WORDS		(ACCELERATOR_EVENT_SIZE / sizeof(__le32))
/* How many bytes those take, and how many more there are for a crash dump. */
#define SP_RING_SIZE		(SP_EVENT_SLOTS * ACCELERATOR_EVENT_SIZE)
#define SP_ROOM_SIZE		ACCELERATOR_DUMP_LENGTH_MOST
/* How long the driver waits for a card that has nothing else to do to take to
 * the ring, or let go of it, and how often it looks.
 */
#define SP_EVENT_PATIENCE_US	(1 * USEC_PER_SEC)
#define SP_EVENT_LOOK_US	100
/* How many times a card may die, with no request answered in between, before
 * it is left alone.
 */
#define SP_MOST_DEATHS		3
/* Room for a line about a record. */
#define SP_LINE			256

/* The card's own names. */
static const char * const sp_sources[] = {
	[ACCELERATOR_EVENT_SOURCE_NONE] = "NONE",
	[ACCELERATOR_EVENT_SOURCE_MEMORY] = "MEMORY",
	[ACCELERATOR_EVENT_SOURCE_LINK] = "LINK",
	[ACCELERATOR_EVENT_SOURCE_ENGINE] = "ENGINE",
	[ACCELERATOR_EVENT_SOURCE_FIRMWARE] = "FIRMWARE",
	[ACCELERATOR_EVENT_SOURCE_SENSOR] = "SENSOR",
};

/* What each severity is called, and how loudly the log says it. */
static const struct {
	const char *name;
	const char *level;
} sp_severities[SP_SEVERITIES] = {
	[SP_CORRECTED] = { "CORRECTED", KERN_WARNING },
	[SP_CONTAINED] = { "CONTAINED", KERN_ERR },
	[SP_FATAL] = { "FATAL", KERN_CRIT },
};

/* A record numbers the severities from 1, in the same order. */
static_assert(SP_CORRECTED + 1 == ACCELERATOR_EVENT_SEVERITY_CORRECTED);
static_assert(SP_CONTAINED + 1 == ACCELERATOR_EVENT_SEVERITY_CONTAINED);
static_assert(SP_FATAL + 1 == ACCELERATOR_EVENT_SEVERITY_FATAL);
/* And so does a source's block of counts, a word for each. */
static_assert(SP_CORRECTED * sizeof(u32) == ACCELERATOR_RINGS_ERRORS_CORRECTED);
static_assert(SP_CONTAINED * sizeof(u32) == ACCELERATOR_RINGS_ERRORS_CONTAINED);
static_assert(SP_FATAL * sizeof(u32) == ACCELERATOR_RINGS_ERRORS_FATAL);

/* The card's first page has a block for each source but SENSOR, which comes after
 * those and whose counts are in the telemetry page.
 */
static_assert(ACCELERATOR_EVENT_SOURCE_SENSOR - 1 ==
	      ACCELERATOR_RINGS_ERRORS_COUNT);

static u32 sp_errors_get(struct sp_errors *errors, unsigned int reg)
{
	return ioread32(errors->registers + reg);
}

static void sp_errors_set(struct sp_errors *errors, unsigned int reg, u32 value)
{
	iowrite32(value, errors->registers + reg);
}

static bool sp_errors_is_enabled(struct sp_errors *errors)
{
	return sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_CONTROL) &
	       ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE;
}

/* An error from here on has a record to be read, or is lost. */
static void sp_errors_start_from_here(struct sp_errors *errors)
{
	errors->seen_to = sp_errors_get(errors, ACCELERATOR_RINGS_ERROR_SEQUENCE) -
			  sp_errors_get(errors, ACCELERATOR_RINGS_EVENTS_LOST);
}

/* Go on with a card whose counts and numbers start from nothing. */
static void sp_errors_start_again(struct sp_errors *errors)
{
	unsigned int i;

	for (i = 0; i < SP_ERROR_COUNTS; i++) {
		errors->before[i] += errors->counts[i];
		errors->counts[i] = 0;
	}
	errors->set_up = false;
	errors->head = 0;
	errors->last = 0;
	errors->seen_to = 0;
	errors->lost = 0;
}

/*
 * Look whether somebody else has reset the card, which nothing tells the
 * driver: then the card has forgotten the ring, or its numbers are lower than
 * they were. Disabling it forgets nothing. What the card had since the driver
 * last looked is lost.
 */
static void sp_errors_notice_a_reset(struct sp_errors *errors)
{
	lockdep_assert_held(&errors->lock);
	if (errors->set_up ?
	    sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_SLOTS) != SP_EVENT_SLOTS :
	    sp_errors_get(errors, ACCELERATOR_RINGS_ERROR_SEQUENCE) < errors->last)
		sp_errors_start_again(errors);
}

/* Whether count @i is of SENSOR, which comes after every source that has a block. */
static bool sp_errors_is_of_a_sensor(unsigned int i)
{
	return i / SP_SEVERITIES == ACCELERATOR_RINGS_ERRORS_COUNT;
}

static u32 sp_errors_read_count(struct sp_errors *errors, unsigned int i)
{
	unsigned int severity = i % SP_SEVERITIES;

	if (sp_errors_is_of_a_sensor(i))
		return sp_telemetry_errors(errors->telemetry, severity);
	return sp_errors_get(errors,
			     ACCELERATOR_RINGS_ERRORS +
			     i / SP_SEVERITIES * ACCELERATOR_RINGS_ERRORS_STRIDE +
			     severity * sizeof(u32));
}

static void sp_errors_read_counts(struct sp_errors *errors)
{
	unsigned int i;

	sp_errors_notice_a_reset(errors);
	for (i = 0; i < SP_ERROR_COUNTS; i++)
		errors->counts[i] = sp_errors_read_count(errors, i);
}

/* Say in @line where in @source an error was, in the source's own terms. */
static int sp_errors_say_where(char *line, size_t size, u32 source, u32 where)
{
	if (where == ACCELERATOR_EVENT_WHERE_UNKNOWN)
		return scnprintf(line, size, "nobody knows where");
	switch (source) {
	case ACCELERATOR_EVENT_SOURCE_MEMORY:
		return scnprintf(line, size, "at %#x", where);
	case ACCELERATOR_EVENT_SOURCE_LINK:
		return scnprintf(line, size, "the switch's port %u", where);
	case ACCELERATOR_EVENT_SOURCE_ENGINE:
		return scnprintf(line, size, "step %u", where);
	case ACCELERATOR_EVENT_SOURCE_FIRMWARE:
		if (!where)
			return scnprintf(line, size,
					 "which hung, and its watchdog bit");
		return scnprintf(line, size, "its reason %u", where);
	default:
		return scnprintf(line, size, "at %u", where);
	}
}

static const char * const sp_crashes[] = {
	[ACCELERATOR_EVENT_ENGINE_CRASH_HUNG] = "hung",
	[ACCELERATOR_EVENT_ENGINE_CRASH_DEAF] = "was deaf",
	[ACCELERATOR_EVENT_ENGINE_CRASH_TRAPPED] = "trapped",
	[ACCELERATOR_EVENT_ENGINE_CRASH_NONSENSE] = "made no sense",
};

/* Say in @line that @engine crashed, how, which is @crash, and at which step. */
static int sp_errors_say_crash(char *line, size_t size, u32 engine, u32 crash,
			       u32 step)
{
	int n = scnprintf(line, size, "engine %u ", engine);

	if (crash == ACCELERATOR_EVENT_ENGINE_CRASH_RETIRED)
		return n + scnprintf(line + n, size - n,
				     "did not come back from its reset, and is used no more");
	if (crash < ARRAY_SIZE(sp_crashes))
		n += scnprintf(line + n, size - n, "%s", sp_crashes[crash]);
	else
		n += scnprintf(line + n, size - n, "crashed (reason %u)", crash);
	if (step == ACCELERATOR_EVENT_WHERE_UNKNOWN)
		return n + scnprintf(line + n, size - n,
				     " at a step it could not say");
	return n + scnprintf(line + n, size - n, " at step %u", step);
}

static const char *sp_errors_source(u32 source)
{
	return source < ARRAY_SIZE(sp_sources) ? sp_sources[source] :
						 "an unknown source";
}

/* Let the card write a crash dump behind the ring. */
static void sp_errors_hand_over_the_room(struct sp_errors *errors)
{
	lockdep_assert_held(&errors->lock);
	/* Somebody else may have reset the card, and to write ENABLE now would
	 * enable a ring that is nowhere.
	 */
	errors->has_given_room = sp_errors_is_enabled(errors);
	if (errors->has_given_room)
		sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_CONTROL,
			      ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE |
			      ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM);
}

/* How many bytes of crash dump the card says go with @record. That is not to be
 * trusted. None do if the card has been given no room.
 */
static u32 sp_errors_dump_length(struct sp_errors *errors, const __le32 *record)
{
	if (!errors->has_given_room ||
	    le32_to_cpu(record[ACCELERATOR_EVENT_SOURCE / sizeof(__le32)]) !=
	    ACCELERATOR_EVENT_SOURCE_ENGINE)
		return 0;
	return le32_to_cpu(record[ACCELERATOR_EVENT_DUMP / sizeof(__le32)]);
}

/* Copy the @length bytes of a crash dump, and let the card write the next. It is
 * NULL if there is no memory for a copy, which the kernel's log says by itself.
 */
static void *sp_errors_take_dump(struct sp_errors *errors, size_t length)
{
	void *dump = vmalloc(length);

	if (dump)
		memcpy(dump, (void *)errors->ring + SP_RING_SIZE, length);
	sp_errors_hand_over_the_room(errors);
	return dump;
}

/* Give the kernel's log a line about the error that @record is of, whose crash
 * dump has @dump_length bytes, as the card says.
 */
static void sp_errors_log(struct sp_errors *errors, const __le32 *record,
			  u32 dump_length)
{
	u32 sequence = le32_to_cpu(record[ACCELERATOR_EVENT_SEQUENCE / sizeof(__le32)]);
	u32 source = le32_to_cpu(record[ACCELERATOR_EVENT_SOURCE / sizeof(__le32)]);
	u32 severity = le32_to_cpu(record[ACCELERATOR_EVENT_SEVERITY / sizeof(__le32)]) - 1;
	u32 where = le32_to_cpu(record[ACCELERATOR_EVENT_WHERE / sizeof(__le32)]);
	u32 channel = le32_to_cpu(record[ACCELERATOR_EVENT_CHANNEL / sizeof(__le32)]);
	u32 request = le32_to_cpu(record[ACCELERATOR_EVENT_REQUEST / sizeof(__le32)]);
	u32 engine = le32_to_cpu(record[ACCELERATOR_EVENT_ENGINE / sizeof(__le32)]);
	u32 reading = le32_to_cpu(record[ACCELERATOR_EVENT_READING / sizeof(__le32)]);
	u32 crash = source == ACCELERATOR_EVENT_SOURCE_ENGINE ?
			    FIELD_GET(ACCELERATOR_EVENT_ENGINE_CRASH_MASK, engine) :
			    ACCELERATOR_EVENT_ENGINE_CRASH_NONE;
	u32 missed = sequence - errors->last - 1;
	char line[SP_LINE];
	int n;

	errors->last = sequence;
	/* A severity of a card's that the driver does not know is the worst. */
	if (severity >= SP_SEVERITIES)
		severity = SP_FATAL;
	/* Whoever waits for an alarm is woken though the log leaves it out. */
	if (source == ACCELERATOR_EVENT_SOURCE_SENSOR)
		sp_telemetry_wake(errors->telemetry, where, severity, reading);
	if (!__ratelimit(&errors->logged[severity]))
		return;
	if (source == ACCELERATOR_EVENT_SOURCE_SENSOR)
		n = sp_telemetry_say(errors->telemetry, line, sizeof(line),
				     where, severity, reading);
	else if (crash != ACCELERATOR_EVENT_ENGINE_CRASH_NONE)
		n = sp_errors_say_crash(line, sizeof(line),
					FIELD_GET(ACCELERATOR_EVENT_ENGINE_NUMBER_MASK,
						  engine),
					crash, where);
	else
		n = sp_errors_say_where(line, sizeof(line), source, where);
	if (channel & ACCELERATOR_EVENT_CHANNEL_HIT)
		n += scnprintf(line + n, sizeof(line) - n, ", hit channel %u",
			       FIELD_GET(ACCELERATOR_EVENT_CHANNEL_NUMBER_MASK,
					 channel));
	if (request)
		n += scnprintf(line + n, sizeof(line) - n,
			       ", failed request %u", request);
	/* The word says nothing of any other error, and a crash's line has it. */
	if (crash == ACCELERATOR_EVENT_ENGINE_CRASH_NONE &&
	    (source == ACCELERATOR_EVENT_SOURCE_ENGINE || request))
		n += scnprintf(line + n, sizeof(line) - n, " on engine %u",
			       FIELD_GET(ACCELERATOR_EVENT_ENGINE_NUMBER_MASK,
					 engine));
	/* Its length and no more: what is in it is a user's. */
	if (dump_length)
		n += scnprintf(line + n, sizeof(line) - n,
			       "; its dump has %u bytes", dump_length);
	if (dump_length > SP_ROOM_SIZE)
		n += scnprintf(line + n, sizeof(line) - n,
			       ", it says, and there is room for %u",
			       SP_ROOM_SIZE);
	if (missed)
		scnprintf(line + n, sizeof(line) - n,
			  " (%u before it have no record)", missed);
	dev_printk(sp_severities[severity].level, errors->dev,
		   "error %u: %s %s, %s\n", sequence,
		   sp_errors_source(source), sp_severities[severity].name, line);
}

/* See to the error that @record is of. */
static void sp_errors_see_to(struct sp_errors *errors, const __le32 *record)
{
	u32 says = sp_errors_dump_length(errors, record);
	size_t length = min(says, SP_ROOM_SIZE);
	void *dump = NULL;

	if (length)
		dump = sp_errors_take_dump(errors, length);
	sp_errors_log(errors, record, says);
	/* The collector frees it, be it at once: it keeps one for each card. */
	if (dump)
		dev_coredumpv(errors->dev, dump, length, GFP_KERNEL);
}

/* Say so if there are errors with no record that there were not. */
static void sp_errors_log_the_lost(struct sp_errors *errors)
{
	u32 lost = sp_errors_get(errors, ACCELERATOR_RINGS_EVENTS_LOST);

	if (lost == errors->lost)
		return;
	errors->lost = lost;
	if (__ratelimit(&errors->logged[SP_CORRECTED]))
		dev_warn(errors->dev,
			 "errors with no record since the card was last reset: %u. They are counted all the same\n",
			 lost);
}

/* Whether the ring has a slot @tail: a card's word is not taken for where to
 * read. Say so in the log if it has not, once until it has.
 */
static bool sp_errors_is_a_slot(struct sp_errors *errors, u32 tail)
{
	bool is_a_slot = tail < SP_EVENT_SLOTS;

	if (!is_a_slot && !errors->has_a_bad_tail)
		dev_err(errors->dev,
			"the card has its event ring's tail at %u, and the ring has %u slots: no record is read until the tail is one of them\n",
			tail, SP_EVENT_SLOTS);
	errors->has_a_bad_tail = !is_a_slot;
	return is_a_slot;
}

bool sp_errors_read_records(struct sp_errors *errors)
{
	bool is_a_slot;
	u32 tail;

	if (!errors->reported)
		return false;
	tail = sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_TAIL);
	is_a_slot = sp_errors_is_a_slot(errors, tail);
	/* After the tail, which would be a new card's otherwise, and the ring's
	 * old records news.
	 */
	sp_errors_notice_a_reset(errors);
	if (errors->set_up && is_a_slot) {
		while (errors->head != tail) {
			sp_errors_see_to(errors,
					 errors->ring + errors->head * SP_EVENT_WORDS);
			errors->seen_to++;
			errors->head = (errors->head + 1) % SP_EVENT_SLOTS;
		}
	}
	/* Even if there was none: a card that died without a record waits for
	 * this, which acknowledges its interrupt.
	 */
	sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_HEAD, errors->head);
	sp_errors_log_the_lost(errors);
	return errors->set_up && is_a_slot &&
	       sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_TAIL) != errors->head;
}

/* Whether each error the card has had has been seen to, or has no record. */
static bool sp_errors_are_all_seen_to(struct sp_errors *errors)
{
	sp_errors_read_records(errors);
	return errors->seen_to + errors->lost >=
	       sp_errors_get(errors, ACCELERATOR_RINGS_ERROR_SEQUENCE);
}

bool sp_errors_find_a_death(struct sp_errors *errors, unsigned long answers)
{
	char where[SP_LINE];
	bool is_so;

	lockdep_assert_held(&errors->lock);
	if (!errors->reported || errors->given_up)
		return false;
	errors->death.source = sp_errors_get(errors, ACCELERATOR_RINGS_FATAL);
	if (!errors->death.source)
		return false;
	errors->death.where = sp_errors_get(errors, ACCELERATOR_RINGS_FATAL_WHERE);
	/* The card says that it has died a moment before its last record, if
	 * it has a ring to write one in.
	 */
	if (sp_errors_is_enabled(errors))
		read_poll_timeout(sp_errors_are_all_seen_to, is_so, is_so,
				  SP_EVENT_LOOK_US, SP_EVENT_PATIENCE_US, false,
				  errors);
	if (answers != errors->answers)
		errors->deaths = 0;
	errors->answers = answers;
	errors->deaths++;
	errors->given_up = errors->deaths == SP_MOST_DEATHS;
	sp_errors_say_where(where, sizeof(where), errors->death.source,
			    errors->death.where);
	dev_crit(errors->dev,
		 "the card died: %s, %s. It is reset, and its users' programs are gone\n",
		 sp_errors_source(errors->death.source), where);
	if (errors->given_up)
		dev_crit(errors->dev,
			 "it has died %u times running without answering a request: it stays down until its RESET is asked for\n",
			 errors->deaths);
	return true;
}

int sp_errors_forget_a_death(struct sp_errors *errors, struct sp_death *death)
{
	guard(mutex)(&errors->lock);
	*death = errors->given_up ? errors->death : (struct sp_death){ };
	return errors->given_up ? -ENOTRECOVERABLE : 0;
}

void sp_errors_hope_again(struct sp_errors *errors)
{
	guard(mutex)(&errors->lock);
	errors->deaths = 0;
	errors->given_up = false;
}

void sp_errors_keep(struct sp_errors *errors)
{
	lockdep_assert_held(&errors->lock);
	if (!errors->reported)
		return;
	sp_errors_read_records(errors);
	sp_errors_read_counts(errors);
	sp_errors_start_again(errors);
}

/* Whether the card is done with the ring, or never will be, having died. */
static bool sp_errors_is_let_go_or_dead(struct sp_errors *errors)
{
	return !(sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_STATUS) &
		 ACCELERATOR_RINGS_EVENT_STATUS_RELEASING) ||
	       sp_errors_get(errors, ACCELERATOR_RINGS_FATAL);
}

/* Whether the card writes records, or never will, having died. */
static bool sp_errors_is_ready_or_dead(struct sp_errors *errors)
{
	return sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_STATUS) &
		       ACCELERATOR_RINGS_EVENT_STATUS_READY ||
	       sp_errors_get(errors, ACCELERATOR_RINGS_FATAL);
}

void sp_errors_enable(struct sp_errors *errors)
{
	bool is_so;

	if (!errors->reported)
		return;
	guard(mutex)(&errors->lock);
	/* The last of the ring before, if there was one. */
	sp_errors_read_records(errors);
	if (sp_errors_is_enabled(errors))
		return;
	/* The card has let go of the ring before: it was not ready otherwise. */
	errors->head = 0;
	sp_errors_start_from_here(errors);
	sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_BASE_LOW,
		      lower_32_bits(errors->ring_dma));
	sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_BASE_HIGH,
		      upper_32_bits(errors->ring_dma));
	sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_SLOTS, SP_EVENT_SLOTS);
	sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_CONTROL,
		      ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);
	errors->set_up = true;
	errors->has_given_room = false;
	if (read_poll_timeout(sp_errors_is_ready_or_dead, is_so, is_so,
			      SP_EVENT_LOOK_US, SP_EVENT_PATIENCE_US, false,
			      errors))
		dev_warn(errors->dev,
			 "the card has not taken to its event ring yet: until it does, there are no records of its errors\n");
}

bool sp_errors_has_room(struct sp_errors *errors)
{
	return errors->reported && errors->has_room;
}

void sp_errors_give_room(struct sp_errors *errors)
{
	guard(mutex)(&errors->lock);
	sp_errors_notice_a_reset(errors);
	/* There may be a dump in it that has not been read. */
	if (!errors->has_given_room)
		sp_errors_hand_over_the_room(errors);
}

void sp_errors_disable(struct sp_errors *errors)
{
	if (!errors->reported)
		return;
	guard(mutex)(&errors->lock);
	sp_errors_read_records(errors);
	sp_errors_set(errors, ACCELERATOR_RINGS_EVENT_CONTROL, 0);
}

bool sp_errors_let_go(struct sp_errors *errors)
{
	bool is_so;

	if (!errors->reported)
		return true;
	sp_errors_disable(errors);
	return !read_poll_timeout(sp_errors_is_let_go_or_dead, is_so, is_so,
				  SP_EVENT_LOOK_US, SP_EVENT_PATIENCE_US, false,
				  errors) &&
	       !sp_errors_get(errors, ACCELERATOR_RINGS_FATAL);
}

unsigned int sp_errors_vector(struct sp_errors *errors)
{
	return sp_errors_get(errors, ACCELERATOR_RINGS_EVENT_VECTOR);
}

void sp_errors_do_without(struct sp_errors *errors)
{
	dev_warn(errors->dev,
		 "there is no interrupt for the card's errors: they are not looked at\n");
	errors->reported = false;
}

int sp_errors_init(struct sp_errors *errors, struct drm_device *drm,
		   void __iomem *registers, struct sp_telemetry *telemetry)
{
	unsigned int i;
	int ret;

	errors->dev = drm->dev;
	errors->registers = registers;
	errors->telemetry = telemetry;
	ret = drmm_mutex_init(drm, &errors->lock);
	if (ret)
		return ret;
	errors->reported = sp_errors_get(errors, ACCELERATOR_RINGS_STATUS) &
			   ACCELERATOR_RINGS_STATUS_ERRORS;
	if (!errors->reported)
		return 0;
	for (i = 0; i < SP_SEVERITIES; i++)
		ratelimit_default_init(&errors->logged[i]);
	/* Whoever had the card before was told of what it has had. */
	errors->last = sp_errors_get(errors, ACCELERATOR_RINGS_ERROR_SEQUENCE);
	errors->lost = sp_errors_get(errors, ACCELERATOR_RINGS_EVENTS_LOST);
	sp_errors_start_from_here(errors);
	/* A dump is for the kernel's collector alone, which a kernel may be built
	 * without. And a card does without dumps sooner than without its ring.
	 */
	if (IS_ENABLED(CONFIG_DEV_COREDUMP))
		errors->ring = dmam_alloc_coherent(drm->dev,
						   SP_RING_SIZE + SP_ROOM_SIZE,
						   &errors->ring_dma,
						   GFP_KERNEL | __GFP_NOWARN);
	errors->has_room = errors->ring;
	if (!errors->ring)
		errors->ring = dmam_alloc_coherent(drm->dev, SP_RING_SIZE,
						   &errors->ring_dma, GFP_KERNEL);
	return errors->ring ? 0 : -ENOMEM;
}

/*
 * The counts, in sysfs: a file for each, with one number in it. `errors` has
 * them since the card was last reset, as its registers do, and `errors_total`
 * for as long as this driver has had the card.
 */
static unsigned int sp_errors_count_of(struct device_attribute *attr)
{
	struct dev_ext_attribute *file =
		container_of(attr, struct dev_ext_attribute, attr);

	return (unsigned long)file->var;
}

static ssize_t sp_errors_count_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct sp_errors *errors = sp_errors_of(dev);

	guard(mutex)(&errors->lock);
	sp_errors_read_counts(errors);
	return sysfs_emit(buf, "%u\n", errors->counts[sp_errors_count_of(attr)]);
}

static ssize_t sp_errors_total_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct sp_errors *errors = sp_errors_of(dev);
	unsigned int which = sp_errors_count_of(attr);

	guard(mutex)(&errors->lock);
	sp_errors_read_counts(errors);
	return sysfs_emit(buf, "%llu\n",
			  errors->before[which] + errors->counts[which]);
}

static ssize_t without_record_show(struct device *dev,
				   struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "%u\n",
			  sp_errors_get(sp_errors_of(dev),
					ACCELERATOR_RINGS_EVENTS_LOST));
}
static DEVICE_ATTR_RO(without_record);

/* The file @_name of a count, which @_show gives. */
#define SP_COUNT_FILE(_prefix, _name, _show, _source, _severity)	\
	static struct dev_ext_attribute _prefix##_name = {		\
		.attr = __ATTR(_name, 0444, _show, NULL),		\
		.var = (void *)(unsigned long)				\
			((ACCELERATOR_EVENT_SOURCE_##_source - 1) *	\
				 SP_SEVERITIES + SP_##_severity),	\
	}

#define SP_COUNT(_name, _source, _severity) \
	SP_COUNT_FILE(sp_count_, _name, sp_errors_count_show, _source, _severity)
SP_COUNT(memory_corrected, MEMORY, CORRECTED);
SP_COUNT(memory_contained, MEMORY, CONTAINED);
SP_COUNT(memory_fatal, MEMORY, FATAL);
SP_COUNT(link_corrected, LINK, CORRECTED);
SP_COUNT(link_contained, LINK, CONTAINED);
SP_COUNT(link_fatal, LINK, FATAL);
SP_COUNT(engine_corrected, ENGINE, CORRECTED);
SP_COUNT(engine_contained, ENGINE, CONTAINED);
SP_COUNT(engine_fatal, ENGINE, FATAL);
SP_COUNT(firmware_corrected, FIRMWARE, CORRECTED);
SP_COUNT(firmware_contained, FIRMWARE, CONTAINED);
SP_COUNT(firmware_fatal, FIRMWARE, FATAL);
SP_COUNT(sensor_corrected, SENSOR, CORRECTED);
SP_COUNT(sensor_contained, SENSOR, CONTAINED);
SP_COUNT(sensor_fatal, SENSOR, FATAL);

#define SP_TOTAL(_name, _source, _severity) \
	SP_COUNT_FILE(sp_total_, _name, sp_errors_total_show, _source, _severity)
SP_TOTAL(memory_corrected, MEMORY, CORRECTED);
SP_TOTAL(memory_contained, MEMORY, CONTAINED);
SP_TOTAL(memory_fatal, MEMORY, FATAL);
SP_TOTAL(link_corrected, LINK, CORRECTED);
SP_TOTAL(link_contained, LINK, CONTAINED);
SP_TOTAL(link_fatal, LINK, FATAL);
SP_TOTAL(engine_corrected, ENGINE, CORRECTED);
SP_TOTAL(engine_contained, ENGINE, CONTAINED);
SP_TOTAL(engine_fatal, ENGINE, FATAL);
SP_TOTAL(firmware_corrected, FIRMWARE, CORRECTED);
SP_TOTAL(firmware_contained, FIRMWARE, CONTAINED);
SP_TOTAL(firmware_fatal, FIRMWARE, FATAL);
SP_TOTAL(sensor_corrected, SENSOR, CORRECTED);
SP_TOTAL(sensor_contained, SENSOR, CONTAINED);
SP_TOTAL(sensor_fatal, SENSOR, FATAL);

/* In the order of the counts, which sp_errors_attr_visible() goes by. */
static struct attribute *sp_count_files[] = {
	&sp_count_memory_corrected.attr.attr,
	&sp_count_memory_contained.attr.attr,
	&sp_count_memory_fatal.attr.attr,
	&sp_count_link_corrected.attr.attr,
	&sp_count_link_contained.attr.attr,
	&sp_count_link_fatal.attr.attr,
	&sp_count_engine_corrected.attr.attr,
	&sp_count_engine_contained.attr.attr,
	&sp_count_engine_fatal.attr.attr,
	&sp_count_firmware_corrected.attr.attr,
	&sp_count_firmware_contained.attr.attr,
	&sp_count_firmware_fatal.attr.attr,
	&sp_count_sensor_corrected.attr.attr,
	&sp_count_sensor_contained.attr.attr,
	&sp_count_sensor_fatal.attr.attr,
	&dev_attr_without_record.attr,
	NULL,
};

static struct attribute *sp_total_files[] = {
	&sp_total_memory_corrected.attr.attr,
	&sp_total_memory_contained.attr.attr,
	&sp_total_memory_fatal.attr.attr,
	&sp_total_link_corrected.attr.attr,
	&sp_total_link_contained.attr.attr,
	&sp_total_link_fatal.attr.attr,
	&sp_total_engine_corrected.attr.attr,
	&sp_total_engine_contained.attr.attr,
	&sp_total_engine_fatal.attr.attr,
	&sp_total_firmware_corrected.attr.attr,
	&sp_total_firmware_contained.attr.attr,
	&sp_total_firmware_fatal.attr.attr,
	&sp_total_sensor_corrected.attr.attr,
	&sp_total_sensor_contained.attr.attr,
	&sp_total_sensor_fatal.attr.attr,
	NULL,
};

/* A card that does not report its errors has neither directory. */
static bool sp_errors_group_visible(struct kobject *kobj)
{
	return sp_errors_of(kobj_to_dev(kobj))->reported;
}

/* Nor has one with no telemetry page any count of its sensors' errors. */
static umode_t sp_errors_attr_visible(struct kobject *kobj,
				      struct attribute *attr, int n)
{
	if (sp_errors_is_of_a_sensor(n) &&
	    !sp_telemetry_is_there(sp_errors_of(kobj_to_dev(kobj))->telemetry))
		return 0;
	return attr->mode;
}

DEFINE_SYSFS_GROUP_VISIBLE(sp_errors);

static const struct attribute_group sp_count_group = {
	.name = "errors",
	.attrs = sp_count_files,
	.is_visible = SYSFS_GROUP_VISIBLE(sp_errors),
};

static const struct attribute_group sp_total_group = {
	.name = "errors_total",
	.attrs = sp_total_files,
	.is_visible = SYSFS_GROUP_VISIBLE(sp_errors),
};

const struct attribute_group *sp_errors_groups[] = {
	&sp_count_group,
	&sp_total_group,
	NULL,
};
