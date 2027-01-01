"""🎭 A host's side of a card's telemetry, on its registers.

What a driver does with the telemetry page of a card that has one: it finds
the page, reads what the sensors say, and asks for warning limits
(docs/models/card-telemetry.md). Its steps are pieces of a host's script.
"""

from typing import NamedTuple

import socpuppet as sp
from socpuppet.regs import accelerator_rings, accelerator_telemetry


class SensorWords(NamedTuple):
    """What the page says of one sensor, each word by its name."""

    kind: int
    state: int
    reading: int
    warning_asked: int
    warning: int
    warning_highest: int
    critical: int
    hysteresis: int


class TelemetryHost:
    """🎭 The host's side of the telemetry page of the card at `registers`."""

    def __init__(self, *, registers):
        self._registers = registers

    def sensor(self, number):
        """All that the page says of sensor `number`, as signed numbers."""
        at = yield from self._sensor_at(number)
        words = []
        for name in SensorWords._fields:
            offset = getattr(accelerator_telemetry, f"SENSOR_{name.upper()}")
            word = yield sp.read32(at + offset)
            words.append(word - (word >> 31 << 32))
        return SensorWords(*words)

    def get(self, register):
        """The value of one of the page's own registers, by its name."""
        page = yield from self._page_at()
        return (
            yield sp.read32(page + getattr(accelerator_telemetry, register))
        )

    def ask_for_a_warning(self, number, limit):
        """Ask for a warning limit for sensor `number`, and wait for nothing."""
        at = yield from self._sensor_at(number)
        yield sp.write32(
            at + accelerator_telemetry.SENSOR_WARNING_ASKED, limit & 0xFFFF_FFFF
        )

    def wait_for_looks(self, count=1):
        """Wait until so many looks have begun and ended since now.

        One may be under way, so it is the one after that which counts."""
        last = (yield from self.get("LOOKS")) + 1 + count
        yield from self.wait_until_it_has_looked(last)

    def wait_until_it_has_looked(self, times):
        """Wait until the firmware has had so many looks since the reset."""
        while (yield from self.get("LOOKS")) < times:
            yield sp.wait(sp.us(20))

    def _page_at(self):
        offset = yield sp.read32(self._registers + accelerator_rings.TELEMETRY)
        return self._registers + offset

    def _sensor_at(self, number):
        return (
            (yield from self._page_at())
            + accelerator_telemetry.SENSOR
            + number * accelerator_telemetry.SENSOR_STRIDE
        )
