"""🎭 A host's side of a card's errors, on its registers.

What a driver does with a card that reports its errors, and no more: it sets
the event ring up, reads the records, reads the counts, and sees whether the
card has died (docs/models/card-errors.md). Its steps are pieces of a host's
script.
"""

import socpuppet as sp
from scripts import with_a_say
from socpuppet.accelerator_messages import Event
from socpuppet.boards.accelerator import card_registers
from socpuppet.regs import (
    accelerator_dump,
    accelerator_event,
    accelerator_rings,
    accelerator_telemetry,
)

#: How a host reads the state of the first card, and of the second.
_LOOKS_AT_STATUS = [
    sp.read32(card_registers(number) + accelerator_rings.STATUS)
    for number in range(2)
]

SLOTS = 4


def leaving_the_errors_to_the_test(host):
    """The script `host`, with the runtime in it leaving the cards' errors to
    an `EventHost`.

    An event ring has one reader, and the runtime would be it: it looks, as it
    enables a card, whether the card reports errors, and here it reads that
    none does."""

    def say(operation, answer):
        yield from ()
        if operation in _LOOKS_AT_STATUS:
            return answer & ~accelerator_rings.STATUS_ERRORS
        return answer

    return with_a_say(host, say)


#: Where a source's count of each severity is, among that source's.
_COUNTS = {
    accelerator_event.SEVERITY_CORRECTED: accelerator_rings.ERRORS_CORRECTED,
    accelerator_event.SEVERITY_CONTAINED: accelerator_rings.ERRORS_CONTAINED,
    accelerator_event.SEVERITY_FATAL: accelerator_rings.ERRORS_FATAL,
}
#: And where a sensor's are, in the telemetry page.
_SENSORS_COUNTS = {
    accelerator_event.SEVERITY_CORRECTED: (
        accelerator_telemetry.SENSOR_ERRORS_CORRECTED
    ),
    accelerator_event.SEVERITY_CONTAINED: (
        accelerator_telemetry.SENSOR_ERRORS_CONTAINED
    ),
    accelerator_event.SEVERITY_FATAL: (
        accelerator_telemetry.SENSOR_ERRORS_FATAL
    ),
}


class EventHost:
    """🎭 The host's side of the errors of the card at `registers`.

    `memory` is where the event ring goes in the host's memory, of `SLOTS`
    records unless told.
    """

    def __init__(self, *, registers, memory, slots=SLOTS):
        self._registers = registers
        self._memory = memory
        self._slots = slots

    @property
    def ring(self):
        """Where the event ring is in the host's memory."""
        return range(
            self._memory, self._memory + self._slots * accelerator_event.SIZE
        )

    def enable(self):
        """Set the ring up, enable it, and wait for the card."""
        for register, value in {
            "EVENT_BASE_LOW": self._memory & 0xFFFF_FFFF,
            "EVENT_BASE_HIGH": self._memory >> 32,
            "EVENT_SLOTS": self._slots,
            "EVENT_CONTROL": accelerator_rings.EVENT_CONTROL_ENABLE,
        }.items():
            yield from self.set(register, value)
        yield from self.wait_until(
            "EVENT_STATUS", accelerator_rings.EVENT_STATUS_READY
        )

    @property
    def room(self):
        """Where a crash dump goes in the host's memory: behind the ring."""
        return range(
            self.ring.stop, self.ring.stop + accelerator_dump.LENGTH_MOST
        )

    def give_room(self):
        """Let the card write a crash dump in the `room`. The ring is
        enabled."""
        yield from self.set(
            "EVENT_CONTROL",
            accelerator_rings.EVENT_CONTROL_ENABLE
            | accelerator_rings.EVENT_CONTROL_DUMP_ROOM,
        )

    def has_given_room(self):
        """Whether the room is the card's, which has not used it yet."""
        return bool(
            (yield from self.get("EVENT_CONTROL"))
            & accelerator_rings.EVENT_CONTROL_DUMP_ROOM
        )

    def disable(self):
        """Disable the ring, and wait for the card to let go of it."""
        yield from self.set("EVENT_CONTROL", 0)
        while (yield from self.get("EVENT_STATUS")) & (
            accelerator_rings.EVENT_STATUS_RELEASING
        ):
            yield sp.wait(sp.us(1))

    def take_records(self):
        """The records that are waiting, which it takes. It may be none."""
        head = yield from self.get("EVENT_HEAD")
        records = []
        while head != (yield from self.get("EVENT_TAIL")):
            slot = yield sp.read(
                self._memory + head * accelerator_event.SIZE,
                accelerator_event.SIZE,
            )
            records.append(Event.from_bytes(slot))
            head = (head + 1) % self._slots
            yield from self.set("EVENT_HEAD", head)
        return records

    def next_records(self, count=1):
        """The next `count` records at least, waiting for them."""
        records = []
        while len(records) < count:
            records += yield from self.take_records()
            yield sp.wait(sp.us(1))
        return records

    def count(self, source, severity):
        """How many errors of `source` and `severity` there have been."""
        if source == accelerator_event.SOURCE_SENSOR:
            page = yield from self.get("TELEMETRY")
            return (
                yield sp.read32(
                    self._registers + page + _SENSORS_COUNTS[severity]
                )
            )
        return (
            yield sp.read32(
                self._registers
                + accelerator_rings.ERRORS
                + (source - 1) * accelerator_rings.ERRORS_STRIDE
                + _COUNTS[severity]
            )
        )

    def wait_for_errors(self, last):
        """Wait until the card has counted its error number `last`."""
        while (yield from self.get("ERROR_SEQUENCE")) < last:
            yield sp.wait(sp.us(1))

    def wait_for_lost_records(self, count):
        """Wait until the card has had `count` errors that it could write no
        record of."""
        while (yield from self.get("EVENTS_LOST")) < count:
            yield sp.wait(sp.us(1))

    def wait_until_it_dies(self):
        """Wait until the card has had an error it cannot go on from."""
        while (yield from self.get("FATAL")) == accelerator_rings.FATAL_NONE:
            yield sp.wait(sp.us(1))

    def wait_until(self, register, bits):
        """Wait until `bits` of a register are not all clear."""
        while not (yield from self.get(register)) & bits:
            yield sp.wait(sp.us(1))

    def get(self, register):
        """The value of one of the card's registers, by its name."""
        return (yield sp.read32(self._at(register)))

    def set(self, register, value):
        yield sp.write32(self._at(register), value)

    def _at(self, register):
        return self._registers + getattr(accelerator_rings, register)
