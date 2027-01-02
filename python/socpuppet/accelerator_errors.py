"""🧵 What a card's host knows of the errors the card has had.

An error is something that went wrong inside the card. A card that reports
them counts each in its registers, and writes a record of it in a ring in its
host's memory (docs/models/card-errors.md). `CardErrors` is what the runtime
has of both, `Card.errors()` gives one, and `ErrorReader` is how a driver that
works the card's registers comes by it. It is also how such a driver comes by
what the card saves of an engine's crash (docs/models/card-crashes.md).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import NamedTuple

from socpuppet.accelerator_boot import name_of
from socpuppet.accelerator_crash_dump import what_crashed
from socpuppet.accelerator_messages import Event, HostBuffer
from socpuppet.accelerator_telemetry import (
    TelemetryPage,
    what_it_said,
    with_unit,
)
from socpuppet.errors import CardKeepsDying, NoErrorReports
from socpuppet.ops import Steps, read, read32, wait, write32
from socpuppet.regs import (
    accelerator_dump,
    accelerator_event,
    accelerator_rings,
)
from socpuppet.time import ms, us

#: How many records the event ring has room for, and one more, since one slot
#: is always empty.
_SLOTS = 32
#: How many bytes of the host's memory the ring takes.
RING_SIZE = _SLOTS * accelerator_event.SIZE
#: How many more go behind it for the card to write a crash dump in.
ROOM_SIZE = accelerator_dump.LENGTH_MOST
#: How many crash dumps are kept. 💡 The first is most often the one worth
#: reading and the last the one just had, so there are a few. They are no more
#: because each may be 64 KiB, and a workload can crash all day.
_MOST_DUMPS = 4
#: How long a card that has died is given to write the record of what it died
#: of, which it does just after it says it has, and how long between looks.
_LAST_RECORD_TIMEOUT = ms(1)
_A_MOMENT = us(1)
#: How many times running a card may die without having answered a request
#: before the driver leaves it be: it would most likely die again, for ever.
_MOST_DEATHS = 3

type Allocate = Callable[[int], HostBuffer]


class SourceCounts(NamedTuple):
    """How many errors one part of a card has had, by how bad each was."""

    corrected: int = 0
    contained: int = 0
    fatal: int = 0


class ErrorCounts(NamedTuple):
    """How many errors a card has had, by the part of it they arose in."""

    memory: SourceCounts = SourceCounts()
    link: SourceCounts = SourceCounts()
    engine: SourceCounts = SourceCounts()
    firmware: SourceCounts = SourceCounts()
    #: A sensor past a limit, or one that does not answer, on a card with
    #: telemetry (docs/models/card-telemetry.md).
    sensor: SourceCounts = SourceCounts()

    @property
    def total(self) -> int:
        """How many there have been, whatever they were."""
        return sum(sum(source) for source in self)

    def plus(self, other: ErrorCounts) -> ErrorCounts:
        """These and `other`'s together."""
        return ErrorCounts(
            *(
                SourceCounts(*(a + b for a, b in zip(mine, its, strict=True)))
                for mine, its in zip(self, other, strict=True)
            )
        )


class ErrorRecord(NamedTuple):
    """A record the card wrote of an error, as its host read it."""

    #: What the card wrote.
    event: Event
    #: How many errors just before it have no record: the event ring was full,
    #: or was not there. They are counted all the same.
    missed: int = 0
    #: Of a sensor past a limit, that limit as it was when the record was
    #: read, in thousandths as `event.reading` is. None if it is not known.
    limit: int | None = None

    def __str__(self) -> str:
        event = self.event
        has_crashed = event.crash != accelerator_event.ENGINE_CRASH_NONE
        line = (
            f"error {event.sequence}: {_event_name(event.source, 'SOURCE_')} "
            f"{_event_name(event.severity, 'SEVERITY_')}, "
            + (
                _crash(event)
                if has_crashed
                else _what_a_sensor_did(event, self.limit)
                if event.source == accelerator_event.SOURCE_SENSOR
                else _place(event.source, event.where)
            )
        )
        if event.channel is not None:
            line += f", hit channel {event.channel}"
        if event.request:
            line += f", failed request {event.request}"
        if event.engine is not None and not has_crashed:
            line += f" on engine {event.engine}"
        if event.dump:
            line += f"; its dump has {event.dump} bytes"
        if event.dump > ROOM_SIZE:
            line += f", it says, and there is room for {ROOM_SIZE}"
        if self.missed:
            line += f" ({self.missed} before it have no record)"
        return line


class CardErrors(NamedTuple):
    """🧵 What a card's host knows of the errors the card has had."""

    #: How many since the card was powered on or last reset, as its registers
    #: say.
    counts: ErrorCounts
    #: How many the card has had in all, with those of before each reset, as
    #: far as this host's driver has seen.
    #: ⚠️ What a reset by somebody else wiped before the driver had looked is
    #: not among them.
    totals: ErrorCounts
    #: How many of `counts` have no record, as its registers say.
    events_lost: int
    #: Every record the driver has read, the oldest first. The errors are
    #: numbered from 1 again after each reset.
    records: tuple[ErrorRecord, ...]


class CardDeath(NamedTuple):
    """What a card died of: an error it could not go on from."""

    #: Where it arose, one of `accelerator_rings.FATAL_*`.
    source: int
    #: Where exactly, as `FATAL_WHERE` says it, in the source's own terms.
    where: int

    def __str__(self) -> str:
        source = name_of(self.source, "FATAL_")
        if self.source == accelerator_rings.FATAL_FIRMWARE and not self.where:
            return f"{source}, which hung, and its watchdog bit"
        return f"{source}, {_place(self.source, self.where)}"


class ErrorReader:
    """🧵 A driver's side of the errors of a card that reports them.

    `registers` is where the card's BAR0 is, and `ring` where in the host's
    memory the event ring goes, of `RING_SIZE` bytes. If it `has_room`, there
    are `ROOM_SIZE` more behind it, for the card to write a crash dump in.
    """

    def __init__(
        self, *, registers: int, ring: int, has_room: bool = False
    ) -> None:
        self._registers = registers
        self._ring = ring
        self._telemetry = TelemetryPage(registers=registers)
        #: Whether there is room for a crash dump, and whether the card has
        #: been given it: since then it is the card's, or has a dump in it.
        self.has_room = has_room
        self._has_given_room = False
        #: The last few crash dumps, the oldest first.
        self.crash_dumps: deque[bytes] = deque(maxlen=_MOST_DUMPS)
        #: Whether the ring is enabled, unless somebody has reset the card.
        self._is_on = False
        #: The slot of the next record to read, and how often that has changed.
        #: ⚠️ Several steps of a host's may read the records at once, and any may
        #: be put aside half way. Each record is taken by the first that has
        #: read it, and one that finds the head moved has read it for nothing.
        self._head = 0
        self._moves = 0
        #: The number of the last error there is a record of, or 0.
        self._last_read = 0
        #: How many records it has read since the card was last reset.
        self._read = 0
        #: The number of the last error of a card that is well up to which
        #: every one has been seen to, or 0: read, or found to have no record.
        self._settled = 0
        #: Every record it has read.
        self._records: list[ErrorRecord] = []
        #: The counts when last read, and all those of before the last reset.
        self._counts = ErrorCounts()
        self._before = ErrorCounts()

    def enable(self) -> Steps[None]:
        """Say where the event ring is, and enable it.

        The card is ready by now. `is_ready` says when it has heard.
        """
        # It is off if somebody has reset the card, and by now it may have had
        # as many errors as it had then.
        yield from self._take_the_records()
        self._move_to(0)
        for register, value in {
            accelerator_rings.EVENT_BASE_LOW: self._ring & 0xFFFF_FFFF,
            accelerator_rings.EVENT_BASE_HIGH: self._ring >> 32,
            accelerator_rings.EVENT_SLOTS: _SLOTS,
            accelerator_rings.EVENT_CONTROL: (
                accelerator_rings.EVENT_CONTROL_ENABLE
            ),
        }.items():
            yield from self._set(register, value)
        # It is not if the card has died meanwhile.
        self._is_on = yield from self._is_enabled()

    def disable(self) -> Steps[None]:
        """Have the card write no more records: `look` for the last first.

        ⚠️ The ring is the host's again once the card `has_let_go`.
        """
        yield from self._set(accelerator_rings.EVENT_CONTROL, 0)
        self._is_on = self._has_given_room = False

    def give_room(self) -> Steps[None]:
        """Let the card write a crash dump behind the ring, if that is enabled.

        ⚠️ A card that writes one may be given room again only once that has
        been read: this is for a card that has none.
        """
        # Somebody else may have reset the card, and to write `ENABLE` now
        # would enable a ring that is nowhere. And so may other steps of this
        # host's, after the look at the register: `_is_on` has that.
        if self.has_room and (yield from self._is_enabled()) and self._is_on:
            yield from self._set(
                accelerator_rings.EVENT_CONTROL,
                accelerator_rings.EVENT_CONTROL_ENABLE
                | accelerator_rings.EVENT_CONTROL_DUMP_ROOM,
            )
            self._has_given_room = True

    def is_ready(self) -> Steps[bool]:
        """Whether the card writes records in the ring."""
        status = yield from self._get(accelerator_rings.EVENT_STATUS)
        return bool(status & accelerator_rings.EVENT_STATUS_READY)

    def has_let_go(self) -> Steps[bool]:
        """Whether the card is done with the ring's memory."""
        status = yield from self._get(accelerator_rings.EVENT_STATUS)
        return not status & accelerator_rings.EVENT_STATUS_RELEASING

    def look(self) -> Steps[CardDeath | None]:
        """Read every record there is. What the card died of, if it has.

        What a driver does when the card interrupts on `EVENT_VECTOR`, and it
        does no harm at any other time. 💡 One register says that there has
        been no error since the last look, and then it is the only one read.
        """
        latest = yield from self._get(accelerator_rings.ERROR_SEQUENCE)
        if latest == self._settled:
            return None
        yield from self._take_the_records()
        if latest != self._counts.total:
            # In case somebody else resets the card before the next look.
            yield from self._read_the_counts()
        source = yield from self._get(accelerator_rings.FATAL)
        if source != accelerator_rings.FATAL_NONE:
            yield from self._wait_for_the_last_record()
            where = yield from self._get(accelerator_rings.FATAL_WHERE)
            return CardDeath(source, where)
        if (yield from self._has_accounted_for(latest)):
            self._settled = latest
        return None

    def errors(self) -> Steps[CardErrors]:
        """What there is to know of the card's errors by now."""
        yield from self.look()
        yield from self._read_the_counts()
        return CardErrors(
            counts=self._counts,
            totals=self._before.plus(self._counts),
            events_lost=(yield from self._get(accelerator_rings.EVENTS_LOST)),
            records=tuple(self._records),
        )

    def keep_what_a_reset_wipes(self) -> Steps[None]:
        """Add the counts to the totals. The card is reset right after."""
        yield from self._read_the_counts()
        self._start_again()

    def _start_again(self) -> None:
        """Go on with a card whose counts and numbers are at zero."""
        self._is_on = self._has_given_room = False
        self._before = self._before.plus(self._counts)
        self._counts = ErrorCounts()
        self._last_read = self._read = self._settled = 0

    def _take_the_records(self) -> Steps[None]:
        """Read the records that are waiting, until there are no more."""
        waiting = yield from self._waiting()
        while waiting is not None:
            for _ in range(waiting):
                if not (yield from self._take_a_record()):
                    break
            # Even if there was none: a card that died without a record waits
            # for this acknowledgement.
            yield from self._set(accelerator_rings.EVENT_HEAD, self._head)
            # What the card wrote meanwhile has no interrupt of its own.
            waiting = (yield from self._waiting()) or None

    def _take_a_record(self) -> Steps[bool]:
        """Take the next record, and its crash dump if it has one.

        False if other steps took it meanwhile.
        """
        moves = self._moves
        slot: bytes = yield read(
            self._ring + self._head * accelerator_event.SIZE,
            accelerator_event.SIZE,
        )
        event = Event.from_bytes(slot)
        dump = b""
        if event.dump and self._has_given_room:
            # ⚠️ The card's word for how long it is, is not trusted: what is
            # beyond the room is somebody else's memory.
            dump = yield read(
                self._ring + RING_SIZE, min(event.dump, ROOM_SIZE)
            )
        limit = yield from self._limit_crossed(event)
        if self._moves != moves:
            return False
        self._keep(event, limit)
        self._move_to((self._head + 1) % _SLOTS)
        if dump:
            self.crash_dumps.append(dump)
            yield from self.give_room()
        return True

    def _limit_crossed(self, event: Event) -> Steps[int | None]:
        """The limit that a sensor is past, if that is what `event` is of."""
        if event.reading is None:
            return None
        return (
            yield from self._telemetry.limit(
                event.where,
                is_critical=_is_past_the_critical(event),
            )
        )

    def _move_to(self, head: int) -> None:
        self._head = head
        self._moves += 1

    def _waiting(self) -> Steps[int | None]:
        """How many records are waiting, or None if the ring is not enabled."""
        while True:
            moves = self._moves
            tail = yield from self._get(accelerator_rings.EVENT_TAIL)
            # Looked at after the tail, which says nothing of this ring if
            # somebody else had reset the card by then.
            if not (yield from self._is_enabled()):
                break
            if self._moves == moves:
                return (tail - self._head) % _SLOTS
        if self._is_on:
            self._start_again()
        return None

    def _is_enabled(self) -> Steps[bool]:
        control = yield from self._get(accelerator_rings.EVENT_CONTROL)
        return bool(control & accelerator_rings.EVENT_CONTROL_ENABLE)

    def _keep(self, event: Event, limit: int | None) -> None:
        missed = event.sequence - self._last_read - 1
        self._records.append(ErrorRecord(event, missed, limit))
        self._last_read = event.sequence
        self._read += 1

    def _wait_for_the_last_record(self) -> Steps[None]:
        """Give a card that has died a moment to write what it died of.

        💡 It says it has died before it writes the record, so a host that
        looks in between finds the one and not the other.
        """
        last = yield from self._get(accelerator_rings.ERROR_SEQUENCE)
        for _ in range(_LAST_RECORD_TIMEOUT // _A_MOMENT):
            if (yield from self._has_accounted_for(last)):
                return
            yield wait(_A_MOMENT)
            yield from self._take_the_records()

    def _has_accounted_for(self, last: int) -> Steps[bool]:
        """Whether every error up to number `last` is read, or has no record.

        Each has a record or is one of `EVENTS_LOST`, once the card is done
        with it.
        """
        lost = yield from self._get(accelerator_rings.EVENTS_LOST)
        return self._read + lost >= last

    def _read_the_counts(self) -> Steps[None]:
        """Read every count from the card's registers."""
        counts = []
        for source in range(accelerator_rings.ERRORS_COUNT):
            at = (
                accelerator_rings.ERRORS
                + source * accelerator_rings.ERRORS_STRIDE
            )
            by_severity = []
            for severity in (
                accelerator_rings.ERRORS_CORRECTED,
                accelerator_rings.ERRORS_CONTAINED,
                accelerator_rings.ERRORS_FATAL,
            ):
                by_severity.append((yield from self._get(at + severity)))
            counts.append(SourceCounts(*by_severity))
        # There was no room for a fifth source beside the four.
        counts.append(
            SourceCounts(*(yield from self._telemetry.error_counts()))
        )
        self._counts = ErrorCounts(*counts)

    def _get(self, register: int) -> Steps[int]:
        value: int = yield read32(self._registers + register)
        return value

    def _set(self, register: int, value: int) -> Steps[None]:
        yield write32(self._registers + register, value)


class CardHealth:
    """🧵 What a driver does about the errors its card reports, if it does.

    `registers` is where the card's BAR0 is, and `allocate` gives a piece of
    the host's memory for the event ring. 💡 Of a card that does not report
    errors nobody knows how it is: each step here then does nothing, and
    touches none of its registers.
    """

    def __init__(self, *, registers: int, allocate: Allocate) -> None:
        self._registers = registers
        self._allocate = allocate
        #: Who reads the errors, once the card has said that it reports them.
        self._reader: ErrorReader | None = None
        #: What the card died of, until it is brought up again.
        self.death: CardDeath | None = None
        #: How many times it has died since it last answered a request.
        self._deaths = 0

    @property
    def is_known(self) -> bool:
        """Whether the card reports its errors: then it can say it has died."""
        return self._reader is not None

    def meet(self) -> Steps[None]:
        """See whether the card reports its errors, unless that is known."""
        if self._reader is not None:
            return
        status: int = yield read32(self._registers + accelerator_rings.STATUS)
        if status & accelerator_rings.STATUS_ERRORS:
            try:
                ring, has_room = self._allocate(RING_SIZE + ROOM_SIZE), True
            except MemoryError:
                # A host with little memory goes without dumps.
                ring, has_room = self._allocate(RING_SIZE), False
            self._reader = ErrorReader(
                registers=self._registers,
                ring=ring.address,
                has_room=has_room,
            )

    def look(self) -> Steps[None]:
        """See to what the card says of its errors, and reset it if it died.

        `death` says what of. ⚠️ It is reset at once, and not when somebody
        next needs it: the requests it had are lost, and their buffers go to
        others, so it must not reach them any more.
        """
        if self._reader is None:
            return
        death = yield from self._reader.look()
        if death is not None:
            yield from self.reset()
            self.death = death
            self._deaths += 1

    def reset(self) -> Steps[None]:
        """Reset the card, once what that would wipe has been read."""
        yield from self.keep_what_a_reset_wipes()
        yield write32(
            self._registers + accelerator_rings.RESET,
            accelerator_rings.RESET_CARD,
        )

    def keep_what_a_reset_wipes(self) -> Steps[None]:
        """Read what is only on the card. Somebody resets it right after."""
        if self._reader is not None:
            yield from self._reader.look()
            yield from self._reader.keep_what_a_reset_wipes()

    def refuse_if_it_keeps_dying(self, *, boot_log: str) -> None:
        """Raise CardKeepsDying if there is no use in bringing the card up.

        `boot_log` is what it said as it last booted.
        """
        if self.death is not None and self._deaths >= _MOST_DEATHS:
            raise CardKeepsDying(
                f"The accelerator card has died {self._deaths} times running "
                "without answering a request in between, the last time of an "
                f"error of its {self.death}. The runtime has reset it each "
                "time, and will not try again by itself. The card's errors() "
                "says what it has had, and its reset() tries again.",
                death=self.death,
                boot_log=boot_log,
            )

    def count_deaths_afresh(self) -> None:
        """Forget how often the card has died: there is reason for hope."""
        self._deaths = 0

    def enable_records(self) -> Steps[None]:
        """Have a card that is ready write the host a record of each error."""
        if self._reader is not None:
            yield from self._reader.enable()

    @property
    def has_room(self) -> bool:
        """Whether there is room for a crash dump, for `give_room` to give."""
        return self._reader is not None and self._reader.has_room

    def give_room(self) -> Steps[None]:
        """Let a card that writes records write crash dumps too."""
        if self._reader is not None:
            yield from self._reader.give_room()

    @property
    def crash_dumps(self) -> tuple[bytes, ...]:
        """The last few crash dumps that have been read, the oldest first."""
        return () if self._reader is None else tuple(self._reader.crash_dumps)

    def disable_records(self) -> Steps[None]:
        """Have the card write no more records: `look` for the last first."""
        if self._reader is not None:
            yield from self._reader.disable()

    def has_records_on(self) -> Steps[bool]:
        """Whether there is no more waiting for `enable_records`."""
        return self._reader is None or (yield from self._reader.is_ready())

    def has_let_go_of_records(self) -> Steps[bool]:
        """Whether there is no more waiting for `disable_records`."""
        return self._reader is None or (yield from self._reader.has_let_go())

    def errors(self) -> Steps[CardErrors]:
        """What there is to know of the card's errors by now."""
        if self._reader is None:
            raise NoErrorReports(
                "This card does not report its errors. Describe it so that it "
                "does, as accelerator(errors=True), and bring it up: "
                "docs/models/card-errors.md says what it will tell you."
            )
        return (yield from self._reader.errors())


def what_became_of_it(death: CardDeath | None) -> str:
    """What happened to a card that is not enabled any more, for a message."""
    return "was reset" if death is None else f"died ({death})"


def _event_name(value: int, prefix: str) -> str:
    """What an event's register map calls `value`, among names with `prefix`."""
    return name_of(value, prefix, among=accelerator_event)


def _crash(event: Event) -> str:
    """What the record of an engine's crash says of it."""
    if event.crash == accelerator_event.ENGINE_CRASH_RETIRED:
        return (
            f"engine {event.engine} did not come back from its reset, and is "
            "used no more"
        )
    return what_crashed(
        event.engine or 0,
        event.crash,
        None if event.where == accelerator_event.WHERE_UNKNOWN else event.where,
    )


def _is_past_the_critical(event: Event) -> bool:
    """Whether a sensor's error is of its critical limit, or of its warning."""
    return event.severity != accelerator_event.SEVERITY_CORRECTED


def _what_a_sensor_did(event: Event, limit: int | None) -> str:
    """What the record of a sensor's error says of it."""
    if event.where == accelerator_event.WHERE_UNKNOWN:
        return _place(event.source, event.where)
    said = what_it_said(event.where, event.reading)
    if limit is None:
        return said
    which = "critical" if _is_past_the_critical(event) else "warning"
    return f"{said}, its {which} limit is {with_unit(event.where, limit)}"


def _place(source: int, where: int) -> str:
    """Where in `source` an error was, in the source's own terms."""
    if where == accelerator_event.WHERE_UNKNOWN:
        return "nobody knows where"
    if source == accelerator_event.SOURCE_MEMORY:
        return f"at {where:#x}"
    what = {
        accelerator_event.SOURCE_LINK: "the switch's port",
        accelerator_event.SOURCE_ENGINE: "step",
        accelerator_event.SOURCE_FIRMWARE: "its reason",
    }.get(source, "at")
    return f"{what} {where}"
