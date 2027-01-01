"""🧵 The operator's part: the fabric up before vLLM starts, and kept up.

🎓 On a real blade the fabric manager is a daemon of the machine's: it
brings the switch and the links up at boot, before any program runs, and
NVIDIA's drivers ask it whether the fabric is ready. Here the operator
does the same with `sp.FabricManager`, giving the cards their accelerator
IDs and the switch its routes, and keeps the switch, for its counters and
to mend with. A card with data channels it keeps too, beside the worker that
has another of them (docs/models/accelerator-card.md, "Several users of one
card"); any other it lets go, so that the worker can open it.

From then on neither side can mend a fault alone: the operator has the
switch and none of the programs, and each of vLLM's workers has its rank's
card, its program on it, and no switch. They tell each other through files in
one directory (`FabricRecord`), each written by one side alone:

- **`fabric.json` is the operator's**: the cards' IDs, the fabric's
  **generation**, a number that goes up each time something has gone wrong,
  whether that generation is ready, and whether the operator has kept the
  cards: a card that was reset is given its ID again by its operator then,
  and by its worker otherwise.
- **`card2.1f3a9c04.json` is the word of a worker of card 2's** (`Word`),
  about a generation: that its card is enabled and has its ID, or what went
  wrong. The middle is the worker's own, and new for each step, since a card
  may have a worker of each of two vLLMs. It is there while the worker has a
  step to do, and beside it `card2.1f3a9c04.lock`, which the worker has
  locked: the lock is let go however the worker ends, so nobody waits for
  one that was killed.

So a fault is mended in turns. The operator, seeing a link change or
reading that a worker's run failed, opens the next generation, not ready;
mends the links and the routes; waits for the word of every worker in the
middle of a step that its card is well; and says the generation is ready. The
others it does not wait for: a card may have no worker, if vLLM has fewer
ranks than there are cards, or one that nobody has asked anything, which sees
to its card as its next step starts. What the workers do is
`socpuppet_vllm.rank`'s.

How the operator opens the cards and the switch, and lets them go, is
the way's (`socpuppet_vllm.vfio_user`, `socpuppet_vllm.accel`).

A grid has no switch: each card has a forwarder, in the card itself
(docs/grid.md). Its record says how many cards are in a row too
(`Standing.columns`), and a worker goes by the record and by its own
card's forwarder (`OnAGrid`). Its operator has the forwarders where a
blade's has the switch, and tends the fabric by the same turns
(`TheGridUp`), with two things of its own: a link that went down is kept
down, everything going round it, and a card that was reset gets its
table from the operator, whoever gives it its ID. ⚠️ That needs a road
to each forwarder beside the card's worker. 🐧 Linux has one, through
sysfs (`socpuppet_vllm.accel`); a vfio-user socket takes one client, the
worker, so there nobody tends a grid (`socpuppet_vllm.vfio_user`).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, NamedTuple, Protocol

from socpuppet.errors import CardWasReset
from socpuppet.fabric_manager import (
    FabricManager,
    FabricRegisters,
    LinkTraffic,
    hold_port_down,
)
from socpuppet.grid_fabric_manager import (
    GridFabricManager,
    NeighbourTraffic,
    cards_ready,
)
from socpuppet.ops import Steps
from socpuppet.time import ms
from socpuppet.user_space import UserSpaceHost

#: What the operator writes once the fabric is up.
FABRIC = "fabric.json"
#: How long the operator waits between two looks at the workers' words:
#: short beside a token's time. A link that changes interrupts the wait.
_BETWEEN_LOOKS = ms(20)


class Standing(NamedTuple):
    """How the fabric stands, as its operator says."""

    #: The accelerator IDs of the cards, by rank.
    ids: tuple[int, ...]
    #: Which fabric this is: 1 as it is brought up, and one more each time
    #: something has gone wrong with it.
    generation: int
    #: Whether every card is well and routed to, in this generation.
    ready: bool
    #: For cards that are a grid, row by row: how many are in a row. None
    #: for a blade's, which a switch joins.
    columns: int | None = None
    #: Whether the operator has every card open too, on a data channel of its
    #: own, and gives a card that was reset its ID again. If not, the card's
    #: worker does.
    cards_are_kept: bool = False


class Word(NamedTuple):
    """What a worker says of its card, in a generation of the fabric."""

    generation: int
    #: What went wrong, or None: the card is enabled and has its ID.
    fault: str | None = None


class FabricRecord:
    """🧵 The directory where the operator and the workers tell each other.

    Each file is replaced whole, so a reader never sees half of one. It is
    a card's `fabric` too, in a worker: the runtime asks it whether the
    fabric is ready before it loads a program that crosses the link.
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)
        #: A worker's, by card, while a step is under way: what its files are
        #: called, and the lock it has.
        self._speaking: dict[int, tuple[str, IO[bytes]]] = {}

    def stand(self, standing: Standing) -> None:
        """Say how the fabric stands: the operator's to say."""
        self._put(FABRIC, standing._asdict())

    def standing(self) -> Standing:
        """How the fabric stands.

        Raises FileNotFoundError if the operator has not brought it up.
        """
        try:
            said = json.loads((self._directory / FABRIC).read_text())
        except FileNotFoundError:
            raise FileNotFoundError(
                f"There is no {self._directory / FABRIC}: the fabric is not "
                "up. Bring it up before vLLM starts (the_fabric_up, in "
                "socpuppet_vllm.vfio_user or socpuppet_vllm.accel), and keep "
                "it up until vLLM has ended."
            ) from None
        return Standing(
            tuple(said["ids"]),
            said["generation"],
            said["ready"],
            said["columns"],
            said["cards_are_kept"],
        )

    def clear(self) -> None:
        """Take the record away, and every worker's word with it."""
        for written in (FABRIC, "card*.json", "card*.lock"):
            for each in self._directory.glob(written):
                each.unlink(missing_ok=True)

    def say(self, card: int, word: Word) -> None:
        """Say `word` of card `card`: a worker's of it to say.

        From then on the worker is one the operator waits for, until it says
        that it is at `rest`, or its process ends.

        💡 Its files have a new name each time, so one whose lock nobody has
        is dead for good, and is the operator's to take away.
        """
        if card not in self._speaking:
            name = f"card{card}.{secrets.token_hex(4)}"
            lock = (self._directory / f"{name}.lock").open("wb")
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._speaking[card] = name, lock
        name, _ = self._speaking[card]
        self._put(f"{name}.json", word._asdict())

    def rest(self, card: int) -> None:
        """Take this worker's word of `card` back: its step is over."""
        if card not in self._speaking:
            return
        name, lock = self._speaking.pop(card)
        with lock:
            for kind in ("json", "lock"):
                (self._directory / f"{name}.{kind}").unlink(missing_ok=True)

    def words(self) -> list[tuple[int, Word]]:
        """The last word of every worker with a step to do, with its card.

        The words of a worker that ended in the middle of one are taken away.
        """
        said = []
        for written in sorted(self._directory.glob("card*.json")):
            lock = written.with_suffix(".lock")
            if _is_held(lock):
                card = int(written.name.removeprefix("card").partition(".")[0])
                # 💡 Its step may be over by now, and its word gone.
                with contextlib.suppress(FileNotFoundError):
                    word = Word(**json.loads(written.read_text()))
                    said.append((card, word))
            else:
                written.unlink(missing_ok=True)
                lock.unlink(missing_ok=True)
        return said

    def ready(self) -> Steps[bool]:
        """Whether the fabric is up, and ready."""
        yield from ()
        try:
            return self.standing().ready
        except FileNotFoundError:
            return False

    def _put(self, name: str, what: dict[str, object]) -> None:
        written = self._directory / f".{name}.{os.getpid()}"
        written.write_text(json.dumps(what))
        written.replace(self._directory / name)


def _is_held(lock: Path) -> bool:
    """Whether a worker that is alive has the file `lock` locked."""
    try:
        with lock.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        return False
    return False


class OnAGrid:
    """🧵 A card's `fabric`, in a worker, when the cards are a grid.

    The fabric is ready when the operator's record says so and the card's
    own forwarder is marked (`socpuppet.grid_fabric_manager.cards_ready`).
    💡 The record is the operator's word, and a file outlives what it was
    written about: a simulation started again, say. The mark is the card's
    own, which a reset of the card clears, and only a fabric manager that
    has written the card's table sets.
    """

    def __init__(
        self, record: FabricRecord, forwarder: FabricRegisters
    ) -> None:
        self._record = record
        self._forwarder = forwarder

    def ready(self) -> Steps[bool]:
        """Whether the record says the fabric is ready, and the card too."""
        (marked,) = yield from cards_ready([self._forwarder])
        return marked and (yield from self._record.ready())


class Counted(Protocol):
    """What a card sent, or sent one of its neighbours, as a manager counts."""

    @property
    def writes(self) -> int:
        """How many writes."""
        ...


class Manager[Sent: Counted](Protocol):
    """What the operator asks of a fabric manager: a blade's, or a grid's.

    `Sent` is what its `traffic` counts by: a card, or a link of a card's.
    """

    def watch(self, *, timeout: int) -> Steps[bool]:
        """Whether a link has changed since the last `mend` looked."""
        ...

    def let_changes_interrupt(self, enabled: bool) -> Steps[None]:
        """Have a link that changes interrupt the host, or not."""
        ...

    def mend(self) -> Steps[Sequence[object]]:
        """Mend what changed: what was seen and done, each a line by `str`."""
        ...

    def ready(self) -> Steps[bool]:
        """Whether every card can reach every other."""
        ...

    def traffic(self) -> Steps[list[Sent]]:
        """What the cards have sent each other."""
        ...


class Tended[Sent: Counted]:
    """🧵 A fabric, up, as its operator keeps it: by what joins the cards.

    What a blade's operator and a grid's share (`TheFabric`, `TheGridUp`).
    `manager` made the fabric, and keeps what joins the cards: the switch,
    or each card's forwarder. The cards are the workers' by now, and unless the
    operator keeps them too the manager has let them go: what the operator
    knows of them then it reads in `record`.

    `host` takes the fabric's interrupt, which says that a link has changed,
    so while nothing does, `tended` reads no register. ⚠️ A reset card's
    forwarder has forgotten to interrupt, and its neighbours' say its links
    went down: with every card of a grid reset at once nobody is left to,
    and the operator hears of it from the workers.
    """

    def __init__(
        self,
        host: UserSpaceHost,
        manager: Manager[Sent],
        record: FabricRecord,
    ) -> None:
        self._host = host
        self._manager = manager
        self._record = record
        #: Whether every card can reach every other, as the manager said
        #: when it last mended.
        self._whole = True
        #: What was seen and done to mend this generation, so far.
        self._events: list[object] = []
        #: One thread at a time has the manager, and the registers it
        #: reaches: `tended` looks from a thread of its own.
        self._lock = threading.Lock()

    def traffic(self) -> list[Sent]:
        """What the cards have sent each other, as the manager counts it."""
        with self._lock:
            return self._host.carry_out(self._manager.traffic())

    def written(self) -> int:
        """How many writes the cards have sent each other, in all."""
        return sum(each.writes for each in self.traffic())

    def wait_for_traffic(self, *, timeout: float, writes: int = 1) -> None:
        """Wait until the cards have sent `writes` more writes across the link.

        One more is a run crossing it: a run's middle. An eighth as many
        as a request sent is an eighth of the way through one like it.
        Raises TimeoutError if they do not within `timeout` seconds.
        """
        enough = self.written() + writes
        deadline = time.monotonic() + timeout
        while self.written() < enough:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"The cards did not send {writes} more writes across the "
                    f"link in {timeout} s. Is vLLM running, and answering a "
                    "request?"
                )
            time.sleep(0.001)

    @contextlib.contextmanager
    def tended(
        self, say: Callable[[str], None] = lambda line: None
    ) -> Iterator[list[str]]:
        """Within it, the fabric is looked after, as a daemon would.

        Yields every line of what the operator saw and did, as it grows,
        and hands each to `say` too, from the thread that looks.
        """
        said: list[str] = []
        over = threading.Event()

        def tend() -> None:
            # 💡 The first look is at the links too, once they interrupt: a
            # change is either seen by it or interrupts after.
            interrupted = True
            try:
                with self._lock:
                    self._let_changes_interrupt()
                while True:
                    for line in self.look(interrupted=interrupted):
                        said.append(line)
                        say(line)
                    # Without the lock, which whoever asks for the traffic
                    # meanwhile would wait for.
                    interrupted = bool(
                        self._host.carry_out(
                            self._host.interrupt(timeout=_BETWEEN_LOOKS)
                        )
                    )
                    if over.is_set():
                        return
            except Exception as error:
                say(f"stopped tending the fabric: {error}")
                raise

        with ThreadPoolExecutor(1, "the-operator") as operator:
            tending = operator.submit(tend)
            try:
                yield said
            finally:
                over.set()
            # What stopped it, if it did not get this far, is raised here.
            tending.result()

    def look(self, *, interrupted: bool = True) -> list[str]:
        """Look once at the links and the workers' words: do what is next.

        If nothing has `interrupted`, no link has changed, and the links are
        not looked at. But a worker's word can overtake an interrupt, so they
        are while this generation is not ready, before it is called so.
        Returns what the operator saw and did, a line each: nothing, if the
        fabric is as it was.
        """
        standing = self._record.standing()
        # 💡 The words first, and the links after: a card its worker calls
        # well had been reset before that, if it was, so by now its link
        # has been heard to go down.
        words = self._record.words()
        said = [
            f"heard card {card}'s worker say: {word.fault}"
            for card, word in words
            if word.generation == standing.generation and word.fault is not None
        ]
        with self._lock:
            changed = (
                interrupted or not standing.ready
            ) and self._host.carry_out(self._manager.watch(timeout=0))
            if said or changed:
                standing = standing._replace(
                    generation=standing.generation + 1, ready=False
                )
                self._record.stand(standing)
                said.append(f"did open generation {standing.generation}")
                self._whole = False
                self._events = []
            if not self._whole:
                said += self._mend()
                # 💡 A card that was reset has forgotten to interrupt.
                self._let_changes_interrupt()
                return said
        if standing.ready or any(
            word.generation != standing.generation for _, word in words
        ):
            return said
        self._record.stand(standing._replace(ready=True))
        if words:
            said = ["heard every worker with a step to do say its card is well"]
        return [*said, f"did mark generation {standing.generation} ready"]

    def _let_changes_interrupt(self) -> None:
        """Have a link that changes interrupt the host, from now on."""
        self._host.carry_out(self._manager.let_changes_interrupt(True))

    def _mend(self) -> list[str]:
        """Mend the links and the routes: what was seen and done, if new.

        A card the operator has may not answer it: it was reset again, or is
        in the middle of another user's long run. The next look mends again.
        ⚠️ Its driver waits for its answer for up to a minute, and whoever asks
        for the traffic waits as long.
        """
        events: Sequence[object]
        try:
            events = self._host.carry_out(self._manager.mend())
            self._whole = self._host.carry_out(self._manager.ready())
        except (CardWasReset, OSError) as error:
            if not _is_a_card_not_answering(error):
                raise
            events = [f"saw a card not answer, and will ask again: {error}"]
        # A link that stays down is said once, however often it is seen to.
        new = [event for event in events if event not in self._events]
        self._events += new
        return [str(event) for event in new]


def _is_a_card_not_answering(error: Exception) -> bool:
    """Whether it is one that may well answer the next time it is asked.

    💡 The card's driver in Linux says EIO of a card reset as it is asked.
    """
    return isinstance(error, CardWasReset | TimeoutError) or (
        isinstance(error, OSError) and error.errno == errno.EIO
    )


class TheFabric(Tended[LinkTraffic]):
    """🧵 A blade's fabric, up, as its operator keeps it: by the switch.

    `switch` is the switch's driver, which `manager` has too.
    """

    def __init__(
        self,
        host: UserSpaceHost,
        switch: FabricRegisters,
        manager: FabricManager,
        record: FabricRecord,
    ) -> None:
        super().__init__(host, manager, record)
        self._switch = switch

    def take_a_link_down(self, port: int) -> None:
        """🎭 A fault, for a test: the switch holds `port`'s link down.

        The fabric manager did not ask for it, so to it this looks like a
        cable pulled out.
        """
        with self._lock:
            self._host.carry_out(hold_port_down(self._switch, port))


def bring_up(
    host: UserSpaceHost, manager: FabricManager, ids: Sequence[int]
) -> None:
    """🧵 Have `manager` bring its fabric up, its cards' IDs `ids`, in order.

    Raises RuntimeError if a card's link did not come up.
    """
    left_out = host.carry_out(manager.bring_up(ids))
    if left_out:
        raise RuntimeError(
            f"The links of the cards {left_out} (by their order) did not "
            "come up, and the fabric was not made. Is the simulation "
            "serving the switch too (--scale-up)?"
        )


@contextlib.contextmanager
def recorded(
    directory: str | os.PathLike[str],
    ids: Sequence[int],
    *,
    columns: int | None = None,
    cards_are_kept: bool = False,
) -> Iterator[FabricRecord]:
    """🧵 The fabric recorded in `directory`, its cards' IDs `ids`: ready.

    For a grid's cards, `columns` is how many are in a row, and
    `cards_are_kept` whether the operator has the cards still. The record is
    taken away at the end. Record it once the operator has let go of any
    cards that it does not keep: a worker opens its card once the record is
    there.
    """
    record = FabricRecord(directory)
    record.clear()
    record.stand(
        Standing(
            tuple(ids),
            generation=1,
            ready=True,
            columns=columns,
            cards_are_kept=cards_are_kept,
        )
    )
    try:
        yield record
    finally:
        record.clear()


class TheGridUp(Tended[NeighbourTraffic]):
    """🧵 A grid's fabric, up, as its operator keeps it: by the forwarders.

    `manager` has each card's forwarder: its links, its table and its
    counters. A card that was reset gets its table again from here, and its ID
    if the cards are kept: otherwise from its own worker
    (`socpuppet_vllm.rank`).

    💡 A link that went down by itself is kept down, as one to be looked
    at, and everything goes round it until somebody lets it up
    (`sp.GridFabricManager.keep_down_what_goes_down`). Reset, it would
    train again, and what broke once would carry the next token.
    """

    def __init__(
        self,
        host: UserSpaceHost,
        manager: GridFabricManager,
        record: FabricRecord,
    ) -> None:
        manager.keep_down_what_goes_down()
        super().__init__(host, manager, record)
