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

import json
import os
import socket as sockets
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import NamedTuple

from socpuppet.components import BridgeExtensions, ProcessBridgeEnd
from socpuppet.far_process import FarProcess, import_path_of, imported, teller
from socpuppet.placed import PlacedProcessBridgeEnd, PlacedUart, Port
from socpuppet.platform import Platform
from socpuppet.time import ms
from socpuppet.transcript import Transcript

#: Once this process's run is over, every far end has said goodbye, so a
#: far process has only to exit: one that has not within this many seconds
#: of the wall is stuck, not slow.
_FAR_PROCESSES_END_WITHIN = 60

# What a far process runs: `_run_far`, with what `run_on_cores` passes it.
_FAR_PROCESS = (
    "import sys\n"
    "from socpuppet.placement import _run_far\n"
    "_run_far(int(sys.argv[1]), *sys.argv[2:])\n"
)


class _Pace(NamedTuple):
    """How every process of a placed board runs: free, or in step."""

    in_step: bool
    step: int

    def run(self, platform: Platform, done: Callable[[], bool]) -> None:
        """Run `platform` until `done()`, then until every far end is done."""
        if self.in_step:
            platform.run_in_step(done, step=self.step)
        else:
            platform.run_free(until=done)


class Soc(NamedTuple):
    """What a SoC's function gives back, having added its parts."""

    #: Its consoles, by the name each is heard by in the transcript.
    consoles: Mapping[str, PlacedUart] = MappingProxyType({})
    #: The ports a link may join to another SoC, by names of its own: what
    #: `Board.link` names, as a board's connector names its pins.
    ports: Mapping[str, Port] = MappingProxyType({})
    #: What to do once the platform is built, such as loading firmware.
    load: Callable[[], None] | None = None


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


def run_on_cores(
    describe: Callable[..., None],
    *,
    cores: int,
    until: Callable[[Transcript], bool],
    timeout: int | None = None,
    in_step: bool = False,
    step: int = ms(1),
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

    ⚠️ A far process that ends with a status other than 0, once its run is
    over, ends this one with a RuntimeError that names its SoCs.
    """
    # Refused on any budget, so that a board that runs on one core runs on
    # more.
    where = import_path_of(describe)
    carried = json.dumps(arguments)
    board = Board()
    describe(board, **arguments)
    placement = place_onto_cores(list(board.socs), cores)
    sockets_of = _sockets(board, placement)
    nearer = _links_nearer_the_first(board, placement)
    pace = _Pace(in_step, step)
    far: list[FarProcess] = []
    try:
        for process in range(1, len(placement)):
            far.append(
                FarProcess.launch(
                    _FAR_PROCESS,
                    [
                        where,
                        carried,
                        json.dumps(placement[process]),
                        json.dumps(sockets_of[process]),
                        json.dumps(nearer[process]),
                        json.dumps(pace._asdict()),
                    ],
                    keep=tuple(sockets_of[process].values()),
                )
            )
            for each in sockets_of[process].values():
                os.close(each)
        platform, consoles, _ = _build(board, placement[0], sockets_of[0])
        transcript = Transcript(platform, consoles, far_processes=far)
        if far:
            _run(pace, platform, transcript, until, timeout)
        else:
            transcript.run_until(lambda: until(transcript), timeout)
        for socs, far_process in zip(placement[1:], far, strict=True):
            status = far_process.wait(timeout=_FAR_PROCESSES_END_WITHIN)
            if status != 0:
                raise RuntimeError(
                    f"The process holding {', '.join(socs)} ended with status "
                    f"{status}. What it wrote last, above, says why."
                )
        transcript.listen()
        if far and in_step:
            transcript.put_in_order()
    finally:
        for far_process in far:
            if far_process.returncode is None:
                far_process.kill()
    return BoardRun(transcript, placement)


def _run(
    pace: _Pace,
    platform: Platform,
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

    pace.run(platform, done)


def _links_between_processes(
    board: Board, placement: tuple[tuple[str, ...], ...]
) -> list[tuple[str, int, int]]:
    """Each link whose SoCs are in two processes: its name, and those two."""
    process_of = {
        soc: process for process, socs in enumerate(placement) for soc in socs
    }
    return [
        (link.name, process_of[link.a], process_of[link.b])
        for link in board.links
        if process_of[link.a] != process_of[link.b]
    ]


def _sockets(
    board: Board, placement: tuple[tuple[str, ...], ...]
) -> list[dict[str, int]]:
    """Each process's half of a socket for each link that leaves it, by name."""
    halves: list[dict[str, int]] = [{} for _ in placement]
    for name, a, b in _links_between_processes(board, placement):
        one, other = sockets.socketpair()
        halves[a][name] = one.detach()
        halves[b][name] = other.detach()
    return halves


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
    return nearer


def _build(
    board: Board, socs: Sequence[str], sockets_of: Mapping[str, int]
) -> tuple[Platform, dict[str, PlacedUart], dict[str, PlacedProcessBridgeEnd]]:
    """Build a platform of `socs`, with a bridge for each link that leaves.

    Returns it, loaded, the SoCs' consoles, and the bridges' ends by the
    name of the link each is in.
    """
    platform = Platform()
    added = {name: board.socs[name](platform) for name in socs}
    ends = {}
    for link in board.links:
        if link.a in added and link.b in added:
            _connect_directly(platform, link, added[link.a], added[link.b])
        elif link.a in added or link.b in added:
            ends[link.name] = _bridge(
                platform, link, sockets_of[link.name], added
            )
    platform.build()
    consoles: dict[str, PlacedUart] = {}
    for soc in added.values():
        if soc.load is not None:
            soc.load()
        consoles |= soc.consoles
    return platform, consoles, ends


def _connect_directly(platform: Platform, link: Link, a: Soc, b: Soc) -> None:
    """Connect `link`'s two SoCs in one kernel, as if it were not there."""
    platform.connect(a.ports[link.to_b[0]], b.ports[link.to_b[1]])
    if link.to_a is not None:
        platform.connect(b.ports[link.to_a[0]], a.ports[link.to_a[1]])


def _bridge(
    platform: Platform, link: Link, socket: int, added: Mapping[str, Soc]
) -> PlacedProcessBridgeEnd:
    """Put this process's end of a process bridge in `link`'s place.

    `added` are the SoCs in this process, which hold one of the link's two.
    """
    here = link.a if link.a in added else link.b
    end = platform.add(
        f"{link.name}.{here}",
        ProcessBridgeEnd(socket=socket, extensions=link.extensions),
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
    lines: int,
    describe: str,
    arguments: str,
    socs: str,
    sockets_of: str,
    nearer: str,
    pace: str,
) -> None:
    """Build and run one far process of a placed board, as `run_on_cores` asks.

    It holds the SoCs `socs`, and runs at `pace` until the far ends of the
    links `nearer` the first process have said goodbye, then until every
    far end has, writing each line its consoles print to `lines`.
    """
    board = Board()
    imported(describe)(board, **json.loads(arguments))
    platform, consoles, ends = _build(
        board, json.loads(socs), json.loads(sockets_of)
    )
    with os.fdopen(lines, "w") as said:
        tell = teller(Transcript(platform, consoles), said)

        waited_on = [ends[link] for link in json.loads(nearer)]

        def the_nearer_far_ends_are_done() -> bool:
            tell()
            return all(end.far_end_has_said_goodbye for end in waited_on)

        _Pace(**json.loads(pace)).run(platform, the_nearer_far_ends_are_done)
        tell()
