"""Accelerator telemetry: the registers.

The telemetry page of the card's frontend: what the card's sensors say, and
their limits. The card's CPU has the same page after its own registers, and
writes there what the host only reads here.

Generated from regs/accelerator_telemetry.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x1000

#: How many looks at its sensors the firmware has had since the card was
#: powered on or reset. One that stands still is a firmware that does.
LOOKS = 0x000

#: How many milliseconds there are between two looks.
LOOK_EVERY = 0x004

#: How many errors whose source is `SENSOR` the card corrected since it was
#: powered on or reset, counted by the frontend as `ERRORS` are: a sensor past
#: its warning limit, or one that does not answer.
SENSOR_ERRORS_CORRECTED = 0x010

#: How many it went on from with something lost: a sensor past its critical
#: limit.
SENSOR_ERRORS_CONTAINED = 0x014

#: How many it could not go on from, which is 0 or 1.
SENSOR_ERRORS_FATAL = 0x018

#: The card's sensors, by number: eight words for each. All zero, which is a
#: `KIND` of `NONE`, where there is no sensor.
SENSOR = 0x100
SENSOR_STRIDE = 0x020
SENSOR_COUNT = 8

#: What the sensor measures, and so what its other numbers are in.
SENSOR_KIND = 0x000
#: There is no such sensor, or no firmware that looks at it.
SENSOR_KIND_NONE = 0
#: A temperature, in thousandths of a degree Celsius.
SENSOR_KIND_TEMPERATURE = 1
#: A power, in thousandths of a watt.
SENSOR_KIND_POWER = 2

#: How the sensor is.
SENSOR_STATE = 0x004
#: There is a reading.
SENSOR_STATE_VALID = 1 << 0
#: It is past the warning limit, or has not come back by the hysteresis since.
SENSOR_STATE_WARNING = 1 << 1
#: It is past the critical limit, or has not come back by the hysteresis
#: since.
SENSOR_STATE_CRITICAL = 1 << 2
#: The sensor does not answer.
SENSOR_STATE_FAULT = 1 << 3

#: The last reading, a signed number.
SENSOR_READING = 0x008

#: The host's: the warning limit it wants. 0, as after every reset of the
#: card, asks for the card's own. Writing it tells the card's CPU, in its
#: `STATUS.WARNING_ASKED`, and `WARNING` says what the card made of it.
#: Disabling the card leaves it as it is.
SENSOR_WARNING_ASKED = 0x00C

#: The warning limit in force.
SENSOR_WARNING = 0x010

#: The highest the warning limit can be set to.
SENSOR_WARNING_HIGHEST = 0x014

#: The critical limit, or 0 if the sensor has none.
SENSOR_CRITICAL = 0x018

#: How far below a limit a reading has to fall before it counts as back.
SENSOR_HYSTERESIS = 0x01C
