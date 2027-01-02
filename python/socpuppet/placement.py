"""🧵 A board of several SoCs, described once and placed onto a budget of cores.

A board says what its SoCs are and what joins them. Each SoC is a function
that adds its parts to a platform (`Board.soc`), and each link joins ports
of two SoCs (`Board.link`). `run_on_cores` places the board onto the cores
it may use, starts a process for each place but the first, which is this
one, runs it, and gives one transcript of every console:

    def a_script_and_a_ram(board):
        board.soc("script", ...)
        board.soc("ram", ...)
        board.link("link", "script", "ram", to_b=("window", "memory"))

    run = sp.run_on_cores(a_script_and_a_ram, cores=2, until=...)

🎓 SystemC runs one thing at a time, so several SoCs in one kernel take
turns on one core of this machine. With a core for each SoC, each gets a
process, and a kernel, of its own; with fewer, neighbours share a process,
joined in its kernel as they are in one kernel today, at no cost, and only
a link that leaves a process is a process bridge. One kernel and a process
each are the two ends of one scale, and the board is the same at every
point on it. A process is one thread, so K cores hold K processes.

The rule (`place_onto_cores`): the SoCs in the order the board lists them,
cut into as many runs as there are cores, or SoCs if fewer, of nearly equal
size, the longer first. Neighbours in the list share a kernel, so list them
as they talk.
"""

from __future__ import annotations

import contextlib
import json
import os
import resource
import socket as sockets
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Literal, NamedTuple

from socpuppet import silkit
from socpuppet.components import BridgeExtensions, ProcessBridgeEnd
from socpuppet.far_process import (
    FarProcess,
    as_a_far_process,
    environment_of_a_started_process,
    import_path_of,
    imported,
    say_it_is_loaded,
    teller,
)
from socpuppet.machines import AnotherMachine, refuse_what_cannot_hold
from socpuppet.placed import PlacedProcessBridgeEnd, PlacedUart, Port
from socpuppet.platform import Platform
from socpuppet.pump import PumpedFarEnd
from socpuppet.time import ms
from socpuppet.transcript import Transcript

#: Once this process's run is over, every far end has said goodbye, so a
#: far process has only to exit: one that has not within this many seconds
#: of the wall is stuck, not slow.
_FAR_PROCESSES_END_WITHIN = 60

#: The most descriptors a process asks to have open at once: what macOS
#: lets one ask for (its OPEN_MAX).
_MOST_DESCRIPTORS = 10240

# What a far process runs: `_run_far`, with what `run_on_cores` passes it.
_FAR_PROCESS = (
    "import sys\n"
    "from socpuppet.placement import _run_far\n"
    "_run_far(*sys.argv[1:])\n"
)


class _Pace(NamedTuple):
    """How every process of a placed board runs: free, or in step."""

    in_step: bool
    step: int

    def run(
        self,
        platform: Platform,
        done: Callable[[], bool],
        far_ends: Sequence[PumpedFarEnd],
    ) -> None:
        """Run `platform` until `done()`, then until every far end is done.

        A free run keeps up with `far_ends` outside the simulation
        meanwhile. In step nothing outside is heard (`refuse_in_step`).
        """
        if self.in_step:
            platform.run_in_step(done, step=self.step)
        else:
            platform.run_free(until=done, far_ends=far_ends)

    def refuse_in_step(self, far_ends: Sequence[PumpedFarEnd]) -> None:
        """Raise a ValueError if in step with any `far_ends` outside."""
        if self.in_step and far_ends:
            raise ValueError(
                "A board with far ends outside the simulation, a QEMU guest "
                "say, cannot run in step: they keep to the wall, and what "
                "comes from them comes at no step's end. Leave in_step out, "
                "so that it runs free."
            )


#: What carries a placed board's process bridges: a local socket, or SIL Kit
#: (`socpuppet.silkit`), in a build with it.
type Pipe = Literal["socket", "silkit"]


class _Carriage(NamedTuple):
    """How a process's links to others are carried, as JSON takes it there.

    By local sockets, `sockets`; or over SIL Kit, joining the registry at
    `registry` as the participant `participant`, with `far` the participant
    at the other end of each link.
    """

    #: This process's half of a socket for each link that leaves it, by
    #: the link's name.
    sockets: Mapping[str, int] = MappingProxyType({})
    #: Where the SIL Kit registry listens, if the links are over SIL Kit.
    registry: str | None = None
    #: This process's name as a SIL Kit participant.
    participant: str = ""
    #: The participant at the other end of each link that leaves this
    #: process, by the link's name.
    far: Mapping[str, str] = MappingProxyType({})

    def to_json(self) -> str:
        """It, as JSON carries it to a far process (`from_json`)."""
        # The mappings are read-only, which JSON cannot carry: as dicts.
        return json.dumps(self._asdict(), default=dict)

    @classmethod
    def from_json(cls, carried: str) -> _Carriage:
        """What `to_json` gave."""
        return cls(**json.loads(carried))


class _Pipe(NamedTuple):
    """A process bridge end's pipe, as `sp.ProcessBridgeEnd` takes it."""

    socket: int | None = None
    handed_pipe: int | None = None


class Soc(NamedTuple):
    """What a SoC's function gives back, having added its parts."""

    #: Its consoles, by the name each is heard by in the transcript.
    consoles: Mapping[str, PlacedUart] = MappingProxyType({})
    #: The ports a link may join to another SoC, by names of its own: what
    #: `Board.link` names, as a board's connector names its pins.
    ports: Mapping[str, Port] = MappingProxyType({})
    #: What to do once the platform is built, such as loading firmware.
    load: Callable[[], None] | None = None
    #: Its far ends outside the simulation, 🐧 a QEMU guest say: the process
    #: the SoC is placed in keeps up with them as it runs free.
    far_ends: Sequence[PumpedFarEnd] = ()
    #: What it does about a line it is told from outside the simulation as
    #: it runs free (`Tell`), between two moments of it: for what a hand on
    #: the hardware would do, such as pressing its reset button.
    hear: Callable[[str], object] | None = None


#: What tells a SoC of a placed board, by its name, a line (`Soc.hear`),
#: whichever process it is in. It returns once the line is said, which may be
#: before it is heard: so a SoC that hears nothing is an error here if it is
#: in this process, and otherwise ends its own process, and so the run.
type Tell = Callable[[str, str], None]

#: A SoC of a board: a function that adds its parts to a platform, which
#: may hold other SoCs of the board, and says what it has.
type AddSoc = Callable[[Platform], Soc]


class Link(NamedTuple):
    """What joins two SoCs of a board: see `Board.link`."""

    name: str
    a: str
    b: str
    to_b: tuple[str, str]
    to_a: tuple[str, str] | None
    extensions: BridgeExtensions


class Board:
    """A board of several SoCs, and the links between them.

    It is described by a function at the top of a module, which
    `run_on_cores` calls in every process, so it describes the same board
    each time.
    """

    def __init__(self) -> None:
        self._socs: dict[str, AddSoc] = {}
        self._links: list[Link] = []

    @property
    def socs(self) -> Mapping[str, AddSoc]:
        """What adds each SoC, by its name, in the order they were described."""
        return MappingProxyType(self._socs)

    @property
    def links(self) -> tuple[Link, ...]:
        """The links, in the order they were described."""
        return tuple(self._links)

    def soc(self, name: str, add: AddSoc) -> None:
        """Describe a SoC: `add` adds its parts to a platform.

        It is called only in the process the SoC is placed in, with that
        process's platform, which other SoCs may share: so its parts go in
        groups of its own.
        """
        self._socs[name] = add

    def link(
        self,
        name: str,
        a: str,
        b: str,
        *,
        to_b: tuple[str, str],
        to_a: tuple[str, str] | None = None,
        extensions: BridgeExtensions = "none",
    ) -> None:
        """Describe a link `name` between SoC `a` and SoC `b`.

        `to_b` is a bus connection from `a` to `b`, as the names of a source
        port of `a`'s and a sink port of `b`'s (`Soc.ports`), and `to_a` one
        back: a link has at most one each way. In one kernel each is
        connected directly; in two processes a process bridge carries both,
        with `extensions` naming what the link's transactions carry beyond
        address and bytes (`sp.ProcessBridgeEnd`).
        """
        self._links.append(Link(name, a, b, to_b, to_a, extensions))


class BoardRun(NamedTuple):
    """What a run of a placed board gives back."""

    #: Every console's lines, this process's and the far processes'.
    transcript: Transcript
    #: Which SoCs each process held, this one's first.
    placement: tuple[tuple[str, ...], ...]


def place_onto_cores(
    socs: Sequence[str], cores: int
) -> tuple[tuple[str, ...], ...]:
    """Which SoCs share each process, on a budget of `cores` cores.

    The SoCs in their order, cut into as many runs as there are cores, or
    SoCs if fewer, of nearly equal size, the longer first: eight into three
    is three, three and two.
    """
    if cores < 1:
        raise ValueError(
            f"A board was given {cores} cores, and runs on at least one core."
        )
    processes = min(cores, len(socs))
    shortest, longer = divmod(len(socs), processes)
    places = []
    start = 0
    for process in range(processes):
        end = start + shortest + (1 if process < longer else 0)
        places.append(tuple(socs[start:end]))
        start = end
    return tuple(places)


def place_onto_machines(
    socs: Sequence[str], cores: Sequence[int]
) -> tuple[tuple[tuple[str, ...], ...], ...]:
    """Which SoCs share each process on each machine, given each its cores.

    `cores` has each machine's budget, this one's first. The SoCs are
    placed onto every machine's cores at once (`place_onto_cores`), and the
    processes fill the machines in order, as many on each as it has cores:
    so neighbours in the board's list share a machine as they share a
    kernel. A machine past the last SoC holds none.
    """
    for machine, budget in enumerate(cores):
        if budget < 1:
            raise ValueError(
                f"A board's machine {machine} was given {budget} cores, "
                "counting this one as machine 0, and each runs on at least "
                "one core."
            )
    processes = place_onto_cores(socs, sum(cores))
    machines = []
    start = 0
    for budget in cores:
        machines.append(processes[start : start + budget])
        start += budget
    return tuple(machines)


def run_on_cores(
    describe: Callable[..., object],
    *,
    cores: int,
    until: Callable[[Transcript], bool],
    timeout: int | None = None,
    in_step: bool = False,
    step: int = ms(1),
    pipe: Pipe | None = None,
    registry: str | None = None,
    other_machines: Sequence[AnotherMachine] = (),
    far_ends: Sequence[PumpedFarEnd] = (),
    once_loaded: Callable[[Tell], None] | None = None,
    **arguments: object,
) -> BoardRun:
    """Place a board onto `cores` cores, and run it until `until`.

    `describe` describes the board, given a `Board` and `arguments` by
    name, which must be what JSON can carry: it is called in every process,
    so it is a function at the top of a module. This process holds the
    board's first SoC, and starts a process for each other place. On one
    core the board runs as one kernel does; on more, each process runs free
    (`Platform.run_free`), or `in_step`, `step` at a time
    (`Platform.run_in_step`). `until` is asked
    of the transcript as the run goes on, and the run ends too once
    `timeout`, if given, has passed on this process's clock (see `ns`,
    `us`). ⚠️ A timeout is a stop for a run that went wrong: one cut short
    by it may end with a crossing still to come, and so with an error from
    a far end that went away.

    In step, a run repeats exactly: the transcript's lines are in the
    order of their times, those of one time in the order of their consoles'
    names (`Transcript.put_in_order`). ⚠️ So `until` decides on this
    process's own consoles: the far processes' lines come as they are
    heard, and may not have been yet.

    🐧 This process keeps up with `far_ends` outside the simulation too, as
    each process does with those of its SoCs (`Soc.far_ends`). With any, a
    board runs free, whatever its budget: `in_step` is refused.
    `once_loaded`, if given, is called before the run, once every process
    has loaded its SoCs, with what tells any of them a line while it runs
    (`Tell`).

    ⚠️ A far process that ends with a status other than 0, once its run is
    over, ends this one with a RuntimeError that names its SoCs.

    🎓 A link between two processes takes descriptors, so this process is
    left allowed as many open as it may allow itself, up to 10,240, and
    each far process the same.

    Each link between two processes is carried by `pipe`: a local socket,
    the default on one machine, or SIL Kit (`"silkit"`,
    docs/models/process-bridge.md), in a build with it. Over SIL Kit the
    run starts a registry on this machine and stops it at the end, or joins
    the one at `registry`, a URI such as `silkit://localhost:8500`, and
    leaves it running.

    With `other_machines`, the board is placed onto this machine's `cores`
    and then each other machine's (`place_onto_machines`), and each far
    process is started on its machine. Every link between two processes is
    then carried by SIL Kit, and the registry the run starts listens on
    every address of this machine, each process joining it at the one its
    machine reaches this one by. ⚠️ A `registry` given is joined at its
    URI by every machine: so not at `localhost`.
    """
    # Refused on any budget, so that a board that runs on one core runs on
    # more.
    if pipe not in ("socket", "silkit", None):
        raise ValueError(
            f'A placed board\'s bridges are carried by "socket" or "silkit", '
            f"and {pipe!r} was asked for."
        )
    if other_machines and pipe == "socket":
        raise ValueError(
            "A board across machines cannot be carried by a local socket, "
            "which joins processes of one machine: SIL Kit carries it. Leave "
            'pipe= out, or give "silkit".'
        )
    pace = _Pace(in_step, step)
    pace.refuse_in_step(far_ends)
    if pipe is None:
        pipe = "silkit" if other_machines else "socket"
    if pipe == "silkit":
        silkit.refuse_without_silkit()
    where = import_path_of(describe)
    described = json.dumps(arguments)
    board = Board()
    describe(board, **arguments)
    machines = place_onto_machines(
        list(board.socs), [cores, *(other.cores for other in other_machines)]
    )
    placement = tuple(process for machine in machines for process in machine)
    # The machine each process is started on, by its place: None for this
    # one's.
    started_on: list[AnotherMachine | None] = [None] * len(machines[0])
    for other, processes in zip(other_machines, machines[1:], strict=True):
        refuse_what_cannot_hold(other, where, arguments)
        started_on += [other] * len(processes)
    # What each far process holds, for an error to say.
    held = [
        ", ".join(socs) + ("" if on is None else f", on {on.name},")
        for socs, on in zip(placement[1:], started_on[1:], strict=True)
    ]
    nearer = _links_nearer_the_first(board, placement)
    far: list[FarProcess] = []
    with contextlib.ExitStack() as stack:
        _allow_this_process_its_descriptors()
        carriages = _carriages(
            pipe,
            registry,
            board,
            placement,
            stack,
            reached_at=[
                "localhost" if on is None else on.reaches_this_one_at()
                for on in started_on
            ],
        )
        try:
            for process in range(1, len(placement)):
                far.append(
                    _start(
                        [
                            where,
                            described,
                            json.dumps(placement[process]),
                            carriages[process].to_json(),
                            json.dumps(nearer[process]),
                            json.dumps(pace._asdict()),
                        ],
                        keep=tuple(carriages[process].sockets.values()),
                        on=started_on[process],
                    )
                )
                for each in carriages[process].sockets.values():
                    os.close(each)
            built = _build(board, placement[0], _pipes(carriages[0]), pace)
            outside = [*far_ends, *built.far_ends]
            platform = built.platform
            transcript = Transcript(platform, built.consoles, far_processes=far)
            if once_loaded is not None:
                for far_process, holds in zip(far, held, strict=True):
                    if not far_process.wait_until_loaded():
                        raise _ended_badly(holds, far_process.wait())
                once_loaded(_teller_of(placement, built, far, pace))
            if far or outside:
                _run(pace, platform, outside, transcript, until, timeout)
            else:
                transcript.run_until(lambda: until(transcript), timeout)
            for far_process, holds in zip(far, held, strict=True):
                status = far_process.wait(timeout=_FAR_PROCESSES_END_WITHIN)
                if status != 0:
                    raise _ended_badly(holds, status)
            transcript.listen()
            if far and in_step:
                transcript.put_in_order()
        finally:
            for far_process in far:
                if far_process.returncode is None:
                    far_process.kill()
    return BoardRun(transcript, placement)


def _allow_this_process_its_descriptors() -> None:
    """Raise how many descriptors this process may have open.

    🎓 A link between two processes takes descriptors in each, and a
    process starts with a limit it may raise as far as a second one: 256 on
    macOS and often 1,024 on Linux, which a grid of 64 chips on eight cores
    is past. So it is raised as far as the second allows, up to
    `_MOST_DESCRIPTORS`, and left there: the processes this one starts
    begin with what it has.

    ⚠️ What waits by `select` (`socpuppet.pump`) takes no descriptor
    numbered 1,024 or more, so a board with enough links to pass that still
    ends with an error, which is then Python's about `select`.
    """
    allowed, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    # No limit is -1 on Linux, which `min` alone would take for the least.
    wanted = (
        _MOST_DESCRIPTORS
        if most == resource.RLIM_INFINITY
        else min(most, _MOST_DESCRIPTORS)
    )
    if allowed < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, most))


def _teller_of(
    placement: tuple[tuple[str, ...], ...],
    built: _Built,
    far: Sequence[FarProcess],
    pace: _Pace,
) -> Tell:
    """What tells a SoC a line: `built`'s here, and others through `far`."""
    process_of = _process_of(placement)

    def tell(soc: str, line: str) -> None:
        if pace.in_step:
            raise ValueError(
                f"{soc} was told {line!r} in step, where nothing outside the "
                "simulation is heard: a line comes at no step's end. Leave "
                "in_step out, so that the board runs free."
            )
        process = process_of[soc]
        if process == 0:
            built.hear(soc, line)
        else:
            far[process - 1].tell(json.dumps([soc, line]))

    return tell


def _process_of(placement: tuple[tuple[str, ...], ...]) -> dict[str, int]:
    """Which process each SoC is in."""
    return {
        soc: process for process, socs in enumerate(placement) for soc in socs
    }


def _ended_badly(holds: str, status: int) -> RuntimeError:
    """The error for a far process that ended with `status`.

    `holds` says which SoCs it held, and where.
    """
    return RuntimeError(
        f"The process holding {holds} ended with status {status}. What it "
        "wrote last, above, says why."
    )


def _start(
    arguments: Sequence[str],
    *,
    keep: Sequence[int],
    on: AnotherMachine | None,
) -> FarProcess:
    """Start a far process with `arguments`, here or `on` another machine.

    Here it is handed the descriptors `keep`, and finds what this Python
    finds; on another machine, its own Python is run there, and it is
    handed nothing.
    """
    program = ["-c", _FAR_PROCESS, *arguments]
    if on is not None:
        return FarProcess.start(on.command(program))
    return FarProcess.start(
        [sys.executable, *program],
        keep=keep,
        environment=environment_of_a_started_process(os.environ),
    )


def _run(
    pace: _Pace,
    platform: Platform,
    far_ends: Sequence[PumpedFarEnd],
    transcript: Transcript,
    until: Callable[[Transcript], bool],
    timeout: int | None,
) -> None:
    """Run this process until `until`, then until the far ends are done.

    Or until `timeout` has passed, if one is given.
    """
    deadline = None if timeout is None else platform.time + timeout

    def done() -> bool:
        transcript.listen()
        return until(transcript) or (
            deadline is not None and platform.time >= deadline
        )

    pace.run(platform, done, far_ends)


def _links_between_processes(
    board: Board, placement: tuple[tuple[str, ...], ...]
) -> list[tuple[str, int, int]]:
    """Each link whose SoCs are in two processes: its name, and those two."""
    process_of = _process_of(placement)
    return [
        (link.name, process_of[link.a], process_of[link.b])
        for link in board.links
        if process_of[link.a] != process_of[link.b]
    ]


def _carriages(
    pipe: Pipe,
    registry: str | None,
    board: Board,
    placement: tuple[tuple[str, ...], ...],
    stack: contextlib.ExitStack,
    *,
    reached_at: Sequence[str],
) -> list[_Carriage]:
    """How each process's links to others are carried, over `pipe`.

    Over SIL Kit, with no `registry` given, one is started on this machine
    and stopped when `stack` closes, and each process joins it at the
    address its machine reaches this one by, in `reached_at` by its place;
    with no link between processes, none is, and nothing is joined.
    """
    if pipe == "socket":
        return _over_sockets(board, placement)
    if not _links_between_processes(board, placement):
        return [_Carriage() for _ in placement]
    if registry is not None:
        return _over_silkit(board, placement, [registry] * len(placement))
    # 💡 Listening on every address, so that each machine reaches it by
    # whichever it can.
    anywhere = any(address != "localhost" for address in reached_at)
    started = stack.enter_context(
        silkit.Registry("0.0.0.0" if anywhere else "localhost")
    )
    return _over_silkit(
        board,
        placement,
        [f"silkit://{address}:{started.port}" for address in reached_at],
    )


def _over_sockets(
    board: Board, placement: tuple[tuple[str, ...], ...]
) -> list[_Carriage]:
    """Each process's half of a socket for each link that leaves it."""
    halves: list[dict[str, int]] = [{} for _ in placement]
    for name, a, b in _links_between_processes(board, placement):
        one, other = sockets.socketpair()
        halves[a][name] = one.detach()
        halves[b][name] = other.detach()
    return [_Carriage(sockets=each) for each in halves]


def _over_silkit(
    board: Board,
    placement: tuple[tuple[str, ...], ...],
    registry: Sequence[str],
) -> list[_Carriage]:
    """Each process's links over SIL Kit, through the registry.

    Each process joins it at the URI `registry` has at its place.

    Each process is a participant named for this process and its place, so
    that two runs may share a registry.
    """
    named = [
        f"socpuppet-{os.getpid()}-{place}" for place in range(len(placement))
    ]
    far: list[dict[str, str]] = [{} for _ in placement]
    for name, a, b in _links_between_processes(board, placement):
        far[a][name] = named[b]
        far[b][name] = named[a]
    return [
        _Carriage(
            registry=registry[place], participant=named[place], far=far[place]
        )
        for place in range(len(placement))
    ]


def _pipes(carriage: _Carriage) -> dict[str, _Pipe]:
    """Each link's pipe, by its name.

    Over SIL Kit, this process joins the simulation to make them.
    """
    if carriage.registry is None:
        return {
            link: _Pipe(socket=each) for link, each in carriage.sockets.items()
        }
    participant = silkit.Participant(carriage.participant, carriage.registry)
    return {
        link: _Pipe(handed_pipe=participant.hand_over_pipe_to(far, link))
        for link, far in carriage.far.items()
    }


def _links_nearer_the_first(
    board: Board, placement: tuple[tuple[str, ...], ...]
) -> list[list[str]]:
    """For each process, its links to processes nearer the first one.

    Nearer is fewer links away, counting only links between processes. 🎓 A
    far process says goodbye once every far end nearer the first has said
    goodbye, so the first's goodbye, said when its run is over, passes out
    along the links to every process. Two processes that waited each for
    the other's goodbye would wait for ever.

    ⚠️ So the first's goodbye ends the board's traffic: nothing crosses
    towards the first once it has said goodbye. A board whose far SoCs ask
    things of nearer ones after that, a drive's DMA through a switch on
    another SoC say, may find a nearer process gone.

    A process that no link reaches from the first, by way of any others, would
    hear no goodbye: so it is refused with a ValueError.
    """
    neighbours: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for name, a, b in _links_between_processes(board, placement):
        neighbours[a].append((name, b))
        neighbours[b].append((name, a))
    distance = {0: 0}
    nearer: list[list[str]] = [[] for _ in placement]
    reached = [0]
    for process in reached:
        for name, there in neighbours[process]:
            if there not in distance:
                distance[there] = distance[process] + 1
                reached.append(there)
            if distance[there] == distance[process] + 1:
                nearer[there].append(name)
    for process, socs in enumerate(placement):
        if process not in distance:
            raise ValueError(
                f"No link joins {', '.join(socs)} to {', '.join(placement[0])}"
                ", by way of any others, and in a process of its own it would "
                "not hear when the run is over. Describe a link between them "
                "(Board.link), or give the board fewer cores."
            )
    return nearer


class _Built(NamedTuple):
    """A process's SoCs, built and loaded."""

    platform: Platform
    consoles: Mapping[str, PlacedUart]
    #: The process bridges' ends here, by the name of the link each is in.
    ends: Mapping[str, PlacedProcessBridgeEnd]
    #: The SoCs' far ends outside the simulation.
    far_ends: Sequence[PumpedFarEnd]
    #: What each SoC that hears lines does about one.
    hears: Mapping[str, Callable[[str], object]]

    def hear(self, soc: str, line: str) -> None:
        """Have `soc`, one of these, do what it does about `line`."""
        if soc not in self.hears:
            raise ValueError(
                f"{soc} was told {line!r}, and hears nothing. Say what it "
                "does about a line: sp.Soc(hear=...)."
            )
        self.hears[soc](line)


class _WhatTheStarterSays:
    """A far end of a far process's run: the lines its SoCs are told.

    They come on the descriptor `heard`, a pipe's (`as_a_far_process`), each
    the JSON `_teller_of` says.
    """

    def __init__(self, heard: int, built: _Built) -> None:
        self._heard = heard
        self._built = built
        self._partial = b""

    def fileno(self) -> int:
        """The pipe, which nothing closes while this process runs."""
        return self._heard

    def due_in(self) -> None:
        """Nothing: what it has to do comes on the pipe."""
        return None

    def service(self) -> None:
        """Hand each line that has come to the SoC it is for."""
        came = self._partial + os.read(self._heard, 4096)
        *lines, self._partial = came.split(b"\n")
        for each in lines:
            self._built.hear(*json.loads(each))

    def refresh(self) -> None:
        """Nothing: it has nothing to bring up to date."""


def _build(
    board: Board,
    socs: Sequence[str],
    pipes: Mapping[str, _Pipe],
    pace: _Pace,
) -> _Built:
    """Build a platform of `socs`, with a bridge for each link that leaves.

    It is to run at `pace`, which is refused if the SoCs cannot.
    """
    platform = Platform()
    added = {name: board.socs[name](platform) for name in socs}
    far_ends = [each for soc in added.values() for each in soc.far_ends]
    hears = {
        name: soc.hear for name, soc in added.items() if soc.hear is not None
    }
    pace.refuse_in_step(far_ends)
    ends = {}
    for link in board.links:
        if link.a in added and link.b in added:
            _connect_directly(platform, link, added[link.a], added[link.b])
        elif link.a in added or link.b in added:
            ends[link.name] = _bridge(platform, link, pipes[link.name], added)
    platform.build()
    consoles: dict[str, PlacedUart] = {}
    for soc in added.values():
        if soc.load is not None:
            soc.load()
        consoles |= soc.consoles
    return _Built(
        platform,
        consoles,
        ends,
        far_ends,
        hears,
    )


def _connect_directly(platform: Platform, link: Link, a: Soc, b: Soc) -> None:
    """Connect `link`'s two SoCs in one kernel, as if it were not there."""
    platform.connect(a.ports[link.to_b[0]], b.ports[link.to_b[1]])
    if link.to_a is not None:
        platform.connect(b.ports[link.to_a[0]], a.ports[link.to_a[1]])


def _bridge(
    platform: Platform,
    link: Link,
    pipe: _Pipe,
    added: Mapping[str, Soc],
) -> PlacedProcessBridgeEnd:
    """Put this process's end of a process bridge in `link`'s place.

    `pipe` is its pipe, and `added` are the SoCs in this process, which
    hold one of the link's two.
    """
    here = link.a if link.a in added else link.b
    end = platform.add(
        f"{link.name}.{here}",
        ProcessBridgeEnd(
            socket=pipe.socket,
            handed_pipe=pipe.handed_pipe,
            extensions=link.extensions,
        ),
    )
    going, coming = (
        (link.to_b, link.to_a) if here == link.a else (link.to_a, link.to_b)
    )
    if going is not None:
        platform.connect(added[here].ports[going[0]], end.target)
    if coming is not None:
        platform.connect(end.initiator, added[here].ports[coming[1]])
    return end


def _run_far(
    describe: str,
    arguments: str,
    socs: str,
    carriage: str,
    nearer: str,
    pace: str,
) -> None:
    """Build and run one far process of a placed board, as `run_on_cores` asks.

    It holds the SoCs `socs`, and runs at `pace` until the far ends of the
    links `nearer` the first process have said goodbye, then until every
    far end has, telling the process that started it each line its
    consoles print.
    """
    # On another machine it starts with that machine's limit, not the
    # first process's.
    _allow_this_process_its_descriptors()
    heard, told = os.pipe()
    with as_a_far_process(told) as said:
        board = Board()
        imported(describe)(board, **json.loads(arguments))
        at_pace = _Pace(**json.loads(pace))
        built = _build(
            board,
            json.loads(socs),
            _pipes(_Carriage.from_json(carriage)),
            at_pace,
        )
        say_it_is_loaded(said)
        tell = teller(Transcript(built.platform, built.consoles), said)

        waited_on = [built.ends[link] for link in json.loads(nearer)]

        def the_nearer_far_ends_are_done() -> bool:
            tell()
            return all(end.far_end_has_said_goodbye for end in waited_on)

        at_pace.run(
            built.platform,
            the_nearer_far_ends_are_done,
            [*built.far_ends, _WhatTheStarterSays(heard, built)],
        )
        tell()
