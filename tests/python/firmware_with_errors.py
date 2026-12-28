"""🎭 The least firmware of an accelerator card that reports its errors.

The stand-in for the card's firmware (python/socpuppet/accelerator_firmware.py)
does all that a card does but this, so this is that one and the difference:
what docs/models/card-errors.md says a firmware has to do. It looks for errors
every few microseconds rather than wait to be interrupted by them, which a
script can do and a real firmware need not.

⚠️ It reaches into the stand-in's own workings, as one of the family. It is
here to show that the contract can be kept, and to test the tests, until the
stand-in keeps it itself.
"""

import contextlib

from socpuppet.accelerator_firmware import (
    AcceleratorFirmware,
    _Ring,
)
from socpuppet.accelerator_messages import Event, HostBuffer
from socpuppet.boards.accelerator import (
    DMA_BASE,
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    MEMORY_ERRORS_BASE,
    PORT_BASE,
)
from socpuppet.ops import read32, wait_irq, write, write32
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    accelerator_identity,
    accelerator_response,
    dma_engine,
    memory_error_log,
    scale_up_port,
)
from socpuppet.time import us

CORRECTED = accelerator_event.SEVERITY_CORRECTED
CONTAINED = accelerator_event.SEVERITY_CONTAINED
FATAL = accelerator_event.SEVERITY_FATAL

#: How long it is, at most, before it looks for errors again.
_BETWEEN_LOOKS = us(10)
#: The start of the card's memory, which the stand-in keeps for itself, and
#: where in it a record is written before it goes to the host.
_OWN = 0x1000
_EVENT_AT = 0x200
_IDENTITY_AT = 0x0C0


class _Died(Exception):
    """The card has had an error that it cannot go on from."""


def firmware_with_errors():
    """🎭 A script for the card's CPU that does all a card's firmware does,
    its errors with it."""
    return FirmwareWithErrors(
        frontend=FRONTEND_BASE,
        dma=DMA_BASE,
        engine=ENGINE_BASE,
        port=PORT_BASE,
        memory=MEMORY_BASE,
    ).script


class FirmwareWithErrors(AcceleratorFirmware):
    """🎭 The stand-in for a card's firmware, reporting the card's errors."""

    def _power_on(self):
        super()._power_on()
        #: The host's event ring, while it has it enabled.
        self._events = _Ring()
        #: The programs whose memory has an error, by handle. No other program
        #: is given the same handle after one is unloaded.
        self._condemned = set()
        #: The run that is going on: its channel, request and program.
        self._running = None
        #: Which of the switch's ports the card's link is on, while it is up.
        self._link_is_on = None
        #: How many errors the memory's log had lost at the last look.
        self._lost = {CORRECTED: 0, FATAL: 0}

    def script(self):
        """The stand-in's, until the card dies, and never waiting long."""
        steps = super().script()
        answer = None
        with contextlib.suppress(_Died, StopIteration):
            while True:
                step = steps.send(answer)
                if step == wait_irq():
                    step = wait_irq(timeout=_BETWEEN_LOOKS)
                answer = yield step

    # ---- Where the stand-in's own steps are added to.

    def _get(self, register, *, channel=0):
        # The stand-in reads this once each time round its loop, which is
        # when to look for what it does not look for.
        if register == accelerator_frontend.INTERRUPTING:
            yield from self._look_around()
        return (yield from super()._get(register, channel=channel))

    def _the_host_disabled(self, number):
        if number == 0:
            # The event ring goes with the card, and is let go of with it.
            self._events = _Ring()
        yield from super()._the_host_disabled(number)

    def _answer(self, channel, request):
        # What is found now was there before the request.
        yield from self._look_at_the_memory()
        return (yield from super()._answer(channel, request))

    def _copy(self, direction, host, local_address):
        if local_address == MEMORY_BASE + _IDENTITY_AT:
            # The identity is on its way out, saying the stand-in's version.
            yield write32(
                local_address + accelerator_identity.INTERFACE_VERSION,
                accelerator_identity.INTERFACE_VERSION_SIXTH,
            )
        return (yield from super()._copy(direction, host, local_address))

    def _execute(self, channel, request):
        if self._held_by(channel, request.handle) is None:
            return accelerator_response.STATUS_BAD_HANDLE, 0
        if request.handle in self._condemned:
            return accelerator_response.STATUS_MEMORY_ERROR, 0
        self._running = (channel.number, request.id, request.handle)
        status, detail = yield from super()._execute(channel, request)
        yield from self._look_at_the_memory()
        yield from self._look_at_the_link(
            failed=status == accelerator_response.STATUS_LINK_DOWN
        )
        if status == accelerator_response.STATUS_ENGINE_FAULT:
            yield from self._report(
                accelerator_event.SOURCE_ENGINE,
                CONTAINED,
                where=detail,
                channel=channel.number,
                request=request.id,
            )
        self._running = None
        if request.handle in self._condemned:
            return accelerator_response.STATUS_MEMORY_ERROR, detail
        return status, detail

    def _why_stop(self, channel, id_):
        yield from self._look_at_the_memory()
        if self._running[2] in self._condemned:
            return accelerator_response.STATUS_MEMORY_ERROR
        return (yield from super()._why_stop(channel, id_))

    def _run_the_engine(self, channel, id_):
        # The stand-in clears the port's CHANGED as a run starts.
        yield from self._look_at_the_link()
        return (yield from super()._run_the_engine(channel, id_))

    # ---- Looking for errors.

    def _look_around(self):
        yield from self._look_at_the_event_ring()
        yield from self._look_at_the_memory()
        yield from self._look_at_the_link()

    def _look_at_the_event_ring(self):
        """Do what the host has done to the event ring asks for."""
        status = yield from self._get(accelerator_frontend.EVENT_STATUS)
        if status & accelerator_frontend.EVENT_STATUS_DISABLED:
            self._events = _Ring()
            yield from self._set(
                accelerator_frontend.EVENT_STATUS,
                accelerator_frontend.EVENT_STATUS_DISABLED,
            )
        if status & accelerator_frontend.EVENT_STATUS_ENABLED:
            yield from self._set(
                accelerator_frontend.EVENT_STATUS,
                accelerator_frontend.EVENT_STATUS_ENABLED,
            )
            self._events = yield from self._ring(
                0,
                accelerator_frontend.EVENT_BASE_LOW,
                accelerator_frontend.EVENT_BASE_HIGH,
                accelerator_frontend.EVENT_SLOTS,
            )
            yield from self._set(
                accelerator_frontend.EVENT_CONTROL,
                accelerator_frontend.EVENT_CONTROL_READY,
            )

    def _look_at_the_memory(self):
        """Report every error the memory's log has, and empty it."""
        log = MEMORY_ERRORS_BASE
        while (
            status := (yield read32(log + memory_error_log.STATUS))
        ) & memory_error_log.STATUS_PENDING:
            kind = yield read32(log + memory_error_log.KIND)
            address = yield read32(log + memory_error_log.ADDRESS)
            yield write32(log + memory_error_log.TAKE, 1)
            if kind == memory_error_log.KIND_CORRECTED:
                yield from self._report_the_memorys(CORRECTED, address)
            elif address < _OWN:
                yield from self._report_the_memorys(FATAL, address)
            else:
                yield from self._condemn_what_is_at(address)
        if status & memory_error_log.STATUS_LOST:
            yield write32(
                log + memory_error_log.STATUS, memory_error_log.STATUS_LOST
            )
            # Where they were is not known, so one that was not corrected
            # could be the firmware's own.
            for severity, register in (
                (CORRECTED, memory_error_log.LOST_CORRECTED),
                (FATAL, memory_error_log.LOST_UNCORRECTED),
            ):
                lost = yield read32(log + register)
                new = lost - self._lost[severity]
                self._lost[severity] = lost
                for _ in range(new):
                    yield from self._report_the_memorys(
                        severity, accelerator_event.WHERE_UNKNOWN
                    )

    def _condemn_what_is_at(self, address):
        """No program with `address` in its memory is to run again."""
        channel, request = None, 0
        for handle, program in self._programs.items():
            start = program.at - MEMORY_BASE
            length = self._arena._allocated[program.at]
            if not start <= address < start + length:
                continue
            self._condemned.add(handle)
            channel = program.channel
            if self._running and self._running[2] == handle:
                request = self._running[1]
            if handle == self._exporter:
                yield write32(PORT_BASE + scale_up_port.WINDOW_CONTROL, 0)
        yield from self._report_the_memorys(
            CONTAINED, address, channel=channel, request=request
        )

    def _look_at_the_link(self, *, failed=False):
        """Report the link if it was up and has gone down, though it may be
        up again. `failed` is whether the run going on has failed by it."""
        port = PORT_BASE
        status = yield read32(port + scale_up_port.STATUS)
        changed = status & scale_up_port.STATUS_CHANGED
        up = status & scale_up_port.STATUS_UP
        if changed:
            yield write32(port + scale_up_port.STATUS, changed)
        was_on = self._link_is_on
        self._link_is_on = (
            (yield read32(port + scale_up_port.FAR_END)) if up else None
        )
        if was_on is not None and (changed or not up):
            channel, request, _ = self._running if failed else (None, 0, None)
            yield from self._report(
                accelerator_event.SOURCE_LINK,
                CONTAINED,
                where=was_on,
                channel=channel,
                request=request,
            )

    # ---- Reporting them.

    def _report_the_memorys(self, severity, address, **whose):
        yield from self._report(
            accelerator_event.SOURCE_MEMORY, severity, where=address, **whose
        )

    def _report(self, source, severity, *, where, channel=None, request=0):
        """Have an error counted, and write the host a record of it."""
        yield from self._set(accelerator_frontend.ERROR_WHERE, where)
        yield from self._set(
            accelerator_frontend.REPORT,
            source << accelerator_frontend.REPORT_SOURCE_SHIFT
            | severity << accelerator_frontend.REPORT_SEVERITY_SHIFT,
        )
        record = Event(
            sequence=(
                yield from self._get(accelerator_frontend.ERROR_SEQUENCE)
            ),
            source=source,
            severity=severity,
            where=where,
            channel=channel,
            request=request,
        )
        if not (yield from self._record(record)):
            # What is written is added.
            yield from self._set(accelerator_frontend.EVENTS_LOST, 1)
        if severity == FATAL:
            raise _Died

    def _record(self, record):
        """Put `record` in the event ring. False if it has no room."""
        status = yield from self._get(accelerator_frontend.EVENT_STATUS)
        slots = self._events.slots
        if status & accelerator_frontend.EVENT_STATUS_DISABLED or slots < 2:
            return False
        tail = yield from self._get(accelerator_frontend.EVENT_TAIL)
        next_tail = (tail + 1) % slots
        if next_tail == (yield from self._get(accelerator_frontend.EVENT_HEAD)):
            return False
        at = MEMORY_BASE + _EVENT_AT
        yield write(at, record.to_bytes())
        if not (
            yield from self._copy(
                dma_engine.COMMAND_TO_HOST,
                HostBuffer(
                    self._events.base + tail * accelerator_event.SIZE,
                    accelerator_event.SIZE,
                ),
                at,
            )
        ):
            return False
        yield from self._set(accelerator_frontend.EVENT_TAIL, next_tail)
        return True
