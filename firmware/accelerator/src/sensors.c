/*
 * The card's sensors: how hot it is, and how much power it draws.
 *
 * Only some cards have them: the frontend says whether this one does, and one
 * that does has a telemetry page, which the host reads. On any other card nothing
 * here touches that page or the sensors' bus.
 *
 * A look is every sensor asked once, ten times a second. What each says goes in
 * the page, is held against its limits, and is an error if it has crossed one.
 * Past a critical limit the card does no runs (runs.c).
 *
 * The bus is slow: a byte takes 90 us, all those of a look some 2 ms, and Zephyr's driver for
 * the bus spends all of that asking whether it is over yet. If a chip holds the
 * bus it asks for ever. So a thread of its own asks the sensors, of lower
 * priority than the loop in main.c: it runs while the loop sleeps, and the loop
 * takes what there is and goes on. All that the two share is `asked` and
 * `answers`, and every decision is the loop's.
 *
 * docs/models/card-telemetry.md in socpuppet has the whole of it.
 */

#include <stdbool.h>

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/sensor.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/util.h>

#include <socpuppet/drivers/accelerator_frontend.h>
#include <socpuppet/regs/accelerator_event.h>
#include <socpuppet/regs/accelerator_telemetry.h>

#include "card.h"

#define LOOK_EVERY_MS 100
#define LOOK_EVERY    k_ms_to_ticks_ceil64(LOOK_EVERY_MS)
/* How much of the loop's sleep the sensors may have for one look. With
 * what the drivers do in between, a look takes 3 ms of it, or twice that while the loop is up at
 * every tick, and the first takes twice as long, since it sets the chips up. Whoever has not
 * answered by then has missed that look. It is counted in the loop's sleep, since that is all the
 * time that the thread gets: a big LOAD is no silent sensor. */
#define PATIENCE      k_ms_to_ticks_ceil64(30)
/* How long a look may take before the loop sleeps for its sake, though it has
 * more to do. */
#define LATE          k_ms_to_ticks_ceil64(10)
/* And then it sleeps for one part in so many of the time that it was at work, so
 * that a look gets done between requests that are long as well. */
#define A_SHARE       10
BUILD_ASSERT(LOOK_EVERY_MS < UNTIL_THE_NEXT_FEED_MS,
	     "The loop would sleep until the next look, and not feed the watchdog.");
/* How many looks in a row a sensor has missed when it has a fault. */
#define MISSES_OF_A_FAULT 3

/* In thousandths of a degree, or of a watt: the lowest that a warning limit can
 * be set to, how far below a limit a reading is back, and the most that the card
 * is built to draw, which is the highest that the power's can be set to. */
#define LOWEST_WARNING 1000
#define HYSTERESIS     5000
#define BUILT_FOR      100000

/* A sensor of the card's, and the card's own limits for it. */
struct chip {
	const struct device *device;
	enum sensor_channel channel;
	/* ACCELERATOR_TELEMETRY_SENSOR_KIND_*. */
	uint32_t kind;
	int32_t warning;
	/* The critical limit, or 0 if it has none. */
	int32_t critical;
};

#define A_TEMPERATURE(label, its_warning, its_critical)                                            \
	{                                                                                          \
		.device = DEVICE_DT_GET(DT_NODELABEL(label)),                                      \
		.channel = SENSOR_CHAN_AMBIENT_TEMP,                                               \
		.kind = ACCELERATOR_TELEMETRY_SENSOR_KIND_TEMPERATURE,                             \
		.warning = its_warning,                                                            \
		.critical = its_critical,                                                          \
	}

/* By the sensor's number: the board's, the engines' and the memory's
 * temperature, and the power. */
static const struct chip chips[] = {
	A_TEMPERATURE(card_i2c_48, 70000, 85000),
	A_TEMPERATURE(card_i2c_49, 90000, 100000),
	A_TEMPERATURE(card_i2c_4a, 85000, 95000),
	{
		.device = DEVICE_DT_GET(DT_NODELABEL(card_i2c_40)),
		.channel = SENSOR_CHAN_POWER,
		.kind = ACCELERATOR_TELEMETRY_SENSOR_KIND_POWER,
		.warning = 75000,
	},
};

#define SENSORS ARRAY_SIZE(chips)
BUILD_ASSERT(SENSORS <= ACCELERATOR_TELEMETRY_SENSOR_COUNT);

static const struct device *const bus = DEVICE_DT_GET(DT_NODELABEL(card_i2c));

/* What a sensor said when it was asked: nothing, or a reading. */
struct heard {
	bool is_there;
	int32_t value;
};

/* ---- The thread that asks the sensors. */

/* What it may use of its stack is for a test to say. */
K_THREAD_STACK_DEFINE(asking_stack, 1024);
static struct k_thread asking;
/* Given when a look begins. */
static K_SEM_DEFINE(begun, 0, 1);

/*
 * Which look it is, and how many sensors have been asked in it: both in one
 * word, so that the thread can only count one on in the look that it asked it
 * in. The loop may have given that look up, and begun another.
 */
static atomic_t asked;
#define ASKED_BITS         8
#define ASKED_NONE_IN(no)  ((atomic_val_t)((uint32_t)(no) << ASKED_BITS))
#define HOW_MANY(asked_is) ((uint32_t)(asked_is) & BIT_MASK(ASKED_BITS))
/* What those have said. */
static struct heard answers[SENSORS];

/* Whether `device` is set up. It is tried once: Zephyr does not set a device up a
 * second time. */
static bool is_set_up(const struct device *device)
{
	return device_is_ready(device) || device_init(device) == 0;
}

static struct heard ask(const struct chip *chip)
{
	struct sensor_value value;

	if (!is_set_up(bus) || !is_set_up(chip->device) ||
	    sensor_sample_fetch_chan(chip->device, chip->channel) != 0 ||
	    sensor_channel_get(chip->device, chip->channel, &value) != 0) {
		return (struct heard){0};
	}
	return (struct heard){.is_there = true, .value = sensor_value_to_milli(&value)};
}

static void ask_the_sensors(void *unused1, void *unused2, void *unused3)
{
	ARG_UNUSED(unused1);
	ARG_UNUSED(unused2);
	ARG_UNUSED(unused3);

	for (;;) {
		(void)k_sem_take(&begun, K_FOREVER);

		atomic_val_t so_far = atomic_get(&asked);

		while (HOW_MANY(so_far) < SENSORS) {
			uint32_t number = HOW_MANY(so_far);

			answers[number] = ask(&chips[number]);
			/* If the look was given up meanwhile, nobody has read that
			 * answer, and nobody will. */
			(void)atomic_cas(&asked, so_far, so_far + 1);
			so_far = atomic_get(&asked);
			accelerator_frontend_wake(card_frontend);
		}
	}
}

/* ---- The loop's side. */

/* What the firmware keeps of a sensor. */
struct sensor {
	/* The warning limit in force. */
	int32_t warning;
	/* The last reading, unless it is silent or has not been looked at. */
	struct heard last;
	bool is_past_warning;
	bool is_past_critical;
	/* How many looks in a row it has missed. */
	uint32_t misses;
	/* Whether it missed the first, in which it was to be set up. What it says
	 * later is not believed: the thread asks it all the same if it was the bus
	 * that was stuck. */
	bool is_lost;
};

static struct sensor sensors[SENSORS];
static bool are_there;

/* The look that is under way, or the last. */
static struct {
	bool is_under_way;
	/* When it began, and how long the loop has slept since, in ticks. */
	int64_t began;
	int64_t slept;
	/* How many sensors' answers were taken. */
	uint32_t taken;
} look;
/* How many looks are over. */
static uint32_t looks;

/* Where in the telemetry page the word at `offset` of sensor `number`'s is. */
static uint32_t place_of(uint32_t number, uint32_t offset)
{
	return ACCELERATOR_TELEMETRY_SENSOR + number * ACCELERATOR_TELEMETRY_SENSOR_STRIDE + offset;
}

static void tell_of(uint32_t number, uint32_t offset, uint32_t value)
{
	accelerator_frontend_set_telemetry(card_frontend, place_of(number, offset), value);
}

static int32_t highest_warning(const struct chip *chip)
{
	/* A warning comes before the critical limit. */
	return chip->critical != 0 ? chip->critical - HYSTERESIS : BUILT_FOR;
}

/* Whether `reading` is past `limit`, or, if the last `was`, not back from it. */
static bool is_past(int32_t reading, int32_t limit, bool was)
{
	return was ? reading > limit - HYSTERESIS : reading >= limit;
}

static uint32_t state_of(const struct sensor *sensor)
{
	if (sensor->misses >= MISSES_OF_A_FAULT) {
		return ACCELERATOR_TELEMETRY_SENSOR_STATE_FAULT;
	}
	if (!sensor->last.is_there) {
		return 0;
	}
	return ACCELERATOR_TELEMETRY_SENSOR_STATE_VALID |
	       (sensor->is_past_warning ? ACCELERATOR_TELEMETRY_SENSOR_STATE_WARNING : 0) |
	       (sensor->is_past_critical ? ACCELERATOR_TELEMETRY_SENSOR_STATE_CRITICAL : 0);
}

static void report(uint32_t number, uint32_t severity, const struct work *hit)
{
	const struct heard *last = &sensors[number].last;

	errors_report_a_sensor(
		number, severity,
		last->is_there ? (uint32_t)last->value : ACCELERATOR_EVENT_READING_NONE, hit);
}

/* Holds the last reading of sensor `number` against its limits, and says which of
 * them it has crossed: in the page first, and then as errors. */
static void compare(uint32_t number)
{
	struct sensor *sensor = &sensors[number];
	const int32_t critical = chips[number].critical;
	const int32_t reading = sensor->last.value;
	const bool was_past_warning = sensor->is_past_warning;
	const bool was_past_critical = sensor->is_past_critical;

	sensor->is_past_warning =
		sensor->last.is_there && is_past(reading, sensor->warning, was_past_warning);
	sensor->is_past_critical = sensor->last.is_there && critical != 0 &&
				   is_past(reading, critical, was_past_critical);
	tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_STATE, state_of(sensor));
	if (sensor->is_past_warning && !was_past_warning) {
		report(number, ACCELERATOR_EVENT_SEVERITY_CORRECTED, NULL);
	}
	if (sensor->is_past_critical && !was_past_critical) {
		const struct work *hit = runs_fail_by_the_heat();

		report(number, ACCELERATOR_EVENT_SEVERITY_CONTAINED, hit);
	}
}

/* Has each warning limit be the one that the host asks for, or the nearest that
 * makes sense, or the card's own if it asks for none. */
static void take_the_limits(void)
{
	for (uint32_t number = 0; number < SENSORS; number++) {
		const struct chip *chip = &chips[number];
		int32_t warning = (int32_t)accelerator_frontend_get_telemetry(
			card_frontend,
			place_of(number, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED));

		warning = warning == 0 ? chip->warning
				       : CLAMP(warning, LOWEST_WARNING, highest_warning(chip));
		if (warning == sensors[number].warning) {
			continue;
		}
		sensors[number].warning = warning;
		tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_WARNING, (uint32_t)warning);
		compare(number);
	}
}

static void begin_a_look(int64_t now)
{
	look.is_under_way = true;
	look.began = now;
	look.slept = 0;
	look.taken = 0;
	atomic_set(&asked, ASKED_NONE_IN(looks + 1));
	k_sem_give(&begun);
}

void sensors_start(void)
{
	are_there = accelerator_frontend_has_telemetry(card_frontend);
	if (!are_there) {
		return;
	}
	accelerator_frontend_set_telemetry(card_frontend, ACCELERATOR_TELEMETRY_LOOK_EVERY,
					   LOOK_EVERY_MS);
	for (uint32_t number = 0; number < SENSORS; number++) {
		const struct chip *chip = &chips[number];

		tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_KIND, chip->kind);
		tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_CRITICAL, (uint32_t)chip->critical);
		tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_WARNING_HIGHEST,
			(uint32_t)highest_warning(chip));
		tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_HYSTERESIS, HYSTERESIS);
	}
	take_the_limits();
	(void)k_thread_create(&asking, asking_stack, K_THREAD_STACK_SIZEOF(asking_stack),
			      ask_the_sensors, NULL, NULL, NULL,
			      k_thread_priority_get(k_current_get()) + 1, 0, K_NO_WAIT);
	begin_a_look(k_uptime_ticks());
}

/* Takes what sensor `number` said at this look. */
static void take(uint32_t number, struct heard heard)
{
	struct sensor *sensor = &sensors[number];

	if (heard.is_there && !sensor->is_lost) {
		sensor->misses = 0;
		sensor->last = heard;
		tell_of(number, ACCELERATOR_TELEMETRY_SENSOR_READING, (uint32_t)heard.value);
		compare(number);
		return;
	}
	if (!sensors_have_looked()) {
		sensor->is_lost = true;
	}
	sensor->misses++;
	/* It has a fault once, however long it is silent. */
	if (sensor->misses == MISSES_OF_A_FAULT) {
		/* With no reading it is past no limit. */
		sensor->last.is_there = false;
		compare(number);
		report(number, ACCELERATOR_EVENT_SEVERITY_CORRECTED, NULL);
	}
}

void sensors_look(void)
{
	if (!are_there) {
		return;
	}
	if (accelerator_frontend_warning_was_asked(card_frontend)) {
		take_the_limits();
	}
	if (!look.is_under_way) {
		int64_t now = k_uptime_ticks();

		if (now - look.began >= LOOK_EVERY) {
			begin_a_look(now);
		}
		return;
	}
	while (look.taken < HOW_MANY(atomic_get(&asked))) {
		take(look.taken, answers[look.taken]);
		look.taken++;
	}
	if (look.taken < SENSORS) {
		if (look.slept < PATIENCE) {
			return;
		}
		/* One holds the bus, and with it everyone who was not asked yet. The
		 * thread is to ask no more until the next look. */
		atomic_set(&asked, ASKED_NONE_IN(looks + 1) + SENSORS);
		for (; look.taken < SENSORS; look.taken++) {
			take(look.taken, (struct heard){0});
		}
	}
	look.is_under_way = false;
	/* Last, as the host counts on. The runs that the heat stops have been told to
	 * by now, since each answer wakes the loop, and the last sensor's has no
	 * critical limit. */
	looks++;
	accelerator_frontend_set_telemetry(card_frontend, ACCELERATOR_TELEMETRY_LOOKS, looks);
}

bool sensors_are_there(void)
{
	return are_there;
}

bool sensors_have_looked(void)
{
	return !are_there || looks != 0;
}

bool sensors_say_it_is_too_hot(void)
{
	for (uint32_t number = 0; number < SENSORS; number++) {
		if (sensors[number].is_past_critical) {
			return true;
		}
	}
	return false;
}

void sensors_were_given(int64_t ticks)
{
	look.slept += ticks;
}

int64_t sensors_can_wait(void)
{
	return look.is_under_way ? PATIENCE - look.slept
				 : look.began + LOOK_EVERY - k_uptime_ticks();
}

int64_t sensors_need(int64_t worked)
{
	if (!look.is_under_way || k_uptime_ticks() - look.began < LATE) {
		return 0;
	}
	/* LATE is more than a whole look takes. */
	return CLAMP(worked / A_SHARE, 1, LATE);
}
