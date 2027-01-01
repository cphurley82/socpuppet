"""🎭 How the stand-in for a card's firmware looks after the card's sensors.

A card with telemetry has sensors on an I2C bus of its CPU's. Its firmware
looks at each of them ten times a second, writes what they say in the
telemetry page for the host to read, and says so once when a reading crosses
a limit (docs/models/card-telemetry.md). `Telemetry` does that. What a card
that is too hot does with its runs is for the firmware to say
(`socpuppet.accelerator_firmware`).

💡 A byte takes 90 µs on the bus, and the firmware has a loop to get back to.
So nothing here waits for the bus: each time round the loop, `get_on` sees
whether the last byte is over, and if so sends the next. A look is twenty
bytes or so.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Generator
from typing import NamedTuple

from socpuppet.accelerator_error_reports import ErrorReports, Work
from socpuppet.ops import Steps, now, read32, write32
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    accelerator_telemetry,
    i2c_controller,
)
from socpuppet.time import ms

#: How many milliseconds there are between two looks.
_LOOK_EVERY_MS = 100
#: How many looks in a row a sensor has missed when it has a fault.
_MISSES_OF_A_FAULT = 3
#: How long a byte may take. 🎓 At the bus's 100 kHz it takes
#: less than a tenth of one: a byte that takes longer is on a bus that is
#: stuck, by a chip that holds its clock low.
_PATIENCE = ms(1)
#: What the bus's clock is made with: the controller's 50 MHz over five times
#: one more than this is 100 kHz, which every I2C chip can do.
_PRESCALE = 99
#: A start, which is written with the byte after it, the address.
_START = i2c_controller.COMMAND_START | i2c_controller.COMMAND_WRITE
#: The bit of an address's byte that makes the transfer a read.
_READ = 1

#: The lowest a warning limit can be set to, and how far below a limit a
#: reading is back: a degree and five, or a watt and five.
_LOWEST_WARNING = 1_000
_HYSTERESIS = 5_000
#: The most the card is built to draw, and so the highest its warning can be.
_BUILT_FOR = 100_000


class SensorsAt(NamedTuple):
    """Where a card's sensors are."""

    #: The I2C controller's registers, on the CPU's bus.
    controller: int
    #: Each sensor's address on the I2C bus.
    board: int
    engines: int
    memory: int
    power: int


class _Byte(NamedTuple):
    """A command for the controller: a byte on the bus, and what is round it."""

    command: int
    data: int = 0


class _Heard(NamedTuple):
    """What came of a byte."""

    is_acknowledged: bool
    data: int


#: What is said to a sensor, a byte at a time: each `_Byte` it yields is sent
#: what came of it. It returns the reading, or None if the sensor is silent.
type _Talk = Generator[_Byte, _Heard, int | None]


def _write_register(device: int, pointer: int, value: int) -> _Talk:
    """Put `value` in a register. Returns it, or None if it was not taken."""
    for byte in (
        _Byte(_START, device << 1),
        _Byte(i2c_controller.COMMAND_WRITE, pointer),
        _Byte(i2c_controller.COMMAND_WRITE, value >> 8),
        _Byte(
            i2c_controller.COMMAND_WRITE | i2c_controller.COMMAND_STOP,
            value & 0xFF,
        ),
    ):
        if not (yield byte).is_acknowledged:
            return (yield from _leave_the_bus())
    return value


def _leave_the_bus() -> _Talk:
    """End a transfer that the device did not acknowledge: it said nothing."""
    yield _Byte(i2c_controller.COMMAND_STOP)
    return None


def _read_register(device: int, pointer: int) -> _Talk:
    """What is in a register, 16 bits, or None if the device is silent."""
    for byte in (
        _Byte(_START, device << 1),
        _Byte(i2c_controller.COMMAND_WRITE, pointer),
        _Byte(_START, device << 1 | _READ),
    ):
        if not (yield byte).is_acknowledged:
            return (yield from _leave_the_bus())
    high = yield _Byte(i2c_controller.COMMAND_READ)
    low = yield _Byte(
        i2c_controller.COMMAND_READ
        | i2c_controller.COMMAND_NACK
        | i2c_controller.COMMAND_STOP
    )
    return high.data << 8 | low.data


class _Temperature:
    """An LM75, as its driver has it: thousandths of a degree."""

    KIND = accelerator_telemetry.SENSOR_KIND_TEMPERATURE
    _TEMPERATURE = 0

    def set_up(self, device: int) -> _Talk:
        """Nothing to do: it measures from power-on."""
        yield from ()
        return 0

    def read(self, device: int) -> _Talk:
        """The temperature: eighths of a degree, in the top eleven bits."""
        raw = yield from _read_register(device, self._TEMPERATURE)
        if raw is None:
            return None
        return (_signed(raw, bits=16) >> 5) * 125


class _Power:
    """An INA226, as its driver has it: thousandths of a watt."""

    KIND = accelerator_telemetry.SENSOR_KIND_POWER
    _POWER, _CALIBRATION = 3, 5
    #: For the card's shunt of 2 mOhm, and a step of the current of 1.25 mA.
    #: 🎓 A step of the power is 25 of those, at a volt: 31.25 mW.
    _CALIBRATED = 2048

    def set_up(self, device: int) -> _Talk:
        """Tell it how big the shunt is. Until then it says 0 W."""
        return (
            yield from _write_register(
                device, self._CALIBRATION, self._CALIBRATED
            )
        )

    def read(self, device: int) -> _Talk:
        """The power."""
        raw = yield from _read_register(device, self._POWER)
        return None if raw is None else raw * 125 // 4


@dataclasses.dataclass
class _Sensor:
    """One of the card's sensors, its limits, and how it stands."""

    number: int
    address: int
    chip: _Temperature | _Power
    #: The card's own limits: the warning, and the critical one, or 0 if it has
    #: none.
    own_warning: int
    critical: int
    #: The warning limit in force.
    warning: int = 0
    #: The last reading, unless it is silent or has not been looked at.
    reading: int | None = None
    is_past_warning: bool = False
    is_past_critical: bool = False
    #: How many looks in a row it has missed.
    misses: int = 0
    #: Whether it was silent at the first look, as it was to be set up. It is
    #: not asked again.
    is_lost: bool = False

    def ask(self, *, is_first: bool) -> _Talk:
        """The reading, or None: its first is taken once it is set up."""
        if is_first and (yield from self.chip.set_up(self.address)) is None:
            return None
        return (yield from self.chip.read(self.address))

    @property
    def highest_warning(self) -> int:
        """The highest the warning can be set to: a warning comes first."""
        return self.critical - _HYSTERESIS if self.critical else _BUILT_FOR

    @property
    def state(self) -> int:
        """Its `STATE`, as the telemetry page has it."""
        if self.misses >= _MISSES_OF_A_FAULT:
            return accelerator_telemetry.SENSOR_STATE_FAULT
        if self.reading is None:
            return 0
        state = accelerator_telemetry.SENSOR_STATE_VALID
        if self.is_past_warning:
            state |= accelerator_telemetry.SENSOR_STATE_WARNING
        if self.is_past_critical:
            state |= accelerator_telemetry.SENSOR_STATE_CRITICAL
        return state


def _is_past(reading: int, limit: int, *, was: bool) -> bool:
    """Whether `reading` is past `limit`, or not back from it: it `was`."""
    return reading > limit - _HYSTERESIS if was else reading >= limit


class Telemetry:
    """🎭 The card's sensors, on their way to its host.

    `frontend` is where the frontend's registers are, and `at` where the
    sensors are. `reports` has the errors. `mark_the_runs` is done as a critical
    limit is crossed: it notes that the runs under way are to be stopped for
    it, and says whose work that hit, or None if it was nobody's. They are
    stopped once the error is reported.
    """

    def __init__(
        self,
        *,
        frontend: int,
        at: SensorsAt,
        reports: ErrorReports,
        mark_the_runs: Callable[[], Steps[Work | None]],
    ) -> None:
        self._frontend = frontend
        self._page = frontend + accelerator_frontend.SIZE
        self._at = at
        self._reports = reports
        self._mark_the_runs = mark_the_runs
        chip = _Temperature()
        self._sensors = (
            _Sensor(0, at.board, chip, own_warning=70_000, critical=85_000),
            _Sensor(1, at.engines, chip, own_warning=90_000, critical=100_000),
            _Sensor(2, at.memory, chip, own_warning=85_000, critical=95_000),
            _Sensor(3, at.power, _Power(), own_warning=75_000, critical=0),
        )
        #: How many looks are over.
        self._looks = 0
        #: When the look that is under way began, or the last, and when its
        #: last byte was sent, in simulated time.
        self._began = 0
        self._sent = 0
        #: What is still to be asked in the look that is under way, the one
        #: that is being asked first, and what is said to that one: None until
        #: the bus is free for its first byte.
        self._to_ask: list[_Sensor] = []
        self._talk: _Talk | None = None

    @property
    def has_looked(self) -> bool:
        """Whether the first look is over: until then no run may begin."""
        return self._looks > 0

    @property
    def is_too_hot(self) -> bool:
        """Whether the card is past a critical limit: it does no runs."""
        return any(sensor.is_past_critical for sensor in self._sensors)

    def start(self) -> Steps[None]:
        """Fill the page in, switch the bus on, and begin the first look.

        Once this is done the card may say that it is ready.
        """
        yield from self._tell(accelerator_telemetry.LOOK_EVERY, _LOOK_EVERY_MS)
        for sensor in self._sensors:
            for register, value in (
                (accelerator_telemetry.SENSOR_KIND, sensor.chip.KIND),
                (accelerator_telemetry.SENSOR_CRITICAL, sensor.critical),
                (
                    accelerator_telemetry.SENSOR_WARNING_HIGHEST,
                    sensor.highest_warning,
                ),
                (accelerator_telemetry.SENSOR_HYSTERESIS, _HYSTERESIS),
            ):
                yield from self._tell_of(sensor, register, value)
        yield from self._take_the_limits()
        enabled = yield read32(
            self._frontend + accelerator_frontend.INTERRUPT_ENABLE
        )
        yield write32(
            self._frontend + accelerator_frontend.INTERRUPT_ENABLE,
            enabled | accelerator_frontend.INTERRUPT_ENABLE_WARNING_ASKED,
        )
        for register, value in (
            (i2c_controller.PRESCALE_LOW, _PRESCALE & 0xFF),
            (i2c_controller.PRESCALE_HIGH, _PRESCALE >> 8),
            (i2c_controller.CONTROL, i2c_controller.CONTROL_ENABLE),
        ):
            yield write32(self._at.controller + register, value)
        yield from self._begin((yield now()))

    def get_on(self) -> Steps[None]:
        """Do what there is to do just now, and wait for nothing."""
        status = yield read32(self._frontend + accelerator_frontend.STATUS)
        if status & accelerator_frontend.STATUS_WARNING_ASKED:
            # Acknowledged before the limits are read, so that one that is
            # asked for meanwhile is heard the next time.
            yield write32(
                self._frontend + accelerator_frontend.STATUS,
                accelerator_frontend.STATUS_WARNING_ASKED,
            )
            yield from self._take_the_limits()
        time = yield now()
        if self._to_ask:
            yield from self._get_on_with_the_look(time)
        elif time - self._began >= ms(_LOOK_EVERY_MS):
            yield from self._begin(time)

    # ---- The limits.

    def _take_the_limits(self) -> Steps[None]:
        """Have each warning limit be the one the host asks for, or nearly."""
        for sensor in self._sensors:
            asked = _signed(
                (
                    yield read32(
                        self._place_of(
                            sensor, accelerator_telemetry.SENSOR_WARNING_ASKED
                        )
                    )
                )
            )
            warning = (
                min(max(asked, _LOWEST_WARNING), sensor.highest_warning)
                if asked
                else sensor.own_warning
            )
            if warning == sensor.warning:
                continue
            sensor.warning = warning
            yield from self._tell_of(
                sensor, accelerator_telemetry.SENSOR_WARNING, warning
            )
            yield from self._compare(sensor)

    def _compare(self, sensor: _Sensor) -> Steps[None]:
        """Hold the last reading against the limits, and say what it crossed."""
        was_past_warning = sensor.is_past_warning
        was_past_critical = sensor.is_past_critical
        reading = sensor.reading
        sensor.is_past_warning = reading is not None and _is_past(
            reading, sensor.warning, was=was_past_warning
        )
        sensor.is_past_critical = (
            reading is not None
            and sensor.critical != 0
            and _is_past(reading, sensor.critical, was=was_past_critical)
        )
        yield from self._tell_of(
            sensor, accelerator_telemetry.SENSOR_STATE, sensor.state
        )
        if sensor.is_past_warning and not was_past_warning:
            yield from self._report(
                sensor, accelerator_event.SEVERITY_CORRECTED
            )
        if sensor.is_past_critical and not was_past_critical:
            yield from self._report(
                sensor,
                accelerator_event.SEVERITY_CONTAINED,
                hit=(yield from self._mark_the_runs()),
            )

    def _report(
        self, sensor: _Sensor, severity: int, *, hit: Work | None = None
    ) -> Steps[None]:
        yield from self._reports.report(
            accelerator_event.SOURCE_SENSOR,
            severity,
            where=sensor.number,
            hit=hit,
            reading=sensor.reading,
        )

    # ---- A look.

    def _begin(self, time: int) -> Steps[None]:
        """Begin a look at every sensor."""
        self._began = self._sent = time
        self._to_ask = list(self._sensors)
        self._talk = None
        yield from self._get_on_with_the_look(time)

    def _get_on_with_the_look(self, time: int) -> Steps[None]:
        """Send the next byte, if the last is over, and take what it ended."""
        controller = self._at.controller
        status = yield read32(controller + i2c_controller.STATUS)
        if status & i2c_controller.STATUS_TRANSFER_IN_PROGRESS:
            if time - self._sent >= _PATIENCE:
                # The bus is stuck, and with it every sensor not asked yet.
                while self._to_ask:
                    yield from self._take(self._to_ask.pop(0), None)
                yield from self._finish()
            return
        heard = _Heard(
            is_acknowledged=not status & i2c_controller.STATUS_NO_ACK,
            data=(yield read32(controller + i2c_controller.RECEIVE)),
        )
        while self._to_ask:
            sensor = self._to_ask[0]
            byte, reading = self._say_next(sensor, heard)
            if byte is not None:
                yield write32(controller + i2c_controller.TRANSMIT, byte.data)
                yield write32(controller + i2c_controller.COMMAND, byte.command)
                self._sent = time
                return
            del self._to_ask[0]
            self._talk = None
            yield from self._take(sensor, reading)
        yield from self._finish()

    def _say_next(
        self, sensor: _Sensor, heard: _Heard
    ) -> tuple[_Byte | None, int | None]:
        """The next byte for `sensor`, or None and what it said in the end."""
        if sensor.is_lost:
            return None, None
        try:
            if self._talk is None:
                self._talk = sensor.ask(is_first=not self.has_looked)
                return next(self._talk), None
            return self._talk.send(heard), None
        except StopIteration as finished:
            return None, finished.value

    def _take(self, sensor: _Sensor, reading: int | None) -> Steps[None]:
        """Take what `sensor` said at this look, which is None for nothing."""
        if reading is not None:
            sensor.misses = 0
            sensor.reading = reading
            yield from self._tell_of(
                sensor,
                accelerator_telemetry.SENSOR_READING,
                reading & 0xFFFF_FFFF,
            )
            yield from self._compare(sensor)
            return
        if not self.has_looked:
            sensor.is_lost = True
        sensor.misses += 1
        if sensor.misses == _MISSES_OF_A_FAULT:
            # With no reading it is past no limit.
            sensor.reading = None
            yield from self._compare(sensor)
            yield from self._report(
                sensor, accelerator_event.SEVERITY_CORRECTED
            )

    def _finish(self) -> Steps[None]:
        """The look is over, and all that came of it is said."""
        self._talk = None
        self._looks += 1
        yield from self._tell(accelerator_telemetry.LOOKS, self._looks)

    # ---- The devices.

    def _tell(self, register: int, value: int) -> Steps[None]:
        """Write a word of the telemetry page."""
        yield write32(self._page + register, value)

    def _tell_of(
        self, sensor: _Sensor, register: int, value: int
    ) -> Steps[None]:
        """Write a word of `sensor`'s own."""
        yield write32(self._place_of(sensor, register), value)

    def _place_of(self, sensor: _Sensor, register: int) -> int:
        return (
            self._page
            + accelerator_telemetry.SENSOR
            + sensor.number * accelerator_telemetry.SENSOR_STRIDE
            + register
        )


def _signed(value: int, *, bits: int = 32) -> int:
    """A word of so many `bits` as the signed number it holds."""
    return value - (1 << bits) if value >> (bits - 1) else value
