/*
 * Accelerator telemetry: the registers.
 *
 * The telemetry page of the card's frontend: what the card's sensors say, and
 * their limits. The card's CPU has the same page after its own registers, and
 * writes there what the host only reads here.
 *
 * Generated from regs/accelerator_telemetry.rdl by tools/regs.py. Do not
 * edit: change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_TELEMETRY_H_
#define SOCPUPPET_REGS_ACCELERATOR_TELEMETRY_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_TELEMETRY_SIZE 0x1000U

/*
 * How many looks at its sensors the firmware has had since the card was
 * powered on or reset. One that stands still is a firmware that does.
 */
#define ACCELERATOR_TELEMETRY_LOOKS 0x000U

/* How many milliseconds there are between two looks. */
#define ACCELERATOR_TELEMETRY_LOOK_EVERY 0x004U

/*
 * How many errors whose source is `SENSOR` the card corrected since it was
 * powered on or reset, counted by the frontend as `ERRORS` are: a sensor past
 * its warning limit, or one that does not answer.
 */
#define ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED 0x010U

/*
 * How many it went on from with something lost: a sensor past its critical
 * limit.
 */
#define ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CONTAINED 0x014U

/* How many it could not go on from, which is 0 or 1. */
#define ACCELERATOR_TELEMETRY_SENSOR_ERRORS_FATAL 0x018U

/*
 * The card's sensors, by number: eight words for each. All zero, which is a
 * `KIND` of `NONE`, where there is no sensor.
 */
#define ACCELERATOR_TELEMETRY_SENSOR        0x100U
#define ACCELERATOR_TELEMETRY_SENSOR_STRIDE 0x020U
#define ACCELERATOR_TELEMETRY_SENSOR_COUNT  8U

/* What the sensor measures, and so what its other numbers are in. */
#define ACCELERATOR_TELEMETRY_SENSOR_KIND             0x000U
/* There is no such sensor, or no firmware that looks at it. */
#define ACCELERATOR_TELEMETRY_SENSOR_KIND_NONE        0U
/* A temperature, in thousandths of a degree Celsius. */
#define ACCELERATOR_TELEMETRY_SENSOR_KIND_TEMPERATURE 1U
/* A power, in thousandths of a watt. */
#define ACCELERATOR_TELEMETRY_SENSOR_KIND_POWER       2U

/* How the sensor is. */
#define ACCELERATOR_TELEMETRY_SENSOR_STATE          0x004U
/* There is a reading. */
#define ACCELERATOR_TELEMETRY_SENSOR_STATE_VALID    (1U << 0U)
/*
 * It is past the warning limit, or has not come back by the hysteresis since.
 */
#define ACCELERATOR_TELEMETRY_SENSOR_STATE_WARNING  (1U << 1U)
/*
 * It is past the critical limit, or has not come back by the hysteresis
 * since.
 */
#define ACCELERATOR_TELEMETRY_SENSOR_STATE_CRITICAL (1U << 2U)
/* The sensor does not answer. */
#define ACCELERATOR_TELEMETRY_SENSOR_STATE_FAULT    (1U << 3U)

/* The last reading, a signed number. */
#define ACCELERATOR_TELEMETRY_SENSOR_READING 0x008U

/*
 * The host's: the warning limit it wants. 0, as after every reset of the
 * card, asks for the card's own. Writing it tells the card's CPU, in its
 * `STATUS.WARNING_ASKED`, and `WARNING` says what the card made of it.
 * Disabling the card leaves it as it is.
 */
#define ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED 0x00CU

/* The warning limit in force. */
#define ACCELERATOR_TELEMETRY_SENSOR_WARNING 0x010U

/* The highest the warning limit can be set to. */
#define ACCELERATOR_TELEMETRY_SENSOR_WARNING_HIGHEST 0x014U

/* The critical limit, or 0 if the sensor has none. */
#define ACCELERATOR_TELEMETRY_SENSOR_CRITICAL 0x018U

/* How far below a limit a reading has to fall before it counts as back. */
#define ACCELERATOR_TELEMETRY_SENSOR_HYSTERESIS 0x01CU

#endif /* SOCPUPPET_REGS_ACCELERATOR_TELEMETRY_H_ */
