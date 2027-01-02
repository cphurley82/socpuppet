/*
 * The card's errors: what went wrong inside it, and telling the host.
 *
 * Only some cards report their errors: the frontend says whether this one
 * does, and one that does has registers for it, and a log of its memory's
 * errors, that another card has not got. So on any other card nothing here
 * touches them. The link is every card's.
 *
 * What goes wrong comes from five places. The memory's log and the scale-up
 * link are looked at here. The tensor engine's faults are found where its runs
 * are looked at, in runs.c. What a sensor says is held against its limits in
 * sensors.c. And the firmware's own are its crashes.
 *
 * Wherever it comes from, report() has the frontend count it, and
 * then puts a record of it in the event ring, which is the host's, in the
 * host's memory. A FATAL one is the end: the card does nothing more until its
 * host resets it. docs/models/card-errors.md in socpuppet has the whole of it.
 */

#include <stdbool.h>

#include <zephyr/arch/riscv/csr.h>
#include <zephyr/devicetree.h>
#include <zephyr/fatal.h>
#include <zephyr/sys/util.h>
#include <zephyr/toolchain.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/drivers/dma_engine.h>
#include <socpuppet/drivers/memory_error_log.h>
#include <socpuppet/drivers/scale_up_port.h>
#include <socpuppet/regs/accelerator_event.h>

#include "card.h"

BUILD_ASSERT(CARD_EVENT_AT + ACCELERATOR_EVENT_SIZE <= CARD_MEMORY_BASE + CARD_OWN,
	     "A record of an error is outside the firmware's own memory.");

/* The two maps have one numbering, so a number of either is the other's. */
BUILD_ASSERT(ACCELERATOR_EVENT_SOURCE_MEMORY == ACCELERATOR_FRONTEND_REPORT_SOURCE_MEMORY);
BUILD_ASSERT(ACCELERATOR_EVENT_SOURCE_LINK == ACCELERATOR_FRONTEND_REPORT_SOURCE_LINK);
BUILD_ASSERT(ACCELERATOR_EVENT_SOURCE_ENGINE == ACCELERATOR_FRONTEND_REPORT_SOURCE_ENGINE);
BUILD_ASSERT(ACCELERATOR_EVENT_SOURCE_FIRMWARE == ACCELERATOR_FRONTEND_REPORT_SOURCE_FIRMWARE);
BUILD_ASSERT(ACCELERATOR_EVENT_SOURCE_SENSOR == ACCELERATOR_FRONTEND_REPORT_SOURCE_SENSOR);
BUILD_ASSERT(ACCELERATOR_EVENT_SEVERITY_CORRECTED ==
	     ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED);
BUILD_ASSERT(ACCELERATOR_EVENT_SEVERITY_CONTAINED ==
	     ACCELERATOR_FRONTEND_REPORT_SEVERITY_CONTAINED);
BUILD_ASSERT(ACCELERATOR_EVENT_SEVERITY_FATAL == ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL);

static const struct device *const memory_errors = DEVICE_DT_GET_ONE(socpuppet_memory_error_log);

/* Whether this card reports its errors. */
static bool reporting;
/* The host's event ring: of no slots while the host does not have it
 * enabled. */
static struct accelerator_ring events;
/* The link as it was last seen, down until it has come up. */
static struct scale_up_port_link link;

/* Has the loop in main.c look for errors. An interrupt handler calls it. */
static void wake_the_loop(void)
{
	accelerator_frontend_wake(card_frontend);
}

bool errors_are_reported(void)
{
	return reporting;
}

void errors_listen(void)
{
	if (!reporting) {
		return;
	}
	memory_error_log_tell(memory_errors, wake_the_loop);
	scale_up_port_tell(card_port, wake_the_loop);
}

void errors_forget_the_ring(void)
{
	events = (struct accelerator_ring){0};
	/* The room for a dump is behind it, and goes with it. */
	dump_abandon();
}

void errors_hear(void)
{
	uint32_t happened = accelerator_frontend_events_happened(card_frontend);

	if ((happened & ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED) != 0) {
		errors_forget_the_ring();
		/* Last, as for a channel: from here on the host may use the
		 * ring's memory for something else. */
		accelerator_frontend_acknowledge_events(card_frontend,
							ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED);
	}
	if ((happened & ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED) != 0) {
		accelerator_frontend_acknowledge_events(card_frontend,
							ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED);
		accelerator_frontend_get_event_ring(card_frontend, &events);
		accelerator_frontend_say_events_ready(card_frontend);
	}
}

/* Whether the host's event ring may be written to. */
static bool there_is_a_ring(void)
{
	/* A ring of one slot can hold nothing, since one is always empty. Once
	 * the host has disabled the ring nothing more is written to it: the
	 * host is waiting for the firmware to let go. */
	return events.slots >= 2 && (accelerator_frontend_events_happened(card_frontend) &
				     ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED) == 0;
}

/*
 * Puts the record that is at CARD_EVENT_AT in the event ring. If it `has_dump`
 * that is written, and the host has its room back. Returns false if the host does
 * not have the record: there is no ring, or no room in it.
 */
static bool post_the_record(bool has_dump)
{
	if (!there_is_a_ring()) {
		return false;
	}
	uint32_t tail = accelerator_frontend_event_tail(card_frontend);
	uint32_t next = (tail + 1) % events.slots;

	if (next == accelerator_frontend_event_head(card_frontend)) {
		return false;
	}
	return dma_engine_copy_to_host(card_dma,
				       events.base + (uint64_t)tail * ACCELERATOR_EVENT_SIZE,
				       (const void *)CARD_EVENT_AT, ACCELERATOR_EVENT_SIZE) == 0 &&
	       accelerator_frontend_set_event_tail(card_frontend, next, has_dump);
}

/* The end of the card, until its host resets it. */
static FUNC_NORETURN void stop(void)
{
	/* A host that knows that the card is dead has nothing to hear from the
	 * watchdog. One that does not, since the firmware crashed at telling it,
	 * hears it from the watchdog, which is left on. A card that reports no
	 * errors has neither. */
	if (accelerator_frontend_reports_errors(card_frontend) &&
	    accelerator_frontend_has_died(card_frontend)) {
		watchdog_stop();
	}
	/* With no interrupt enabled nothing ends a wfi, which puts the CPU to
	 * sleep. One that was pending would end every one at once. */
	csr_write(mie, 0);
	for (;;) {
		__asm__ volatile("wfi");
	}
}

void errors_start(void)
{
	if (!accelerator_frontend_reports_errors(card_frontend)) {
		return;
	}
	if (accelerator_frontend_has_died(card_frontend)) {
		stop();
	}
	reporting = true;
	watchdog_start();
}

/* An error, as its record has it. */
struct error {
	/* ACCELERATOR_EVENT_SOURCE_* and _SEVERITY_*. */
	uint32_t source;
	uint32_t severity;
	/* Where it is, in the source's own terms. */
	uint32_t where;
	/* Whose work it hit, or NULL if it was nobody's. */
	const struct work *hit;
	/* The engine that it arose in, if it did in one, and how that has crashed,
	 * ACCELERATOR_EVENT_ENGINE_CRASH_*, if it has. */
	uint32_t engine;
	uint32_t engine_crash;
	/* What the sensor said that it arose in, if it did in one. */
	uint32_t reading;
	/* The crash whose dump goes with it, if it is that of one. */
	const struct crash *dump_of;
};

/* Reports `error`. Returns only if it is not FATAL: whether its dump, if it is to
 * have one, is the host's. */
static bool report_error(const struct error *error)
{
	/* Whether an error has been counted, and is neither recorded nor said to
	 * have no record; and whether one that is FATAL has been reported, or
	 * nearly. If either is so already, the firmware has crashed in here. */
	static bool untold;
	static bool dying;

	if (untold) {
		untold = false;
		accelerator_frontend_say_unrecorded(card_frontend);
	}
	if (dying) {
		stop();
	}
	dying = error->severity == ACCELERATOR_EVENT_SEVERITY_FATAL;

	uint32_t sequence = accelerator_frontend_report(card_frontend, error->source,
							error->severity, error->where);
	uint32_t dump = 0;
	uintptr_t at = CARD_EVENT_AT;

	untold = true;
	memset((void *)at, 0, ACCELERATOR_EVENT_SIZE);
	put_word(at, ACCELERATOR_EVENT_SEQUENCE, sequence);
	put_word(at, ACCELERATOR_EVENT_SOURCE, error->source);
	put_word(at, ACCELERATOR_EVENT_SEVERITY, error->severity);
	put_word(at, ACCELERATOR_EVENT_WHERE, error->where);
	if (error->hit != NULL) {
		put_word(at, ACCELERATOR_EVENT_CHANNEL,
			 ACCELERATOR_EVENT_CHANNEL_HIT | error->hit->channel);
		put_word(at, ACCELERATOR_EVENT_REQUEST, error->hit->request);
	}
	put_word(at, ACCELERATOR_EVENT_ENGINE,
		 error->engine | error->engine_crash << ACCELERATOR_EVENT_ENGINE_CRASH_SHIFT);
	if (error->dump_of != NULL) {
		/* Not before, since it has the error's number in it. */
		dump = dump_finish(error->dump_of, sequence);
		put_word(at, ACCELERATOR_EVENT_DUMP, dump);
	} else {
		/* It is the same word. */
		put_word(at, ACCELERATOR_EVENT_READING, error->reading);
	}

	bool is_recorded = post_the_record(dump != 0);

	if (!is_recorded) {
		accelerator_frontend_say_unrecorded(card_frontend);
	}
	untold = false;
	if (dying) {
		stop();
	}
	return is_recorded && dump != 0;
}

/* Reports an error that did not arise in an engine, but may have hit the work on
 * one. What each says is as struct error has it. */
static void report(uint32_t source, uint32_t severity, uint32_t where, const struct work *hit)
{
	const struct error error = {
		.source = source,
		.severity = severity,
		.where = where,
		.hit = hit,
		.engine = hit != NULL ? hit->engine : 0,
	};

	(void)report_error(&error);
}

void errors_look_at_the_memory(void)
{
	struct memory_error error;
	struct memory_errors_lost lost;

	if (!reporting) {
		return;
	}
	while (memory_error_log_take(memory_errors, &error)) {
		if (error.corrected) {
			report(ACCELERATOR_EVENT_SOURCE_MEMORY,
			       ACCELERATOR_EVENT_SEVERITY_CORRECTED, error.address, NULL);
		} else if (error.address < CARD_OWN) {
			report(ACCELERATOR_EVENT_SOURCE_MEMORY, ACCELERATOR_EVENT_SEVERITY_FATAL,
			       error.address, NULL);
		} else {
			struct work hit;
			bool is_a_programs = programs_condemn(error.address, &hit);

			report(ACCELERATOR_EVENT_SOURCE_MEMORY,
			       ACCELERATOR_EVENT_SEVERITY_CONTAINED, error.address,
			       is_a_programs ? &hit : NULL);
		}
	}
	memory_error_log_take_lost(memory_errors, &lost);
	for (; lost.corrected != 0; lost.corrected--) {
		watchdog_feed();
		report(ACCELERATOR_EVENT_SOURCE_MEMORY, ACCELERATOR_EVENT_SEVERITY_CORRECTED,
		       ACCELERATOR_EVENT_WHERE_UNKNOWN, NULL);
	}
	if (lost.uncorrected != 0) {
		/* It could have been the firmware's own memory. One is the end,
		 * however many there were. */
		report(ACCELERATOR_EVENT_SOURCE_MEMORY, ACCELERATOR_EVENT_SEVERITY_FATAL,
		       ACCELERATOR_EVENT_WHERE_UNKNOWN, NULL);
	}
}

void errors_look_at_the_link(void)
{
	const struct scale_up_port_link was = link;

	/* One that was up, and has changed, went down, though it may be up again.
	 * One that was down may only have failed to train. */
	if (!scale_up_port_take_change(card_port, &link) || !was.up) {
		return;
	}
	const struct work *hit = runs_cut_off(link.up);

	if (reporting) {
		report(ACCELERATOR_EVENT_SOURCE_LINK, ACCELERATOR_EVENT_SEVERITY_CONTAINED,
		       was.far_end, hit);
	}
}

void errors_report_the_engine(uint32_t step, const struct work *failed)
{
	if (reporting) {
		report(ACCELERATOR_EVENT_SOURCE_ENGINE, ACCELERATOR_EVENT_SEVERITY_CONTAINED, step,
		       failed);
	}
}

void errors_start_saving(const struct crash *crash)
{
	if (reporting && there_is_a_ring() && accelerator_frontend_has_dump_room(card_frontend)) {
		dump_start(crash, events.base + (uint64_t)events.slots * ACCELERATOR_EVENT_SIZE);
	}
}

bool errors_save_more_of(const struct crash *crash)
{
	return dump_write_a_piece(crash);
}

void errors_report_the_crash(const struct crash *crash)
{
	if (!reporting) {
		return;
	}
	const struct error error = {
		.source = ACCELERATOR_EVENT_SOURCE_ENGINE,
		.severity = ACCELERATOR_EVENT_SEVERITY_CONTAINED,
		.where = crash->step,
		.hit = &crash->work,
		.engine = crash->work.engine,
		.engine_crash = crash->reason,
		.dump_of = crash,
	};

	dump_over(crash, report_error(&error));
}

void errors_report_a_retirement(uint32_t number, bool was_the_last)
{
	if (!reporting) {
		return;
	}
	const struct error error = {
		.source = ACCELERATOR_EVENT_SOURCE_ENGINE,
		.severity = was_the_last ? ACCELERATOR_EVENT_SEVERITY_FATAL
					 : ACCELERATOR_EVENT_SEVERITY_CONTAINED,
		.where = ACCELERATOR_EVENT_WHERE_UNKNOWN,
		.engine = number,
		.engine_crash = ACCELERATOR_EVENT_ENGINE_CRASH_RETIRED,
	};

	(void)report_error(&error);
}

void errors_report_a_sensor(uint32_t number, uint32_t severity, uint32_t reading,
			    const struct work *hit)
{
	if (!reporting) {
		return;
	}
	const struct error error = {
		.source = ACCELERATOR_EVENT_SOURCE_SENSOR,
		.severity = severity,
		.where = number,
		.hit = hit,
		.engine = hit != NULL ? hit->engine : 0,
		.reading = reading,
	};

	(void)report_error(&error);
}

/*
 * Zephyr calls this when the firmware cannot go on: the CPU trapped, an
 * interrupt came that nobody handles, a stack overflowed, or the code said so
 * itself, with k_panic(). What `reason` is, is K_ERR_* in
 * <zephyr/fatal_types.h>. The first of them is 0, and the host is told of a
 * number that is not, so it is told of one more.
 */
void k_sys_fatal_error_handler(unsigned int reason, const struct arch_esf *esf)
{
	ARG_UNUSED(esf);

	/* Asked of the frontend, since the firmware may have got no further than
	 * its first few instructions. */
	if (accelerator_frontend_reports_errors(card_frontend)) {
		report(ACCELERATOR_EVENT_SOURCE_FIRMWARE, ACCELERATOR_EVENT_SEVERITY_FATAL,
		       1 + reason, NULL);
	}
	stop();
}
