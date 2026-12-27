"""🧵 The fabric manager of a grid: cards joined to each other, no switch.

        column 0     1         2
    row 0   card 0 ══ card 1 ══ card 2     each is joined to every card of
            ║         ║         ║          its row and of its column (card 0
    row 1   card 3 ══ card 4 ══ card 5     to card 2 as well, and 3 to 5)

On a blade the way to a card is the switch's to know, and the fabric
manager writes it there (`socpuppet.fabric_manager`). A grid has no
switch. Each card has a forwarder, a small switch of its own
(docs/models/scale-up-forwarder.md), with a table of which of its ports
each accelerator ID leaves by, and the manager writes one for each card.

🎓 The rule it writes them by is *dimension-order routing*: along the row
first, then the column. A card of the same row or column is a neighbour,
one link away. Any other is two: what card 0 sends to card 5 goes along
the row to card 2, whose forwarder sends it down the column. With one
order for every access, no ring of cards can each wait for the next, which
is how a real fabric avoids deadlock.

When a link is down, everything that went by it goes another way: the
detours, and the one rule that makes them and the plain ways alike, are
`socpuppet.grid_routing`'s. `GridFabricManager.mend` sees what has changed,
writes the tables that need it and tries the link again.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Iterable, Sequence
from typing import NamedTuple

from socpuppet.accelerator_host import Card, InterruptWait
from socpuppet.accelerator_messages import WORD
from socpuppet.errors import CardBootError
from socpuppet.fabric_manager import (
    LOOKS,
    CardBooted,
    CardDidNotBoot,
    CardTakenOut,
    FabricMarked,
    FabricRegisters,
    IdGiven,
    LinkCameUp,
    LinkStayedDown,
    LinkWentDown,
    MappedFabricRegisters,
    boot_those_that_wait,
    look_until,
    mend_until_none_is_missing,
    refusals,
    refuse_unless_one_id_each,
    waits_to_be_booted,
    watch_for_a_change,
)
from socpuppet.grid_routing import (
    GridShape,
    Link,
    Table,
    link_between,
    links_away,
    main_piece,
    tables,
)
from socpuppet.ops import Steps, read32
from socpuppet.regs import accelerator_rings, scale_up_forwarder
from socpuppet.time import ms

#: How many links an error names, of those that are down, and how many ways
#: an event does, of those that changed.
_MOST_NAMED = 8
#: A forwarder's port 0 is its own card's.
_OWN_PORT = 0
#: A forwarder's ports to its card's neighbours: every other, a bit each.
_NEIGHBOURS_PORTS = 0xFFFF_FFFF & ~(1 << _OWN_PORT)


class NeighbourTraffic(NamedTuple):
    """What one card has sent one neighbour, as its forwarder counts it.

    `card` and `neighbour` are their places in the manager's cards. How
    many reads, writes and atomics went out by the link between them, and
    how many bytes of data those carried, either way; and how many of the
    accesses, and of the bytes, `card` only forwarded, for another card.
    Each count wraps at 32 bits.
    """

    card: int
    neighbour: int
    reads: int
    writes: int
    atomics: int
    bytes: int
    forwarded: int
    forwarded_bytes: int


# ---- What the manager saw and did that a blade's does not say.


@dataclasses.dataclass(frozen=True)
class TableLost:
    """The table of card `card`'s forwarder is empty: the card was reset.

    Its accelerator ID went with it.
    """

    card: int

    def __str__(self) -> str:
        return (
            f"saw card {self.card} with an empty table: it was reset, and "
            "has lost its ID too"
        )


@dataclasses.dataclass(frozen=True)
class CpuStartedAgain:
    """The CPU of card `card`, which boots from its host, is in its ROM.

    It has started again by itself, as one that its watchdog has bitten
    does. The card's table and its links are as they were, and there is no
    firmware behind them.
    """

    card: int

    def __str__(self) -> str:
        return (
            f"saw card {self.card} back in its ROM: its CPU started again "
            "by itself"
        )


@dataclasses.dataclass(frozen=True)
class IdLeft:
    """Card `card` is back in, and its ID, `id`, is left for another to give.

    The manager has let the cards go (`let_the_cards_go`): it wrote the
    card's table, and the program that has the card open gives it its ID.
    """

    card: int
    id: int

    def __str__(self) -> str:
        return (
            f"did leave card {self.card}'s ID {self.id:#04x} to the program "
            "that has the card"
        )


@dataclasses.dataclass(frozen=True)
class TableChanged:
    """The manager wrote new entries in the table of card `card`'s forwarder.

    `ways` has a pair for each: which card the entry is for, and which
    neighbour what is for it goes to next, or None if no way leads there.
    """

    card: int
    ways: tuple[tuple[int, int | None], ...]

    def __str__(self) -> str:
        said = [_way(to, neighbour) for to, neighbour in self.ways]
        return f"did write card {self.card}'s table: " + _the_first_of(said)


@dataclasses.dataclass(frozen=True)
class LinkReset:
    """The link between two cards was taken down and let up, at both ends.

    `trained_again` if it did, in the time given.
    """

    card: int
    neighbour: int
    trained_again: bool

    def __str__(self) -> str:
        how = "trained again" if self.trained_again else "did not train again"
        return (
            f"did reset the link between cards {self.card} and "
            f"{self.neighbour}, and it {how}"
        )


@dataclasses.dataclass(frozen=True)
class LinkKeptDown:
    """The manager itself holds the link between two cards, and left it so."""

    card: int
    neighbour: int

    def __str__(self) -> str:
        return (
            f"did keep the link between cards {self.card} and "
            f"{self.neighbour} down, as the fabric manager holds it"
        )


@dataclasses.dataclass(frozen=True)
class CardCutOff:
    """No way leads to card `card`: it is missing from the fabric."""

    card: int

    def __str__(self) -> str:
        return f"saw card {self.card} cut off: no way leads to it"


#: What a grid's `mend` says it saw and did.
type GridEvent = (
    LinkWentDown
    | LinkCameUp
    | LinkStayedDown
    | FabricMarked
    | CardTakenOut
    | CardBooted
    | CardDidNotBoot
    | IdGiven
    | IdLeft
    | TableLost
    | CpuStartedAgain
    | TableChanged
    | LinkReset
    | LinkKeptDown
    | CardCutOff
)


def _way(to: int, neighbour: int | None) -> str:
    """An entry of a table, in words."""
    if neighbour is None:
        return f"no way to card {to}"
    if neighbour == to:
        return f"to card {to} straight"
    return f"to card {to} through card {neighbour}"


def _the_first_of(said: Sequence[str]) -> str:
    """`said`, with commas between, or as many as a person would read."""
    more = len(said) - _MOST_NAMED
    return ", ".join(said[:_MOST_NAMED]) + (
        f", and {more} more" if more > 0 else ""
    )


def hold_link_down(forwarder: FabricRegisters, port: int) -> Steps[None]:
    """Have a card's forwarder hold down the link on `port`."""
    yield from forwarder.write(
        scale_up_forwarder.PORT_CONTROL + port * WORD.size,
        scale_up_forwarder.PORT_CONTROL_DOWN,
    )


def let_link_up(forwarder: FabricRegisters, port: int) -> Steps[None]:
    """Have a card's forwarder let up the link on `port`.

    Its two ends train it again, unless the other holds it down too.
    """
    yield from forwarder.write(
        scale_up_forwarder.PORT_CONTROL + port * WORD.size, 0
    )


class _Seen(NamedTuple):
    """What a look at every forwarder saw."""

    #: The cards that were reset since they were given their tables.
    were_reset: list[int]
    #: The cards whose CPUs have started again by themselves, and wait for
    #: their host to boot them. Their tables are as they were.
    started_again: list[int]
    #: The links that both ends say are up, but for one that the manager
    #: holds down: a reset of its ends lets it go until they are in again.
    up: frozenset[Link]
    #: The links that either end says went up or down since the last look.
    changed: frozenset[Link]


def forwarder_of(registers: int) -> Steps[MappedFabricRegisters]:
    """Find the forwarder of the card whose registers are at `registers`.

    The card's own registers say where in its BAR0 its forwarder's start.
    ⚠️ Raises LookupError for a card with none.
    """
    offset = yield read32(registers + accelerator_rings.FORWARDER)
    if not offset:
        raise LookupError(
            f"The accelerator card at {registers:#x} has no forwarder, so it "
            "has no neighbours to reach. Describe it with some: "
            "add_accelerator(..., neighbours=2)."
        )
    return MappedFabricRegisters(registers=registers + offset)


def cards_ready(forwarders: Sequence[FabricRegisters]) -> Steps[list[bool]]:
    """Whether each card's forwarder is marked as in a fabric that is ready.

    💡 It asks the forwarders alone, so a program that neither brought the
    fabric up nor has a card open can ask. Every card it means to use has to
    say so: a card that is late, or was reset, does not.
    """
    marks = []
    for forwarder in forwarders:
        mark = yield from forwarder.read(scale_up_forwarder.READY)
        marks.append(bool(mark & scale_up_forwarder.READY_READY))
    return marks


class GridFabricManager:
    """🧵 Makes the scale-up fabric of a grid of `cards`, and mends it.

    `cards` come row by row, `columns` to a row, and `forwarders` has each
    one's forwarder's registers, in the same order. The manager is told
    where a card is, and not how it is wired: `bring_up` finds out which
    neighbour is on which port, from the serial numbers the two ends of a
    link tell each other, and refuses links that are not the grid's.

    💡 Where a card is cannot be found out from the links alone. Turn a
    grid on its side and every card has the same neighbours, so somebody
    has to say which way the rows run. 🎓 On a real machine that is the
    slot a card is in, which the fabric manager's configuration lists.

    It is to a grid what `socpuppet.fabric_manager.FabricManager` is to a
    blade: until `bring_up` has made the fabric, each `Card` refuses a
    program that uses the link (`FabricNotReady`), and `mend` looks again,
    has everything go round a link that is down, and tries that link again.

    💡 The manager remembers which links it holds down itself
    (`hold_down`), and `mend` leaves those down until `let_up`. A link held
    down by anything else is a fault to mend.

    `interrupt` is steps that wait for the host's interrupt, for a host that
    has the forwarders' sent to it: `watch` then waits for one, and reads
    nothing while no link changes. Without it, `watch` looks at every link
    every so often.
    """

    def __init__(
        self,
        forwarders: Sequence[FabricRegisters],
        cards: Sequence[Card],
        *,
        columns: int,
        interrupt: InterruptWait | None = None,
    ) -> None:
        if len(cards) % columns:
            raise ValueError(
                f"The grid's fabric manager was given {len(cards)} cards in "
                f"rows of {columns}, and the last row is not full. Give it "
                "every card, row by row, and how many are in a row."
            )
        self._forwarders = tuple(forwarders)
        self._cards = tuple(cards)
        self._interrupt = interrupt
        self._shape = GridShape(len(cards), columns)
        self._ids: tuple[int, ...] = ()
        #: Each card's place in `cards`, by its serial number.
        self._number_of: dict[int, int] = {}
        #: Which port of each card's forwarder each neighbour is on, by the
        #: neighbour's place in `cards`: found once the link has come up.
        self._ports: list[dict[int, int]] = [{} for _ in cards]
        #: The cards that have their ID and a table, and have not been
        #: reset since: only these does anything go by.
        self._in: set[int] = set()
        #: The cards that have been in the fabric at some time. One that has
        #: not is late, and is not missed.
        self._expected: set[int] = set()
        #: Each card's table, as it was last written.
        self._tables: list[Table] = [{} for _ in cards]
        #: The links that were up at the last look.
        self._up: frozenset[Link] = frozenset()
        #: The links that have been in the fabric at some time. One that has
        #: not is late, and nothing is wrong with it.
        self._used: set[Link] = set()
        #: The links the manager holds down itself, on purpose.
        self._held: set[Link] = set()
        #: The cards every other can reach, and those that cannot be
        #: reached and are missed: the fabric is not ready without them.
        self._reached: frozenset[int] = frozenset()
        self._missing: frozenset[int] = frozenset()
        self._ready = False
        #: The cards whose forwarders are marked as in a ready fabric.
        self._marked: frozenset[int] = frozenset()
        #: The cards that did not boot when they were last tried, and why.
        self._did_not_boot: dict[int, CardBootError] = {}
        #: Whether other programs have the cards now (`let_the_cards_go`).
        self._let_go = False
        #: Whether `mend` keeps down a link it finds down
        #: (`keep_down_what_goes_down`).
        self._keeps_down = False
        for card in self._cards:
            card.fabric = self

    @property
    def columns(self) -> int:
        """How many cards are in a row: what a `Communicator` is to know."""
        return self._shape.columns

    def bring_up(
        self,
        ids: Sequence[int],
        *,
        timeout: int = ms(100),
        degraded: bool = False,
    ) -> Steps[list[int]]:
        """Make the fabric: the cards' IDs are `ids`, in the cards' order.

        Waits for every link, finds out which port each neighbour is on,
        gives each card its accelerator ID and writes each its table. Then
        it marks each card's forwarder: the fabric is ready (`cards_ready`).
        A fabric that was ready before is not, while it is made again.

        ⚠️ Raises ValueError unless `ids` has one ID for each card and no
        ID twice, and if a link joins two cards that share neither a row
        nor a column. Raises TimeoutError, naming the cards at its ends, if
        a link is not up within `timeout` of simulated time. Or, with
        `degraded`, makes the fabric with the links that are up, everything
        going round those that are not, and `mend` uses each once it comes
        up. Returns the cards left out, by their place in `cards`: those
        that no way leads to.
        """
        refuse_unless_one_id_each(ids, self._cards)
        # Whoever marked a card, this manager or another program's before it.
        self._marked = frozenset(range(self._shape.cards))
        yield from self._mark_ready(False)
        self._ids = tuple(ids)
        self._in.clear()
        self._expected.clear()
        self._used.clear()
        self._tables = [{} for _ in self._cards]
        self._up = frozenset()
        for number, card in enumerate(self._cards):
            serial = (yield from card.identify()).serial_number
            self._number_of[serial] = number
        down = yield from self._wait_for(self._shape.links(), timeout)
        if down and not degraded:
            self._raise_that_they_are_down(down, timeout)
        # The links coming up is what made the fabric: from here on, a
        # change is news.
        yield from self._take_stock()
        yield from self._mark_ready(True)
        return [
            card for card in range(self._shape.cards) if card not in self._in
        ]

    def let_the_cards_go(self) -> None:
        """Ask the cards nothing from now on: other programs have them.

        One program at a time has a card open, so a manager that has made
        the fabric lets the cards go for the programs that use them, and
        keeps the forwarders. `mend` then goes by the forwarders alone: a
        card that was reset is given its table again once a link of its is
        up, and is `IdLeft`. ⚠️ Its ID the manager cannot give: the program
        that has the card open must, and until it has, the card's `READY`
        mark says only that its table is written.
        """
        self._let_go = True

    def keep_down_what_goes_down(self) -> None:
        """Have `mend` keep down a link it finds down, as one to look at.

        From now on a link that went down by itself is not reset: `mend`
        holds it down as `hold_down` does, says `LinkKeptDown`, and
        everything goes round it until `let_up`. 💡 A link that broke once
        may break again, and a reset would have it carry the next job. A
        reset card's links are not kept: they come up with the card.
        """
        self._keeps_down = True

    def mend(self, *, timeout: int = ms(100)) -> Steps[list[GridEvent]]:
        """Look at every link again, and mend the fabric where one changed.

        What went by a link that is down goes another way at once
        (`socpuppet.grid_routing` has the rule), and only the tables that
        need it are written. Then the link is reset at both ends, which
        trains it again, unless the manager holds it down itself; and if it
        is back within `timeout` of simulated time, everything goes the
        plain way again. One that is not is `LinkStayedDown`: the detour
        stays, and the next `mend` tries it again. Or, told to
        (`keep_down_what_goes_down`), it keeps the link down and tries it
        no more.

        A card that was reset has lost its ID and its table, and is known by
        the second. Everything goes round it while it is away. One that
        boots from its host is then booted, and one that will not boot is
        `CardDidNotBoot`: the fabric is ready without it, and each `mend`
        tries it again. Once a link of its is up, a card is given its ID and
        its table again, and everything goes the plain way again.

        The fabric is not ready while its tables are written, and is ready
        again, by a detour or not, once every card can reach every other. A
        card that no way leads to is `CardCutOff`, and the fabric stays not
        ready without it, unless it is the manager that holds down every
        link it has.

        A card or a link that `bring_up` went ahead without is used once it
        has come up, and is neither missed nor waited for until then.

        Returns what the manager saw and did, an event each: nothing, if
        every link of the fabric is up, and has been since the last look.
        """
        events = yield from self._take_stock()
        tried = yield from self._boot_the_reset()
        events.extend(tried)
        booted = {each.card for each in tried if isinstance(each, CardBooted)}
        joined = {
            event.card
            for event in events
            if isinstance(event, IdGiven | IdLeft)
        }
        down = [
            link
            for link in self._shape.links()
            # A card that has just booted trains its links again, whatever
            # was seen of them before.
            if (self._is_out(link) or not booted.isdisjoint(link))
            and link not in self._held
            # A card that did not boot trains none.
            and self._did_not_boot.keys().isdisjoint(link)
            # A late link is not waited for until a card it joins comes in.
            and (link in self._used or not joined.isdisjoint(link))
        ]
        # A reset card's links train by themselves, once its firmware asks.
        broken = [
            link
            for link in down
            if self._in.issuperset(link) and joined.isdisjoint(link)
        ]
        reset = [] if self._keeps_down else broken
        for link in reset:
            yield from self._reset(link)
        if self._keeps_down:
            for link in broken:
                if (yield from self._keep_down(link)):
                    events.append(LinkKeptDown(*link))
                    down.remove(link)
        if down:
            yield from self._wait_for(down, timeout)
        if down or broken:
            events.extend((yield from self._take_stock(reset)))
        events.extend(
            self._stayed_down(link)
            for link in down
            if link in self._used and link not in self._up
        )
        events.extend(CardCutOff(card) for card in sorted(self._missing))
        if self._ready == bool(self._missing):
            events.append((yield from self._mark_ready(not self._missing)))
        return events

    def mend_until_whole(
        self, *, looks: int = LOOKS, timeout: int = ms(100)
    ) -> Steps[list[GridEvent]]:
        """Mend, and watch and mend again, until no card is missing.

        💡 A link that stays down with a detour round it leaves no card
        missing, and is not waited for: `watch` says when it is back.
        Returns what every `mend` saw and did. ⚠️ Raises TimeoutError,
        naming the cards still missing and what was seen and done, after
        `looks` of them. Raises CardsDidNotBoot, as the blade's manager
        does, if a card that boots from its host would not: every other can
        reach every other by then.
        """
        return (
            yield from mend_until_none_is_missing(
                lambda: self.mend(timeout=timeout),
                lambda: self.watch(timeout=timeout),
                lambda: self._missing,
                lambda: self._did_not_boot,
                looks=looks,
            )
        )

    def watch(self, *, timeout: int = ms(100)) -> Steps[bool]:
        """Wait for a link to change: whether one did within `timeout`.

        A link has changed if a forwarder at either end says it has since
        the last `mend` looked, which is what to call next. ⚠️ On a host
        that takes the forwarders' interrupts, another device's starts the
        `timeout` again.
        """
        return (
            yield from watch_for_a_change(
                self._any_has_changed,
                interrupt=self._interrupt,
                enable=self.let_changes_interrupt,
                timeout=timeout,
            )
        )

    def let_changes_interrupt(self, enabled: bool) -> Steps[None]:
        """Have every link between two cards interrupt the host, or none.

        For whoever waits for the interrupts itself: `watch` does this too,
        and leaves them off. A card that is reset forgets it.

        💡 Not a card's link to its own forwarder, on port 0: it changes as
        the card starts, no `mend` clears that, and the fabric has nothing
        to mend by it.
        """
        ports = _NEIGHBOURS_PORTS if enabled else 0
        for forwarder in self._forwarders:
            yield from forwarder.write(
                scale_up_forwarder.INTERRUPT_ENABLE, ports
            )

    def hold_down(self, card: int, neighbour: int) -> Steps[None]:
        """Hold the link between two cards down, on purpose, at both ends.

        `mend` has everything go round it, and leaves it down until
        `let_up`. ⚠️ Raises ValueError if the two have no link that has
        ever come up.
        """
        link = link_between(card, neighbour)
        self._refuse_a_link_there_is_not(link)
        self._held.add(link)
        for end in self._ends(link):
            yield from hold_link_down(*end)

    def let_up(self, card: int, neighbour: int) -> Steps[None]:
        """Let the link between two cards up again: it trains again."""
        link = link_between(card, neighbour)
        self._refuse_a_link_there_is_not(link)
        self._held.discard(link)
        for end in self._ends(link):
            yield from let_link_up(*end)

    def ready(self) -> Steps[bool]:
        """Whether every card can reach every other, as far as it is known.

        As `bring_up` or the last `mend` left it, but for a card that has
        been reset since, which is seen at once: its table is empty.

        💡 A program that did not make the fabric asks `cards_ready`. A
        blade's switch has one mark for everybody, and a grid has no one
        place for it, so the manager marks each card's forwarder.
        """
        if not self._ready:
            return False
        for card in sorted(self._in):
            if (yield from self._was_reset(card)):
                return False
        return True

    def _mark_ready(self, ready: bool) -> Steps[FabricMarked]:
        """Say the fabric is ready, or that it is not, on every card of it."""
        self._ready = ready
        yield from self._write_the_marks()
        return FabricMarked(ready=ready)

    def _write_the_marks(self) -> Steps[None]:
        """Have each forwarder's mark say if its card is in a ready fabric.

        A card that no way leads to is not, though the fabric be ready
        without it: it is late, or the manager holds it out.
        """
        ready = self._reached if self._ready else frozenset()
        for card in sorted(self._marked - ready):
            yield from self._forwarders[card].write(scale_up_forwarder.READY, 0)
        self._marked &= ready
        for card in sorted(ready - self._marked):
            # One reset since its table was written has lost it, and a mark
            # would say it had not. The next `mend` brings it in.
            if not (yield from self._was_reset(card)):
                yield from self._forwarders[card].write(
                    scale_up_forwarder.READY, scale_up_forwarder.READY_READY
                )
                self._marked |= {card}

    def traffic(self) -> Steps[list[NeighbourTraffic]]:
        """What each card has sent each of its neighbours, link by link.

        A link's two directions are two entries, the cards' in their order
        and each card's neighbours' in theirs. Nothing, before `bring_up`.
        """
        sent = []
        for card, ports in enumerate(self._ports):
            for neighbour, port in sorted(ports.items()):
                counts = []
                for counter in (
                    scale_up_forwarder.PORT_READS,
                    scale_up_forwarder.PORT_WRITES,
                    scale_up_forwarder.PORT_ATOMICS,
                    scale_up_forwarder.PORT_BYTES,
                    scale_up_forwarder.PORT_FORWARDED,
                    scale_up_forwarder.PORT_FORWARDED_BYTES,
                ):
                    counts.append(
                        (yield from self._of_port(card, counter, port))
                    )
                sent.append(NeighbourTraffic(card, neighbour, *counts))
        return sent

    # ---- Seeing what is up, and writing the tables to match.

    def _boot_the_reset(self) -> Steps[list[CardBooted | CardDidNotBoot]]:
        """Boot each card out of the fabric that waits for its host to.

        By now everything goes round it. A card whose every link the manager
        holds down is left alone, and one that does not boot is not missed:
        the others have the fabric meanwhile, and the next `mend` tries it
        again.
        """
        if self._let_go:
            return []
        out = {
            number: card
            for number, card in enumerate(self._cards)
            if number not in self._in and not self._is_held_out(number)
        }
        tried = yield from boot_those_that_wait(out)
        # A card that did not boot before and does not wait now was booted
        # by a program that uses it.
        came_back = {each.card for each in tried} | (
            self._did_not_boot.keys() & out.keys()
        )
        self._did_not_boot = refusals(tried)
        self._missing = (self._missing | came_back) - self._did_not_boot.keys()
        return tried

    def _take_stock(
        self, reset: Collection[Link] = ()
    ) -> Steps[list[GridEvent]]:
        """Look at every link, and write every table that no longer fits.

        `reset` are the links the manager has just reset, whose change is
        its own doing. A card with no ID or table that a way now leads to
        is given both. Returns what it saw and did.
        """
        seen = yield from self._look()
        events: list[GridEvent] = [TableLost(card) for card in seen.were_reset]
        events.extend(CpuStartedAgain(card) for card in seen.started_again)
        for card in (*seen.were_reset, *seen.started_again):
            self._in.discard(card)
            self._tables[card] = {}
        for link in self._shape.links():
            events.extend(self._what_became_of(link, seen, link in reset))
        lost = self._up - seen.up
        self._up = seen.up
        self._used |= seen.up
        if lost or seen.were_reset or seen.started_again:
            events.append((yield from self._mark_ready(False)))
        for card in self._newcomers():
            # Its links may be up, and nothing behind them to be asked.
            if (yield from self._waits(card)):
                continue
            events.append((yield from self._bring_in(card)))
        events.extend((yield from self._write_the_tables()))
        yield from self._write_the_marks()
        return events

    def _what_became_of(
        self, link: Link, seen: _Seen, was_reset: bool
    ) -> list[GridEvent]:
        """What there is to say of `link`, if anything, by a look at it."""
        card, neighbour = link
        is_up, was_up = link in seen.up, link in self._up
        if was_reset:
            return [LinkReset(card, neighbour, trained_again=is_up)]
        if was_up and (not is_up or link in seen.changed):
            went = LinkWentDown(
                card,
                self._ports[card][neighbour],
                came_up_again=is_up,
                neighbour=neighbour,
            )
            kept = link in self._held and not is_up
            return [went, LinkKeptDown(card, neighbour)] if kept else [went]
        if is_up and not was_up:
            port = self._ports[card][neighbour]
            return [LinkCameUp(card, port, neighbour=neighbour)]
        return []

    def _newcomers(self) -> list[int]:
        """The cards that have no ID and table yet, and have a way to them."""
        if len(self._in) == self._shape.cards:
            return []
        everyone = range(self._shape.cards)
        joined = main_piece(tables(self._shape, self._up), everyone)
        # A card alone has no link up, and its firmware may not be running:
        # to give it an ID would be to wait for it.
        return sorted(joined - self._in) if len(joined) > 1 else []

    def _bring_in(self, card: int) -> Steps[IdGiven | IdLeft]:
        """Give `card` its accelerator ID, and its table's entry for itself.

        The rest of its table is written with the others'. With the cards
        let go, the ID is left to the program that has the card.

        A link of its that the manager holds down is held at its end again:
        a reset has let it go.
        """
        # 💡 In this order: were the card reset between the two, or after,
        # its table would be empty, which is how the next look knows.
        yield from self._write_route(card, card, _OWN_PORT)
        if not self._let_go:
            yield from self._cards[card].assign_id(self._ids[card])
        for neighbour, port in self._ports[card].items():
            if link_between(card, neighbour) in self._held:
                yield from hold_link_down(self._forwarders[card], port)
        self._in.add(card)
        self._expected.add(card)
        brought_in = IdLeft if self._let_go else IdGiven
        return brought_in(card, self._ids[card])

    def _write_the_tables(self) -> Steps[list[GridEvent]]:
        """Have every table be the rule's for the links that are up.

        Only the entries that are not already are written, those nearest to
        where they lead first. 💡 So each new entry leads to a card whose
        own is right by then, and while a way that worked is changed for a
        better one, no access is refused or goes round in a ring: the cards
        may be at work.
        """
        usable = {link for link in self._up if self._in.issuperset(link)}
        made = tables(self._shape, usable)
        changed = [
            (card, to)
            for card, table in enumerate(made)
            for to in range(self._shape.cards)
            if table.get(to) != self._tables[card].get(to)
        ]
        for card, to in sorted(
            changed, key=lambda entry: links_away(made, *entry)
        ):
            neighbour = made[card].get(to)
            port = None if neighbour is None else self._ports[card][neighbour]
            yield from self._write_route(card, to, port)
        self._tables = made
        ways: dict[int, list[tuple[int, int | None]]] = {}
        for card, to in changed:
            ways.setdefault(card, []).append((to, made[card].get(to)))
        events: list[GridEvent] = [
            TableChanged(card, tuple(new)) for card, new in ways.items()
        ]
        reached = main_piece(made, self._in)
        events.extend(
            CardTakenOut(card) for card in sorted(self._reached - reached)
        )
        self._reached = reached
        self._missing = frozenset(
            card
            for card in self._expected - reached
            if not self._is_held_out(card) and card not in self._did_not_boot
        )
        return events

    def _write_route(self, card: int, to: int, port: int | None) -> Steps[None]:
        """Have what is for card `to` leave `card`'s forwarder by `port`.

        With None, the forwarder refuses it.
        """
        forwarder = self._forwarders[card]
        yield from forwarder.write(scale_up_forwarder.ROUTE_ID, self._ids[to])
        yield from forwarder.write(
            scale_up_forwarder.ROUTE,
            0 if port is None else port | scale_up_forwarder.ROUTE_VALID,
        )

    # ---- What is down.

    def _is_out(self, link: Link) -> bool:
        """Whether `link` is down, and not by the manager's own hold."""
        return link not in self._up and link not in self._held

    def _is_held_out(self, card: int) -> bool:
        """Whether the manager itself holds down every link `card` has."""
        return all(
            link_between(card, neighbour) in self._held
            for neighbour in self._shape.neighbours(card)
        )

    def _stayed_down(self, link: Link) -> LinkStayedDown:
        card, neighbour = link
        return LinkStayedDown(
            card, self._ports[card][neighbour], neighbour=neighbour
        )

    def _keep_down(self, link: Link) -> Steps[bool]:
        """Hold `link`, which is down, at both ends: whether it was done.

        Not if a card at an end of it has been reset since the look: the
        link went with the card, and comes up with it.
        """
        for card in link:
            if (yield from self._was_reset(card)):
                return False
        self._held.add(link)
        for end in self._ends(link):
            yield from hold_link_down(*end)
        return True

    def _reset(self, link: Link) -> Steps[None]:
        """Take a link down at both ends, and let it up again at both.

        Whichever of them held it down, and whoever had it do so, neither
        does now.
        """
        for end in self._ends(link):
            yield from hold_link_down(*end)
        for end in self._ends(link):
            yield from let_link_up(*end)

    def _ends(self, link: Link) -> list[tuple[FabricRegisters, int]]:
        """The forwarder at each end of `link`, and the port it is on."""
        return [
            (self._forwarders[near], self._ports[near][far])
            for near, far in (link, link[::-1])
        ]

    def _refuse_a_link_there_is_not(self, link: Link) -> None:
        card, neighbour = link
        if (
            neighbour not in self._ports[card]
            or card not in self._ports[neighbour]
        ):
            raise ValueError(
                f"The fabric manager knows of no link between cards {card} "
                f"and {neighbour}. Name two cards of one row or of one "
                "column, once the fabric has been brought up."
            )

    def _raise_that_they_are_down(
        self, down: Sequence[Link], timeout: int
    ) -> None:
        named = _the_first_of(
            [f"card {card} to card {neighbour}" for card, neighbour in down]
        )
        raise TimeoutError(
            f"These links of the grid did not come up within "
            f"{timeout // ms(1)} ms: {named}. Is each card joined to every "
            "card of its row and of its column, and its firmware running?"
        )

    # ---- Reading the forwarders.

    def _wait_for(
        self, links: Iterable[Link], timeout: int
    ) -> Steps[list[Link]]:
        """Wait for `links` to be up, for no longer than `timeout`.

        Returns those that are still down.
        """
        down = list(links)

        def they_are_up() -> Steps[bool]:
            # A link that is up is not looked at again: a grid has many.
            nonlocal down
            up = yield from self._up_among(
                {card for link in down for card in link}
            )
            down = [link for link in down if link not in up]
            return not down

        yield from look_until(they_are_up, timeout=timeout)
        return down

    def _look(self) -> Steps[_Seen]:
        """How every link is, and what has changed since the last look.

        It clears what says that a link has.
        """
        were_reset, started_again = [], []
        up_at, changed = set(), set()
        for card in range(self._shape.cards):
            # The table first: what a reset card's links are then said to be
            # is what they are since.
            if card in self._in and (yield from self._was_reset(card)):
                were_reset.append(card)
            elif card in self._in and (yield from self._waits(card)):
                started_again.append(card)
            statuses = yield from self._statuses(card)
            for neighbour, status in statuses.items():
                if status & scale_up_forwarder.PORT_STATUS_UP:
                    up_at.add((card, neighbour))
                if status & scale_up_forwarder.PORT_STATUS_CHANGED:
                    changed.add(link_between(card, neighbour))
                    yield from self._forwarders[card].write(
                        scale_up_forwarder.PORT_STATUS
                        + self._ports[card][neighbour] * WORD.size,
                        scale_up_forwarder.PORT_STATUS_CHANGED,
                    )
        return _Seen(
            were_reset,
            started_again,
            _at_both_ends(up_at) - self._held,
            frozenset(changed),
        )

    def _was_reset(self, card: int) -> Steps[bool]:
        """Whether `card`, which had its table, has lost it: it was reset.

        💡 The forwarder says so at once, whatever the card's firmware is
        doing. To ask the card for its ID would be to wait for it to start.
        """
        forwarder = self._forwarders[card]
        yield from forwarder.write(scale_up_forwarder.ROUTE_ID, self._ids[card])
        route = yield from forwarder.read(scale_up_forwarder.ROUTE)
        return not route & scale_up_forwarder.ROUTE_VALID

    def _waits(self, card: int) -> Steps[bool]:
        """Whether `card` waits for its host to boot it, as far as is known.

        With the cards let go it is for the programs that have them to see.
        """
        if self._let_go:
            return False
        return (yield from waits_to_be_booted(self._cards[card]))

    def _up_among(self, cards: Collection[int]) -> Steps[frozenset[Link]]:
        """The links between any two of `cards` that are up, at both ends."""
        up_at = set()
        for card in cards:
            statuses = yield from self._statuses(card)
            for neighbour, status in statuses.items():
                if status & scale_up_forwarder.PORT_STATUS_UP:
                    up_at.add((card, neighbour))
        return _at_both_ends(up_at)

    def _any_has_changed(self) -> Steps[bool]:
        """Whether a forwarder says any of its links has changed."""
        for card in range(self._shape.cards):
            for status in (yield from self._statuses(card)).values():
                if status & scale_up_forwarder.PORT_STATUS_CHANGED:
                    return True
        return False

    def _statuses(self, card: int) -> Steps[dict[int, int]]:
        """How each of `card`'s links is, by neighbour, as its forwarder says.

        Only those that have come up at some time: until one has, nothing
        says which neighbour is on its port.
        """
        on_port = {port: far for far, port in self._ports[card].items()}
        statuses = {}
        count = yield from self._forwarders[card].read(scale_up_forwarder.PORTS)
        for port in range(_OWN_PORT + 1, count):
            status = yield from self._of_port(
                card, scale_up_forwarder.PORT_STATUS, port
            )
            if port not in on_port:
                if not status:
                    continue
                serial = yield from self._of_port(
                    card, scale_up_forwarder.PORT_FAR_END, port
                )
                # Had the card been reset since, it would have said nobody.
                if not (
                    yield from self._of_port(
                        card, scale_up_forwarder.PORT_STATUS, port
                    )
                ):
                    continue
                on_port[port] = self._neighbour_with(serial, card)
                self._ports[card][on_port[port]] = port
            statuses[on_port[port]] = status
        return statuses

    def _neighbour_with(self, serial: int, card: int) -> int:
        """The neighbour of `card` with that serial number.

        Raises ValueError if it is a card that should not be linked to it.
        """
        far = self._number_of.get(serial)
        if far is not None and far in self._shape.neighbours(card):
            return far
        who = (
            f"a card with serial number {serial}, which is not one the "
            "manager was given"
            if far is None
            else f"card {far}, at {self._place(far)}"
        )
        raise ValueError(
            f"The links are not a grid's with {self._shape.columns} cards to "
            f"a row: card {card}, at {self._place(card)}, is linked to "
            f"{who}. A card of a grid is linked to the cards of its row and "
            "of its column alone. Give the manager the cards row by row, and "
            "check how many are in a row."
        )

    def _place(self, card: int) -> str:
        """Where `card` is on the grid, in words."""
        return f"row {self._shape.row(card)}, column {self._shape.column(card)}"

    def _of_port(self, card: int, registers: int, port: int) -> Steps[int]:
        """`port`'s of the per-port `registers` of `card`'s forwarder."""
        return (
            yield from self._forwarders[card].read(registers + port * WORD.size)
        )


def _at_both_ends(up_at: Collection[tuple[int, int]]) -> frozenset[Link]:
    """The links that are up at both ends.

    `up_at` has a card and a neighbour for each end that says it is. 💡 The
    two may disagree for a moment, as when one card was reset and the other
    has not heard.
    """
    return frozenset(
        (one, other)
        for one, other in up_at
        if one < other and (other, one) in up_at
    )
