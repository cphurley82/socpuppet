"""🧵 What a card's host reads of the card's sensors.

A card with telemetry has sensors, and a page of registers where its firmware
writes what they say (docs/models/card-telemetry.md). `TelemetryPage` is how a
driver that works the card's registers comes by it.
"""

from __future__ import annotations

from typing import NamedTuple

from socpuppet.ops import Steps, read32
from socpuppet.regs import accelerator_rings, accelerator_telemetry


class _Measured(NamedTuple):
    """What one of a card's sensors measures, and how that is written."""

    #: What a `CardTelemetry` calls it.
    name: str
    #: What a line in a log calls it, which is hwmon's label for it too.
    label: str
    unit: str


#: The sensors that a card has, by their numbers.
_SENSORS = (
    _Measured("board", "board", "C"),
    _Measured("engines", "engines", "C"),
    _Measured("memory", "memory", "C"),
    _Measured("power", "card", "W"),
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
