"""🧵 What a card's host reads of the card's sensors.

A card with telemetry has sensors, and a page of registers where its firmware
writes what they say (docs/models/card-telemetry.md). `CardTelemetry` is what
the runtime makes of that, `Card.telemetry()` gives one, and `TelemetryPage` is
how a driver that works the card's registers comes by it.
"""

from __future__ import annotations

from typing import NamedTuple

from socpuppet.errors import NoTelemetry
from socpuppet.ops import Steps, read32
from socpuppet.regs import (
    accelerator_identity,
    accelerator_rings,
    accelerator_telemetry,
)


class CardTemperature(NamedTuple):
    """🧵 What one of a card's temperature sensors says, in degrees Celsius."""

    #: How hot it was when the card last looked, which it does ten times a
    #: second. None if it has not looked yet, or if the sensor is `silent`.
    celsius: float | None
    #: Where the card says that it is warm, and the highest that this can be
    #: set to (`Card.set_warning`).
    warning: float
    highest_warning: float
    #: Where the card stops its runs until it has cooled. Nobody can move it.
    critical: float
    #: How far below a limit it has to fall before it is back from it.
    hysteresis: float
    #: Whether it is past each limit, or not back from it yet: the card's word,
    #: and no comparison of the numbers here.
    past_warning: bool
    past_critical: bool
    #: Whether the sensor does not answer.
    silent: bool


class CardPower(NamedTuple):
    """🧵 What a card's power meter says, in watts.

    Each is as a `CardTemperature`'s. A power has no critical limit.
    """

    watts: float | None
    warning: float
    highest_warning: float
    hysteresis: float
    past_warning: bool
    silent: bool


class CardTelemetry(NamedTuple):
    """🧵 What a card says of itself: how hot it is, and what it draws."""

    #: The air the card gets, more or less; the chip, where the engines are;
    #: and the memory chips.
    board: CardTemperature
    engines: CardTemperature
    memory: CardTemperature
    #: What the whole card draws.
    power: CardPower
    #: How many looks the card has had at its sensors since it was powered on
    #: or reset. If it stands still, so does the card's firmware.
    looks: int


class _Measured(NamedTuple):
    """What one of a card's sensors measures, and how that is written."""

    #: What a `CardTelemetry` calls it.
    name: str
    #: What a line in a log calls it, which is hwmon's label for it too.
    label: str
    unit: str
    kind: int = accelerator_telemetry.SENSOR_KIND_TEMPERATURE


class _Words(NamedTuple):
    """What the page says of one sensor: in thousandths, but for `state`."""

    state: int
    #: None if there is none.
    reading: int | None
    warning: int
    highest_warning: int
    critical: int
    hysteresis: int


#: The sensors that a card has, by their numbers.
_SENSORS = (
    _Measured("board", "board", "C"),
    _Measured("engines", "engines", "C"),
    _Measured("memory", "memory", "C"),
    _Measured("power", "card", "W", accelerator_telemetry.SENSOR_KIND_POWER),
)


class TelemetryPage:
    """🧵 A driver's side of a card's telemetry page, if the card has one.

    `registers` is where the card's BAR0 is.
    """

    def __init__(self, *, registers: int) -> None:
        self._registers = registers
        #: Where the page is, or 0 if there is none, once that is known. It is
        #: the same for as long as there is the card.
        self._at: int | None = None

    def read(self) -> Steps[CardTelemetry]:
        """What the sensors say. Raises NoTelemetry if none say anything."""
        yield from self._refuse_if_nobody_looks()
        said = []
        for number in range(len(_SENSORS)):
            said.append((yield from self._words_of(number)))
        board, engines, memory, power = said
        looks = yield from self._get(accelerator_telemetry.LOOKS)
        # A reset in the middle of this has cleared the page.
        yield from self._refuse_if_nobody_looks()
        return CardTelemetry(
            _temperature(board),
            _temperature(engines),
            _temperature(memory),
            _power(power),
            looks,
        )

    def _refuse_if_nobody_looks(self) -> Steps[None]:
        """Raise NoTelemetry unless the card's firmware looks at its sensors."""
        if not (yield from self._is_there()):
            raise NoTelemetry(
                "This card does not say how hot it is: it has no sensors. "
                "Describe it with some, as accelerator(errors=True, "
                "telemetry=True): docs/models/card-telemetry.md says what "
                "they will tell you."
            )
        for number, sensor in enumerate(_SENSORS):
            kind = yield from self._get_of(
                number, accelerator_telemetry.SENSOR_KIND
            )
            # Of all that the firmware writes as it starts, this is the last.
            warning = yield from self._get_of(
                number, accelerator_telemetry.SENSOR_WARNING
            )
            if kind != sensor.kind or not warning:
                raise _nobody_looks()

    def _words_of(self, number: int) -> Steps[_Words]:
        """All that the page says of sensor `number`."""
        before = yield from self._get_of(
            number, accelerator_telemetry.SENSOR_STATE
        )
        reading = yield from self._get_of(
            number, accelerator_telemetry.SENSOR_READING
        )
        # ⚠️ Once more: where there is no reading there is a 0, which would be a
        # temperature. The card's first look may come just after that 0 is
        # read, and a reset just before.
        state = yield from self._get_of(
            number, accelerator_telemetry.SENSOR_STATE
        )
        limits = []
        for register in (
            accelerator_telemetry.SENSOR_WARNING,
            accelerator_telemetry.SENSOR_WARNING_HIGHEST,
            accelerator_telemetry.SENSOR_CRITICAL,
            accelerator_telemetry.SENSOR_HYSTERESIS,
        ):
            limits.append((yield from self._get_of(number, register)))
        is_valid = before & state & accelerator_telemetry.SENSOR_STATE_VALID
        return _Words(state, reading if is_valid else None, *limits)

    def error_counts(self) -> Steps[tuple[int, int, int]]:
        """How many errors the sensors have had: corrected, contained, fatal.

        Since the card was powered on or last reset. None, on a card with no
        such page.
        """
        if not (yield from self._is_there()):
            return 0, 0, 0
        return (
            (
                yield from self._get(
                    accelerator_telemetry.SENSOR_ERRORS_CORRECTED
                )
            ),
            (
                yield from self._get(
                    accelerator_telemetry.SENSOR_ERRORS_CONTAINED
                )
            ),
            (yield from self._get(accelerator_telemetry.SENSOR_ERRORS_FATAL)),
        )

    def limit(self, number: int, *, is_critical: bool) -> Steps[int | None]:
        """The limit of sensor `number`, the warning or the critical one.

        It is in thousandths, or None if the page has none. ⚠️ The number may be
        the card's word, which is not trusted: beyond the last sensor are
        somebody else's registers.
        """
        if number >= accelerator_telemetry.SENSOR_COUNT or not (
            yield from self._is_there()
        ):
            return None
        register = (
            accelerator_telemetry.SENSOR_CRITICAL
            if is_critical
            else accelerator_telemetry.SENSOR_WARNING
        )
        return (yield from self._get_of(number, register)) or None

    def _is_there(self) -> Steps[bool]:
        """Whether the card has the page. It is asked once."""
        if self._at is None:
            offset: int = yield read32(
                self._registers + accelerator_rings.TELEMETRY
            )
            self._at = self._registers + offset if offset else 0
        return self._at != 0

    def _get(self, register: int) -> Steps[int]:
        """A word of the page, which is there."""
        assert self._at, "Nobody has asked whether there is a page."
        value: int = yield read32(self._at + register)
        return value

    def _get_of(self, number: int, register: int) -> Steps[int]:
        """A word of sensor `number`'s own, as the signed number it is."""
        value = yield from self._get(
            accelerator_telemetry.SENSOR
            + number * accelerator_telemetry.SENSOR_STRIDE
            + register
        )
        return value - (1 << 32) if value >> 31 else value


def _nobody_looks() -> NoTelemetry:
    """The error for a page that no firmware has filled in."""
    return NoTelemetry(
        "Nobody is looking at this card's sensors. If the card was reset just "
        "now, its firmware has not started yet: recover() waits for that. "
        "Otherwise its firmware is from before cards had telemetry, which "
        f"came with version {accelerator_identity.INTERFACE_VERSION_NINTH} of "
        "the host interface. identify() says which it speaks. Give it newer "
        "firmware."
    )


def _temperature(said: _Words) -> CardTemperature:
    return CardTemperature(
        celsius=_in_units(said.reading),
        warning=said.warning / 1000,
        highest_warning=said.highest_warning / 1000,
        critical=said.critical / 1000,
        hysteresis=said.hysteresis / 1000,
        past_warning=_has(said, accelerator_telemetry.SENSOR_STATE_WARNING),
        past_critical=_has(said, accelerator_telemetry.SENSOR_STATE_CRITICAL),
        silent=_has(said, accelerator_telemetry.SENSOR_STATE_FAULT),
    )


def _power(said: _Words) -> CardPower:
    return CardPower(
        watts=_in_units(said.reading),
        warning=said.warning / 1000,
        highest_warning=said.highest_warning / 1000,
        hysteresis=said.hysteresis / 1000,
        past_warning=_has(said, accelerator_telemetry.SENSOR_STATE_WARNING),
        silent=_has(said, accelerator_telemetry.SENSOR_STATE_FAULT),
    )


def _in_units(thousandths: int | None) -> float | None:
    return None if thousandths is None else thousandths / 1000


def _has(said: _Words, bit: int) -> bool:
    return bool(said.state & bit)


def what_it_said(number: int, reading: int | None) -> str:
    """What sensor `number` measures and said, for a line in a log."""
    if reading is None:
        return f"{_measured(number).label} does not answer"
    return f"{_measured(number).label} at {with_unit(number, reading)}"


def with_unit(number: int, thousandths: int) -> str:
    """A reading of sensor `number`, or a limit, as a person writes it."""
    return f"{thousandths / 1000:.1f} {_measured(number).unit}".rstrip()


def _measured(number: int) -> _Measured:
    if number < len(_SENSORS):
        return _SENSORS[number]
    # A card of a later make may have more.
    return _Measured("", f"sensor {number}", "")
