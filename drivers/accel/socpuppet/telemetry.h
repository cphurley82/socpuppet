/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * How hot a card is, and how much power it draws (telemetry.c), for the card's
 * driver (card.c) and for what it says of the card's errors (errors.c).
 */

#ifndef SOCPUPPET_TELEMETRY_H_
#define SOCPUPPET_TELEMETRY_H_

#include <linux/device.h>
#include <linux/io.h>
#include <linux/mutex.h>
#include <linux/types.h>

#include <drm/drm_device.h>

#include "errors.h"

/* The card's sensors, by its own numbers for them. */
enum sp_sensor {
	SP_SENSOR_BOARD,
	SP_SENSOR_ENGINES,
	SP_SENSOR_MEMORY,
	SP_SENSOR_POWER,
	SP_SENSORS,
};

/* A sensor, and its limits, in thousandths of a degree or of a watt. */
struct sp_sensor_info {
	/* Whether the card has the sensor at all. */
	bool is_there;
	/* The warning limit that somebody on this host asks for, or 0 for none:
	 * then the card has its own.
	 */
	u32 asked;
	/* What the card said of the others when the driver last watched it come up,
	 * for while it is down: its own warning limit, the highest it can be set to, the
	 * critical one, and how far below a limit is back.
	 */
	u32 own;
	u32 highest;
	u32 critical;
	u32 hysteresis;
};

/* What the driver knows of a card's sensors. All of it is telemetry.c's. */
struct sp_telemetry {
	struct device *dev;
	/* The telemetry page of the card's registers, or NULL if it has none. */
	void __iomem *page;
	/* Guards what is asked, here and in the card. */
	struct mutex lock;
	struct sp_sensor_info sensors[SP_SENSORS];
	/* The card as hwmon has it, once its sensors are found. */
	struct device *hwmon;
	/* Guards that: an alarm may go off as the driver lets go of the card. */
	struct mutex hwmon_lock;
};

/* Get ready for the sensors of the card whose registers are at @registers, if it
 * has a telemetry page. What a host before this one asked for is forgotten.
 */
int sp_telemetry_init(struct sp_telemetry *telemetry, struct drm_device *drm,
		      void __iomem *registers);

/* Whether the card has a telemetry page. */
static inline bool sp_telemetry_is_there(const struct sp_telemetry *telemetry)
{
	return telemetry->page;
}

/*
 * Give hwmon the card's sensors, if it has not been given them, once the card's
 * firmware has looked at them since its reset. Returns whether the firmware has,
 * even if hwmon would not take them. If it has not, or the card was reset by
 * somebody else meanwhile, ask again later. ⚠️ For a card with a telemetry page, and one
 * caller at a time.
 */
bool sp_telemetry_find_the_sensors(struct sp_telemetry *telemetry);

/* Ask the card for the warning limits that it is to have, which a reset has it
 * forget. It may be before its firmware is up.
 */
void sp_telemetry_set_the_limits(struct sp_telemetry *telemetry);

/* Take the card's sensors from hwmon, and have the card go back to its own limits,
 * as the driver lets go of it. Nobody looks for its sensors any more.
 */
void sp_telemetry_let_go(struct sp_telemetry *telemetry);

/* How many errors of its sensors the card has had of @severity since it was
 * reset.
 */
u32 sp_telemetry_errors(struct sp_telemetry *telemetry,
			enum sp_severity severity);

/* Say in @line what an error of @sensor was: what the sensor said, which is
 * @reading, and the limit it is past, or that it said nothing.
 */
int sp_telemetry_say(struct sp_telemetry *telemetry, char *line, size_t size,
		     u32 sensor, enum sp_severity severity, u32 reading);

/* Wake whoever waits for the alarm that the same error has set off. */
void sp_telemetry_wake(struct sp_telemetry *telemetry, u32 sensor,
		       enum sp_severity severity, u32 reading);

#endif /* SOCPUPPET_TELEMETRY_H_ */
