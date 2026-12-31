/*
 * The card's errors: what went wrong inside it, and telling the host.
 *
 * Only some cards report their errors: the frontend says whether this one
 * does, and one that does has registers for it, and a log of its memory's
 * errors, that another card has not got. So on any other card nothing here
 * touches them. The link is every card's.
 *
 * What goes wrong comes from four places. The memory's log and the scale-up
 * link are looked at here. The tensor engine's faults are found where its runs
 * are looked at, in runs.c. And the firmware's own are its crashes.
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
/* The link as it was last seen, down until it has come up, and whether it has
 * gone down since that was last reported, and from which of the switch's
 * ports. */
static struct scale_up_port_link link;
static bool link_went_down;
static uint32_t link_was_on;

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

/*
 * Puts the record that is at CARD_EVENT_AT in the event ring. Returns false
 * if the host does not have it: there is no ring, or no room in it.
 */
static bool post_the_record(void)
{
	/* A ring of one slot can hold nothing, since one is always empty. Once
	 * the host has disabled the ring nothing more is written to it: the
	 * host is waiting for the firmware to let go. */
	if (events.slots < 2 || (accelerator_frontend_events_happened(card_frontend) &
				 ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED) != 0) {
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
	       accelerator_frontend_set_event_tail(card_frontend, next);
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

/*
 * Reports an error: its source and its severity, ACCELERATOR_EVENT_SOURCE_*
 * and _SEVERITY_*, where it is, in the source's own terms, and whose work it
 * hit, or NULL if it was nobody's. Returns only if it is not FATAL.
 */
static void report(uint32_t source, uint32_t severity, uint32_t where, const struct work *hit)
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
	dying = severity == ACCELERATOR_EVENT_SEVERITY_FATAL;

	uint32_t sequence = accelerator_frontend_report(card_frontend, source, severity, where);
	uintptr_t at = CARD_EVENT_AT;

	untold = true;
	memset((void *)at, 0, ACCELERATOR_EVENT_SIZE);
	put_word(at, ACCELERATOR_EVENT_SEQUENCE, sequence);
	put_word(at, ACCELERATOR_EVENT_SOURCE, source);
	put_word(at, ACCELERATOR_EVENT_SEVERITY, severity);
	put_word(at, ACCELERATOR_EVENT_WHERE, where);
	if (hit != NULL) {
		put_word(at, ACCELERATOR_EVENT_CHANNEL,
			 ACCELERATOR_EVENT_CHANNEL_HIT | hit->channel);
		put_word(at, ACCELERATOR_EVENT_REQUEST, hit->request);
		put_word(at, ACCELERATOR_EVENT_ENGINE, hit->engine);
	}
	if (!post_the_record()) {
		accelerator_frontend_say_unrecorded(card_frontend);
	}
	untold = false;
	if (dying) {
		stop();
	}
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

bool errors_watch_the_link(void)
{
	struct scale_up_port_link now;

	if (scale_up_port_take_change(card_port, &now)) {
		/* One that was up, and has changed, went down, though it may be
		 * up again. One that was down may only have failed to train. */
		if (link.up) {
			link_went_down = true;
			runs_note_that_the_link_went_down();
			link_was_on = link.far_end;
		}
		link = now;
	}
	return link.up;
}

void errors_report_the_link(const struct work *failed)
{
	(void)errors_watch_the_link();
	if (link_went_down && reporting) {
		report(ACCELERATOR_EVENT_SOURCE_LINK, ACCELERATOR_EVENT_SEVERITY_CONTAINED,
		       link_was_on, failed);
	}
	link_went_down = false;
}

void errors_report_the_engine(uint32_t step, const struct work *failed)
{
	if (reporting) {
		report(ACCELERATOR_EVENT_SOURCE_ENGINE, ACCELERATOR_EVENT_SEVERITY_CONTAINED, step,
		       failed);
	}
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
