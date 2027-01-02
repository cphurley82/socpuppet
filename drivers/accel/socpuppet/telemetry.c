// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * The telemetry of a card that has sensors: how hot it is, and how much power
 * it draws.
 *
 * The card's firmware looks at its sensors ten times a second, and writes what
 * they say in a page of the card's registers. The driver hands that on to
 * hwmon, the kernel's one interface for temperatures and power, which makes
 * the files. The rules are socpuppet's docs/models/card-telemetry.md, "What
 * the kernel's driver has to do".
 *
 * No reading is kept here, and none is compared with a limit: both are the
 * card's. A file that is read is a register that is read. What is kept is the
 * limits, which a reset has the card forget.
 *
 * A limit is never 0, and a reset clears the page. So a limit that reads 0 is
 * that of a card that is down, whose firmware has yet to come up.
 */

#include <linux/build_bug.h>
#include <linux/cleanup.h>
#include <linux/err.h>
#include <linux/hwmon.h>
#include <linux/iopoll.h>
#include <linux/kernel.h>
#include <linux/math.h>
#include <linux/minmax.h>

#include <drm/drm_managed.h>

#include <socpuppet/regs/accelerator_event.h>
#include <socpuppet/regs/accelerator_rings.h>
#include <socpuppet/regs/accelerator_telemetry.h>

#include "telemetry.h"

/* The lowest a warning limit can be: a degree, or a watt. */
#define SP_LOWEST_LIMIT		1000
/* How long the driver waits for the card to take a new limit, and how often it
 * looks.
 */
#define SP_LIMIT_PATIENCE_US	(1 * USEC_PER_SEC)
#define SP_LIMIT_LOOK_US	100
/* hwmon has power in millionths of a watt, and the card in thousandths. */
#define SP_MICROWATTS		1000

/* What each sensor is. The label is of what it measures, and the instrument is
 * the chip: a power meter that is silent is not a card that is. hwmon numbers
 * those of each type from 0 here, and from 1 in its files.
 */
static const struct {
	const char *label;
	const char *instrument;
	enum hwmon_sensor_types type;
	int channel;
	u32 kind;
} sp_sensors[SP_SENSORS] = {
	[SP_SENSOR_BOARD] = { "board", "the board's sensor", hwmon_temp, 0,
			      ACCELERATOR_TELEMETRY_SENSOR_KIND_TEMPERATURE },
	[SP_SENSOR_ENGINES] = { "engines", "the engines' sensor", hwmon_temp, 1,
				ACCELERATOR_TELEMETRY_SENSOR_KIND_TEMPERATURE },
	[SP_SENSOR_MEMORY] = { "memory", "the memory's sensor", hwmon_temp, 2,
			       ACCELERATOR_TELEMETRY_SENSOR_KIND_TEMPERATURE },
	[SP_SENSOR_POWER] = { "card", "the power meter", hwmon_power, 0,
			      ACCELERATOR_TELEMETRY_SENSOR_KIND_POWER },
};

/* The counts are in the order of the severities. */
static_assert(ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED +
		      SP_CONTAINED * sizeof(u32) ==
	      ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CONTAINED);
static_assert(ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED +
		      SP_FATAL * sizeof(u32) ==
	      ACCELERATOR_TELEMETRY_SENSOR_ERRORS_FATAL);

static void __iomem *sp_sensor_at(struct sp_telemetry *telemetry,
				  unsigned int sensor, unsigned int reg)
{
	return telemetry->page + ACCELERATOR_TELEMETRY_SENSOR +
	       sensor * ACCELERATOR_TELEMETRY_SENSOR_STRIDE + reg;
}

static u32 sp_sensor_get(struct sp_telemetry *telemetry, unsigned int sensor,
			 unsigned int reg)
{
	return ioread32(sp_sensor_at(telemetry, sensor, reg));
}

/* The sensor that hwmon has as @channel of @type. */
static unsigned int sp_sensor_of(enum hwmon_sensor_types type, int channel)
{
	return type == hwmon_power ? SP_SENSOR_POWER : channel;
}

/* The warning limit in force, or the one that there will be. */
static u32 sp_sensor_warning(struct sp_telemetry *telemetry, unsigned int sensor)
{
	struct sp_sensor_info *info = &telemetry->sensors[sensor];

	return sp_sensor_get(telemetry, sensor,
			     ACCELERATOR_TELEMETRY_SENSOR_WARNING) ?:
	       READ_ONCE(info->asked) ?: READ_ONCE(info->own);
}

/* How @sensor is: -ENODATA if nobody has looked at it since the card's reset. */
static int sp_sensor_state(struct sp_telemetry *telemetry, unsigned int sensor,
			   u32 *state)
{
	*state = sp_sensor_get(telemetry, sensor,
			       ACCELERATOR_TELEMETRY_SENSOR_STATE);
	return *state & (ACCELERATOR_TELEMETRY_SENSOR_STATE_VALID |
			 ACCELERATOR_TELEMETRY_SENSOR_STATE_FAULT) ?
		       0 :
		       -ENODATA;
}

/* Whether @sensor is as the bit @is of its state says. */
static int sp_sensor_is(struct sp_telemetry *telemetry, unsigned int sensor,
			u32 is, long *val)
{
	u32 state;
	int ret = sp_sensor_state(telemetry, sensor, &state);

	*val = !!(state & is);
	return ret;
}

/* What @sensor said last, if there is a reading: a card that is reset meanwhile
 * has none, and 0 is not what it said.
 */
static int sp_sensor_reading(struct sp_telemetry *telemetry, unsigned int sensor,
			     long *val)
{
	long had_one, has_one;
	int ret;

	ret = sp_sensor_is(telemetry, sensor,
			   ACCELERATOR_TELEMETRY_SENSOR_STATE_VALID, &had_one);
	*val = (s32)sp_sensor_get(telemetry, sensor,
				  ACCELERATOR_TELEMETRY_SENSOR_READING);
	if (!ret)
		ret = sp_sensor_is(telemetry, sensor,
				   ACCELERATOR_TELEMETRY_SENSOR_STATE_VALID,
				   &has_one);
	if (ret)
		return ret;
	return had_one && has_one ? 0 : -ENODATA;
}

static umode_t sp_hwmon_is_visible(const void *drvdata,
				   enum hwmon_sensor_types type, u32 attr,
				   int channel)
{
	const struct sp_telemetry *telemetry = drvdata;
	unsigned int sensor = sp_sensor_of(type, channel);

	if (type != hwmon_chip && !telemetry->sensors[sensor].is_there)
		return 0;
	if ((type == hwmon_temp && attr == hwmon_temp_max) ||
	    (type == hwmon_power && attr == hwmon_power_max))
		return 0644;
	return 0444;
}

static int sp_hwmon_read_temp(struct sp_telemetry *telemetry, u32 attr,
			      unsigned int sensor, long *val)
{
	struct sp_sensor_info *info = &telemetry->sensors[sensor];

	switch (attr) {
	case hwmon_temp_input:
		return sp_sensor_reading(telemetry, sensor, val);
	case hwmon_temp_max:
		*val = sp_sensor_warning(telemetry, sensor);
		return 0;
	case hwmon_temp_max_hyst:
		*val = (long)sp_sensor_warning(telemetry, sensor) -
		       READ_ONCE(info->hysteresis);
		return 0;
	case hwmon_temp_crit:
		*val = READ_ONCE(info->critical);
		return 0;
	case hwmon_temp_crit_hyst:
		*val = (long)READ_ONCE(info->critical) -
		       READ_ONCE(info->hysteresis);
		return 0;
	case hwmon_temp_max_alarm:
		return sp_sensor_is(telemetry, sensor,
				    ACCELERATOR_TELEMETRY_SENSOR_STATE_WARNING,
				    val);
	case hwmon_temp_crit_alarm:
		return sp_sensor_is(telemetry, sensor,
				    ACCELERATOR_TELEMETRY_SENSOR_STATE_CRITICAL,
				    val);
	case hwmon_temp_fault:
		return sp_sensor_is(telemetry, sensor,
				    ACCELERATOR_TELEMETRY_SENSOR_STATE_FAULT,
				    val);
	default:
		return -EOPNOTSUPP;
	}
}

static int sp_hwmon_read_power(struct sp_telemetry *telemetry, u32 attr,
			       unsigned int sensor, long *val)
{
	int ret;

	switch (attr) {
	case hwmon_power_input:
		ret = sp_sensor_reading(telemetry, sensor, val);
		*val *= SP_MICROWATTS;
		return ret;
	case hwmon_power_max:
		*val = (long)sp_sensor_warning(telemetry, sensor) * SP_MICROWATTS;
		return 0;
	case hwmon_power_max_alarm:
		return sp_sensor_is(telemetry, sensor,
				    ACCELERATOR_TELEMETRY_SENSOR_STATE_WARNING,
				    val);
	default:
		return -EOPNOTSUPP;
	}
}

static int sp_hwmon_read(struct device *dev, enum hwmon_sensor_types type,
			 u32 attr, int channel, long *val)
{
	struct sp_telemetry *telemetry = dev_get_drvdata(dev);

	switch (type) {
	case hwmon_chip:
		/* How often the card's firmware looks, and it has no other pace. */
		*val = ioread32(telemetry->page + ACCELERATOR_TELEMETRY_LOOK_EVERY);
		return *val ? 0 : -ENODATA;
	case hwmon_temp:
		return sp_hwmon_read_temp(telemetry, attr,
					  sp_sensor_of(type, channel), val);
	case hwmon_power:
		return sp_hwmon_read_power(telemetry, attr,
					   sp_sensor_of(type, channel), val);
	default:
		return -EOPNOTSUPP;
	}
}

static int sp_hwmon_read_string(struct device *dev, enum hwmon_sensor_types type,
				u32 attr, int channel, const char **str)
{
	*str = sp_sensors[sp_sensor_of(type, channel)].label;
	return 0;
}

/* Ask the card for what is asked of @sensor, if it has not been. */
static void sp_sensor_ask(struct sp_telemetry *telemetry, unsigned int sensor)
{
	void __iomem *asked = sp_sensor_at(telemetry, sensor,
					   ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED);

	lockdep_assert_held(&telemetry->lock);
	/* Each write interrupts the card's CPU. */
	if (ioread32(asked) != telemetry->sensors[sensor].asked)
		iowrite32(telemetry->sensors[sensor].asked, asked);
}

/*
 * Have @sensor's warning limit be @val, or the nearest that makes sense, and
 * wait until it is in force. A card that is down takes it as it comes up.
 */
static int sp_hwmon_write(struct device *dev, enum hwmon_sensor_types type,
			  u32 attr, int channel, long val)
{
	struct sp_telemetry *telemetry = dev_get_drvdata(dev);
	unsigned int sensor = sp_sensor_of(type, channel);
	struct sp_sensor_info *info = &telemetry->sensors[sensor];
	long scale = type == hwmon_power ? SP_MICROWATTS : 1;
	u32 warning;

	val = clamp_val(val, SP_LOWEST_LIMIT * scale,
			(long)READ_ONCE(info->highest) * scale);
	scoped_guard(mutex, &telemetry->lock) {
		WRITE_ONCE(info->asked, DIV_ROUND_CLOSEST(val, scale));
		sp_sensor_ask(telemetry, sensor);
	}
	return read_poll_timeout(sp_sensor_get, warning,
				 !warning || warning == READ_ONCE(info->asked),
				 SP_LIMIT_LOOK_US, SP_LIMIT_PATIENCE_US, false,
				 telemetry, sensor,
				 ACCELERATOR_TELEMETRY_SENSOR_WARNING);
}

static const struct hwmon_ops sp_hwmon_ops = {
	.is_visible = sp_hwmon_is_visible,
	.read = sp_hwmon_read,
	.read_string = sp_hwmon_read_string,
	.write = sp_hwmon_write,
};

#define SP_TEMPERATURE							\
	(HWMON_T_LABEL | HWMON_T_INPUT | HWMON_T_FAULT | HWMON_T_MAX |	\
	 HWMON_T_MAX_HYST | HWMON_T_MAX_ALARM | HWMON_T_CRIT |		\
	 HWMON_T_CRIT_HYST | HWMON_T_CRIT_ALARM)

static const struct hwmon_channel_info * const sp_hwmon_channels[] = {
	HWMON_CHANNEL_INFO(chip, HWMON_C_UPDATE_INTERVAL),
	HWMON_CHANNEL_INFO(temp, SP_TEMPERATURE, SP_TEMPERATURE, SP_TEMPERATURE),
	HWMON_CHANNEL_INFO(power, HWMON_P_LABEL | HWMON_P_INPUT | HWMON_P_MAX |
				  HWMON_P_MAX_ALARM),
	NULL,
};

static const struct hwmon_chip_info sp_hwmon_chip = {
	.ops = &sp_hwmon_ops,
	.info = sp_hwmon_channels,
};

/* Keep what the card says of @sensor's limits, which another firmware may say
 * otherwise after a reset. Returns whether it says them: somebody else may have
 * reset it just now, and then what was known of them stays.
 */
static bool sp_sensor_learn(struct sp_telemetry *telemetry, unsigned int sensor)
{
	struct sp_sensor_info *info = &telemetry->sensors[sensor];
	u32 critical, hysteresis, own, highest;

	info->is_there = sp_sensor_get(telemetry, sensor,
				       ACCELERATOR_TELEMETRY_SENSOR_KIND) ==
			 sp_sensors[sensor].kind;
	if (!info->is_there)
		return true;
	critical = sp_sensor_get(telemetry, sensor,
				 ACCELERATOR_TELEMETRY_SENSOR_CRITICAL);
	hysteresis = sp_sensor_get(telemetry, sensor,
				   ACCELERATOR_TELEMETRY_SENSOR_HYSTERESIS);
	own = sp_sensor_get(telemetry, sensor,
			    ACCELERATOR_TELEMETRY_SENSOR_WARNING);
	/* Last: a reset before any of the others has it 0 as well, until the
	 * firmware is up again.
	 */
	highest = sp_sensor_get(telemetry, sensor,
				ACCELERATOR_TELEMETRY_SENSOR_WARNING_HIGHEST);
	if (!highest)
		return false;
	WRITE_ONCE(info->critical, critical);
	WRITE_ONCE(info->hysteresis, hysteresis);
	WRITE_ONCE(info->highest, highest);
	guard(mutex)(&telemetry->lock);
	/* It is the card's own only while nobody asks for another. */
	if (!info->asked)
		WRITE_ONCE(info->own, own);
	return true;
}

bool sp_telemetry_find_the_sensors(struct sp_telemetry *telemetry)
{
	struct device *hwmon;
	unsigned int i;

	/* The firmware says what each sensor is before its first look. One from
	 * before there were sensors never looks.
	 */
	if (!ioread32(telemetry->page + ACCELERATOR_TELEMETRY_LOOKS))
		return false;
	for (i = 0; i < SP_SENSORS; i++)
		if (!sp_sensor_learn(telemetry, i))
			return false;
	/* A card that was reset meanwhile has said that it has no sensors. */
	if (!ioread32(telemetry->page + ACCELERATOR_TELEMETRY_LOOKS))
		return false;
	if (telemetry->hwmon)
		return true;
	/* Not the devm_ one: that would go before the card's interrupts do, and an
	 * alarm would be told to what is no longer there.
	 */
	hwmon = hwmon_device_register_with_info(telemetry->dev, "socpuppet_accel",
						telemetry, &sp_hwmon_chip, NULL);
	if (IS_ERR(hwmon)) {
		dev_warn(telemetry->dev,
			 "hwmon does not take the card's sensors: %pe\n", hwmon);
		return true;
	}
	guard(mutex)(&telemetry->hwmon_lock);
	telemetry->hwmon = hwmon;
	return true;
}

void sp_telemetry_set_the_limits(struct sp_telemetry *telemetry)
{
	unsigned int i;

	if (!telemetry->page)
		return;
	guard(mutex)(&telemetry->lock);
	for (i = 0; i < SP_SENSORS; i++)
		sp_sensor_ask(telemetry, i);
}

void sp_telemetry_let_go(struct sp_telemetry *telemetry)
{
	struct device *hwmon;
	unsigned int i;

	scoped_guard(mutex, &telemetry->hwmon_lock) {
		hwmon = telemetry->hwmon;
		telemetry->hwmon = NULL;
	}
	/* It waits for whoever is setting a limit, and nobody can set one after. */
	if (hwmon)
		hwmon_device_unregister(hwmon);
	/* A card that the driver does not reset as it goes has them else still. */
	scoped_guard(mutex, &telemetry->lock)
		for (i = 0; i < SP_SENSORS; i++)
			WRITE_ONCE(telemetry->sensors[i].asked, 0);
	sp_telemetry_set_the_limits(telemetry);
}

u32 sp_telemetry_errors(struct sp_telemetry *telemetry,
			enum sp_severity severity)
{
	if (!telemetry->page)
		return 0;
	return ioread32(telemetry->page +
			ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED +
			severity * sizeof(u32));
}

enum sp_sensor_trouble {
	SP_IS_SILENT,
	SP_PAST_WARNING,
	SP_PAST_CRITICAL,
};

/* What an error of a sensor's means. One that is worse than any the card is to
 * have is no mere warning.
 */
static enum sp_sensor_trouble sp_sensor_trouble_of(enum sp_severity severity,
						   u32 reading)
{
	if (reading == ACCELERATOR_EVENT_READING_NONE)
		return SP_IS_SILENT;
	return severity == SP_CORRECTED ? SP_PAST_WARNING : SP_PAST_CRITICAL;
}

/* Say @milli, thousandths of what @sensor measures, to a tenth of it. */
static int sp_sensor_say(char *line, size_t size, unsigned int sensor, s32 milli)
{
	s32 tenths = DIV_ROUND_CLOSEST(milli, 100);

	return scnprintf(line, size, "%s%d.%d %c", tenths < 0 ? "-" : "",
			 abs(tenths) / 10, abs(tenths) % 10,
			 sp_sensors[sensor].type == hwmon_power ? 'W' : 'C');
}

int sp_telemetry_say(struct sp_telemetry *telemetry, char *line, size_t size,
		     u32 sensor, enum sp_severity severity, u32 reading)
{
	enum sp_sensor_trouble trouble = sp_sensor_trouble_of(severity, reading);
	bool is_critical = trouble == SP_PAST_CRITICAL;
	u32 limit;
	int n;

	if (sensor >= SP_SENSORS || !telemetry->page)
		return scnprintf(line, size, "its sensor %u", sensor);
	if (trouble == SP_IS_SILENT)
		return scnprintf(line, size, "%s does not answer",
				 sp_sensors[sensor].instrument);
	n = scnprintf(line, size, "%s at ", sp_sensors[sensor].label);
	n += sp_sensor_say(line + n, size - n, sensor, reading);
	/* From the card, whose sensors may not have been found yet. */
	limit = sp_sensor_get(telemetry, sensor,
			      is_critical ? ACCELERATOR_TELEMETRY_SENSOR_CRITICAL :
					    ACCELERATOR_TELEMETRY_SENSOR_WARNING);
	/* Somebody else has reset it since. */
	if (!limit)
		return n;
	n += scnprintf(line + n, size - n, ", its %s limit is ",
		       is_critical ? "critical" : "warning");
	return n + sp_sensor_say(line + n, size - n, sensor, limit);
}

void sp_telemetry_wake(struct sp_telemetry *telemetry, u32 sensor,
		       enum sp_severity severity, u32 reading)
{
	static const u32 alarms[] = {
		[SP_IS_SILENT] = hwmon_temp_fault,
		[SP_PAST_WARNING] = hwmon_temp_max_alarm,
		[SP_PAST_CRITICAL] = hwmon_temp_crit_alarm,
	};
	u32 alarm = alarms[sp_sensor_trouble_of(severity, reading)];

	if (sensor >= SP_SENSORS)
		return;
	if (sp_sensors[sensor].type == hwmon_power)
		alarm = hwmon_power_max_alarm;
	guard(mutex)(&telemetry->hwmon_lock);
	if (telemetry->hwmon)
		hwmon_notify_event(telemetry->hwmon, sp_sensors[sensor].type,
				   alarm, sp_sensors[sensor].channel);
}

int sp_telemetry_init(struct sp_telemetry *telemetry, struct drm_device *drm,
		      void __iomem *registers)
{
	u32 page = ioread32(registers + ACCELERATOR_RINGS_TELEMETRY);
	int ret;

	telemetry->dev = drm->dev;
	ret = drmm_mutex_init(drm, &telemetry->lock);
	if (ret)
		return ret;
	ret = drmm_mutex_init(drm, &telemetry->hwmon_lock);
	if (ret)
		return ret;
	if (page)
		telemetry->page = registers + page;
	sp_telemetry_set_the_limits(telemetry);
	return 0;
}
