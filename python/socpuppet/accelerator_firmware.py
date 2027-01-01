"""🎭 A stand-in for the accelerator card's firmware, played by a script.

The card's hardware keeps the rings' heads and tails, copies data and
does the arithmetic; its firmware makes the decisions
(docs/models/accelerator-card.md). `AcceleratorFirmware` is those
decisions as a Python script, for a `ScriptedBusMaster` in the place of
the card's CPU. The Zephyr application in firmware/accelerator makes the
same ones in the same order, and the two are held to the same contract
(tests/python/test_accelerator_contract.py), so this is also the place to
read how the card answers its host. 🚧 One part is the stand-in's alone so far:
what it does about an engine that crashes.

1. Find out from the frontend whether something has happened, and on which of
   the card's channels: its control channel, and each of its data channels if
   it has any (docs/models/accelerator-frontend.md).
2. If the host has disabled the channel, let go of all it held, and say so.
   Disabling the control channel disables the card, and every channel.
3. If the host has enabled it, find out where its rings are, and say the
   channel is ready.
4. Look at each of the card's tensor engines that has a run. Answer the run if
   it has ended, and have the engine stop it if there is a reason to.
5. Take one request from each channel that has one, in turn, do what it
   asks, and put a response in that channel's other ring. A run is only
   started, if the engine it is to have is free.
6. When there is nothing to do, wait for the frontend to interrupt.

A run on an activation has an engine that was set aside for its program, and one
that names a program borrows an idle one (docs/models/card-engines.md). So
several may be under way, and there is a note of each: which request, on which
engine, and whether it has been told to stop.

💡 That is one loop, and nothing in it waits for a run, which may take as long
as other cards make it. So whatever one user runs, the card hears the others.

On a card that reports its errors it looks for them each time round, and
before each request, and says whose each one is (docs/models/card-errors.md).
A real firmware can have most of them interrupt it, and the end of a run too.
A script has one interrupt line, the frontend's, and looks every so often.

An engine can crash, and its looks at the engines are how the firmware finds
out (docs/models/card-crashes.md). It resets that engine alone, writes the host
a dump of the crash, a piece each time round, and runs nothing more of that
workload until its host restarts it.

On a card with sensors it looks at them ten times a second, a byte of their bus
each time round, and runs nothing while the card is too hot
(`socpuppet.accelerator_sensors`, docs/models/card-telemetry.md).

A card that its frontend says boots from its host has two programs to run
before this one, its ROM and its loader: the script plays those first
(`socpuppet.accelerator_rom`), and then says it is the firmware.
"""

from __future__ import annotations

import contextlib
import dataclasses
import enum
from collections.abc import Sequence
from typing import NamedTuple

from socpuppet import accelerator_crashes, command_device
from socpuppet.accelerator_boot import CardImages
from socpuppet.accelerator_crash_dump_writer import CrashDumpWriter
from socpuppet.accelerator_crashes import Crash
from socpuppet.accelerator_error_reports import (
    CardDied,
    ErrorReports,
    MemoryErrors,
    Work,
)
from socpuppet.accelerator_messages import (
    WORD,
    HostBuffer,
    Identity,
    Request,
    Response,
    word,
)
from socpuppet.accelerator_rom import RomAndLoader
from socpuppet.accelerator_sensors import SensorsAt, Telemetry
from socpuppet.arena import Arena
from socpuppet.ops import (
    Steps,
    now,
    read,
    read32,
    wait,
    wait_irq,
    write,
    write32,
)
from socpuppet.regs import (
    accelerator_entry,
    accelerator_event,
    accelerator_frontend,
    accelerator_identity,
    accelerator_program,
    accelerator_request,
    accelerator_response,
    dma_engine,
    scale_up_port,
    tensor_descriptor,
    tensor_engine,
)
from socpuppet.time import ns, us

#: What the firmware keeps for itself at the start of the card's memory:
#: room for a request, a response, a program's header, the card's identity
#: the record of an error and the parts of a crash dump that are no copies, as
#: they pass through, and for what the ROM and the loader have passing through
#: before it. The programs have the rest.
_OWN = 0x1000
_REQUEST_AT = 0x000
_RESPONSE_AT = 0x040
_HEADER_AT = 0x080
_IDENTITY_AT = 0x0C0
_ROM_AND_LOADER_AT = 0x100
_EVENT_AT = 0x200
_DUMP_AT = 0x280
#: How far after the stand-in's image of a loader its image of the firmware
#: goes: the loader is still there while the firmware comes in.
_LOADERS_ROOM = 0x100
#: The control channel's number: the data channels are numbered after it.
_CONTROL_CHANNEL = 0
#: The most programs the card holds at once.
_MOST_PROGRAMS = 16
#: What the firmware says it is, in the card's identity.
NAME = "socpuppet script"
VERSION = 1
# As the Zephyr firmware's BUILD_ASSERT: the name fits where it goes.
assert len(NAME) <= accelerator_identity.FIRMWARE_NAME_SIZE
#: The most operands a step has, as many as a descriptor has room for.
_MOST_OPERANDS = tensor_descriptor.OPERAND_ADDRESS_SIZE // WORD.size
#: How long the firmware waits for the host to make room in a full
#: response ring before it looks again.
_A_MOMENT = ns(100)


#: How long the firmware waits before it looks at a busy engine again, at
#: first: each wait is twice the last, up to `_LONGEST_LOOK`.
_FIRST_LOOK = ns(100)
_LONGEST_LOOK = us(10)
#: How long it waits, with nothing to do, before it looks for errors again.
_BETWEEN_LOOKS = us(10)
#: How many times it resets an engine that has crashed before it gives it up.
_MOST_TRIES = 3
#: What the firmware says it cannot go on from, as the `WHERE` of an error of
#: its own: a DMA engine that has a command and never finishes it.
DMA_ENGINE_HUNG = 1


#: What the engine's FAULT says, as the status the host is answered with.
_STATUS_OF_FAULT = {
    tensor_engine.FAULT_OUTSIDE_WINDOW: (
        accelerator_response.STATUS_OUTSIDE_WINDOW
    ),
    tensor_engine.FAULT_NO_ROUTE: accelerator_response.STATUS_NO_ROUTE,
    tensor_engine.FAULT_LINK_DOWN: accelerator_response.STATUS_LINK_DOWN,
    tensor_engine.FAULT_ABORTED: accelerator_response.STATUS_ABORTED,
}
#: The program layouts the firmware takes.
_VERSIONS = (
    accelerator_program.VERSION_FIRST,
    accelerator_program.VERSION_SECOND,
    accelerator_program.VERSION_THIRD,
)


class _Entry(NamedTuple):
    """One way into a program: some of its steps, their input and output."""

    first_step: int
    steps: int
    input_offset: int
    input_length: int
    output_offset: int
    output_length: int

    @classmethod
    def from_bytes(cls, data: bytes) -> _Entry:
        """An entry from its place in a program's table."""
        return cls(
            first_step=word(data, accelerator_entry.FIRST_STEP),
            steps=word(data, accelerator_entry.STEPS),
            input_offset=word(data, accelerator_entry.INPUT_OFFSET),
            input_length=word(data, accelerator_entry.INPUT_LENGTH),
            output_offset=word(data, accelerator_entry.OUTPUT_OFFSET),
            output_length=word(data, accelerator_entry.OUTPUT_LENGTH),
        )


class _Program(NamedTuple):
    """A program the card holds: whose it is, where, and its header."""

    #: The channel its LOAD came by, by number: nobody else's to name.
    channel: int
    at: int
    steps_offset: int
    steps: int
    #: Its entries: one, all its steps, unless its image has a table.
    entries: tuple[_Entry, ...] = ()
    #: How many bytes of the card's memory it has, from `at`.
    memory: int = 0
    #: The piece of its memory other cards may reach: none if 0 long.
    export_offset: int = 0
    export_length: int = 0
    #: Whether it uses the card's link: it exports memory, or a step of it waits
    #: or has a tensor in another card's memory.
    uses_the_link: bool = False
    #: Whether its memory has had an error that was not corrected: it is not
    #: to run again.
    is_spoiled: bool = False
    #: Whether an engine crashed on a run of it, and other cards count its
    #: steps in what it exports: it is not to run again either.
    has_crashed: bool = False

    @property
    def is_unusable_for(self) -> int:
        """The status that a run or an ACTIVATE of it is refused with, or 0."""
        if self.is_spoiled:
            return accelerator_response.STATUS_MEMORY_ERROR
        if self.has_crashed:
            return accelerator_response.STATUS_CRASHED
        return accelerator_response.STATUS_OK


@dataclasses.dataclass
class _Run:
    """A run that is under way: whose it is, and how it stands."""

    channel: int
    request: Request
    #: The handle of the program it is of, which is not the request's if that
    #: names an activation, and the entry of the program.
    program: int
    entry: _Entry
    #: The number of the engine it is on.
    engine: int
    #: Whether the engine has been told to start on it, and to stop.
    has_started: bool = False
    is_to_stop: bool = False
    #: Whether the card's link went down under it. It fails by that, though the
    #: link may be up again.
    is_cut_off: bool = False
    #: Whether the card was past a critical limit under it.
    is_too_hot: bool = False
    #: How long the firmware waits before it looks at the engine again.
    next_look: int = _FIRST_LOOK
    #: What it has seen of the engine while that is on the run.
    watch: accelerator_crashes.Watch = dataclasses.field(
        default_factory=accelerator_crashes.Watch
    )
    #: Its engine's crash, if that is how it ends, and the dump of it, if there
    #: is room for one. The run is answered once both are with the host.
    crash: Crash | None = None
    dump: CrashDumpWriter | None = None

    @property
    def work(self) -> Work:
        """Whose work it is, for the record of an error that it fails by."""
        return Work(self.channel, self.request.id, self.engine)


class _Activation(NamedTuple):
    """A program with an engine set aside for it, and whose it is."""

    handle: int
    #: The channel its ACTIVATE came by, by number, as a program's LOAD.
    channel: int
    #: The program's handle.
    program: int
    #: Whether the engine crashed on a run of it: it takes no more until its
    #: user has it restarted.
    has_crashed: bool = False


@dataclasses.dataclass
class _Mending:
    """An engine that has crashed, on its way back."""

    #: When it was last reset, and asked whether it is well.
    asked: int
    #: How many times it has been.
    tries: int
    #: How long the firmware waits before it looks for the answer again.
    next_look: int = _FIRST_LOOK


@dataclasses.dataclass
class _Engine:
    """One of the card's tensor engines: where it is, and who has it."""

    number: int
    #: Where its registers are.
    at: int
    #: The activation it is set aside for, if it is. A run on an engine that
    #: is not has borrowed it.
    activation: _Activation | None = None
    #: The run that is under way on it, if one is.
    run: _Run | None = None
    #: How its mending goes, if it has crashed and is not well yet, or its host
    #: has not been told.
    mending: _Mending | None = None
    #: Whether it crashed and did not come back: it is used no more.
    is_retired: bool = False

    @property
    def is_idle(self) -> bool:
        """Whether no activation has it, no run is on it, and it is well."""
        return (
            self.activation is None
            and self.run is None
            and self.mending is None
            and not self.is_retired
        )


class _NotYet(enum.Enum):
    """What the card has to say of a request that it does not answer yet."""

    #: It is a run, and it is under way: the channel's next may be begun.
    UNDER_WAY = enum.auto()
    #: It needs what a run still has: it is to be asked for again.
    HAS_TO_WAIT = enum.auto()


class _Ring(NamedTuple):
    """One of the host's rings, as the frontend's registers say."""

    base: int = 0
    slots: int = 0


@dataclasses.dataclass
class _Channel:
    """A channel the host has enabled: its number, and its two rings."""

    number: int
    requests: _Ring
    responses: _Ring
    #: The request at the head of its ring, once the card has read it.
    taken: Request | None = None
    #: The responses that the host has left no room for yet, oldest first.
    unposted: list[Response] = dataclasses.field(default_factory=list)


class _Disabled(Exception):
    """The host disabled a channel while the firmware was answering it."""


class AcceleratorFirmware:
    """🎭 Stand-in for the accelerator card's firmware.

    `frontend`, `dma` and `port` are where those devices' register blocks are
    on the card's bus, `engines` where each tensor engine's would be on a card
    with as many as there can be, and `memory` where the card's own memory
    starts: how big it is, and how many engines there are, the firmware reads
    from the frontend's straps as it starts. `memory_errors` is where the log
    of that memory's errors would be: the firmware reads it only on a card
    whose frontend says it reports its errors. `sensors` is where a card's
    sensors would be, and it touches none of that on a card whose frontend has
    no telemetry page. `script` is the generator
    function to hand to a `ScriptedBusMaster`.
    """

    def __init__(
        self,
        *,
        frontend: int,
        dma: int,
        engines: Sequence[int],
        port: int,
        memory: int,
        memory_errors: int,
        sensors: SensorsAt | None = None,
    ) -> None:
        self._frontend = frontend
        self._dma = dma
        self._engines_at = tuple(engines)
        self._port = port
        self._own = memory
        self._memory_errors_at = memory_errors
        self._sensors_at = sensors
        self._rom_and_loader = RomAndLoader(
            frontend_at=frontend,
            dma_at=dma,
            scratch=memory + _ROM_AND_LOADER_AT,
            memory=memory,
            images_from=memory + _OWN,
        )
        self._power_on()

    def images(self) -> CardImages:
        """What a host hands a card with this for its firmware, to boot it.

        🎭 Two images that check out, whose programs are a sentence each:
        the script runs neither. They go where the card has room for them.
        """
        # ⚠️ Imported here: a QEMU guest's Python imports this module by way
        # of the cards' boards, and has no zlib, which an image needs.
        from socpuppet.boot_image import BootImage

        loader_at = self._own + _OWN
        loader, firmware = (
            BootImage(
                name=f"stand-in {name}",
                xlen=32,
                load_address=at,
                entry=at,
                payload=f"The {name} would be here.".encode(),
            ).to_bytes()
            for name, at in (
                ("loader", loader_at),
                ("firmware", loader_at + _LOADERS_ROOM),
            )
        )
        return CardImages(loader=loader, firmware=firmware)

    def _power_on(self) -> None:
        """Forget everything, as the firmware does when the card starts."""
        #: When the script was started, in simulated time.
        self._started = 0
        #: The program whose export the port's window is, if one's is.
        self._exporter: int | None = None
        # No room until the script has read how much memory the card has.
        self._arena = Arena(self._own + _OWN, 0)
        self._programs: dict[int, _Program] = {}
        #: Programs and activations are counted together, so that no handle is
        #: ever both.
        self._last_handle = 0
        #: The channels the host has enabled, by number.
        self._channels: dict[int, _Channel] = {}
        #: Those the host has enabled that it has not been told are ready.
        self._enabled: set[int] = set()
        #: The first channel whose turn it is to be answered.
        self._first_in_turn = _CONTROL_CHANNEL
        #: The card's tensor engines: none until the script has read how many.
        self._engines: list[_Engine] = []
        #: How it reports the card's errors, on a card that does.
        self._reports: ErrorReports | None = None
        self._memory_errors = MemoryErrors(self._memory_errors_at)
        #: How it looks after the card's sensors, on a card that has them.
        self._telemetry: Telemetry | None = None
        #: Which of the switch's ports the card's link was on when last
        #: looked at, or None if it was down.
        self._link_was_on: int | None = None

    def script(self) -> Steps[None]:
        """What the firmware does, for ever: hand it to a ScriptedBusMaster.

        A reset of the card's CPU starts it again from the top, which is
        the card starting again. ⚠️ After an error the card cannot go on from
        it does nothing more until then.
        """
        self._power_on()
        self._started = yield now()
        control = yield from self._get(accelerator_frontend.CONTROL)
        # The frontend of a board that does not say has 0 there.
        engines = max(
            1,
            (control & accelerator_frontend.CONTROL_ENGINES_MASK)
            >> accelerator_frontend.CONTROL_ENGINES_SHIFT,
        )
        self._engines = [
            _Engine(number, at)
            for number, at in enumerate(self._engines_at[:engines])
        ]
        if control & accelerator_frontend.CONTROL_ERRORS:
            self._reports = ErrorReports(
                frontend=self._frontend,
                dma=self._dma,
                scratch=self._own + _EVENT_AT,
                dump_scratch=self._own + _DUMP_AT,
            )
            if (
                control & accelerator_frontend.CONTROL_TELEMETRY
                and self._sensors_at is not None
            ):
                self._telemetry = Telemetry(
                    frontend=self._frontend,
                    at=self._sensors_at,
                    reports=self._reports,
                    mark_the_runs=self._mark_the_runs_too_hot,
                )
        try:
            yield from self._start_and_answer()
        except CardDied:
            return
        except command_device.DeviceHung:
            if self._reports is None:
                raise
            yield from self._reports.give_up(DMA_ENGINE_HUNG)

    def _start_and_answer(self) -> Steps[None]:
        """Boot, if the host boots the card, and answer the host for ever."""
        memory_size = yield from self._get(accelerator_frontend.MEMORY_SIZE)
        if (
            yield from self._get(accelerator_frontend.BOOT_STAGE)
        ) != accelerator_frontend.BOOT_STAGE_BOOTS_ITSELF:
            if not (yield from self._rom_and_loader.boot()):
                return
            yield write32(
                self._frontend + accelerator_frontend.BOOT_STAGE,
                accelerator_frontend.BOOT_STAGE_FIRMWARE,
            )
        # A card too small for the firmware's own area has no room for
        # programs, as the Zephyr firmware says too.
        self._arena = Arena(self._own + _OWN, max(memory_size - _OWN, 0))
        # The scale-up link comes up as the card does, saying which card
        # this is. The script leaves the port's interrupt off: it reads
        # the link's state when an IDENTIFY asks, and each time round.
        serial_number = yield from self._get(accelerator_frontend.SERIAL_NUMBER)
        yield write32(self._port + scale_up_port.SERIAL_NUMBER, serial_number)
        yield write32(
            self._port + scale_up_port.CONTROL, scale_up_port.CONTROL_TRAIN
        )
        numbers = range(
            1 + (yield from self._get(accelerator_frontend.CHANNELS))
        )
        for number in numbers:
            yield from self._set(
                accelerator_frontend.CHANNEL_INTERRUPT_ENABLE,
                accelerator_frontend.CHANNEL_INTERRUPT_ENABLE_ENABLED
                | accelerator_frontend.CHANNEL_INTERRUPT_ENABLE_DISABLED
                | accelerator_frontend.CHANNEL_INTERRUPT_ENABLE_DOORBELL,
                channel=number,
            )
        if self._reports is not None:
            yield from self._reports.start()
        if self._telemetry is not None:
            yield from self._telemetry.start()
        while True:
            interrupting = yield from self._get(
                accelerator_frontend.INTERRUPTING
            )
            for number in numbers:
                if interrupting >> number & 1:
                    yield from self._hear(number)
            if self._telemetry is not None:
                # Before a channel is ready, so that a host that sees it ready
                # can count on the limits that it asked for.
                yield from self._telemetry.get_on()
            yield from self._open_the_enabled()
            if self._reports is not None:
                if interrupting & accelerator_frontend.INTERRUPTING_EVENTS:
                    yield from self._reports.hear()
                yield from self._look_at_the_memory(self._reports)
            yield from self._look_at_the_link()
            got_on = False
            for engine in self._engines:
                if engine.run is not None:
                    got_on |= yield from self._look_at(engine, engine.run)
                elif engine.mending is not None:
                    # Once the host has been told of the crash: what comes of
                    # the engine is the next thing it hears.
                    yield from self._look_at_the_mending(engine, engine.mending)
            for channel in self._in_turn():
                # If the host disables the channel meanwhile, the next time
                # round sees to that.
                with contextlib.suppress(_Disabled):
                    got_on |= yield from self._get_on_with(channel)
            if not got_on:
                yield from self._sleep()

    def _runs(self) -> list[_Run]:
        """The runs that are under way."""
        return [
            engine.run for engine in self._engines if engine.run is not None
        ]

    def _in_turn(self) -> list[_Channel]:
        """The channels, the one whose turn it is first.

        💡 The turn goes to the channel after the one that was given an engine
        last, so that of several with runs waiting for one none waits for ever.
        """
        return sorted(
            self._channels.values(),
            key=lambda channel: (
                channel.number < self._first_in_turn,
                channel.number,
            ),
        )

    def _sleep(self) -> Steps[None]:
        """Wait until there may be something to do."""
        runs = self._runs()
        looks = []
        # The frontend is not asked to say that the host has made room in
        # a full response ring, so one that was full is looked at again.
        if any(channel.unposted for channel in self._channels.values()):
            looks.append(_A_MOMENT)
        if self._reports is not None:
            looks.append(_BETWEEN_LOOKS)
        busy: list[_Run | _Mending] = [*runs]
        busy += [
            engine.mending
            for engine in self._engines
            if engine.mending is not None
        ]
        for each in busy:
            looks.append(each.next_look)
            each.next_look = min(2 * each.next_look, _LONGEST_LOOK)
        if any(run.is_to_stop for run in runs):
            # What the host did to a channel may have to wait until its runs
            # have stopped, and interrupts all the while.
            yield wait(min(looks))
        elif looks:
            yield wait_irq(timeout=min(looks))
        else:
            yield wait_irq()

    def _hear(self, number: int) -> Steps[None]:
        """Do what the host has done to channel `number` asks for."""
        status = yield from self._get(
            accelerator_frontend.CHANNEL_STATUS, channel=number
        )
        # The disabling first: what the host enabled is the channel as it is
        # after it.
        if status & accelerator_frontend.CHANNEL_STATUS_DISABLED:
            yield from self._the_host_disabled(number)
        if status & accelerator_frontend.CHANNEL_STATUS_ENABLED:
            yield from self._acknowledge(
                number, accelerator_frontend.CHANNEL_STATUS_ENABLED
            )
            self._enabled.add(number)
        if status & accelerator_frontend.CHANNEL_STATUS_DOORBELL:
            # Acknowledged before the requests are looked for, so that the
            # host's next ring, while they are being answered, is heard.
            yield from self._acknowledge(
                number, accelerator_frontend.CHANNEL_STATUS_DOORBELL
            )

    def _the_host_disabled(self, number: int) -> Steps[bool]:
        """Let go of channel `number`, and say so. Whether it could be yet.

        ⚠️ Not while a run of its own is under way, which its engine is told to
        stop (`_look_at`). Until then the frontend goes on saying that the
        channel was disabled, so the next time round hears it again.
        """
        if any(
            number in (_CONTROL_CHANNEL, run.channel) for run in self._runs()
        ):
            return False
        if number == _CONTROL_CHANNEL:
            # The card is disabled, and every channel with it. ⚠️ The one
            # acknowledgement says that they have all been let go of.
            for each in tuple(self._channels):
                yield from self._let_go_of(each)
            if self._reports is not None:
                self._reports.let_go()
        else:
            yield from self._let_go_of(number)
        yield from self._acknowledge(
            number, accelerator_frontend.CHANNEL_STATUS_DISABLED
        )
        return True

    def _let_go_of(self, number: int) -> Steps[None]:
        """Forget channel `number`, its activations and its programs."""
        self._channels.pop(number, None)
        for engine in self._engines:
            activation = engine.activation
            if activation is not None and activation.channel == number:
                engine.activation = None
        for handle, program in tuple(self._programs.items()):
            if program.channel == number:
                yield from self._forget(handle)

    def _let_go_of_the_disabled(self) -> Steps[bool]:
        """Let go of every channel whose host has disabled it by now.

        Whether each could be yet.
        """
        count = 1 + (yield from self._get(accelerator_frontend.CHANNELS))
        all_are = True
        for number in range(count):
            if (yield from self._is_disabled(number)):
                all_are &= yield from self._the_host_disabled(number)
        return all_are

    def _open_the_enabled(self) -> Steps[None]:
        """Say that each channel the host has enabled is ready, if it may be.

        A host that sees one ready may count on the card having let go of
        every one that it disabled before it enabled this.

        This one may be among them: the host may have disabled the card and
        enabled it again just before the ENABLED was acknowledged, which then
        acknowledged both enablings. No second ENABLED will come, so the
        channel stays noted until it can be opened.
        """
        if self._enabled and (yield from self._let_go_of_the_disabled()):
            for number in sorted(self._enabled):
                yield from self._open(number)
            self._enabled.clear()

    def _open(self, number: int) -> Steps[None]:
        """Find out where the rings of channel `number` are: it is ready."""
        channel = _Channel(
            number,
            requests=(
                yield from self._ring(
                    number,
                    accelerator_frontend.CHANNEL_REQUEST_BASE_LOW,
                    accelerator_frontend.CHANNEL_REQUEST_BASE_HIGH,
                    accelerator_frontend.CHANNEL_REQUEST_SLOTS,
                )
            ),
            responses=(
                yield from self._ring(
                    number,
                    accelerator_frontend.CHANNEL_RESPONSE_BASE_LOW,
                    accelerator_frontend.CHANNEL_RESPONSE_BASE_HIGH,
                    accelerator_frontend.CHANNEL_RESPONSE_SLOTS,
                )
            ),
        )
        yield from self._set(
            accelerator_frontend.CHANNEL_CONTROL,
            accelerator_frontend.CHANNEL_CONTROL_READY,
            channel=number,
        )
        # The frontend takes that only of a channel that is enabled. The rings
        # of one that was disabled since are the host's.
        control = yield from self._get(
            accelerator_frontend.CHANNEL_CONTROL, channel=number
        )
        if control & accelerator_frontend.CHANNEL_CONTROL_READY:
            self._channels[number] = channel

    def _get_on_with(self, channel: _Channel) -> Steps[bool]:
        """Do the next request of `channel`, and answer it. Whether it got on.

        ⚠️ A channel is held up, and no other is, while a run of its own that
        named a program is under way, while its next request needs what a run
        still has, and while its host leaves its responses unread until their
        ring is full: the next are then kept until there is room.
        """
        if channel.unposted:
            return (yield from self._post_what_there_is_room_for(channel))
        if any(
            engine.activation is None
            and engine.run is not None
            and engine.run.channel == channel.number
            for engine in self._engines
        ):
            return False
        # A ring of no slots, or of one, can hold no requests.
        if channel.requests.slots < 2 or channel.responses.slots < 2:
            return False
        head = yield from self._get(
            accelerator_frontend.CHANNEL_REQUEST_HEAD, channel=channel.number
        )
        if head == (
            yield from self._get(
                accelerator_frontend.CHANNEL_REQUEST_TAIL,
                channel=channel.number,
            )
        ):
            return False
        yield from self._still_enabled(channel)
        if channel.taken is None:
            channel.taken = yield from self._take(channel, head)
            if channel.taken is None:
                # A request the card could not read is nobody's: there is no
                # ID to answer it with, so it is passed over.
                yield from self._pass(channel)
                return True
        answer = yield from self._answer(channel, channel.taken)
        if answer is _NotYet.HAS_TO_WAIT:
            return False
        channel.taken = None
        yield from self._still_enabled(channel)
        yield from self._pass(channel)
        if isinstance(answer, Response):
            channel.unposted.append(answer)
            yield from self._post_what_there_is_room_for(channel)
        return True

    def _post_what_there_is_room_for(self, channel: _Channel) -> Steps[bool]:
        """Put the responses that `channel` is owed in its ring, in order.

        Whether it put any: the host may have left no room.
        """
        posted = False
        while channel.unposted:
            yield from self._still_enabled(channel)
            if not (yield from self._post(channel, channel.unposted[0])):
                break
            del channel.unposted[0]
            posted = True
        return posted

    def _pass(self, channel: _Channel) -> Steps[None]:
        """Give the slot at the head of the ring of `channel` back."""
        head = yield from self._get(
            accelerator_frontend.CHANNEL_REQUEST_HEAD, channel=channel.number
        )
        yield from self._set(
            accelerator_frontend.CHANNEL_REQUEST_HEAD,
            (head + 1) % channel.requests.slots,
            channel=channel.number,
        )

    def _take(self, channel: _Channel, slot: int) -> Steps[Request | None]:
        """The request in `slot` of its ring, or None if out of reach."""
        at = self._own + _REQUEST_AT
        if not (
            yield from self._copy(
                dma_engine.COMMAND_FROM_HOST,
                HostBuffer(
                    channel.requests.base + slot * accelerator_request.SIZE,
                    accelerator_request.SIZE,
                ),
                at,
            )
        ):
            return None
        return Request.from_bytes((yield read(at, accelerator_request.SIZE)))

    def _answer(
        self, channel: _Channel, request: Request
    ) -> Steps[Response | _NotYet]:
        """Do what `request` asks, which came by `channel`.

        Returns the response, or why there is none yet.
        """
        if self._reports is not None:
            # What is found now was there before the request.
            yield from self._look_at_the_memory(self._reports)
        if request.opcode == accelerator_request.OPCODE_IDENTIFY:
            status = yield from self._identify(request.to_host)
            return Response(request.id, status)
        if request.opcode == accelerator_request.OPCODE_LOAD:
            status, answer = yield from self._load(channel, request.from_host)
            if status == accelerator_response.STATUS_OK:
                return Response(request.id, status, handle=answer)
            return Response(request.id, status, detail=answer)
        if request.opcode == accelerator_request.OPCODE_UNLOAD:
            status = yield from self._unload(channel, request.handle)
            return Response(request.id, status)
        if request.opcode == accelerator_request.OPCODE_EXECUTE:
            return (yield from self._execute(channel, request))
        if request.opcode == accelerator_request.OPCODE_ASSIGN_ID:
            status = yield from self._assign_id(channel, request.accelerator_id)
            return Response(request.id, status)
        if request.opcode == accelerator_request.OPCODE_ACTIVATE:
            return self._activate_or_restart(channel, request)
        if request.opcode == accelerator_request.OPCODE_DEACTIVATE:
            return self._deactivate(channel, request)
        return Response(request.id, accelerator_response.STATUS_UNKNOWN_OPCODE)

    # ---- The requests.

    def _assign_id(self, channel: _Channel, accelerator_id: int) -> Steps[int]:
        """Give the port the card's ID. Returns the status."""
        if channel.number != _CONTROL_CHANNEL:
            # The ID is the whole card's, and not one user's to change.
            return accelerator_response.STATUS_CONTROL_CHANNEL_ONLY
        if accelerator_id > scale_up_port.ACCELERATOR_ID_ID_MASK:
            return accelerator_response.STATUS_BAD_ID
        yield write32(
            self._port + scale_up_port.ACCELERATOR_ID,
            accelerator_id | scale_up_port.ACCELERATOR_ID_ASSIGNED,
        )
        return accelerator_response.STATUS_OK

    def _identify(self, into: HostBuffer) -> Steps[int]:
        """Write the card's identity for the host. Returns the status."""
        if into.length < accelerator_identity.SIZE:
            return accelerator_response.STATUS_BAD_LENGTH
        at = self._own + _IDENTITY_AT
        # What the port says now, link and all.
        given = yield read32(self._port + scale_up_port.ACCELERATOR_ID)
        link = yield read32(self._port + scale_up_port.STATUS)
        identity = Identity(
            memory_size=self._arena.size,
            memory_free=self._arena.free,
            programs=len(self._programs),
            most_programs=_MOST_PROGRAMS,
            serial_number=(
                yield from self._get(accelerator_frontend.SERIAL_NUMBER)
            ),
            interface_version=accelerator_identity.INTERFACE_VERSION_NINTH,
            firmware_name=NAME,
            firmware_version=VERSION,
            accelerator_id=(
                given & scale_up_port.ACCELERATOR_ID_ID_MASK
                if given & scale_up_port.ACCELERATOR_ID_ASSIGNED
                else None
            ),
            link_up=bool(link & scale_up_port.STATUS_UP),
            switch_port=(yield read32(self._port + scale_up_port.FAR_END)),
            engines=len(self._engines),
            idle_engines=sum(engine.is_idle for engine in self._engines),
            retired_engines=sum(engine.is_retired for engine in self._engines),
        )
        yield write(at, identity.to_bytes())
        if not (
            yield from self._copy(
                dma_engine.COMMAND_TO_HOST,
                into._replace(length=accelerator_identity.SIZE),
                at,
            )
        ):
            return accelerator_response.STATUS_HOST_MEMORY
        return accelerator_response.STATUS_OK

    def _load(
        self, channel: _Channel, image: HostBuffer
    ) -> Steps[tuple[int, int]]:
        """Copy a program in. Returns the status, and what goes with it.

        That is the program's handle, or more about why there is none, or 0.
        """
        if image.length < accelerator_program.SIZE:
            return accelerator_response.STATUS_BAD_PROGRAM, 0
        header_at = self._own + _HEADER_AT
        if not (
            yield from self._copy(
                dma_engine.COMMAND_FROM_HOST,
                image._replace(length=accelerator_program.SIZE),
                header_at,
            )
        ):
            return accelerator_response.STATUS_HOST_MEMORY, 0
        header = yield read(header_at, accelerator_program.SIZE)
        version = word(header, accelerator_program.VERSION)
        if (
            word(header, accelerator_program.MAGIC)
            != accelerator_program.MAGIC_NUMBER
            or version not in _VERSIONS
        ):
            return accelerator_response.STATUS_BAD_PROGRAM, 0
        if word(header, accelerator_program.IMAGE_LENGTH) != image.length:
            return accelerator_response.STATUS_BAD_LENGTH, 0
        memory = word(header, accelerator_program.MEMORY)
        program = _Program(
            channel=channel.number,
            at=0,
            steps_offset=word(header, accelerator_program.STEPS_OFFSET),
            steps=word(header, accelerator_program.STEPS),
            memory=memory,
        )
        # The first layout has no export: those words are not its.
        if version != accelerator_program.VERSION_FIRST:
            program = program._replace(
                export_offset=word(header, accelerator_program.EXPORT_OFFSET),
                export_length=word(header, accelerator_program.EXPORT_LENGTH),
            )
        # Where the image's table of entries is: nowhere, for a program
        # of the layouts before the third.
        entries_offset = entries_in_table = 0
        if version == accelerator_program.VERSION_THIRD:
            entries_offset = word(header, accelerator_program.ENTRIES_OFFSET)
            entries_in_table = word(header, accelerator_program.ENTRIES)
            if not 0 < entries_in_table <= accelerator_program.ENTRIES_MOST:
                return accelerator_response.STATUS_BAD_PROGRAM, 0
        else:
            # A program with no table of entries is one entry: all its
            # steps, on the header's input and output.
            program = program._replace(
                entries=(
                    _Entry(
                        first_step=0,
                        steps=program.steps,
                        input_offset=word(
                            header, accelerator_program.INPUT_OFFSET
                        ),
                        input_length=word(
                            header, accelerator_program.INPUT_LENGTH
                        ),
                        output_offset=word(
                            header, accelerator_program.OUTPUT_OFFSET
                        ),
                        output_length=word(
                            header, accelerator_program.OUTPUT_LENGTH
                        ),
                    ),
                )
            )
        if (
            memory < image.length
            or program.steps == 0
            or not _inside(
                program.steps_offset,
                program.steps * tensor_descriptor.SIZE,
                image.length,
            )
            or not _inside(
                entries_offset,
                entries_in_table * accelerator_entry.SIZE,
                image.length,
            )
            or not _inside(program.export_offset, program.export_length, memory)
            # The entry a header gives is checked here, as it always was:
            # before the program is given room.
            or not all(
                _is_within(entry, program, memory) for entry in program.entries
            )
        ):
            return accelerator_response.STATUS_BAD_PROGRAM, 0
        if program.export_length and self._exporter is not None:
            # The port has one window, and another program's memory is in it.
            return (
                accelerator_response.STATUS_NO_ROOM,
                accelerator_response.DETAIL_NO_ROOM_IN_WINDOW,
            )
        if len(self._programs) >= _MOST_PROGRAMS:
            return (
                accelerator_response.STATUS_NO_ROOM,
                accelerator_response.DETAIL_NO_ROOM_FOR_PROGRAMS,
            )
        at = self._arena.allocate(memory)
        if at is None:
            return (
                accelerator_response.STATUS_NO_ROOM,
                accelerator_response.DETAIL_NO_ROOM_IN_MEMORY,
            )
        program = program._replace(at=at)
        if not (yield from self._copy(dma_engine.COMMAND_FROM_HOST, image, at)):
            self._arena.release(at)
            return accelerator_response.STATUS_HOST_MEMORY, 0
        if entries_in_table:
            table = yield read(
                at + entries_offset, entries_in_table * accelerator_entry.SIZE
            )
            program = program._replace(
                entries=tuple(
                    _Entry.from_bytes(
                        table[each : each + accelerator_entry.SIZE]
                    )
                    for each in range(0, len(table), accelerator_entry.SIZE)
                )
            )
        relocated = None
        if all(_is_within(entry, program, memory) for entry in program.entries):
            relocated = yield from self._relocate(program, memory)
        if relocated is None:
            self._arena.release(at)
            return accelerator_response.STATUS_BAD_PROGRAM, 0
        program = relocated
        handle = self._next_handle()
        self._programs[handle] = program
        if program.export_length:
            # What another card may reach starts as zeros, not as whatever
            # the memory held before: a program's flags start unset.
            yield write(
                program.at + program.export_offset,
                bytes(program.export_length),
            )
            yield from self._open_the_window(program)
            self._exporter = handle
        return accelerator_response.STATUS_OK, handle

    def _open_the_window(self, program: _Program) -> Steps[None]:
        """Let other cards reach what `program` exports, and nothing else."""
        port = self._port
        yield write32(
            port + scale_up_port.WINDOW_BASE,
            program.at + program.export_offset,
        )
        yield write32(port + scale_up_port.WINDOW_LENGTH, program.export_length)
        yield write32(
            port + scale_up_port.WINDOW_CONTROL,
            scale_up_port.WINDOW_CONTROL_ENABLED,
        )

    def _close_the_window(self) -> Steps[None]:
        """Let no other card reach this one's memory."""
        yield write32(self._port + scale_up_port.WINDOW_CONTROL, 0)

    def _relocate(
        self, program: _Program, memory: int
    ) -> Steps[_Program | None]:
        """Make each step's addresses the card's, from the image's.

        Returns the program, with whether it uses the card's link, or None if a
        step names memory outside the program's own. A tensor in another card's
        memory is left as it is: what that card exports is that card's to know.
        """
        uses_the_link = bool(program.export_length)
        for index in range(program.steps):
            step = (
                program.at
                + program.steps_offset
                + index * tensor_descriptor.SIZE
            )
            descriptor = bytearray((yield read(step, tensor_descriptor.SIZE)))
            operands = word(descriptor, tensor_descriptor.OPERANDS)
            if operands > _MOST_OPERANDS:
                return None
            uses_the_link |= _reaches_other_cards(descriptor, operands)
            remote = word(descriptor, tensor_descriptor.REMOTE)
            tensors = [
                (
                    tensor_descriptor.OPERAND_ADDRESS + i * WORD.size,
                    tensor_descriptor.OPERAND_LENGTH + i * WORD.size,
                )
                for i in range(operands)
                if not remote
                & (1 << (tensor_descriptor.REMOTE_OPERANDS_SHIFT + i))
            ]
            if not remote & tensor_descriptor.REMOTE_RESULT:
                tensors.append(
                    (
                        tensor_descriptor.RESULT_ADDRESS,
                        tensor_descriptor.RESULT_LENGTH,
                    )
                )
            for address, length in tensors:
                offset = word(descriptor, address)
                if not _inside(offset, word(descriptor, length), memory):
                    return None
                WORD.pack_into(descriptor, address, program.at + offset)
            yield write(step, bytes(descriptor))
        return program._replace(uses_the_link=uses_the_link)

    def _unload(self, channel: _Channel, handle: int) -> Steps[int]:
        if self._held_by(channel, handle) is None:
            return accelerator_response.STATUS_BAD_HANDLE
        if self._is_activated(handle):
            return accelerator_response.STATUS_ACTIVATED
        yield from self._forget(handle)
        return accelerator_response.STATUS_OK

    def _held_by(self, channel: _Channel, handle: int) -> _Program | None:
        """The program `handle` names on `channel`, or None if none does.

        A program loaded on another channel is no program on this one.
        """
        program = self._programs.get(handle)
        if program is None or program.channel != channel.number:
            return None
        return program

    def _forget(self, handle: int) -> Steps[None]:
        """Unload the program `handle`, and give its memory back."""
        program = self._programs.pop(handle)
        if handle == self._exporter:
            # Its memory is no longer its: no other card may reach it.
            yield from self._close_the_window()
            self._exporter = None
        self._arena.release(program.at)

    def _activate_or_restart(
        self, channel: _Channel, request: Request
    ) -> Response | _NotYet:
        """Do an ACTIVATE: of a program, or of an activation that crashed."""
        engine = self._engine_of(channel, request.handle)
        if engine is None:
            return self._activate(channel, request)
        if engine.mending is not None:
            return _NotYet.HAS_TO_WAIT
        activation = engine.activation
        if activation is None or not activation.has_crashed:
            return Response(request.id, accelerator_response.STATUS_BAD_HANDLE)
        unusable_for = self._programs[activation.program].is_unusable_for
        if unusable_for:
            return _refused(request, unusable_for)
        if engine.is_retired:
            another = self._an_idle_engine()
            if another is None:
                return Response(
                    request.id, accelerator_response.STATUS_NO_ENGINE
                )
            engine.activation = None
            engine = another
        engine.activation = activation._replace(has_crashed=False)
        return Response(
            request.id,
            accelerator_response.STATUS_OK,
            handle=activation.handle,
            engines=1 << engine.number,
        )

    def _activate(self, channel: _Channel, request: Request) -> Response:
        """Set an idle engine aside for a program, if there is one.

        ⚠️ An ACTIVATE never waits for one: whoever has the last may never give
        it back, and only the host knows whom to ask.
        """
        program = self._held_by(channel, request.handle)
        if program is None:
            return Response(request.id, accelerator_response.STATUS_BAD_HANDLE)
        if self._is_activated(request.handle):
            return Response(request.id, accelerator_response.STATUS_ACTIVATED)
        if program.is_unusable_for:
            return _refused(request, program.is_unusable_for)
        engine = self._an_idle_engine()
        if engine is None:
            return Response(request.id, accelerator_response.STATUS_NO_ENGINE)
        handle = self._next_handle()
        engine.activation = _Activation(handle, channel.number, request.handle)
        return Response(
            request.id,
            accelerator_response.STATUS_OK,
            handle=handle,
            engines=1 << engine.number,
        )

    def _deactivate(
        self, channel: _Channel, request: Request
    ) -> Response | _NotYet:
        """Give an activation's engine back, once the run on it is over."""
        engine = self._engine_of(channel, request.handle)
        if engine is None:
            return Response(request.id, accelerator_response.STATUS_BAD_HANDLE)
        if engine.run is not None or engine.mending is not None:
            return _NotYet.HAS_TO_WAIT
        engine.activation = None
        return Response(request.id, accelerator_response.STATUS_OK)

    def _engine_of(self, channel: _Channel, handle: int) -> _Engine | None:
        """The engine of the activation `handle` names on `channel`.

        None if it names none there.
        """
        for engine in self._engines:
            activation = engine.activation
            if (
                activation is not None
                and activation.handle == handle
                and activation.channel == channel.number
            ):
                return engine
        return None

    def _is_activated(self, program: int) -> bool:
        """Whether the program with the handle `program` is activated."""
        return any(
            engine.activation is not None
            and engine.activation.program == program
            for engine in self._engines
        )

    def _an_idle_engine(self) -> _Engine | None:
        """The first engine that nobody has, or None if there is none."""
        return next((each for each in self._engines if each.is_idle), None)

    def _next_handle(self) -> int:
        """A handle for a program or an activation, which is never 0."""
        self._last_handle = self._last_handle % 0xFFFF_FFFF + 1
        return self._last_handle

    def _execute(
        self, channel: _Channel, request: Request
    ) -> Steps[Response | _NotYet]:
        """Start a run of one entry of a program, once.

        It goes to the engine of the activation the request names. If that names
        a program it borrows an idle one, and waits for one to be, unless
        activations have them all: they may never give one back.
        """
        its_own = self._engine_of(channel, request.handle)
        activation = None if its_own is None else its_own.activation
        refused_for = yield from self._why_refuse(channel, request, activation)
        if refused_for:
            return _refused(request, refused_for)
        engine = its_own or self._an_idle_engine()
        if engine is None and all(
            each.activation is not None or each.is_retired
            for each in self._engines
        ):
            return Response(request.id, accelerator_response.STATUS_NO_ENGINE)
        if self._telemetry is not None:
            if not self._telemetry.has_looked:
                return _NotYet.HAS_TO_WAIT
            if self._telemetry.is_too_hot:
                return _refused(request, accelerator_response.STATUS_TOO_HOT)
        if engine is None or engine.run is not None:
            return _NotYet.HAS_TO_WAIT
        if activation is None:
            # The turn goes to the channel after this one (`_in_turn`).
            self._first_in_turn = channel.number + 1
        program = request.handle if activation is None else activation.program
        run = _Run(
            channel.number,
            request,
            program,
            self._programs[program].entries[request.entry],
            engine.number,
        )
        return (yield from self._begin(run, engine))

    def _begin(self, run: _Run, engine: _Engine) -> Steps[Response | _NotYet]:
        """Copy the input of `run` in, and have `engine` start on its steps."""
        program = self._programs[run.program]
        engine.run = run
        if not (
            yield from self._copy(
                dma_engine.COMMAND_FROM_HOST,
                run.request.from_host,
                program.at + run.entry.input_offset,
            )
        ):
            return (
                yield from self._end(
                    engine, run, accelerator_response.STATUS_HOST_MEMORY
                )
            )
        yield write32(
            engine.at + tensor_engine.LIST_ADDRESS,
            program.at
            + program.steps_offset
            + run.entry.first_step * tensor_descriptor.SIZE,
        )
        yield write32(engine.at + tensor_engine.LIST_LENGTH, run.entry.steps)
        # What the link did before the run is not the run's, though it may be
        # that of others that are under way.
        yield from self._look_at_the_link()
        run.has_started = True
        yield write32(
            engine.at + tensor_engine.COMMAND, tensor_engine.COMMAND_RUN
        )
        return _NotYet.UNDER_WAY

    def _why_refuse(
        self,
        channel: _Channel,
        request: Request,
        activation: _Activation | None,
    ) -> Steps[int]:
        """Why the run `request` asks for is not to be, as a status, or 0.

        `activation` is the one that it names, or None if it names a program.
        """
        if (yield from self._host_stops(channel.number, request.id)):
            return accelerator_response.STATUS_ABORTED
        handle = request.handle if activation is None else activation.program
        program = self._held_by(channel, handle)
        if program is None:
            return accelerator_response.STATUS_BAD_HANDLE
        if activation is None and self._is_activated(handle):
            return accelerator_response.STATUS_ACTIVATED
        if program.is_unusable_for:
            return program.is_unusable_for
        if activation is not None and activation.has_crashed:
            return accelerator_response.STATUS_CRASHED
        if request.entry >= len(program.entries):
            return accelerator_response.STATUS_BAD_ENTRY
        entry = program.entries[request.entry]
        if (
            request.from_host.length != entry.input_length
            or request.to_host.length != entry.output_length
        ):
            return accelerator_response.STATUS_BAD_LENGTH
        return 0

    def _look_at(self, engine: _Engine, run: _Run) -> Steps[bool]:
        """See how `run` goes on `engine`, and answer it if it has ended.

        Whether there was something to do about it.

        💡 A step that waits waits as long as its peers take, so the firmware
        has no time limit for a run, only for an engine with no sign of life.
        It has the engine stop if there is a reason to (`_has_to_stop`), and
        finds it stopped another time round.
        """
        if run.crash is not None:
            yield from self._get_on_with_the_crash(engine, run, run.crash)
            return True
        says, crash = yield from accelerator_crashes.look_at(
            engine.at, run.watch, run.entry.steps
        )
        if crash != accelerator_crashes.NONE:
            yield from self._contain(engine, run, crash)
            return True
        if says.is_busy:
            yield from self._stop_if_it_has_to(engine, run)
            return False
        if says.has_failed:
            response = yield from self._end(
                engine,
                run,
                _STATUS_OF_FAULT.get(
                    says.fault, accelerator_response.STATUS_ENGINE_FAULT
                ),
                says.failed_at,
            )
        else:
            response = yield from self._end_with_its_output(engine, run)
        yield from self._answer_the_run(run, response)
        return True

    def _answer_the_run(self, run: _Run, response: Response) -> Steps[None]:
        """Give the host the `response` to `run`, or keep it until it can be."""
        channel = self._channels[run.channel]
        channel.unposted.append(response)
        # If the host has disabled the channel nobody reads the answer.
        with contextlib.suppress(_Disabled):
            yield from self._post_what_there_is_room_for(channel)

    def _stop_if_it_has_to(self, engine: _Engine, run: _Run) -> Steps[None]:
        """Tell `engine` to stop `run`, once, if there is a reason to."""
        if run.is_to_stop:
            return
        run.is_to_stop = yield from self._has_to_stop(run)
        if run.is_to_stop:
            yield write32(
                engine.at + tensor_engine.COMMAND, tensor_engine.COMMAND_ABORT
            )
            run.watch.tell_to_stop((yield now()))

    def _contain(self, engine: _Engine, run: _Run, reason: int) -> Steps[None]:
        """Stop the workload whose engine has crashed, and mend the engine.

        The run stays where it is until its host has been told, so nothing more
        is begun on the engine, and the program's memory holds still.
        """
        program = self._programs[run.program]
        if program.export_length:
            yield from self._close_the_window()
        # What the reset wipes is read first.
        registers = yield from accelerator_crashes.registers_of(engine.at)
        run.crash = Crash(
            reason=reason,
            step=accelerator_crashes.where_it_crashed(
                reason, registers, run.entry.steps
            ),
            engine=engine.number,
            at=engine.at,
            registers=registers,
            list_at=(
                program.at
                + program.steps_offset
                + run.entry.first_step * tensor_descriptor.SIZE
            ),
            steps=run.entry.steps,
            channel=run.channel,
            request=run.request.id,
            program=run.program,
            activation=(
                0 if engine.activation is None else engine.activation.handle
            ),
            memory=range(program.at, program.at + program.memory),
            time=((yield now()) - self._started) // us(1),
        )
        yield from self._reset(engine, tries=1)
        if self._reports is not None:
            run.dump = yield from self._reports.start_dump(run.crash)

    def _get_on_with_the_crash(
        self, engine: _Engine, run: _Run, crash: Crash
    ) -> Steps[None]:
        """Write the next piece of the dump, or tell the host and end `run`.

        In that order: the host never knows less than its user. ⚠️ The engine
        has crashed whatever else has hit the run, and that is what the run is
        answered with: its activation takes no more.
        """
        if self._reports is not None:
            if run.dump is not None and run.dump.is_under_way:
                yield from run.dump.write_a_piece()
                return
            yield from self._reports.report_crash(crash, run.dump, hit=run.work)
        engine.run = None
        # Not before: whoever is refused for the crash hears of it after this.
        if engine.activation is not None:
            engine.activation = engine.activation._replace(has_crashed=True)
        program = self._programs[run.program]
        if program.export_length:
            # The other cards' counts of its steps are no longer right.
            self._programs[run.program] = program._replace(has_crashed=True)
        yield from self._answer_the_run(
            run,
            Response(
                run.request.id,
                accelerator_response.STATUS_CRASHED,
                detail=crash.step_or_unknown,
            ),
        )

    def _reset(self, engine: _Engine, *, tries: int) -> Steps[None]:
        """Reset `engine`, for the `tries`-th time, and ask whether it is well.

        What it is asked is a list with no steps, which every engine has to
        refuse. The answer is looked for another time round.
        """
        reset = engine.at + tensor_engine.RESET
        yield write32(reset, tensor_engine.RESET_HELD)
        yield write32(reset, 0)
        yield write32(engine.at + tensor_engine.LIST_LENGTH, 0)
        yield write32(
            engine.at + tensor_engine.COMMAND, tensor_engine.COMMAND_RUN
        )
        engine.mending = _Mending((yield now()), tries)

    def _look_at_the_mending(
        self, engine: _Engine, mending: _Mending
    ) -> Steps[None]:
        """See whether `engine` has answered, and so is well.

        If it takes too long it is reset again, and in the end it is retired.
        """
        status = yield read32(engine.at + tensor_engine.STATUS)
        if status == tensor_engine.STATUS_ERROR:
            engine.mending = None
        elif (yield now()) - mending.asked < accelerator_crashes.PATIENCE:
            return
        elif mending.tries < _MOST_TRIES:
            yield from self._reset(engine, tries=mending.tries + 1)
        else:
            yield from self._retire(engine)

    def _retire(self, engine: _Engine) -> Steps[None]:
        """Use `engine` no more, and say so.

        ⚠️ A card whose last engine that was is of no use to anybody, and dies
        of it. One that does not report its errors has no way to say so, and
        goes on refusing runs.
        """
        yield write32(engine.at + tensor_engine.RESET, tensor_engine.RESET_HELD)
        engine.mending = None
        engine.is_retired = True
        if self._reports is not None:
            yield from self._reports.report(
                accelerator_event.SOURCE_ENGINE,
                (
                    accelerator_event.SEVERITY_FATAL
                    if all(each.is_retired for each in self._engines)
                    else accelerator_event.SEVERITY_CONTAINED
                ),
                where=accelerator_event.WHERE_UNKNOWN,
                engine=engine.number,
                crash=accelerator_event.ENGINE_CRASH_RETIRED,
            )

    def _end_with_its_output(
        self, engine: _Engine, run: _Run
    ) -> Steps[Response]:
        """End `run`, whose every step `engine` carried out."""
        if (
            yield from self._copy(
                dma_engine.COMMAND_TO_HOST,
                run.request.to_host,
                self._programs[run.program].at + run.entry.output_offset,
            )
        ):
            status = accelerator_response.STATUS_OK
        else:
            status = accelerator_response.STATUS_HOST_MEMORY
        return (yield from self._end(engine, run, status))

    def _end(
        self, engine: _Engine, run: _Run, status: int, detail: int = 0
    ) -> Steps[Response]:
        """Forget `run`, which has ended with `status`: `engine` is idle.

        Returns the response to it. What went wrong inside the card is reported
        first, and if it hit the run, that is what the run ended with, however
        the engine stopped.
        """
        if self._reports is not None:
            yield from self._look_at_the_memory(self._reports)
        yield from self._look_at_the_link()
        if (
            self._reports is not None
            and status == accelerator_response.STATUS_ENGINE_FAULT
        ):
            yield from self._reports.report(
                accelerator_event.SOURCE_ENGINE,
                accelerator_event.SEVERITY_CONTAINED,
                where=detail,
                hit=run.work,
            )
        engine.run = None
        return Response(
            run.request.id, self._what_hit(run) or status, detail=detail
        )

    def _what_hit(self, run: _Run) -> int:
        """What went wrong in the card under `run`, or 0 if nothing did.

        It is a status, the one to answer the run with: of two the first that
        the contract has.
        """
        if self._programs[run.program].is_spoiled:
            return accelerator_response.STATUS_MEMORY_ERROR
        if run.is_cut_off:
            return accelerator_response.STATUS_LINK_DOWN
        if run.is_too_hot:
            return accelerator_response.STATUS_TOO_HOT
        return 0

    def _has_to_stop(self, run: _Run) -> Steps[bool]:
        """Whether something has hit `run`, or its host wants it no more.

        💡 A channel that was disabled has its run aborted, and nobody reads the
        answer.
        """
        return (
            self._what_hit(run) != 0
            or (yield from self._is_disabled(run.channel))
            or (yield from self._host_stops(run.channel, run.request.id))
        )

    def _host_stops(self, number: int, id_: int) -> Steps[bool]:
        """Whether the host has asked for request `id_`'s run to stop.

        It has if the ABORT of channel `number`, which it came by, is that ID
        or a later one. IDs are each channel's own.
        """
        last = yield from self._get(
            accelerator_frontend.CHANNEL_ABORT, channel=number
        )
        return _not_after(id_, last)

    # ---- The card's link.

    def _look_at_the_link(self) -> Steps[None]:
        """See what the card's link has done since the last look.

        If it went down that is reported, though it may be up again, and runs
        that are under way may fail by it. A link that was not up has not gone
        down when it changes: it may only have failed to train.
        """
        port = self._port
        status = yield read32(port + scale_up_port.STATUS)
        if not status & scale_up_port.STATUS_CHANGED:
            return
        far_end = 0
        # The change is cleared before the link is looked at, and again if
        # there is another by then, so that none is cleared unseen.
        while status & scale_up_port.STATUS_CHANGED:
            yield write32(
                port + scale_up_port.STATUS, scale_up_port.STATUS_CHANGED
            )
            far_end = yield read32(port + scale_up_port.FAR_END)
            status = yield read32(port + scale_up_port.STATUS)
        was_on = self._link_was_on
        is_up = bool(status & scale_up_port.STATUS_UP)
        self._link_was_on = far_end if is_up else None
        if was_on is None:
            return
        hit = yield from self._cut_the_runs_off(is_up=is_up)
        if self._reports is not None:
            yield from self._reports.report(
                accelerator_event.SOURCE_LINK,
                accelerator_event.SEVERITY_CONTAINED,
                where=was_on,
                hit=hit,
            )

    def _cut_the_runs_off(self, *, is_up: bool) -> Steps[Work | None]:
        """Have each run fail by the link that has to.

        The link has gone down, and `is_up` again or not. Returns whose work
        the one on the engine with the lowest number is, or None if none fails.
        """
        cut_off = []
        for engine in self._engines:
            run = engine.run
            if (
                run is not None
                and run.has_started
                and run.crash is None
                and (
                    yield from self._fails_by_the_link(
                        engine, self._programs[run.program], is_up=is_up
                    )
                )
            ):
                run.is_cut_off = True
                cut_off.append(run.work)
        return cut_off[0] if cut_off else None

    def _fails_by_the_link(
        self, engine: _Engine, program: _Program, *, is_up: bool
    ) -> Steps[bool]:
        """Whether `engine`'s run of `program` fails by the link going down.

        It does if the link refused a step of it, and if it is still on its
        steps with the link down, and `program` uses the link.
        """
        status = yield read32(engine.at + tensor_engine.STATUS)
        if status & tensor_engine.STATUS_BUSY:
            return not is_up and program.uses_the_link
        fault = yield read32(engine.at + tensor_engine.FAULT)
        return bool(fault == tensor_engine.FAULT_LINK_DOWN)

    # ---- The card's heat, on a card with sensors.

    def _mark_the_runs_too_hot(self) -> Steps[Work | None]:
        """Note that the runs under way are to stop: the card is too hot.

        One that its engine has finished is well. Returns whose work the one on
        the engine with the lowest number is, or None if there is none.
        """
        hit = None
        for engine in self._engines:
            run = engine.run
            if run is None:
                continue
            status = yield read32(engine.at + tensor_engine.STATUS)
            if status & tensor_engine.STATUS_BUSY:
                run.is_too_hot = True
                hit = hit or run.work
        return hit

    # ---- The card's errors, on a card that reports them.

    def _look_at_the_memory(self, reports: ErrorReports) -> Steps[None]:
        """Report each error the card's memory has had since the last look."""
        for where, corrected in (yield from self._memory_errors.take()):
            if corrected:
                yield from reports.report(
                    accelerator_event.SOURCE_MEMORY,
                    accelerator_event.SEVERITY_CORRECTED,
                    where=where,
                )
            elif where < _OWN or where == accelerator_event.WHERE_UNKNOWN:
                # The firmware's own memory, or it could have been.
                yield from reports.report(
                    accelerator_event.SOURCE_MEMORY,
                    accelerator_event.SEVERITY_FATAL,
                    where=where,
                )
            else:
                yield from self._spoil_what_is_at(reports, where)

    def _spoil_what_is_at(
        self, reports: ErrorReports, where: int
    ) -> Steps[None]:
        """Have no program with the byte `where` in its memory run again."""
        hit = None
        for handle, program in self._programs.items():
            start = program.at - self._own
            if not start <= where < start + program.memory:
                continue
            self._programs[handle] = program._replace(is_spoiled=True)
            hit = Work(program.channel)
            for run in self._runs():
                if run.program == handle:
                    hit = run.work
            if handle == self._exporter:
                # Before it is reported, so that whoever hears of it can count
                # on no other card reading what is bad.
                yield from self._close_the_window()
            break
        yield from reports.report(
            accelerator_event.SOURCE_MEMORY,
            accelerator_event.SEVERITY_CONTAINED,
            where=where,
            hit=hit,
        )

    # ---- The rings.

    def _post(self, channel: _Channel, response: Response) -> Steps[bool]:
        """Put a response in the ring of `channel`. False if it is full."""
        slots = channel.responses.slots
        tail = yield from self._get(
            accelerator_frontend.CHANNEL_RESPONSE_TAIL, channel=channel.number
        )
        if (tail + 1) % slots == (
            yield from self._get(
                accelerator_frontend.CHANNEL_RESPONSE_HEAD,
                channel=channel.number,
            )
        ):
            return False
        at = self._own + _RESPONSE_AT
        yield write(at, response.to_bytes())
        yield from self._copy(
            dma_engine.COMMAND_TO_HOST,
            HostBuffer(
                channel.responses.base + tail * accelerator_response.SIZE,
                accelerator_response.SIZE,
            ),
            at,
        )
        yield from self._set(
            accelerator_frontend.CHANNEL_RESPONSE_TAIL,
            (tail + 1) % slots,
            channel=channel.number,
        )
        return True

    def _ring(
        self, number: int, low: int, high: int, slots: int
    ) -> Steps[_Ring]:
        base_low = yield from self._get(low, channel=number)
        base_high = yield from self._get(high, channel=number)
        return _Ring(
            base_low | base_high << 32,
            (yield from self._get(slots, channel=number)),
        )

    def _still_enabled(self, channel: _Channel) -> Steps[None]:
        """Raise _Disabled if the host has disabled `channel` since."""
        if (yield from self._is_disabled(channel.number)):
            raise _Disabled

    def _is_disabled(self, number: int) -> Steps[bool]:
        """Whether the host has disabled channel `number`, unacknowledged."""
        status = yield from self._get(
            accelerator_frontend.CHANNEL_STATUS, channel=number
        )
        return bool(status & accelerator_frontend.CHANNEL_STATUS_DISABLED)

    def _acknowledge(self, number: int, bit: int) -> Steps[None]:
        yield from self._set(
            accelerator_frontend.CHANNEL_STATUS, bit, channel=number
        )

    def _get(
        self, register: int, *, channel: int = _CONTROL_CHANNEL
    ) -> Steps[int]:
        """Read one of the card's registers, or of a channel's.

        💡 Each channel has its registers at the same offsets, from a place
        of its own, and the control channel's are among the card's.
        """
        value: int = yield read32(
            self._frontend
            + channel * accelerator_frontend.CHANNEL_STRIDE
            + register
        )
        return value

    def _set(
        self, register: int, value: int, *, channel: int = _CONTROL_CHANNEL
    ) -> Steps[None]:
        yield write32(
            self._frontend
            + channel * accelerator_frontend.CHANNEL_STRIDE
            + register,
            value,
        )

    # ---- The two devices.

    def _copy(
        self, direction: int, host: HostBuffer, local_address: int
    ) -> Steps[bool]:
        """Copy between a host buffer and the card's memory, by DMA.

        True if it was done.
        """
        return (
            yield from command_device.copy(
                self._dma,
                direction,
                host_address=host.address,
                local_address=local_address,
                length=host.length,
            )
        )


def _refused(request: Request, status: int) -> Response:
    """The response to `request`, which is refused with `status`.

    Of one refused for a crash before it, or because the card is too hot, it
    says that it was not started: a run that ended so at its first step would
    look the same.
    """
    if status in (
        accelerator_response.STATUS_CRASHED,
        accelerator_response.STATUS_TOO_HOT,
    ):
        return Response(
            request.id, status, detail=accelerator_response.DETAIL_NOT_STARTED
        )
    return Response(request.id, status)


def _not_after(id_: int, last: int) -> bool:
    """Whether request ID `id_` is `last` or was sent before it.

    IDs go round from 0xFFFF_FFFF to 1, so before is within half of all
    IDs before it. A `last` of 0 is none.
    """
    return last != 0 and (last - id_) % 0x1_0000_0000 < 0x8000_0000


def _reaches_other_cards(step: bytearray, operands: int) -> bool:
    """Whether a step of so many `operands` waits, or has a tensor elsewhere.

    It waits for another card, and elsewhere is another card's memory.
    """
    tensors = (
        tensor_descriptor.REMOTE_RESULT
        | ((1 << operands) - 1) << tensor_descriptor.REMOTE_OPERANDS_SHIFT
    )
    operation = word(step, tensor_descriptor.OPERATION)
    waits = operation == tensor_descriptor.OPERATION_WAIT
    return waits or bool(word(step, tensor_descriptor.REMOTE) & tensors)


def _is_within(entry: _Entry, program: _Program, memory: int) -> bool:
    """Whether `entry` is one `program` can have, in `memory` bytes.

    Its steps are the program's, at least one of them, and its input and
    its output are within the program's memory.
    """
    return (
        entry.steps > 0
        and entry.first_step + entry.steps <= program.steps
        and _inside(entry.input_offset, entry.input_length, memory)
        and _inside(entry.output_offset, entry.output_length, memory)
    )


def _inside(offset: int, length: int, size: int) -> bool:
    """Whether `length` bytes from `offset` are within `size` bytes."""
    return offset + length <= size
