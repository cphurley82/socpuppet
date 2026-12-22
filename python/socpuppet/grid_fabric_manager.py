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
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from socpuppet.accelerator_host import Card
from socpuppet.accelerator_messages import WORD
from socpuppet.fabric_manager import (
    FabricRegisters,
    MappedFabricRegisters,
    refuse_unless_one_id_each,
)
from socpuppet.ops import Steps, read32, wait
from socpuppet.regs import accelerator_rings, scale_up_forwarder
from socpuppet.time import ms, us

#: How long the manager waits between looks at the links.
_A_MOMENT = us(100)
#: How many links an error names, of those that are down.
_MOST_NAMED = 8
#: A forwarder's port 0 is its own card's.
_OWN_PORT = 0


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


class GridFabricManager:
    """🧵 Makes the scale-up fabric of `cards`, joined in rows and columns.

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
    program that uses the link (`FabricNotReady`).
    """

    def __init__(
        self,
        forwarders: Sequence[FabricRegisters],
        cards: Sequence[Card],
        *,
        columns: int,
    ) -> None:
        if len(cards) % columns:
            raise ValueError(
                f"The grid's fabric manager was given {len(cards)} cards in "
                f"rows of {columns}, and the last row is not full. Give it "
                "every card, row by row, and how many are in a row."
            )
        self._forwarders = tuple(forwarders)
        self._cards = tuple(cards)
        self._columns = columns
        #: Each card's neighbours, by their places in `cards`.
        self._neighbours = [
            self._sharing_a_row_or_column(card) for card in range(len(cards))
        ]
        #: Which port of each card's forwarder each neighbour is on, by the
        #: neighbour's place in `cards`: found by `bring_up`.
        self._ports: list[dict[int, int]] = []
        self._ready = False
        for card in self._cards:
            card.fabric = self

    @property
    def columns(self) -> int:
        """How many cards are in a row: what a `Communicator` is to know."""
        return self._columns

    def bring_up(
        self, ids: Sequence[int], *, timeout: int = ms(100)
    ) -> Steps[None]:
        """Make the fabric: the cards' IDs are `ids`, in the cards' order.

        Waits for every link, finds out which port each neighbour is on,
        gives each card its accelerator ID and writes each its table.

        ⚠️ Raises ValueError unless `ids` has one ID for each card and no
        ID twice, and if a link joins two cards that share neither a row
        nor a column. Raises TimeoutError, naming the cards at its ends, if
        a link is not up within `timeout` of simulated time.
        """
        refuse_unless_one_id_each(ids, self._cards)
        number_of = {}
        for number, card in enumerate(self._cards):
            number_of[(yield from card.identify()).serial_number] = number
        self._ports = yield from self._wait_for_links(number_of, timeout)
        for number, card in enumerate(self._cards):
            yield from card.assign_id(ids[number])
            yield from self._write_table(number, ids)
        self._ready = True

    def ready(self) -> Steps[bool]:
        """Whether `bring_up` has made the fabric.

        💡 A blade's switch has a register that says so, which any program
        on the host can read. A grid has no one place for such a mark, so
        the manager remembers it, for the cards of its own program.
        """
        yield from ()
        return self._ready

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

    def _sharing_a_row_or_column(self, card: int) -> frozenset[int]:
        """The cards that share `card`'s row or its column."""
        return frozenset(
            other
            for other in range(len(self._cards))
            if other != card
            and (
                self._row(other) == self._row(card)
                or self._column(other) == self._column(card)
            )
        )

    def _row(self, card: int) -> int:
        return card // self._columns

    def _column(self, card: int) -> int:
        return card % self._columns

    def _next_on_the_way(self, card: int, to: int) -> int:
        """Which neighbour of `card` what is for `to` goes to next.

        Along the row first: to the card of this row in `to`'s column,
        unless this is that card, and then down the column to `to`.
        """
        if self._column(card) == self._column(to):
            return to
        return self._row(card) * self._columns + self._column(to)

    def _write_table(self, card: int, ids: Sequence[int]) -> Steps[None]:
        """Write `card`'s table: the port each card's ID leaves by."""
        forwarder = self._forwarders[card]
        for to, id_ in enumerate(ids):
            port = (
                _OWN_PORT
                if to == card
                else self._ports[card][self._next_on_the_way(card, to)]
            )
            yield from forwarder.write(scale_up_forwarder.ROUTE_ID, id_)
            yield from forwarder.write(
                scale_up_forwarder.ROUTE, port | scale_up_forwarder.ROUTE_VALID
            )

    def _wait_for_links(
        self, number_of: dict[int, int], timeout: int
    ) -> Steps[list[dict[int, int]]]:
        """Each card's neighbours' ports, once every link of the grid is up.

        `number_of` has each card's place in `cards` by its serial number.
        """
        waited = 0
        while True:
            ports = []
            for card in range(len(self._cards)):
                ports.append((yield from self._look(card, number_of)))
            # A link is one, whichever of its ends says it is down.
            down = sorted(
                {
                    (min(card, neighbour), max(card, neighbour))
                    for card in range(len(self._cards))
                    for neighbour in self._neighbours[card]
                    if neighbour not in ports[card]
                }
            )
            if not down:
                return ports
            if waited >= timeout:
                named = ", ".join(
                    f"card {card} to card {neighbour}"
                    for card, neighbour in down[:_MOST_NAMED]
                )
                if len(down) > _MOST_NAMED:
                    named += f" and {len(down) - _MOST_NAMED} more"
                raise TimeoutError(
                    f"These links of the grid did not come up within "
                    f"{timeout // ms(1)} ms: {named}. Is each card joined "
                    "to every card of its row and of its column, and its "
                    "firmware running?"
                )
            yield wait(_A_MOMENT)
            waited += _A_MOMENT

    def _look(
        self, card: int, number_of: dict[int, int]
    ) -> Steps[dict[int, int]]:
        """Which port each neighbour of `card` whose link is up is on."""
        ports = {}
        count = yield from self._forwarders[card].read(scale_up_forwarder.PORTS)
        for port in range(_OWN_PORT + 1, count):
            status = yield from self._of_port(
                card, scale_up_forwarder.PORT_STATUS, port
            )
            if not status & scale_up_forwarder.PORT_STATUS_UP:
                continue
            serial = yield from self._of_port(
                card, scale_up_forwarder.PORT_FAR_END, port
            )
            far = number_of.get(serial)
            if far is None or far not in self._neighbours[card]:
                who = (
                    f"a card with serial number {serial}, which is not one "
                    "the manager was given"
                    if far is None
                    else f"card {far}, at {self._place(far)}"
                )
                raise ValueError(
                    f"The links are not a grid's with {self._columns} cards "
                    f"to a row: card {card}, at {self._place(card)}, is "
                    f"linked to {who}. A card of a grid is linked to the "
                    "cards of its row and of its column alone. Give the "
                    "manager the cards row by row, and check how many are "
                    "in a row."
                )
            ports[far] = port
        return ports

    def _place(self, card: int) -> str:
        """Where `card` is on the grid, in words."""
        return f"row {self._row(card)}, column {self._column(card)}"

    def _of_port(self, card: int, registers: int, port: int) -> Steps[int]:
        """`port`'s of the per-port `registers` of `card`'s forwarder."""
        return (
            yield from self._forwarders[card].read(registers + port * WORD.size)
        )
