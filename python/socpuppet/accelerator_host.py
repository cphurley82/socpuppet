"""🧵 The host's runtime for socpuppet's accelerator card.

A host talks to the card with messages: it puts a request in a ring in
its own memory and rings the doorbell, and the card's firmware puts a
response in a second ring, with the request's ID and how it went
(docs/models/accelerator-card.md). `Card` is that conversation, in the
words a program for the card is used in:

    card = yield from bring_up_the_card()      # socpuppet.boards.accelerator
    handle = yield from card.load(program.image())
    job = yield from card.execute(handle, input_bytes, output_length)
    output = yield from card.wait(job)
    yield from card.close()

`Card` does not know which host it is on. What it needs of one is a
`CardDriver`: a way to send a request and receive a response, and memory
the card can reach. 🎭 `PcieCardDriver` is the scripted host's, which
works the card's registers itself; a driver in a real host's kernel
would be another. Every method is steps, to hand over to with
`yield from`, as a scripted host's are; a driver that needs no simulated
time has steps that yield nothing.
"""

from __future__ import annotations

import abc
import contextlib
from collections.abc import Callable, Iterator
from typing import NamedTuple, Protocol, Self

from socpuppet.accelerator_boot import CardBoot, CardImages, ImageSource
from socpuppet.accelerator_errors import (
    CardDeath,
    CardErrors,
    CardHealth,
    what_became_of_it,
)
from socpuppet.accelerator_messages import (
    HostBuffer,
    Identity,
    Request,
    Response,
)
from socpuppet.accelerator_program import exports_memory, uses_the_link
from socpuppet.accelerator_telemetry import (
    CardTelemetry,
    Sensor,
    TelemetryPage,
)
from socpuppet.arena import Arena
from socpuppet.errors import (
    AcceleratorError,
    CardBootError,
    CardMemoryError,
    CardTooHot,
    CardWasReset,
    ChannelLost,
    FabricNotReady,
    NoChannel,
    NoEngine,
    StaleHandle,
    WorkloadCrashed,
)
from socpuppet.ops import Steps, read, read32, wait, write, write32
from socpuppet.regs import (
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    accelerator_rings,
)
from socpuppet.time import ms, us


@contextlib.contextmanager
def saying_which_card(number: int) -> Iterator[None]:
    """Bring up card `number` of several: if it does not boot, it is named.

    The CardBootError that is raised says so (`CardBootError.card`).
    """
    try:
        yield
    except CardBootError as error:
        error.card = number
        raise


class UserDriver(Protocol):
    """🧵 What a user of a card needs of a host, whoever the user is.

    A way to send requests and to take their responses, and memory that the
    card can reach.
    """

    def send(self, request: bytes) -> Steps[None]:
        """Put a request in the ring, and ring the doorbell."""
        ...

    def poll(self) -> Steps[bytes | None]:
        """Take the next response from the ring, or None if there is none."""
        ...

    def interrupted(self, *, timeout: int) -> Steps[None]:
        """Wait for the card's interrupt, or `timeout`, whichever is first.

        Another device's interrupt beside the card's may end it too.
        """
        ...

    def enabled(self) -> Steps[bool]:
        """Whether the card is enabled, and its firmware there to answer.

        A reset of the card disables it. One that says it has died is reset
        here: the buffers of what it was doing are about to be given back, and
        it must not reach them any more.
        """
        ...

    def allocate(self, length: int) -> HostBuffer:
        """A buffer of `length` bytes the card can reach."""
        ...

    def fill(self, buffer: HostBuffer, data: bytes) -> Steps[None]:
        """Put `data` in `buffer`, for the card to read."""
        ...

    def contents(self, buffer: HostBuffer) -> Steps[bytes]:
        """What is in `buffer`, which the card may have written."""
        ...

    def free(self, buffer: HostBuffer) -> None:
        """Give `buffer` back."""
        ...

    def abort(self, last: int) -> Steps[None]:
        """Have the card stop the runs of request `last` and before it."""
        ...


class ChannelDriver(UserDriver, Protocol):
    """🧵 What `CardChannel` needs of a host: a user's own way to the card.

    `CardDriver.open_channel` gives one. What it sends, aborts and is
    answered is its own user's alone, and so are its buffers. Its `enabled`
    is false for good once the card has been reset or closed, even if the
    card has another user where this one was.
    """

    def enable(self) -> Steps[None]:
        """Enable the channel, and wait for the card to say it is ready.

        Raises TimeoutError if the card does not say so in time. A channel
        that could not be enabled needs no `close`: it is given back once the
        card has let go of it.
        """
        ...

    def close(self) -> Steps[None]:
        """Give the channel back, once the card has let go of it.

        The card stops the channel's runs and unloads its programs, and only
        then is the memory of its rings and buffers given back. Raises
        TimeoutError if the card takes too long, and can be called again; a
        driver in a host's kernel waits for the card itself, and never does.
        Once it is closed, calling it does nothing, and so does `free`.
        """
        ...


class CardDriver(UserDriver, Protocol):
    """🧵 What `Card` needs of a host: what differs from one to the next."""

    @property
    def boot_log(self) -> str:
        """What the card's ROM and loader said as it last booted.

        Nothing, for a card that boots itself.
        """
        ...

    @property
    def boots_from_host(self) -> bool:
        """Whether the card has no flash, and this driver boots it.

        Then nobody else will: after a reset by someone else it waits in
        its ROM until `enable`.
        """
        ...

    @property
    def death(self) -> CardDeath | None:
        """What the card died of, if that is why it is not enabled.

        A card that reports its errors can have one it cannot go on from
        (docs/models/card-errors.md). The driver resets it when it finds it
        so, `enabled` is false from then on, and this says why until `enable`.
        None for a card somebody else reset.
        """
        ...

    @property
    def crash_dumps(self) -> tuple[bytes, ...]:
        """The last few crash dumps that this driver has read, oldest first.

        Empty if it does not read them.
        """
        ...

    def errors(self) -> Steps[CardErrors]:
        """What the card has said of its errors by now.

        Raises NoErrorReports if the card reports none, or if this driver
        does not read them.
        """
        ...

    def telemetry(self) -> Steps[CardTelemetry]:
        """What the card's sensors say.

        Raises NoTelemetry if they say nothing.
        """
        ...

    def set_warning(self, sensor: Sensor, limit: float) -> Steps[float]:
        """Have the card warn at `limit`, and return what it made of that.

        It is what this driver sets again whenever the card has been reset.
        Raises NoTelemetry if the card has no such limits.
        """
        ...

    def enable(self) -> Steps[None]:
        """Enable the card, and wait for its firmware to say it is ready.

        A card that boots from its host, and that nothing has booted since
        it was powered on or reset, is booted first. Raises CardKeepsDying if
        the card dies again and again before it has answered anything.
        """
        ...

    def open_channel(self) -> Steps[ChannelDriver]:
        """Give another user of the card a way to it of its own.

        The user is as good as alone there: nothing it is given says which
        of the card's channels it has, or how it is worked. 🎓 A driver that
        works the card's registers finds a channel that is free and sets its
        rings up. One in a host's kernel has done so for whoever opens its
        device's file, so there this is opening the file again.

        The channel is the user's to enable, or to close. Raises NoChannel if
        there is none to give. 💡 The card's firmware has no part in this, and
        may be busy for as long as it likes.
        """
        ...

    def assign_id(self, accelerator_id: int) -> Steps[int | None]:
        """Give the card its accelerator ID, if this driver has its own way.

        Returns the card's status, one of `accelerator_response`'s `STATUS_*`,
        or None if there is no such way: then the request is this user's to
        send. 🎓 The ID is the whole card's. A driver in a host's kernel, which
        gives each program a channel of its own, has to send it for them.
        """
        ...

    def close(self) -> Steps[None]:
        """Disable the card, which forgets everything it held."""
        ...

    def reset(self) -> Steps[None]:
        """Reset the card, and enable it again once it has started.

        A card that boots from its host is booted again on the way.
        """
        ...


class InterruptWait(Protocol):
    """Steps that wait for a host's interrupt, and take it: `MsiHost.wait`.

    With `timeout`, they wait no longer than that much simulated time.
    """

    def __call__(self, *, timeout: int | None = None) -> Steps[int]:
        """Wait for the interrupt, or `timeout`, and return what came.

        That is 0 if nothing came within `timeout`, and something else if an
        interrupt did.
        """
        ...


class Fabric(Protocol):
    """🧵 What `Card` needs of the scale-up fabric its card is on.

    Whether it is ready: its fabric manager says so, a blade's
    (`socpuppet.fabric_manager.FabricManager`) or a grid's
    (`socpuppet.grid_fabric_manager.GridFabricManager`).
    """

    def ready(self) -> Steps[bool]:
        """Whether every card has its ID, and every route is written."""
        ...


class FabricsAsked:
    """🧵 What each fabric said when a host asked whether it is ready.

    A host that loads a group of cards asks through one of these
    (`Card.start_load`), so that a fabric is asked once for the group and
    not once for each card. 🎓 A grid has no one place that says it is
    ready, so its fabric manager answers by looking at every card: asked
    for each card's load on an 8 by 8 grid, that is 64 times 64 looks
    where 64 do.
    """

    def __init__(self) -> None:
        self._said: dict[Fabric, bool] = {}

    def ready(self, fabric: Fabric) -> Steps[bool]:
        """Whether `fabric` is ready, as it said when first asked."""
        if fabric not in self._said:
            self._said[fabric] = yield from fabric.ready()
        return self._said[fabric]


class Handle(int):
    """A handle the card gave for a program, and the card's life it is of.

    Each reset of the card starts another life: `Card` refuses a handle of
    an earlier one. `channel` is the channel the program was loaded on, or
    None for the card itself: nobody else can name the program.
    """

    life: int
    channel: CardChannel | None

    def __new__(
        cls, handle: int, life: int, channel: CardChannel | None = None
    ) -> Self:
        """The card's `handle`, given in its `life` on `channel`."""
        made = super().__new__(cls, handle)
        made.life = life
        made.channel = channel
        return made


class Activation(Handle):
    """A handle the card gave for a program with an engine of its own.

    A run names it where it would name the program (`CardUser.activate`). It
    is the user's who activated the program, and of one life of the card's,
    as a program's handle is. `engines` has the number of each engine it has,
    counted from 0.
    """

    engines: tuple[int, ...]

    def __new__(
        cls,
        handle: int,
        life: int,
        channel: CardChannel | None = None,
        *,
        engines: tuple[int, ...] = (),
    ) -> Self:
        """The card's `handle`, given in its `life` on `channel`."""
        made = super().__new__(cls, handle, life, channel)
        made.engines = engines
        return made


class Loading(NamedTuple):
    """A program the card has been sent to load.

    `image` is the buffer its image is in, which is the host's again once
    the card has answered, `life` the card's life it was sent in (see
    `Handle`), and `channel` the channel it was sent on, or None for the card
    itself.
    """

    id: int
    image: HostBuffer
    life: int
    channel: CardChannel | None = None
    #: Whether the program exports memory (`Program.export`).
    exports: bool = False


class Job(NamedTuple):
    """A run of a program the card has been sent, and its two buffers.

    `life` is the card's life it was sent in (see `Handle`): a reset of
    the card loses it. `channel` is the channel it was sent on, or None for
    the card itself.
    """

    id: int
    input: HostBuffer
    output: HostBuffer
    life: int
    channel: CardChannel | None = None


class _Asked(NamedTuple):
    """A request the card has been sent: its ID, and when and where it was.

    `life` and `channel` are as a `Job`'s.
    """

    id: int
    life: int
    channel: CardChannel | None


class CardUser(abc.ABC):
    """🧵 What a user of a card asks of it: programs, and their runs.

    `driver` is how this host carries the user's requests to the card and
    the responses back (`UserDriver`). 💡 A user is a `Card` or a kind of its
    own, and what differs is what becomes of it when the card is reset.
    """

    def __init__(self, driver: UserDriver) -> None:
        self._driver = driver
        self._last_id = 0
        #: Responses received before anyone asked for them, by ID.
        self._early: dict[int, Response] = {}
        #: How many times the card has been reset: the handles it gave
        #: before the last are stale.
        self._life = 0
        #: Which version of the host interface the card's firmware speaks,
        #: once it has been asked. 💡 It is asked once, because it answers only
        #: when the user's run before the question has ended.
        self._speaks: int | None = None

    def send(self, request: Request) -> Steps[int]:
        """Send `request` with an ID of its own, and return the ID."""
        # IDs go from 1, and 0 is never one.
        self._last_id = self._last_id % 0xFFFF_FFFF + 1
        yield from self._driver.send(
            request._replace(id=self._last_id).to_bytes()
        )
        return self._last_id

    @abc.abstractmethod
    def response_to(self, id_: int) -> Steps[Response]:
        """The response to the request with ID `id_`, waiting for it."""

    def ask(self, request: Request) -> Steps[Response]:
        """Send `request`, and return its response, whatever it says."""
        return (yield from self.response_to((yield from self.send(request))))

    def identify(self) -> Steps[Identity]:
        """What the card has: its memory, and the programs it holds.

        And its engines: how many there are, and how many were idle when it
        looked. ⚠️ The next moment that may be otherwise, so to find out
        whether there is one to have, `activate`.
        """
        buffer = self._driver.allocate(accelerator_identity.SIZE)
        try:
            yield from self._ask_expecting_ok(
                Request(
                    opcode=accelerator_request.OPCODE_IDENTIFY,
                    to_host=buffer,
                )
            )
            return Identity.from_bytes(
                (yield from self._driver.contents(buffer))
            )
        finally:
            self._driver.free(buffer)

    def load(self, image: bytes) -> Steps[Handle]:
        """Load a program, and return the handle the card knows it by.

        `image` is the program as `socpuppet.accelerator_program` makes it.
        ⚠️ A program that reaches other cards is refused with
        FabricNotReady until the card's fabric is ready. It is
        `start_load` and then `finish_load`.
        """
        loading = yield from self.start_load(image)
        return (yield from self.finish_load(loading))

    def start_load(
        self, image: bytes, *, fabrics_asked: FabricsAsked | None = None
    ) -> Steps[Loading]:
        """Send the card a program to load. `finish_load` waits for it.

        💡 For a host with several cards: it sends each its program, and
        then waits for each, so that the cards load at the same time
        (`socpuppet.collectives.load_together`). ⚠️ As `load`, a program
        that reaches other cards is refused with FabricNotReady until the
        card's fabric is ready, and nothing is sent. The fabric is asked
        through `fabrics_asked`, if given: a host hands the same one to
        each card of a group, and the fabric is asked once for them all.
        """
        asked = FabricsAsked() if fabrics_asked is None else fabrics_asked
        fabric = self._the_fabric()
        if uses_the_link(image) and not (
            fabric is not None and (yield from asked.ready(fabric))
        ):
            raise FabricNotReady(
                "This program reaches other cards across the scale-up link, "
                "and the fabric is not ready: no fabric manager has given "
                "the cards their IDs and the fabric its routes. Bring the "
                "fabric up first, with the bring_up() of a "
                "socpuppet.FabricManager, or a GridFabricManager for cards "
                "with no switch between them."
            )
        buffer = self._driver.allocate(len(image))
        try:
            yield from self._driver.fill(buffer, image)
            id_ = yield from self.send(
                Request(
                    opcode=accelerator_request.OPCODE_LOAD, from_host=buffer
                )
            )
        except BaseException:
            self._driver.free(buffer)
            raise
        return Loading(
            id_, buffer, self._life, self._channel, exports_memory(image)
        )

    def finish_load(self, loading: Loading) -> Steps[Handle]:
        """Wait for the card to have loaded what `start_load` sent it.

        Returns the handle the card knows the program by.
        """
        self._refuse_anothers(loading)
        try:
            if loading.life != self._life:
                lost = yield from self._loss_of(loading)
                assert lost is not None, "The card has forgotten it."
                raise lost
            response = yield from self.response_to(loading.id)
        finally:
            self._driver.free(loading.image)
        if response.status == accelerator_response.STATUS_NO_ROOM:
            raise AcceleratorError(
                _why_there_is_no_room(response.detail, exports=loading.exports),
                status=response.status,
                detail=response.detail,
            )
        _check(accelerator_request.OPCODE_LOAD, response)
        # The card may have been reset since it answered.
        return Handle(response.handle, loading.life, self._channel)

    def unload(self, handle: int) -> Steps[None]:
        """Have the card forget a program, and give its memory back."""
        yield from self.check(handle)
        yield from self._ask_expecting_ok(
            Request(opcode=accelerator_request.OPCODE_UNLOAD, handle=handle)
        )

    def activate(self, handle: int) -> Steps[Activation]:
        """Set an idle engine aside for a program, and return its activation.

        Runs name the activation in the program's place, and need not wait
        for any other's: each activation has an engine of its own, which does
        its runs one at a time. So runs on two activations of one user's may
        end in either order. Whoever activates a program deactivates it.

        The card does not wait for an engine to be idle, and one that is on
        a run of a program that is not activated is not. A program is
        activated once at a time, and until it is deactivated its own handle
        cannot be run or unloaded.

        Raises NoEngine if none is idle. ⚠️ Firmware from before there were
        activations is asked nothing, and the AcceleratorError has the status
        it would have answered, UNKNOWN_OPCODE. The first time, the card is
        asked which version it speaks, behind what this user asked before,
        unless opening the user's channel has asked already.
        """
        yield from self.check(handle)
        yield from self._refuse_firmware_with_no_activations()
        id_ = yield from self.send(
            Request(opcode=accelerator_request.OPCODE_ACTIVATE, handle=handle)
        )
        life = self._life
        response = yield from self.response_to(id_)
        _check(accelerator_request.OPCODE_ACTIVATE, response)
        return Activation(
            response.handle,
            # The card may have been reset since it answered.
            life,
            self._channel,
            engines=tuple(
                number
                for number in range(response.engines.bit_length())
                if response.engines >> number & 1
            ),
        )

    def restart(self, activation: int) -> Steps[Activation]:
        """Have an activation that has crashed take runs again.

        Returns it with the same handle, so the one that `activate` gave is
        good again too. ⚠️ Its `engines` may be others: an engine that does not
        come back from its reset is used no more, and then this raises NoEngine
        if no other is idle.

        ⚠️ The card does nothing to the program's memory. What the program kept
        there from run to run is the user's to put back, a key-value cache for
        one. Raises WorkloadCrashed for a program that exports memory to other
        cards: it has to be deactivated, unloaded and loaded again, and so
        do the programs of the cards it works with.
        """
        if isinstance(activation, Handle) and not isinstance(
            activation, Activation
        ):
            raise ValueError(
                "This is a program's handle, and what is restarted is an "
                "activation: give restart() what activate() gave. A program "
                "that was run by its own handle needs no restart, and can be "
                "run again."
            )
        # It is asked of the card in the same way.
        return (yield from self.activate(activation))

    def deactivate(self, activation: int) -> Steps[None]:
        """Give an activation's engine back. The program stays loaded.

        ⚠️ It stops nothing. The card waits for the runs that were sent to
        the activation before it, whose outputs can still be waited for, and
        so does this. For a run that may never end, `abort` it first.
        """
        yield from self.check(activation)
        yield from self._ask_expecting_ok(
            Request(
                opcode=accelerator_request.OPCODE_DEACTIVATE,
                handle=activation,
            )
        )

    def execute(
        self, handle: int, input_: bytes, output_length: int, *, entry: int = 0
    ) -> Steps[Job]:
        """Start a run of a program on `input_`. `wait` for its output.

        `handle` is the program's, or its activation's (`activate`).
        `entry` is which of the program's entries to run
        (`sp.Program.entry`): its first, unless told. Runs can be started
        one after another and waited for later.
        ⚠️ A handle from before the card was last reset is refused with
        StaleHandle, and nothing is sent.
        """
        yield from self.check(handle)
        input_buffer = self._driver.allocate(len(input_))
        try:
            output = self._driver.allocate(output_length)
        except BaseException:
            self._driver.free(input_buffer)
            raise
        try:
            yield from self._driver.fill(input_buffer, input_)
            id_ = yield from self.send(
                Request(
                    opcode=accelerator_request.OPCODE_EXECUTE,
                    handle=handle,
                    from_host=input_buffer,
                    to_host=output,
                    entry=entry,
                )
            )
        except BaseException:
            self._driver.free(input_buffer)
            self._driver.free(output)
            raise
        return Job(id_, input_buffer, output, self._life, self._channel)

    def finished(self, job: Job) -> Steps[bool]:
        """Whether `job` has finished, without waiting for it.

        If it has, `wait` for it gives its output, or raises, at once. A
        job the card was reset in the middle of has finished: it is lost.
        """
        self._refuse_anothers(job)
        if job.id in self._early:
            return True
        if (yield from self._loss_of(job)) is not None:
            return True
        while job.id not in self._early:
            response = yield from self._driver.poll()
            if response is None:
                return False
            self._keep(response)
        return True

    def interrupted(self) -> Steps[None]:
        """Wait for the card to interrupt, or a while, whichever is first.

        A while is `LOOK_AGAIN`, and another device's interrupt beside the
        card's may end the wait too.

        💡 For a host that waits on several cards at once: it looks at
        each with `finished`, and waits here when none has. 🎓 It looks
        again after a while whatever interrupts, because a card that is
        reset never answers, and the runs waiting for it never end.
        """
        yield from self._driver.interrupted(timeout=LOOK_AGAIN)

    def wait(self, job: Job) -> Steps[bytes]:
        """Wait for a run to finish, and return its output.

        ⚠️ Raises CardWasReset if the card was reset before the run
        answered, or died: it never will. Raises CardMemoryError if the
        program's memory on the card went bad: load the program again. Raises
        WorkloadCrashed if the engine it was on crashed, or had before. Raises
        CardTooHot if the card is too hot for it: run it again later.
        """
        self._refuse_anothers(job)
        try:
            response = yield from self._answer_to(job)
            _check(accelerator_request.OPCODE_EXECUTE, response)
            return (yield from self._driver.contents(job.output))
        finally:
            self._driver.free(job.input)
            self._driver.free(job.output)

    def abort(self, job: Job) -> Steps[None]:
        """Have the card stop `job`, and every run started before it.

        That is every run of this user's, whichever activation it is on. The
        activations stay.

        Each ends with the status ABORTED, which its `wait` raises as an
        AcceleratorError, whether it had started or not: its `DETAIL` says
        the step it stopped at. A run that is done by then is answered as
        it went. 🎓 It is what NCCL's `ncclCommAbort` is for: a run that
        waits for a peer that will never come waits for ever otherwise.
        """
        self._refuse_anothers(job)
        yield from self._driver.abort(job.id)

    def run(
        self, handle: int, input_: bytes, output_length: int, *, entry: int = 0
    ) -> Steps[bytes]:
        """Run a program on `input_`, and return its output.

        From its first entry, unless `entry` names another.
        """
        job = yield from self.execute(
            handle, input_, output_length, entry=entry
        )
        return (yield from self.wait(job))

    def check(self, handle: int) -> Steps[None]:
        """Raise StaleHandle if `handle` is from before the card's last reset.

        💡 A reset by someone other than this runtime is seen here: the
        card is no longer enabled, and every handle from before is stale.
        The card is not enabled again: `recover` does that. ⚠️ A handle
        that another user of the card was given is a ValueError.
        """
        if isinstance(handle, Handle):
            self._refuse_anothers(handle)
        yield from self._look_for_a_reset()
        self._refuse_if_stale(handle)

    @property
    def _channel(self) -> CardChannel | None:
        """The channel this user has, or None for the card itself."""
        return None

    def _refuse_anothers(self, given: Handle | Loading | Job) -> None:
        """Raise ValueError if `given` came of another user of the card.

        💡 A run's ID says too little: each channel counts its own from 1, so
        another's is most likely one of this user's too.
        """
        if given.channel is not self._channel:
            raise ValueError(
                "This is of another user of the card. A program belongs to "
                "the channel it was loaded on, or to the card itself, and so "
                "do its handle and its runs: use them there, or load the "
                "program here too."
            )

    @abc.abstractmethod
    def _the_fabric(self) -> Fabric | None:
        """The scale-up fabric the card is on, once there is one."""

    @abc.abstractmethod
    def _look_for_a_reset(self) -> Steps[None]:
        """Look for a reset of the card, and forget what it held then."""

    @abc.abstractmethod
    def _loss_of(self, sent: Job | Loading | _Asked) -> Steps[Exception | None]:
        """Why `sent` will never be answered, as the error to say so with.

        None if it may yet be.
        """

    def _keep(self, response: bytes) -> None:
        """Keep a response that has come until somebody asks for it."""
        taken = Response.from_bytes(response)
        self._early[taken.id] = taken

    def _refuse_if_stale(self, handle: int) -> None:
        """Raise StaleHandle if `handle` was given before the last reset.

        A plain number, not a Handle, is sent as it is: it says nothing of
        when it was given.
        """
        if not isinstance(handle, Handle) or handle.life == self._life:
            return
        if isinstance(handle, Activation):
            raise StaleHandle(
                f"Activation {int(handle)} was given before the card was last "
                "reset, and the card has forgotten it and its program: the "
                "same number may now be another's. Load the program again, "
                "and activate it."
            )
        raise StaleHandle(
            f"Handle {int(handle)} was given before the card was last "
            "reset, and the card has forgotten that program: the same "
            "number may now be another's. Load the program again, and "
            "use the handle that load gives."
        )

    def _version_spoken(self) -> Steps[int]:
        """Which version of the host interface the card's firmware speaks.

        If it has not said since it last started, it is asked, and again if it
        was reset before its answer was here: it may have other firmware since.
        """
        while self._speaks is None:
            life = self._life
            identity = yield from self.identify()
            if self._life == life:
                self._speaks = identity.interface_version
        return self._speaks

    def _refuse_firmware_with_no_activations(self) -> Steps[None]:
        """Raise AcceleratorError if the firmware cannot activate a program."""
        speaks = yield from self._version_spoken()
        if speaks < accelerator_identity.INTERFACE_VERSION_SEVENTH:
            raise AcceleratorError(
                "The card's firmware is from before there were activations: "
                f"it speaks version {speaks} of the host interface, and "
                "they came with version "
                f"{accelerator_identity.INTERFACE_VERSION_SEVENTH}. A run can "
                "still name the program itself, by the handle that load() "
                "gave. Or give the card newer firmware.",
                status=accelerator_response.STATUS_UNKNOWN_OPCODE,
                detail=0,
            )

    def _answer_to(self, sent: Job) -> Steps[Response]:
        """Wait for the answer to `sent`, or raise why there will be none."""
        while not (yield from self.finished(sent)):
            yield from self.interrupted()
        if sent.id not in self._early:
            lost = yield from self._loss_of(sent)
            assert lost is not None, "It has finished, or is lost."
            raise lost
        return self._early.pop(sent.id)

    def _ask_expecting_ok(self, request: Request) -> Steps[Response]:
        """`ask`, and raise AcceleratorError unless the card did as asked."""
        response = yield from self.ask(request)
        _check(request.opcode, response)
        return response


class Card(CardUser):
    """🧵 The accelerator card, from its host: programs and their runs.

    `driver` is how this host reaches the card (`CardDriver`). `fabric` is
    the scale-up fabric the card is on, once a fabric manager has made it:
    until it is ready, a program that uses the link is refused.
    """

    _driver: CardDriver

    def __init__(self, driver: CardDriver) -> None:
        super().__init__(driver)
        self.fabric: Fabric | None = None
        #: Whether the card is open: from its bring-up until `close`.
        self.is_open = True
        #: Whether someone other than this runtime has reset the card since
        #: it was last enabled: `recover` enables it again.
        self._disabled_by_a_reset = False
        #: Whether steps of this runtime's are starting the card, whose other
        #: steps are to leave it alone until it is up.
        self._is_starting = False
        #: What the card died of at the end of each life that ended so.
        self._deaths: dict[int, CardDeath] = {}

    @property
    def boot_log(self) -> str:
        """What the card's ROM and its loader said as it last booted.

        A line or so for each image, for a card that boots from its host. A
        boot that failed has its log in its error (`sp.CardBootError`).
        Empty for one that boots itself, which its host never hears boot.
        """
        return self._driver.boot_log

    @property
    def life(self) -> int:
        """How many times the card has been reset, as this runtime knows."""
        return self._life

    @property
    def boots_from_host(self) -> bool:
        """Whether it is this runtime that boots the card, which has no flash.

        Then nobody else will: after a reset by someone else the card waits
        in its ROM until `recover`.
        """
        return self._driver.boots_from_host

    def errors(self) -> Steps[CardErrors]:
        """What the card has said of the errors it has had.

        How many there have been, by the part of the card they arose in and
        how bad each was, and the records the card wrote of them
        (docs/models/card-errors.md). Asking changes nothing about the card,
        and nothing is sent to it: the counts are in its registers, and can be
        read whatever its firmware is doing.

        Raises NoErrorReports for a card that was described without
        `errors=True`, and for one behind a driver that does not read them.
        """
        return (yield from self._driver.errors())

    def telemetry(self) -> Steps[CardTelemetry]:
        """How hot the card is, what it draws, and its limits.

        The card's firmware looks at its sensors ten times a second and
        writes what they say in registers, so this is a tenth of a second old at
        the most (docs/models/card-telemetry.md). As with `errors`, asking
        changes nothing and sends the card nothing, so a card that is too busy
        to answer a request can be asked as well.

        Raises NoTelemetry for a card that was described without
        `telemetry=True`, for one that nobody has brought up since it was
        reset, and for one whose firmware is from before there was any.

        🐧 Behind the card's Linux driver this is what hwmon's files say, for
        any user. They have no `looks`, no `highest_warning`, and no
        `hysteresis` of the power: each is None.
        """
        return (yield from self._driver.telemetry())

    def set_warning(self, sensor: Sensor, limit: float) -> Steps[float]:
        """Have the card say so when a sensor reaches `limit`.

        `sensor` is "board", "engines", "memory" or "power", and `limit` is in
        degrees Celsius, or in watts. Returns the limit that is in force now:
        one that makes no sense becomes the nearest that does, from 1 up to
        the sensor's `highest_warning`. A reading that is past it already is an
        error at once, as it is when the sensor reaches it later
        (docs/models/card-telemetry.md).

        💡 A reset of the card forgets its limits, and the runtime then sets
        this one again, before the card does anything else. It does so for as
        long as the runtime has the card.

        🐧 Behind the card's Linux driver it takes root, and raises
        PermissionError without. There the driver sets it again, for as long as
        it has the card: the limit outlives this program. If the card is reset
        meanwhile, this is no error, and returns the limit that the driver sets
        as the card comes up.

        As for a request, a card that was reset by someone else is recovered
        first. Raises NoTelemetry as `telemetry` does, CardWasReset if the card
        is reset meanwhile, and TimeoutError if its firmware does not take the
        limit. After either of those two it is what the runtime sets the next
        time it brings the card up.
        """
        yield from self.recover()
        return (yield from self._driver.set_warning(sensor, limit))

    @property
    def crash_dumps(self) -> tuple[bytes, ...]:
        """What the card saved of its engines' last few crashes, as bytes.

        The oldest is first, and `sp.CrashDump.from_bytes` takes one apart. By
        the time a user is told that their workload crashed, its dump is here.
        There are four at most, since each may be 64 KiB: take what you want to
        keep. They outlive a reset of the card.

        ⚠️ A dump has a user's data in it, so it is for whoever looks after the
        card, and no channel has it. There are none of a card that does not
        report its errors (`errors=True`), or of one whose firmware is from
        before there were any. And a crash has none if an earlier one's was
        still in the room for it (docs/models/card-crashes.md). Behind the
        card's Linux driver this is empty: Linux has the dump, in a file
        beneath /sys/class/devcoredump.
        """
        return self._driver.crash_dumps

    def send(self, request: Request) -> Steps[int]:
        """Send `request` with an ID of its own, and return the ID.

        A card reset by someone else since the last request, or one that has
        died, is recovered first (`recover`), so that it can answer. If the
        request names a Handle from before that, StaleHandle is raised and
        nothing is sent. Raises CardWasReset if the card is reset, and enabled
        again, while the request is on its way: other steps of this host's can
        do that between two of these.
        """
        yield from self.recover()
        # Its handle was looked at before, and that may have been in time.
        self._refuse_if_stale(request.handle)
        return (yield from super().send(request))

    def response_to(self, id_: int) -> Steps[Response]:
        """The response to the request with ID `id_`, waiting for it.

        Raises CardWasReset if the card is reset, or dies, before it answers.
        💡 The answer may stand behind a run, and a run may last for ever, so
        each wait is a short one. An answer that comes by the first costs no
        look at the card.
        """
        asked = _Asked(id_, self._life, self._channel)
        has_waited = False
        while id_ not in self._early:
            response = yield from self._driver.poll()
            if response is not None:
                self._keep(response)
                continue
            if has_waited and (lost := (yield from self._loss_of(asked))):
                raise lost
            yield from self.interrupted()
            has_waited = True
        return self._early.pop(id_)

    def open_channel(self) -> Steps[CardChannel]:
        """Give another user of the card a channel of its own.

        The user has the lowest data channel that is free, with rings and
        buffers of its own in the host's memory, and closes it when it is
        done (`CardChannel.close`). It is there at once, whatever another user
        runs meanwhile.

        Raises NoChannel if there is none to give: all are in use, the card
        was made with none or is closed, or its firmware is from before there
        were any. Raises TimeoutError if the card does not open it in time.
        ⚠️ The first time there is one to give, the card is asked its version
        on its own channel, behind what this `Card` itself has asked of it: a
        run of its own that never ends is in the way.
        """
        if not self.is_open:
            raise NoChannel(
                "The card is closed, and so are its channels. Bring it up "
                "again, as at first, and ask it for one then."
            )
        yield from self.recover()
        life = self._life
        channel = yield from self._driver.open_channel()
        try:
            yield from self._refuse_firmware_with_no_channels()
        except Exception:
            yield from channel.close()
            raise
        if self._life != life:
            # The card had been reset by the time it was to be asked, and the
            # channel went with that.
            yield from channel.close()
            return (yield from self.open_channel())
        yield from channel.enable()
        return CardChannel(self, channel, speaks=self._speaks)

    def _refuse_firmware_with_no_channels(self) -> Steps[None]:
        """Raise NoChannel if the firmware is from before there were channels.

        It would leave a channel that is enabled unanswered.
        """
        speaks = yield from self._version_spoken()
        if speaks < accelerator_identity.INTERFACE_VERSION_FIFTH:
            raise NoChannel(
                "The card's firmware is from before cards had channels: it "
                f"speaks version {speaks} of the host interface, and "
                "channels came with version "
                f"{accelerator_identity.INTERFACE_VERSION_FIFTH}. Give the "
                "card newer firmware, or load and run on the card itself."
            )

    def with_channel[Result](
        self, use: Callable[[CardChannel], Steps[Result]]
    ) -> Steps[Result]:
        """Do the steps `use(channel)` on a channel that is closed after them.

        However they end: what they return is returned, and what they raise is
        raised, once the channel is closed. 💡 It is what a `with` block would
        be, if the end of one could wait: a channel is closed in steps.
        """
        channel = yield from self.open_channel()
        try:
            result = yield from use(channel)
        except Exception:
            yield from channel.close()
            raise
        yield from channel.close()
        return result

    def assign_id(self, accelerator_id: int) -> Steps[None]:
        """Give the card its accelerator ID on the scale-up link.

        The fabric manager does this for every card it finds. ⚠️ On a card
        with data channels, behind its Linux driver, it needs root, and raises
        PermissionError without (`socpuppet.accel.assign_id`).
        """
        yield from self.recover()
        status = yield from self._driver.assign_id(accelerator_id)
        if status is None:
            yield from self._ask_expecting_ok(
                Request(
                    opcode=accelerator_request.OPCODE_ASSIGN_ID,
                    accelerator_id=accelerator_id,
                )
            )
        elif status != accelerator_response.STATUS_OK:
            raise AcceleratorError(
                f"The accelerator card refused {accelerator_id:#x} for its "
                f"accelerator ID ({status_name(status)}). An ID is a number "
                "of ten bits.",
                status=status,
                detail=0,
            )

    def close(self) -> Steps[None]:
        """Disable the card. It forgets its programs, on every channel."""
        self.is_open = False
        yield from self._driver.close()

    def was_reset(self) -> Steps[bool]:
        """Whether someone else has reset the card, and it is not yet back.

        The card is not enabled again, as by `check`: `recover` does that. 💡
        A card that has died is reset as soon as this runtime sees it, and
        counts as one that was.
        """
        yield from self._look_for_a_reset()
        return self._disabled_by_a_reset

    def recover(self) -> Steps[None]:
        """Enable the card again if someone else has reset it, or it died.

        🎓 A reset by anyone but this runtime, a bus reset or another
        program's, leaves the card disabled, its programs gone. Every
        handle from before is stale, as `reset` leaves them. So it is with a
        card that had an error it could not go on from: the runtime reset it
        when it saw. Raises CardKeepsDying if that goes on happening, and
        CardWasReset if other steps of this host's are resetting the card, or
        recovering it, at the moment.
        """
        yield from self._look_for_a_reset()
        self._refuse_if_starting()
        if self._disabled_by_a_reset:
            self._is_starting = True
            try:
                yield from self._driver.enable()
            finally:
                self._is_starting = False
            self._disabled_by_a_reset = False

    def _refuse_if_starting(self) -> None:
        """Raise CardWasReset if other steps are in the middle of a start.

        💡 They are not waited for: a host may have put them aside until these
        are done.
        """
        if self._is_starting:
            raise CardWasReset(
                "The card is being reset, or brought back after a reset, by "
                "other steps of this host's. Let those end, and then load "
                "what you need again."
            )

    def _the_fabric(self) -> Fabric | None:
        """The scale-up fabric the card is on, once there is one."""
        return self.fabric

    def _look_for_a_reset(self) -> Steps[None]:
        """Look for a reset by someone else: the card is not enabled.

        If it has been, what the card held is forgotten here too, and it is
        not enabled again. The driver has reset it itself if it had died.
        """
        life = self._life
        if (
            not self.is_open
            or self._disabled_by_a_reset
            or (yield from self._driver.enabled())
        ):
            return
        # Unless this runtime began a reset meanwhile, and that was what it
        # saw.
        if self._life == life and not self._is_starting:
            self._disabled_by_a_reset = True
            self._started_again(self._driver.death)

    def _loss_of(self, sent: Job | Loading | _Asked) -> Steps[Exception | None]:
        """Why `sent` will never be answered: the card was reset since."""
        yield from self._look_for_a_reset()
        if sent.life == self._life:
            return None
        death = self.death_in(sent.life)
        return CardWasReset(
            f"The card {what_became_of_it(death)} before it answered request "
            f"{sent.id}, and has forgotten it. Load the program again, and "
            "run it again.",
            death=death,
        )

    def death_in(self, life: int) -> CardDeath | None:
        """What the card died of in its `life`, or None if it did not."""
        return self._deaths.get(life)

    def reset(self) -> Steps[None]:
        """Reset the card, as at power-on, and open it again.

        It forgets its programs and its accelerator ID, and its scale-up
        link goes down until its firmware has trained it again. A request
        it had not answered never will be. Every channel goes with it. Raises
        CardWasReset if other steps of this host's are doing so already.
        """
        # If it has died, its users are to hear of what.
        yield from self._look_for_a_reset()
        self._refuse_if_starting()
        self._is_starting = True
        try:
            yield from self._driver.reset()
        finally:
            self._is_starting = False
        # The driver enables it again, whoever had reset it before.
        self._disabled_by_a_reset = False
        self._started_again()

    def _started_again(self, death: CardDeath | None = None) -> None:
        """Forget what the card held before it started again.

        `death` is what it died of, if that was why.
        """
        if death is not None:
            self._deaths[self._life] = death
        # It may have other firmware now.
        self._speaks = None
        self._early.clear()
        self._life += 1


class CardChannel(CardUser):
    """🧵 A user of a card, with a channel of its own: programs and their runs.

    `Card.open_channel` gives one. The user loads and runs programs with it
    as with a `Card`, beside the card's other users: what it loads is its
    own, and its runs are answered to it alone. Whoever opens one closes it.
    """

    _driver: ChannelDriver

    def __init__(
        self, card: Card, driver: ChannelDriver, *, speaks: int | None = None
    ) -> None:
        super().__init__(driver)
        self._speaks = speaks
        self._card = card
        self._is_closed = False
        #: The card's life the channel is of, which it ends with.
        self._life = card.life

    def send(self, request: Request) -> Steps[int]:
        """Send `request` with an ID of its own, and return the ID."""
        yield from self._look_for_a_reset()
        try:
            return (yield from super().send(request))
        except CardWasReset:
            # Of the card. What went with it is this user's channel.
            yield from self._look_for_a_reset()
            raise

    def response_to(self, id_: int) -> Steps[Response]:
        """The response to the request with ID `id_`, waiting for it."""
        while True:
            yield from self._look_for_a_reset()
            if id_ in self._early:
                return self._early.pop(id_)
            response = yield from self._driver.poll()
            if response is None:
                yield from self.interrupted()
            else:
                self._keep(response)

    def finished(self, job: Job) -> Steps[bool]:
        """Whether `job` has finished, without waiting for it.

        As `Card.finished`. ⚠️ A run whose output has not been fetched when
        the channel ends is lost, answered or not: the buffer it is in goes
        with the channel.
        """
        if (yield from self._why_it_ended()) is not None:
            self._early.clear()
        return (yield from super().finished(job))

    def abort(self, job: Job) -> Steps[None]:
        """Have the card stop `job`, and every run this user sent before it.

        As `Card.abort`. No other user's run is stopped.
        """
        yield from self._look_for_a_reset()
        yield from super().abort(job)

    def close(self) -> Steps[None]:
        """Give the channel back: the card forgets its programs and its runs.

        It waits until the card has let go, which it does as soon as it has
        stopped this user's run, whatever another user runs. ⚠️ Raises
        TimeoutError if that takes too long: call it again then, because
        until the card has let go it may still use this user's memory.
        """
        self._is_closed = True
        yield from self._driver.close()

    @property
    def _channel(self) -> CardChannel | None:
        """The channel this user has: itself."""
        return self

    def _the_fabric(self) -> Fabric | None:
        """The scale-up fabric the card is on, once there is one."""
        return self._card.fabric

    def _look_for_a_reset(self) -> Steps[None]:
        """Raise an error if the user has no channel any more."""
        end = yield from self._why_it_ended()
        if end is not None:
            raise end

    def _loss_of(self, sent: Job | Loading | _Asked) -> Steps[Exception | None]:
        """Why `sent` will never be answered: the channel is no more."""
        return (yield from self._why_it_ended())

    def _why_it_ended(self) -> Steps[Exception | None]:
        """Why the user has no channel any more, as an error, if it has none."""
        if self._is_closed:
            return ValueError(
                "This channel is closed, and the card has forgotten its "
                "programs and its runs. Open another with the card's "
                "open_channel(), and load them again."
            )
        if (yield from self._driver.enabled()):
            return None
        # The card's own user may not have looked yet, and it keeps what the
        # card died of.
        yield from self._card.was_reset()
        death = self._card.death_in(self._life)
        how = what_became_of_it(death) if self._card.is_open else "was closed"
        return ChannelLost(
            f"The card {how}, and this channel went with it, its programs "
            "and its runs. Once the card is up again, open another with its "
            "open_channel(), and load them again.",
            death=death,
        )


_STATUS_NAMES = {
    value: name.removeprefix("STATUS_")
    for name, value in vars(accelerator_response).items()
    if name.startswith("STATUS_") and isinstance(value, int)
}


def status_name(status: int) -> str:
    """A response's status by its name: ABORTED, for one."""
    return _STATUS_NAMES.get(status, "not a status there is")


#: What there may be no room in, by the NO_ROOM's DETAIL, and what to do.
_NO_ROOM_IN = {
    accelerator_response.DETAIL_NO_ROOM_IN_MEMORY: (
        "it has too little memory free. identify() says how much; unload a "
        "program that is no longer needed."
    ),
    accelerator_response.DETAIL_NO_ROOM_FOR_PROGRAMS: (
        "it holds as many programs as it can. identify() says how many; "
        "unload one that is no longer needed."
    ),
    accelerator_response.DETAIL_NO_ROOM_IN_WINDOW: (
        "the program exports memory for other cards to reach, and a card has "
        "one export window, for one program at a time, whichever user's it "
        "is. Another has it. Wait until that program is unloaded, or use "
        "another card."
    ),
}


def _why_there_is_no_room(detail: int, *, exports: bool) -> str:
    """What a card's NO_ROOM means for a program, and what to do.

    `detail` is the reason the card gave. Firmware from before there were any
    gives 0, and then `exports`, whether the program exports memory, says
    which there can be.
    """
    no_room = "The accelerator card has no room for the program (NO_ROOM): "
    if detail in _NO_ROOM_IN:
        return no_room + _NO_ROOM_IN[detail]
    window = (
        ". Or, since this program exports memory for other cards to reach: "
        "a card has one export window, for one program at a time, whichever "
        "user's it is, and another has it. Wait until that program is "
        "unloaded, or use another card"
        if exports
        else ""
    )
    return (
        f"{no_room}it has too little memory free, or holds as many programs "
        "as it can. identify() says how much and how many; unload a program "
        f"that is no longer needed{window}."
    )


#: What to say of a handle that the card does not know, by what was asked of
#: it: what it had to be a handle of, and how it may have come to be none.
_NO_SUCH_HANDLE = {
    accelerator_request.OPCODE_UNLOAD: (
        "program",
        "It may have been unloaded already. Or it is an activation's, which "
        "is deactivated instead. Use what load() gave.",
    ),
    accelerator_request.OPCODE_EXECUTE: (
        "program or activation",
        "It may have been unloaded, or deactivated, since. Use what load() "
        "or activate() gave.",
    ),
    accelerator_request.OPCODE_ACTIVATE: (
        "program",
        "It may have been unloaded since. Or it is an activation's, which "
        "is activated already, and is restarted only once it has crashed. "
        "Use what load() gave.",
    ),
    accelerator_request.OPCODE_DEACTIVATE: (
        "activation",
        "It may have been deactivated already. Or it is a program's, which "
        "is unloaded instead. Use what activate() gave.",
    ),
}


def _why_there_is_no_engine(opcode: int) -> str:
    """What a card's NO_ENGINE means for a request, and what to do."""
    if opcode == accelerator_request.OPCODE_ACTIVATE:
        return (
            "The accelerator card has no idle engine to set aside for the "
            "program (NO_ENGINE): each belongs to an activation, or is on a "
            "run of a program that has none. Such a run ends, so ask again "
            "in a while; or deactivate something. identify() says how many "
            "engines there are, and how many were idle when it was asked."
        )
    return (
        "The accelerator card did not run the program: each of its engines "
        "belongs to an activation (NO_ENGINE), and a run that names a "
        "program borrows one that does not. Once something is deactivated, "
        "run it again, or activate it and have an engine of its own."
    )


#: What a user does about a workload that has crashed.
_HOW_TO_GO_ON = (
    "restart() has an activation take runs again. A program that was run by "
    "its own handle can be run again as it is. What either keeps in the "
    "card's memory from run to run may be half written, so put that back "
    "first. And one that exports memory to other cards is not run again "
    "until it has been unloaded and loaded afresh."
)


def _how_it_crashed(opcode: int, response: Response) -> str:
    """What a card's CRASHED means for a request, and what to do."""
    if response.detail != accelerator_response.DETAIL_NOT_STARTED:
        where = (
            "a step that the engine could not say"
            if response.detail == accelerator_response.DETAIL_UNKNOWN_STEP
            else f"step {response.detail}"
        )
        return (
            f"The engine that run {response.id} was on crashed, at {where} "
            "(CRASHED). The accelerator card resets that engine alone, and "
            f"starts nothing over by itself. {_HOW_TO_GO_ON}"
        )
    if opcode == accelerator_request.OPCODE_ACTIVATE:
        return (
            f"The accelerator card refused request {response.id}: the "
            "program it names has crashed (CRASHED), and exports memory to "
            "other cards, whose counts of each other's steps are no longer "
            "right. Unload it and load it again, once its activation, if it "
            "has one, is deactivated. Do the same with the programs of the "
            "cards it works with."
        )
    return (
        f"The accelerator card refused run {response.id}, and did none of it: "
        f"its workload had crashed before (CRASHED). {_HOW_TO_GO_ON}"
    )


def _how_it_got_too_hot(response: Response) -> str:
    """What a card's TOO_HOT means for a run, and what to do."""
    what_then = (
        "Every program and activation is still there, so run it again once "
        "the card has cooled: its telemetry() says how hot it is, and past "
        "which limits. But if it works together with programs on other cards, "
        "load them all again first, this one too: what each has counted of "
        "the others' steps is no longer right."
    )
    if response.detail == accelerator_response.DETAIL_NOT_STARTED:
        return (
            f"The accelerator card refused run {response.id}, and did none of "
            f"it: it is too hot (TOO_HOT). {what_then}"
        )
    return (
        f"The accelerator card stopped run {response.id} at step "
        f"{response.detail}, because it is too hot (TOO_HOT). {what_then} And "
        "what the program keeps in the card's memory from run to run may be "
        "half written, so put that back."
    )


def _check(opcode: int, response: Response) -> None:
    """Raise AcceleratorError if the card did not do as it was asked."""
    if response.status != accelerator_response.STATUS_OK:
        raise refusal_of(opcode, response)


def refusal_of(opcode: int, response: Response) -> AcceleratorError:
    """The error for a request that was answered with a `response` not OK.

    💡 It is a function of its own for a host whose kernel refuses a request
    in the card's place (`socpuppet.accel`), so that its user is told the same.
    """
    if response.status == accelerator_response.STATUS_MEMORY_ERROR:
        return CardMemoryError(
            f"The accelerator card ended request {response.id}: the memory of "
            "the program it names had an error that could not be corrected, "
            "so the card will not run it again. Load the program again, which "
            "writes its memory afresh, and unload this one.",
            status=response.status,
            detail=response.detail,
        )
    if response.status == accelerator_response.STATUS_TOO_HOT:
        return CardTooHot(
            _how_it_got_too_hot(response),
            status=response.status,
            detail=response.detail,
        )
    if response.status == accelerator_response.STATUS_CRASHED:
        return WorkloadCrashed(
            _how_it_crashed(opcode, response),
            status=response.status,
            detail=response.detail,
        )
    if response.status == accelerator_response.STATUS_NO_ENGINE:
        return NoEngine(
            _why_there_is_no_engine(opcode),
            status=response.status,
            detail=response.detail,
        )
    if response.status == accelerator_response.STATUS_ACTIVATED:
        return AcceleratorError(
            f"The accelerator card refused request {response.id}: the program "
            "it names is activated (ACTIVATED), and until it no longer is, "
            "its own handle cannot be run, unloaded or activated again. Run "
            "what activate() gave, or deactivate() that first.",
            status=response.status,
            detail=response.detail,
        )
    if (
        response.status == accelerator_response.STATUS_BAD_HANDLE
        and opcode in _NO_SUCH_HANDLE
    ):
        what, why = _NO_SUCH_HANDLE[opcode]
        return AcceleratorError(
            f"The accelerator card refused request {response.id}: this user "
            f"has no {what} there by the handle it names (BAD_HANDLE). {why}",
            status=response.status,
            detail=response.detail,
        )
    name = status_name(response.status)
    return AcceleratorError(
        f"The accelerator card answered request {response.id} (opcode "
        f"{opcode}) with status {response.status} ({name}), detail "
        f"{response.detail}. What each status means is in "
        "docs/models/accelerator-card.md.",
        status=response.status,
        detail=response.detail,
    )


#: How long the runtime waits for an interrupt before it looks at its card
#: again: far longer than a run's step, and short beside a person's
#: patience, so a card reset in the middle of a run is seen soon.
LOOK_AGAIN = ms(10)
#: How many slots each ring has. One is always empty, so that a full ring
#: and an empty one look different.
_SLOTS = 8
#: How long the driver waits between looks at a register, and how long in
#: all for the card to say it is ready: its firmware takes a few
#: milliseconds of simulated time to start, so a second is plenty.
_A_MOMENT = us(1)
_READY_TIMEOUT = ms(1000)
#: The longest it waits between looks at a channel's: a run of another user's
#: may be in the way, and then it has long to wait.
_LONGEST_LOOK = us(100)
#: How long the driver waits for the card to say that it writes records in the
#: event ring. ⚠️ Firmware from before there was one never does, and the card is
#: as good without: what its hardware counts can be read all the same.
_EVENTS_TIMEOUT = ms(10)


def reset_through_its_register(registers: int) -> Steps[None]:
    """Reset the card whose registers are at `registers`, and do no more.

    What anyone who reaches the card can do, behind its runtime's back.
    """
    yield write32(
        registers + accelerator_rings.RESET, accelerator_rings.RESET_CARD
    )


def _lost_on_its_way() -> CardWasReset:
    """The error for a request that a reset came before."""
    return CardWasReset(
        "The card was reset while its host was sending it a request, which it "
        "has not had. It has forgotten every program and request: load what "
        "you need again."
    )


class _PcieRings(abc.ABC):
    """🎭 One pair of a card's rings, worked through its registers.

    `registers` is where the pair's registers are: 💡 a channel has each at
    the offset where the card's own block has the control channel's, so this
    works either. The rings, and the buffers of whoever uses them, are pieces
    of `memory`. `interrupt` is steps that wait for the card's interrupt, or
    with a timeout no longer than that. `health` is the card's, whoever's
    rings these are.
    """

    def __init__(
        self,
        *,
        registers: int,
        memory: Arena,
        interrupt: InterruptWait,
        health: CardHealth,
    ) -> None:
        self._health = health
        self._registers = registers
        self._memory = memory
        self._interrupt = interrupt
        rings = self.allocate(
            _SLOTS * (accelerator_request.SIZE + accelerator_response.SIZE)
        )
        self._requests = rings.address
        self._responses = rings.address + _SLOTS * accelerator_request.SIZE
        self._request_tail = 0
        self._response_head = 0
        #: How many times the rings were started, or given back. ⚠️ A reset can
        #: come between any two steps, and once this has changed, a position
        #: from before it says nothing of the rings there are now.
        self._starts = 0

    def send(self, request: bytes) -> Steps[None]:
        """Put a request in the ring, once there is room, and ring.

        Raises CardWasReset if the card is reset, and enabled again, before
        that is done: it has not had the request, and never will.
        """
        starts = self._starts
        next_tail = (self._request_tail + 1) % _SLOTS
        while True:
            head = yield from self._get(accelerator_rings.CHANNEL_REQUEST_HEAD)
            self._refuse_if_started_since(starts)
            # Full until the card has taken the oldest.
            if head != next_tail:
                break
            yield from self._refuse_if_down()
            yield wait(_A_MOMENT)
        slot = self._requests + self._request_tail * accelerator_request.SIZE
        yield write(slot, request)
        self._refuse_if_started_since(starts)
        self._request_tail = next_tail
        yield from self._set(accelerator_rings.CHANNEL_REQUEST_TAIL, next_tail)
        if self._starts != starts:
            # The new rings may have had the doorbell. The slots it is about
            # are empty, but the next request goes after them.
            self._request_tail = yield from self._get(
                accelerator_rings.CHANNEL_REQUEST_TAIL
            )
            self._refuse_if_started_since(starts)

    def _refuse_if_started_since(self, starts: int) -> None:
        """Raise CardWasReset if there are other rings than after `starts`."""
        if self._starts != starts:
            raise _lost_on_its_way()

    def poll(self) -> Steps[bytes | None]:
        """Take the next response, or None if the card has written none.

        💡 Of a run whose engine crashed, the record and the dump were here
        before the answer, so they are read first: whoever hears of the crash
        finds them in `Card.crash_dumps`, and the next crash finds room.
        """
        response = yield from self._take_a_response()
        if response is not None:
            self._health.count_deaths_afresh()
            status = Response.from_bytes(response).status
            if status == accelerator_response.STATUS_CRASHED:
                yield from self._health.look()
        return response

    def _take_a_response(self) -> Steps[bytes | None]:
        """Take the next response, or None if the card has written none."""
        starts = self._starts
        tail = yield from self._get(accelerator_rings.CHANNEL_RESPONSE_TAIL)
        if tail == self._response_head:
            return None
        slot = self._responses + self._response_head * accelerator_response.SIZE
        response: bytes = yield read(slot, accelerator_response.SIZE)
        if self._starts != starts:
            # What was there is of the rings before, or not written yet.
            return None
        self._response_head = (self._response_head + 1) % _SLOTS
        # Giving the slot back acknowledges the interrupt. A response the
        # card wrote while the head lagged behind raises none of its own,
        # which the next call finds by reading the tail first.
        yield from self._set(
            accelerator_rings.CHANNEL_RESPONSE_HEAD, self._response_head
        )
        if self._starts != starts:
            yield from self._say_the_head_again()
        return response

    def _say_the_head_again(self) -> Steps[None]:
        """Tell the card where the responses are read to in its new rings.

        It may have been told of those before, which can make new ones look
        full.
        """
        yield from self._set(
            accelerator_rings.CHANNEL_RESPONSE_HEAD, self._response_head
        )

    @abc.abstractmethod
    def enabled(self) -> Steps[bool]:
        """Whether these rings are enabled, and the firmware there."""

    def _refuse_if_down(self) -> Steps[None]:
        """Raise CardWasReset if whoever waits for the card waits in vain.

        💡 Only a card that reports its errors is asked, since only it can say
        that it has died: on another this does nothing.
        """
        if not self._health.is_known or (yield from self.enabled()):
            return
        death = self._health.death
        raise CardWasReset(
            f"The card {what_became_of_it(death)} while its host waited for "
            "it, and has forgotten every program and request. Load what you "
            "need again.",
            death=death,
        )

    def allocate(self, length: int) -> HostBuffer:
        """A buffer of `length` bytes of the driver's memory."""
        at = self._memory.allocate(length)
        if at is None:
            raise MemoryError(
                f"The host memory given to the card's driver has no room for "
                f"{length} bytes. Give it more, or free buffers."
            )
        return HostBuffer(at, length)

    def fill(self, buffer: HostBuffer, data: bytes) -> Steps[None]:
        """Put `data` in `buffer`."""
        yield write(buffer.address, data)

    def contents(self, buffer: HostBuffer) -> Steps[bytes]:
        """What is in `buffer`."""
        data: bytes = yield read(buffer.address, buffer.length)
        return data

    def free(self, buffer: HostBuffer) -> None:
        """Give `buffer` back to the driver's memory."""
        self._memory.release(buffer.address)

    def interrupted(self, *, timeout: int) -> Steps[None]:
        """Wait for the card's interrupt, or `timeout`, whichever is first.

        Another device's interrupt beside the card's may end it too.
        """
        yield from self._interrupt(timeout=timeout)

    def abort(self, last: int) -> Steps[None]:
        """Have the card stop the runs of request `last` and before."""
        yield from self._set(accelerator_rings.CHANNEL_ABORT, last)

    def _start(self, *, longest: int = _A_MOMENT) -> Steps[bool]:
        """Say where the rings are, enable them, and wait for the firmware.

        False if it has not said it is ready in time (`_look_until`).
        """
        # Before anything else, so that whoever is in the middle of a request
        # goes no further. A doorbell of theirs may still reach the new rings,
        # and the tail that `send` then reads back is to stand.
        self._request_tail = self._response_head = 0
        self._starts += 1
        # A doorbell on its way from before a reset must find no old request.
        yield write(self._requests, bytes(_SLOTS * accelerator_request.SIZE))
        for register, value in {
            accelerator_rings.CHANNEL_REQUEST_BASE_LOW: self._requests,
            accelerator_rings.CHANNEL_REQUEST_BASE_HIGH: self._requests >> 32,
            accelerator_rings.CHANNEL_REQUEST_SLOTS: _SLOTS,
            accelerator_rings.CHANNEL_RESPONSE_BASE_LOW: self._responses,
            accelerator_rings.CHANNEL_RESPONSE_BASE_HIGH: self._responses >> 32,
            accelerator_rings.CHANNEL_RESPONSE_SLOTS: _SLOTS,
            accelerator_rings.CHANNEL_CONTROL: (
                accelerator_rings.CHANNEL_CONTROL_ENABLE
            ),
        }.items():
            yield from self._set(register, value)
        return (yield from self._look_until(self._is_ready, longest=longest))

    def _is_ready(self) -> Steps[bool]:
        """Whether the firmware has said it takes requests.

        Raises CardWasReset if it never will.
        """
        yield from self._refuse_if_down()
        status = yield from self._get(accelerator_rings.CHANNEL_STATUS)
        return bool(status & accelerator_rings.CHANNEL_STATUS_READY)

    def _look_until(
        self,
        is_so: Callable[[], Steps[bool]],
        *,
        longest: int,
        timeout: int = _READY_TIMEOUT,
    ) -> Steps[bool]:
        """Look again and again until `is_so`. False if it never was.

        That is within `timeout`. Each wait between two looks is twice the
        last, from `_A_MOMENT` up to `longest`.
        """
        waited, between = 0, _A_MOMENT
        while not (yield from is_so()):
            if waited >= timeout:
                return False
            yield wait(between)
            waited += between
            between = min(2 * between, longest)
        return True

    def _get(self, register: int) -> Steps[int]:
        value: int = yield read32(self._registers + register)
        return value

    def _set(self, register: int, value: int) -> Steps[None]:
        yield write32(self._registers + register, value & 0xFFFF_FFFF)


class _PcieChannelDriver(_PcieRings):
    """🎭 The scripted host's driver for one of the card's data channels."""

    def __init__(
        self,
        card: PcieCardDriver,
        *,
        registers: int,
        memory: Arena,
        interrupt: InterruptWait,
        health: CardHealth,
    ) -> None:
        self._card = card
        #: Where each piece of the memory it has is, its rings' among them.
        self._pieces: set[int] = set()
        #: Whether its user is done with it, and whether the card is too.
        self._is_closing = False
        self._is_closed = False
        super().__init__(
            registers=registers,
            memory=memory,
            interrupt=interrupt,
            health=health,
        )

    def enable(self) -> Steps[None]:
        """Enable the channel, and wait for the card to say it is ready."""
        if (yield from self._start(longest=_LONGEST_LOOK)):
            return
        # Its memory stays until the card has let go of the channel, which
        # `has_let_go` finds when the next user asks for one.
        yield from self._disable()
        raise TimeoutError(
            "The accelerator card did not say that a channel was ready "
            f"within {_READY_TIMEOUT // ms(1)} ms. Its firmware opens one "
            "whatever another user runs, so it is at something else that "
            "takes long, or has hung. Wait and ask again, and if that does "
            "not help, reset the card."
        )

    def enabled(self) -> Steps[bool]:
        """Whether the channel is enabled: a reset of the card disables it."""
        if self._is_closed:
            return False
        yield from self._health.look()
        control = yield from self._get(accelerator_rings.CHANNEL_CONTROL)
        if not control & accelerator_rings.CHANNEL_CONTROL_ENABLE:
            return False
        return (yield from self._card.runs_its_firmware())

    def close(self) -> Steps[None]:
        """Disable the channel, and take its memory back once that is safe."""
        if self._is_closed:
            return
        yield from self._disable()
        if not (
            yield from self._look_until(self.has_let_go, longest=_LONGEST_LOOK)
        ):
            raise TimeoutError(
                "The accelerator card did not let go of a channel within "
                f"{_READY_TIMEOUT // ms(1)} ms, so the memory of its rings and "
                "buffers is not free yet. Its firmware lets go of one "
                "whatever another user runs, so it is at something else that "
                "takes long, or has hung. Wait and close the channel again, "
                "and if that does not help, reset the card."
            )

    def has_let_go(self) -> Steps[bool]:
        """Whether the card has let go of the channel, if its user has.

        The channel's memory is given back when it is found so.
        """
        if self._is_closing and not self._is_closed:
            # A dead card never lets go, and one that is reset has.
            yield from self._health.look()
            status = yield from self._get(accelerator_rings.CHANNEL_STATUS)
            if not status & accelerator_rings.CHANNEL_STATUS_RELEASING:
                self.give_back()
        return self._is_closed

    def give_back(self) -> None:
        """Give back all the memory the channel has: the card is done with it.

        ⚠️ From here on its registers may be another user's.
        """
        self._is_closed = True
        self._starts += 1
        for at in self._pieces:
            self._memory.release(at)
        self._pieces.clear()

    # ⚠️ Once the channel is given back its registers may be another user's, who
    # has come since this one last looked.

    def send(self, request: bytes) -> Steps[None]:
        """Put a request in the ring, once there is room, and ring."""
        if self._is_closed:
            raise _lost_on_its_way()
        yield from super().send(request)

    def poll(self) -> Steps[bytes | None]:
        """Take the next response, or None if the card has written none."""
        if self._is_closed:
            return None
        return (yield from super().poll())

    def abort(self, last: int) -> Steps[None]:
        """Have the card stop the runs of request `last` and before."""
        if not self._is_closed:
            yield from super().abort(last)

    def _say_the_head_again(self) -> Steps[None]:
        """Nothing: a channel given back has no new rings."""
        yield from ()

    def allocate(self, length: int) -> HostBuffer:
        """A buffer of `length` bytes of the card's driver's memory."""
        buffer = super().allocate(length)
        self._pieces.add(buffer.address)
        return buffer

    def free(self, buffer: HostBuffer) -> None:
        """Give `buffer` back, unless it went with the channel."""
        if buffer.address in self._pieces:
            self._pieces.remove(buffer.address)
            super().free(buffer)

    def _disable(self) -> Steps[None]:
        self._is_closing = True
        yield from self._set(accelerator_rings.CHANNEL_CONTROL, 0)


class PcieCardDriver(_PcieRings):
    """🎭 The scripted host's driver for the card, through its registers.

    `registers` is where the host placed the card's BAR0, and `memory` and
    `memory_size` the host memory it may use for the rings and buffers.
    `interrupt` is steps that wait for the card's interrupt, or with a
    timeout no longer than that (`MsiHost.wait`). `images` is what the host
    has for a card that boots from it, or a function that has them, asked at
    each boot; a card that boots itself needs none. Call `enable` before
    anything else.
    """

    def __init__(
        self,
        *,
        registers: int,
        memory: int,
        memory_size: int,
        interrupt: InterruptWait,
        images: ImageSource | None = None,
    ) -> None:
        super().__init__(
            registers=registers,
            memory=Arena(memory, memory_size),
            interrupt=interrupt,
            health=CardHealth(registers=registers, allocate=self.allocate),
        )
        self._images = images
        #: Who has, or last had, each data channel, by the channel's number.
        self._channels: dict[int, _PcieChannelDriver] = {}
        #: Whether the card has no flash, and boots from this host: known
        #: once it has been enabled.
        self.boots_from_host = False
        self.boot_log = ""
        self._telemetry = TelemetryPage(registers=registers)
        #: Where the card says who it is, if it has been asked.
        self._identity: HostBuffer | None = None

    @property
    def death(self) -> CardDeath | None:
        """What the card died of, if that is why it is not enabled."""
        return self._health.death

    @property
    def crash_dumps(self) -> tuple[bytes, ...]:
        """The last few crash dumps that the card wrote, the oldest first."""
        return self._health.crash_dumps

    def enable(self) -> Steps[None]:
        """Tell the card where the rings are, enable it, and wait for it.

        A card that boots from its host is booted first, unless its
        firmware runs already. One that dies meanwhile is reset and enabled
        again, a few times. Then it raises CardKeepsDying.
        """
        yield from self._health.meet()
        yield from self._health.look()
        # A card that is to be enabled has been reset since it last was, if it
        # was, and holds nothing of any channel's.
        for channel in self._channels.values():
            channel.give_back()
        while True:
            self._health.refuse_if_it_keeps_dying(boot_log=self.boot_log)
            self._health.death = None
            try:
                yield from self._try_to_enable()
            except CardWasReset:
                if self.death is None:
                    raise
            else:
                return

    def _try_to_enable(self) -> Steps[None]:
        """Boot the card if it needs it, and enable it and its event ring.

        Raises CardWasReset if it dies meanwhile.
        """
        stage = yield from self._get(accelerator_rings.BOOT_STAGE)
        self.boots_from_host = (
            stage != accelerator_rings.BOOT_STAGE_BOOTS_ITSELF
        )
        if (
            self.boots_from_host
            and stage != accelerator_rings.BOOT_STAGE_FIRMWARE
        ):
            if self._images is None:
                raise ValueError(
                    "This card has no flash and boots from its host, and the "
                    "host was given nothing to boot it with. Give it a "
                    "loader and the card's firmware: bring_up_the_card("
                    "images=real_images()), or 🎭 images=scripted_images() "
                    "for a card with the stand-in for its firmware. Images "
                    "of your own go in an sp.CardImages."
                )
            # A boot starts with a reset.
            yield from self._health.keep_what_a_reset_wipes()
            self.boot_log = yield from CardBoot(
                self._read_the_images(self._images),
                registers=self._registers,
                allocate=self.allocate,
                free=self.free,
                interrupt=self._interrupt,
            ).run()
        if self._health.is_known:
            # A card with telemetry reports its errors too. 💡 Before it is
            # enabled, so that it has no run by the time it has its limits.
            yield from self._telemetry.ask_for_every_warning()
        # 💡 A host before this one may have gone without a word, killed say,
        # and left the card enabled. Its rings are then somewhere else, and
        # enabling a card that is enabled does nothing. Disabled first, the
        # card forgets that host, and is ready once it has.
        yield from self._set(accelerator_rings.CONTROL, 0)
        if not (yield from self._start()):
            raise TimeoutError(
                f"The accelerator card did not say it was ready within "
                f"{_READY_TIMEOUT // ms(1)} ms. Is its firmware running?"
            )
        yield from self._health.enable_records()
        # ⚠️ Not for long: see `_EVENTS_TIMEOUT`.
        writes_records = yield from self._look_until(
            self._has_records_on, longest=_LONGEST_LOOK, timeout=_EVENTS_TIMEOUT
        )
        if writes_records:
            yield from self._give_room_for_dumps()

    def _give_room_for_dumps(self) -> Steps[None]:
        """Have the card write crash dumps, if its firmware knows of any.

        The version it speaks says so, and it is asked for that. 💡 The
        question has the ID 0, which is no request of the user's, and nobody has
        asked anything yet.
        """
        if not self._health.has_room:
            return
        if self._identity is None:
            # Never given back: the card may answer late.
            self._identity = self.allocate(accelerator_identity.SIZE)
        yield from self.fill(self._identity, bytes(self._identity.length))
        yield from self.send(
            Request(
                opcode=accelerator_request.OPCODE_IDENTIFY,
                to_host=self._identity,
            ).to_bytes()
        )
        yield from self._look_until(
            self._has_answered, longest=_LONGEST_LOOK, timeout=_EVENTS_TIMEOUT
        )
        # ⚠️ Not `poll`: a card that dies each time it starts has answered
        # nobody by this.
        yield from self._take_a_response()
        identity = Identity.from_bytes(
            (yield from self.contents(self._identity))
        )
        if (
            identity.interface_version
            >= accelerator_identity.INTERFACE_VERSION_EIGHTH
        ):
            yield from self._health.give_room()

    def _has_answered(self) -> Steps[bool]:
        """Whether the card has answered the first request in its rings.

        Raises CardWasReset if it never will.
        """
        yield from self._refuse_if_down()
        tail = yield from self._get(accelerator_rings.CHANNEL_RESPONSE_TAIL)
        return tail != 0

    def _has_records_on(self) -> Steps[bool]:
        """Whether the card writes a record of each error, if it is to.

        Raises CardWasReset if it never will.
        """
        yield from self._refuse_if_down()
        return (yield from self._health.has_records_on())

    def enabled(self) -> Steps[bool]:
        """Whether the card is enabled: a reset of the card disables it.

        And so does a CPU that has started again by itself, bitten by its
        watchdog say, on a card that boots from its host. The frontend was
        not reset, so it still says `ENABLE`, but the CPU is back in its ROM.
        A card that says it has died is reset here (`death`).
        """
        yield from self._health.look()
        control = yield from self._get(accelerator_rings.CONTROL)
        if not control & accelerator_rings.CONTROL_ENABLE:
            return False
        return (yield from self.runs_its_firmware())

    def runs_its_firmware(self) -> Steps[bool]:
        """Whether the card's CPU is past its boot, if its host booted it."""
        # A card that boots itself says nothing of it, and is not asked.
        return (
            not self.boots_from_host
            or (yield from self._get(accelerator_rings.BOOT_STAGE))
            == accelerator_rings.BOOT_STAGE_FIRMWARE
        )

    def assign_id(self, accelerator_id: int) -> Steps[int | None]:
        """None: the rings are the card's own, and take the request."""
        yield from ()
        return None

    def open_channel(self) -> Steps[ChannelDriver]:
        """Give another user the lowest data channel that is free."""
        status = yield from self._get(accelerator_rings.STATUS)
        count = (
            status & accelerator_rings.STATUS_CHANNELS_MASK
        ) >> accelerator_rings.STATUS_CHANNELS_SHIFT
        if not count:
            raise NoChannel(
                "The card was made with no data channels, so it has one user. "
                "Describe it with some, as accelerator(channels=2) does, or "
                "load and run on the card itself."
            )
        for number in range(1, count + 1):
            holder = self._channels.get(number)
            if holder is None or (yield from holder.has_let_go()):
                break
        else:
            raise NoChannel(
                f"The card's data channels, {count} in all, are each in use. "
                "Close one, or describe the card with more of them "
                f"(accelerator(channels={count + 1}))."
                if count < accelerator_rings.CHANNEL_COUNT
                else f"The card's data channels are each in use, and {count} "
                "is as many as a card has. Close one."
            )
        channel = self._channels[number] = _PcieChannelDriver(
            self,
            registers=self._registers
            + number * accelerator_rings.CHANNEL_STRIDE,
            memory=self._memory,
            interrupt=self._interrupt,
            health=self._health,
        )
        return channel

    def close(self) -> Steps[None]:
        """Disable the card, and wait for it to let go of every channel.

        And of its event ring, if it has one, once the records in it are read.
        """
        yield from self._health.look()
        yield from self._health.disable_records()
        yield from self._set(accelerator_rings.CONTROL, 0)
        for channel in self._channels.values():
            yield from channel.close()
        if not (
            yield from self._look_until(
                self._has_let_go_of_records, longest=_LONGEST_LOOK
            )
        ):
            raise TimeoutError(
                "The accelerator card did not let go of its event ring within "
                f"{_READY_TIMEOUT // ms(1)} ms, so it may still write there. "
                "Reset the card before its driver's memory is anything "
                "else's."
            )

    def _has_let_go_of_records(self) -> Steps[bool]:
        """Whether the card is done with the event ring, if it had one."""
        # A dead card never lets go, and one that is reset has.
        yield from self._health.look()
        return (yield from self._health.has_let_go_of_records())

    def reset(self) -> Steps[None]:
        """Reset the card, and enable it again once it has started.

        However often it has died: whoever asks may have mended it.
        """
        yield from self._health.reset()
        self._health.count_deaths_afresh()
        yield from self.enable()

    def errors(self) -> Steps[CardErrors]:
        """What the card has said of its errors by now."""
        return (yield from self._health.errors())

    def telemetry(self) -> Steps[CardTelemetry]:
        """What the card's sensors say."""
        return (yield from self._telemetry.read())

    def set_warning(self, sensor: Sensor, limit: float) -> Steps[float]:
        """Have the card warn at `limit`, and return what it made of that."""

        def is_in_force() -> Steps[bool]:
            yield from self._refuse_if_down()
            return (yield from self._telemetry.insist_on_warning(sensor))

        yield from self._telemetry.ask_for_warning(sensor, limit)
        was_taken = yield from self._look_until(
            is_in_force, longest=_LONGEST_LOOK
        )
        if not was_taken:
            raise TimeoutError(
                "The accelerator card did not take a warning limit for "
                f"{sensor} within {_READY_TIMEOUT // ms(1)} ms. Is its "
                "firmware running?"
            )
        # Other steps may have asked for another meanwhile.
        return self._telemetry.warning_wanted(sensor)

    def _read_the_images(self, images: ImageSource) -> CardImages:
        """What to boot the card with, read now if `images` is a function.

        Files that cannot be read are a boot that failed, as an image the
        card refuses is: raises CardBootError.
        """
        if not callable(images):
            return images
        try:
            return images()
        except OSError as error:
            raise CardBootError(
                "The host could not read what it boots the accelerator card "
                f"with: {error}. Put the file there, and bring the card up "
                "again.",
                boot_log="",
            ) from error
