/*
 * The frontend of socpuppet's accelerator card, as the card's firmware
 * uses it.
 *
 * The frontend is the hardware between the host and the firmware. The
 * host keeps two rings in its own memory, one of requests and one of
 * responses, and says where they are in the frontend's registers. The
 * firmware reads the requests and writes the responses itself, with the
 * card's DMA engine. The frontend keeps each ring's head and tail, tells
 * the firmware when the host rings the doorbell, and interrupts the host
 * when its response ring goes from empty to not.
 *
 * A pair of rings is a channel. Every card has one, its control channel, and
 * a card may have data channels beside it, one for each of several users.
 *
 * What a firmware does with it, once and then for ever:
 *
 *	accelerator_frontend_say_running(dev);
 *
 *	uint32_t channels = accelerator_frontend_wait(dev, K_FOREVER);
 *
 * and for each channel whose bit is set in `channels`:
 *
 *	uint32_t happened = accelerator_frontend_happened(dev, channel);
 *
 *	if (happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED) {
 *		... forget everything of the channel's from before, or of
 *		every channel's if it is the control channel ...
 *		accelerator_frontend_acknowledge(dev, channel,
 *			ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
 *	}
 *	if (happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED) {
 *		accelerator_frontend_acknowledge(dev, channel,
 *			ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
 *		... for every channel that accelerator_frontend_disabled()
 *		says is disabled by now, do as above first: once this one is
 *		ready, the host counts on those it disabled earlier being let
 *		go of. This one may be among them, and enabled again since,
 *		which has just been acknowledged too ...
 *		accelerator_frontend_get_rings(dev, channel, &requests, &responses);
 *		is_ready = accelerator_frontend_say_ready(dev, channel);
 *	}
 *	if (happened & ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL) {
 *		accelerator_frontend_acknowledge(dev, channel,
 *			ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL);
 *	}
 *
 * and then it takes a request from each channel that has one, from its head
 * to its tail, in turn, and answers it, until none has any.
 *
 * A card may also report its errors: accelerator_frontend_reports_errors()
 * says whether this one does, and nothing below that is about errors or
 * events may be called on one that does not. Such a card has a ring more,
 * the event ring, which the firmware puts a record of each error in.
 * accelerator_frontend_wait() tells of it with ACCELERATOR_FRONTEND_EVENT_RING
 * among the channels' bits, and it is seen to as they are:
 *
 *	uint32_t happened = accelerator_frontend_events_happened(dev);
 *
 *	if (happened & ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED) {
 *		... write to it no more ...
 *		accelerator_frontend_acknowledge_events(dev,
 *			ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED);
 *	}
 *	if (happened & ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED) {
 *		accelerator_frontend_acknowledge_events(dev,
 *			ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED);
 *		accelerator_frontend_get_event_ring(dev, &events);
 *		accelerator_frontend_say_events_ready(dev);
 *	}
 *
 * Disabling the card disables the event ring too, and acknowledging the
 * card's disabling acknowledges the ring's: it is let go of before that.
 *
 * An error is reported in this order, whichever part of the card it is of:
 *
 *	uint32_t sequence = accelerator_frontend_report(dev, source, severity, where);
 *
 *	if (... the ring is ready, and has room at its tail ...) {
 *		... copy a record that says `sequence` to the slot there ...
 *		recorded = accelerator_frontend_set_event_tail(dev, next, has_dump);
 *	}
 *	if (!recorded) {
 *		accelerator_frontend_say_unrecorded(dev);
 *	}
 *
 * A crash dump, if the record has one, is written before that, where
 * accelerator_frontend_has_dump_room() is about: whole, but for what it has of
 * `sequence`, which goes in between the report and the record.
 *
 * and that is the end of it for one that is FATAL: the frontend hears no
 * more of the firmware until the host has reset the card.
 *
 * See docs/models/accelerator-frontend.md in socpuppet.
 */

#ifndef SOCPUPPET_DRIVERS_ACCELERATOR_FRONTEND_H_
#define SOCPUPPET_DRIVERS_ACCELERATOR_FRONTEND_H_

#include <stdbool.h>
#include <stdint.h>

#include <zephyr/device.h>
#include <zephyr/kernel.h>

/*
 * The frontend's registers, generated from its register map. The bits of
 * a channel's status register are what accelerator_frontend_happened()
 * reports, under the register map's own names for them.
 */
#include <socpuppet/regs/accelerator_frontend.h>

/*
 * The control channel's number. The data channels are numbered from 1 up.
 * What is about a pair of rings takes the number of the channel whose rings
 * they are.
 */
#define ACCELERATOR_FRONTEND_CONTROL_CHANNEL 0U
/* The most channels a card has, the control channel among them. */
#define ACCELERATOR_FRONTEND_MOST_CHANNELS   (1U + ACCELERATOR_FRONTEND_CHANNEL_COUNT)
/* The event ring's bit, among the channels' that accelerator_frontend_wait()
 * returns. */
#define ACCELERATOR_FRONTEND_EVENT_RING      ACCELERATOR_FRONTEND_INTERRUPTING_EVENTS

/* One of the host's rings: where it is in the host's memory, and how many
 * slots it has. */
struct accelerator_ring {
	uint64_t base;
	uint32_t slots;
};

/*
 * Says that the firmware runs, which is the last stage of a boot from the
 * host. A card that boots from a flash has no stages, and drops it.
 */
void accelerator_frontend_say_running(const struct device *dev);

/* How many data channels the card has beside its control channel. */
uint32_t accelerator_frontend_channels(const struct device *dev);

/* How many tensor engines the card has: 1 or more. */
uint32_t accelerator_frontend_engines(const struct device *dev);

/*
 * Sleeps until the host has enabled or disabled a channel, or rung its
 * doorbell, and returns which channels, bit n for channel n. The event ring,
 * on a card that has one, is ACCELERATOR_FRONTEND_EVENT_RING. It returns at
 * once if the host already has. It returns 0 if nothing has happened in
 * `timeout`, or if accelerator_frontend_wake() was called.
 *
 * Waiting again says that the firmware has seen to the channels it was told
 * of: any that still has something to say is told of again.
 */
uint32_t accelerator_frontend_wait(const struct device *dev, k_timeout_t timeout);

/*
 * Has accelerator_frontend_wait() return, now or as soon as it is called:
 * for the interrupt handler of another device that the firmware's one thread
 * also waits for.
 */
void accelerator_frontend_wake(const struct device *dev);

/*
 * What the host has done to the channel that the firmware has not
 * acknowledged: enabled or disabled it, or rung its doorbell, as
 * ACCELERATOR_FRONTEND_CHANNEL_STATUS_* bits.
 */
uint32_t accelerator_frontend_happened(const struct device *dev, uint32_t channel);

/*
 * Says that the firmware has seen to what it was told of a channel.
 * Acknowledging a disable is a promise that the firmware holds nothing of
 * the channel's from before it: until then the frontend drops what the
 * firmware says of its rings. The control channel's is the whole card's.
 */
void accelerator_frontend_acknowledge(const struct device *dev, uint32_t channel,
				      uint32_t happened);

/* Whether the host has disabled the channel since the firmware last
 * acknowledged it. */
bool accelerator_frontend_disabled(const struct device *dev, uint32_t channel);

/* Where the channel's two rings are, as the host said when it enabled it. */
void accelerator_frontend_get_rings(const struct device *dev, uint32_t channel,
				    struct accelerator_ring *requests,
				    struct accelerator_ring *responses);

/* The card's straps, which the board sets when the card is made: its
 * serial number, which no other card on the host shares, and how many
 * bytes of memory it has, from where its devicetree says it starts. */
uint32_t accelerator_frontend_serial_number(const struct device *dev);
uint32_t accelerator_frontend_memory_size(const struct device *dev);

/*
 * Whether the host has asked for the run of the channel's request `id` to
 * be stopped: the channel's ABORT names it, or a request sent after it.
 */
bool accelerator_frontend_aborts(const struct device *dev, uint32_t channel, uint32_t id);

/*
 * Says that the firmware takes requests from the channel, which the host
 * waits for. Returns false if the host does not have it enabled, or has
 * disabled it since: then it is not said, and the rings are not the card's.
 */
bool accelerator_frontend_say_ready(const struct device *dev, uint32_t channel);

/* The request ring's head, which the firmware moves on as it takes each
 * request, and its tail, which the host moves on as it puts one in. */
uint32_t accelerator_frontend_request_head(const struct device *dev, uint32_t channel);
uint32_t accelerator_frontend_request_tail(const struct device *dev, uint32_t channel);
void accelerator_frontend_set_request_head(const struct device *dev, uint32_t channel,
					   uint32_t head);

/*
 * The response ring's head, which the host moves on as it reads, and its
 * tail, which the firmware moves on as it writes each response. Moving the
 * tail on from the head interrupts the host.
 */
uint32_t accelerator_frontend_response_head(const struct device *dev, uint32_t channel);
uint32_t accelerator_frontend_response_tail(const struct device *dev, uint32_t channel);
void accelerator_frontend_set_response_tail(const struct device *dev, uint32_t channel,
					    uint32_t tail);

/*
 * Whether the card has sensors, and with them a telemetry page, as the board made
 * it: the registers of <socpuppet/regs/accelerator_telemetry.h>, which the host
 * reads. Only on a card that has one may the next three be called.
 */
bool accelerator_frontend_has_telemetry(const struct device *dev);

/* The word at `offset` of the telemetry page. */
uint32_t accelerator_frontend_get_telemetry(const struct device *dev, uint32_t offset);
void accelerator_frontend_set_telemetry(const struct device *dev, uint32_t offset, uint32_t value);

/*
 * Whether the host has asked for a warning limit since this was last called: it
 * has written the WARNING_ASKED of a sensor. Those are to be read after this, and
 * not before. accelerator_frontend_wait() returns for it, with the control
 * channel's bit.
 */
bool accelerator_frontend_warning_was_asked(const struct device *dev);

/* Whether the card reports its errors, as the board made it. */
bool accelerator_frontend_reports_errors(const struct device *dev);

/* Whether the card has had an error that is FATAL since its host last reset
 * it. The frontend then hears no more of the firmware. */
bool accelerator_frontend_has_died(const struct device *dev);

/* What the host has done to the event ring that the firmware has not
 * acknowledged: enabled or disabled it, as
 * ACCELERATOR_FRONTEND_EVENT_STATUS_* bits. */
uint32_t accelerator_frontend_events_happened(const struct device *dev);

/* Says that the firmware has seen to it. Acknowledging a disable is a promise
 * to write to the ring no more. */
void accelerator_frontend_acknowledge_events(const struct device *dev, uint32_t happened);

/* Where the event ring is, as the host said when it enabled it. */
void accelerator_frontend_get_event_ring(const struct device *dev, struct accelerator_ring *events);

/* Says that the firmware writes a record of each error in the event ring,
 * which the host waits for. It is dropped if the host has disabled the ring
 * since. */
void accelerator_frontend_say_events_ready(const struct device *dev);

/*
 * Reports an error, which the frontend counts: its source and its severity
 * are ACCELERATOR_FRONTEND_REPORT_SOURCE_* and _SEVERITY_*, and `where` is in
 * the source's own terms. Returns the error's number, for its record.
 */
uint32_t accelerator_frontend_report(const struct device *dev, uint32_t source, uint32_t severity,
				     uint32_t where);

/*
 * Whether the host has given room for a crash dump, which is right after the
 * event ring's last slot. It is the firmware's to write to until it moves the
 * ring's tail on for a record that has a dump, or lets go of the ring.
 */
bool accelerator_frontend_has_dump_room(const struct device *dev);

/*
 * The event ring's head, which the host moves on as it reads, and its tail,
 * which the firmware moves on as it writes each record. Moving the tail on
 * returns false if the frontend did not take it, since the host has disabled
 * the ring: the host then has no record. If the record `has_dump`, the host
 * has the room for that back in the same moment.
 */
uint32_t accelerator_frontend_event_head(const struct device *dev);
uint32_t accelerator_frontend_event_tail(const struct device *dev);
bool accelerator_frontend_set_event_tail(const struct device *dev, uint32_t tail, bool has_dump);

/* Says that the error that was just reported has no record. */
void accelerator_frontend_say_unrecorded(const struct device *dev);

#endif /* SOCPUPPET_DRIVERS_ACCELERATOR_FRONTEND_H_ */
