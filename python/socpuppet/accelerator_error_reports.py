"""🎭 How the stand-in for a card's firmware reports the card's errors.

An error is something that went wrong inside the card. Its firmware says so
twice: it has the frontend count the error, which cannot be lost, and it
writes a record of it in the event ring, which is in the host's memory and
may be full (docs/models/card-errors.md). `ErrorReports` does both, and
`MemoryErrors` reads the log of what went wrong in the card's memory. What
an error means, whose it is and who has to stop, is for the firmware to say
(`socpuppet.accelerator_firmware`).
"""

from __future__ import annotations

from typing import NamedTuple

from socpuppet import command_device
from socpuppet.accelerator_crash_dump_writer import CrashDumpWriter
from socpuppet.accelerator_crashes import Crash
from socpuppet.accelerator_messages import Event
from socpuppet.ops import Steps, read32, write, write32
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    dma_engine,
    memory_error_log,
)

#: A ring of fewer can hold no record.
_FEWEST_SLOTS = 2


class CardDied(Exception):
    """The card has had an error it cannot go on from, and has said so."""


class Work(NamedTuple):
    """Whose work an error hit."""

    channel: int
    #: The ID of the request that failed by it, and the number of the engine
    #: that its run was on, or 0 and None if none was running.
    request: int = 0
    engine: int | None = None


class ErrorReports:
    """🎭 The card's errors, on their way to its host.

    `frontend` and `dma` are where the two devices' registers are on the
    card's bus, and `scratch` a place in the card's memory for a record to
    pass through, and `dump_scratch` one for the parts of a crash dump.
    """

    def __init__(
        self, *, frontend: int, dma: int, scratch: int, dump_scratch: int
    ) -> None:
        self._frontend = frontend
        self._dma = dma
        self._scratch = scratch
        self._dump_scratch = dump_scratch
        #: Where the host's event ring is, and how many slots it has: none,
        #: while the firmware has not been given one.
        self._base = 0
        self._slots = 0
        #: The dump that the host's room for one is taken by, if it is, and how
        #: many crashes since the last that was written had none.
        self._dump: CrashDumpWriter | None = None
        self._crashes_with_no_dump = 0

    def start(self) -> Steps[None]:
        """Have the frontend interrupt for what the host does to the ring."""
        yield from self._set(
            accelerator_frontend.EVENT_INTERRUPT_ENABLE,
            accelerator_frontend.EVENT_INTERRUPT_ENABLE_ENABLED
            | accelerator_frontend.EVENT_INTERRUPT_ENABLE_DISABLED,
        )

    def hear(self) -> Steps[None]:
        """Do what the host has done to the event ring asks for."""
        status = yield from self._get(accelerator_frontend.EVENT_STATUS)
        if status & accelerator_frontend.EVENT_STATUS_DISABLED:
            self.let_go()
            yield from self._set(
                accelerator_frontend.EVENT_STATUS,
                accelerator_frontend.EVENT_STATUS_DISABLED,
            )
        if status & accelerator_frontend.EVENT_STATUS_ENABLED:
            yield from self._set(
                accelerator_frontend.EVENT_STATUS,
                accelerator_frontend.EVENT_STATUS_ENABLED,
            )
            low = yield from self._get(accelerator_frontend.EVENT_BASE_LOW)
            high = yield from self._get(accelerator_frontend.EVENT_BASE_HIGH)
            self._base = low | high << 32
            self._slots = yield from self._get(accelerator_frontend.EVENT_SLOTS)
            yield from self._set(
                accelerator_frontend.EVENT_CONTROL,
                accelerator_frontend.EVENT_CONTROL_READY,
            )

    def let_go(self) -> None:
        """Forget the event ring, and the room for a dump behind it.

        Nothing more is written there.
        """
        self._slots = 0
        if self._dump is not None:
            self._dump.abandon()
            self._dump = None

    def report(
        self,
        source: int,
        severity: int,
        *,
        where: int,
        hit: Work | None = None,
        engine: int | None = None,
        crash: int = accelerator_event.ENGINE_CRASH_NONE,
        reading: int | None = None,
    ) -> Steps[None]:
        """Have an error counted, and write the host a record of it.

        What each says is as `Event` has it, and `hit` is whose work it hit,
        or None if it was nobody's: then `engine` is the one that it arose in,
        if it was in one. `crash` is how that has crashed, if it has. Raises
        CardDied after one that is `FATAL`.
        """
        yield from self._count_and_write(
            Event(
                sequence=0,
                source=source,
                severity=severity,
                where=where,
                channel=None if hit is None else hit.channel,
                request=0 if hit is None else hit.request,
                engine=engine if hit is None else hit.engine,
                crash=crash,
                reading=reading,
            )
        )
        if severity == accelerator_event.SEVERITY_FATAL:
            raise CardDied

    def start_dump(self, crash: Crash) -> Steps[CrashDumpWriter | None]:
        """Take the room that the host has given for a dump, for `crash`'s.

        None if there is none: the host has given none, or has not taken the
        last dump yet, or another crash is having its own written.
        """
        status = yield from self._get(accelerator_frontend.EVENT_STATUS)
        if (
            self._dump is not None
            or self._slots < _FEWEST_SLOTS
            or status & accelerator_frontend.EVENT_STATUS_DISABLED
            or not status & accelerator_frontend.EVENT_STATUS_DUMP_ROOM
        ):
            return None
        dump = CrashDumpWriter(
            crash,
            dma=self._dma,
            scratch=self._dump_scratch,
            into=self._base + self._slots * accelerator_event.SIZE,
        )
        yield from dump.plan()
        self._dump = dump
        return dump

    def report_crash(
        self, crash: Crash, dump: CrashDumpWriter | None, *, hit: Work
    ) -> Steps[None]:
        """`report` a crash, whose `dump` is written but for its header."""
        has_its_dump = yield from self._count_and_write(
            Event(
                sequence=0,
                source=accelerator_event.SOURCE_ENGINE,
                severity=accelerator_event.SEVERITY_CONTAINED,
                where=crash.step_or_unknown,
                channel=hit.channel,
                request=hit.request,
                engine=hit.engine,
                crash=crash.reason,
            ),
            dump,
        )
        if dump is self._dump:
            self._dump = None
        if has_its_dump:
            self._crashes_with_no_dump = 0
        else:
            self._crashes_with_no_dump += 1

    def give_up(self, number: int) -> Steps[None]:
        """Report that the firmware itself cannot go on, and why, a `number`.

        ⚠️ With no record: it takes the DMA engine to write one, and that may
        be what is the matter.
        """
        yield from self._count(
            accelerator_event.SOURCE_FIRMWARE,
            accelerator_event.SEVERITY_FATAL,
            number,
        )
        yield from self._lose_one()

    def _count(self, source: int, severity: int, where: int) -> Steps[int]:
        """Have the frontend count an error. Returns its number."""
        yield from self._set(accelerator_frontend.ERROR_WHERE, where)
        yield from self._set(
            accelerator_frontend.REPORT,
            source << accelerator_frontend.REPORT_SOURCE_SHIFT
            | severity << accelerator_frontend.REPORT_SEVERITY_SHIFT,
        )
        return (yield from self._get(accelerator_frontend.ERROR_SEQUENCE))

    def _count_and_write(
        self, error: Event, dump: CrashDumpWriter | None = None
    ) -> Steps[bool]:
        """Have `error` counted, and put a record of it in the event ring.

        Returns whether that is there and has a whole `dump` with it. ⚠️ Every
        error that is counted has a record or is lost. The dump's header is
        written in between: it has the error's number, which there is none of
        before the error is counted.
        """
        number = yield from self._count(
            error.source, error.severity, error.where
        )
        record = error._replace(sequence=number)
        try:
            if dump is not None and (
                yield from dump.finish(number, self._crashes_with_no_dump)
            ):
                record = record._replace(dump=dump.length)
            is_written = yield from self._write(record)
        except command_device.DeviceHung:
            yield from self._lose_one()
            raise
        if not is_written:
            yield from self._lose_one()
        return is_written and record.dump > 0

    def _lose_one(self) -> Steps[None]:
        """Say that an error has no record: what is written is added."""
        yield from self._set(accelerator_frontend.EVENTS_LOST, 1)

    def _write(self, record: Event) -> Steps[bool]:
        """Put `record` in the event ring. False if it has no room."""
        # The host may have disabled the ring since `hear`. It takes its
        # memory back only once that is acknowledged, so a record that is on
        # its way as it does so harms nothing.
        status = yield from self._get(accelerator_frontend.EVENT_STATUS)
        if (
            status & accelerator_frontend.EVENT_STATUS_DISABLED
            or self._slots < _FEWEST_SLOTS
        ):
            return False
        tail = yield from self._get(accelerator_frontend.EVENT_TAIL)
        after = (tail + 1) % self._slots
        if after == (yield from self._get(accelerator_frontend.EVENT_HEAD)):
            return False
        yield write(self._scratch, record.to_bytes())
        if not (
            yield from command_device.copy(
                self._dma,
                dma_engine.COMMAND_TO_HOST,
                host_address=self._base + tail * accelerator_event.SIZE,
                local_address=self._scratch,
                length=accelerator_event.SIZE,
            )
        ):
            return False
        # The write that shows the host the record gives it its room back.
        yield from self._set(
            accelerator_frontend.EVENT_TAIL,
            after
            | (accelerator_frontend.EVENT_TAIL_DUMP if record.dump else 0),
        )
        return True

    def _get(self, register: int) -> Steps[int]:
        value: int = yield read32(self._frontend + register)
        return value

    def _set(self, register: int, value: int) -> Steps[None]:
        yield write32(self._frontend + register, value)


class FoundInMemory(NamedTuple):
    """An error the card's memory has had."""

    #: How far from the memory's start: `WHERE_UNKNOWN` for one that its log
    #: had no room for.
    where: int
    #: Whether the memory put it right.
    corrected: bool


class MemoryErrors:
    """🎭 The log of the card's memory's errors, whose registers are at `log`.

    It is a `MemoryErrorLog` (docs/models/memory-error-log.md).
    """

    def __init__(self, log: int) -> None:
        self._log = log
        #: How many it had lost at the last look, corrected and not.
        self._lost_corrected = 0
        self._lost_uncorrected = 0

    def take(self) -> Steps[list[FoundInMemory]]:
        """Every error since the last look, which leaves the log empty."""
        found = []
        while (
            status := (yield from self._get(memory_error_log.STATUS))
        ) & memory_error_log.STATUS_PENDING:
            kind = yield from self._get(memory_error_log.KIND)
            where = yield from self._get(memory_error_log.ADDRESS)
            yield write32(
                self._log + memory_error_log.TAKE, memory_error_log.TAKE_OLDEST
            )
            found.append(
                FoundInMemory(where, kind == memory_error_log.KIND_CORRECTED)
            )
        if status & memory_error_log.STATUS_LOST:
            # Acknowledged before the counts are read, so that one lost
            # meanwhile is seen at the next look.
            yield write32(
                self._log + memory_error_log.STATUS,
                memory_error_log.STATUS_LOST,
            )
            corrected = yield from self._get(memory_error_log.LOST_CORRECTED)
            uncorrected = yield from self._get(
                memory_error_log.LOST_UNCORRECTED
            )
            unknown = accelerator_event.WHERE_UNKNOWN
            found += [FoundInMemory(unknown, corrected=True)] * (
                corrected - self._lost_corrected
            )
            found += [FoundInMemory(unknown, corrected=False)] * (
                uncorrected - self._lost_uncorrected
            )
            self._lost_corrected = corrected
            self._lost_uncorrected = uncorrected
        return found

    def _get(self, register: int) -> Steps[int]:
        value: int = yield read32(self._log + register)
        return value
