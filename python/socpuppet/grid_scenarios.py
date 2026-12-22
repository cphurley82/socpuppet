"""🧵 What goes wrong on the grid, done to it by its head node.

`GridFaults` is the grid's own of `socpuppet.blade_scenarios.Faults`: behind
the back of the fabric manager, which is told nothing and has to find out
(docs/grid.md#when-things-go-wrong). `link_down` is a scenario of one of
them, the same steps on any head node: the scripted one of the simulation,
or Linux in a QEMU guest (tools/guest/mend_the_grid.py).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from socpuppet.accelerator_host import Card, reset_through_its_register
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.grid import load_every_pair, pairs_that_do_not_reach
from socpuppet.fabric_manager import FabricRegisters
from socpuppet.grid_fabric_manager import (
    GridFabricManager,
    hold_link_down,
    let_link_up,
)
from socpuppet.grid_routing import GridShape
from socpuppet.ops import Steps


class GridFaults:
    """🧵 What goes wrong on a grid, as a person at its head node would do it.

    A chip reset through its own register, and a scale-up link held down
    through the register of the forwarder at one end of it, which is as
    near as the model comes to a cable pulled out. `cards` is where the
    head node placed each chip's registers, by number, and `forwarders` has
    each one's forwarder.
    """

    def __init__(
        self, cards: Sequence[int], forwarders: Sequence[FabricRegisters]
    ) -> None:
        self._cards = tuple(cards)
        self._forwarders = tuple(forwarders)

    def reset_card(self, number: int) -> Steps[None]:
        """Reset card `number` through its register."""
        yield from reset_through_its_register(self._cards[number])

    def hold_down(self, card: int, port: int) -> Steps[None]:
        """Have `card`'s forwarder hold down the link on its `port`."""
        yield from hold_link_down(self._forwarders[card], port)

    def let_up(self, card: int, port: int) -> Steps[None]:
        """Have `card`'s forwarder let the link on its `port` up again."""
        yield from let_link_up(self._forwarders[card], port)


def link_down(
    cards: Sequence[Card],
    fabric: GridFabricManager,
    ids: Sequence[int],
    *,
    faults: GridFaults,
    say: Callable[[str], Steps[None]],
) -> Steps[None]:
    """🧵 The first two chips' link goes down, and the manager mends it.

    Then the manager holds the same link down itself, so that the detour
    stays, and lets it up. At each step every chip reads a word of every
    other's memory and writes one there, and `say` says how many pairs that
    reached and how often the link was used: not once, by the detour. It
    says what the manager saw and did, too. The fabric is not yet up.

    💡 A mend that finds a link down resets it, so the detour round a fault
    may be gone again before a chip has used it. A link that the manager
    holds down is left so.
    """
    first, second = 0, 1
    neighbours = GridShape(len(cards), fabric.columns).neighbours(first)
    port = neighbours.index(second) + 1

    def mend() -> Steps[None]:
        for event in (yield from fabric.mend()):
            yield from say(str(event))

    def used() -> Steps[int]:
        [accesses] = [
            sent.reads + sent.writes + sent.atomics
            for sent in (yield from fabric.traffic())
            if (sent.card, sent.neighbour) == (first, second)
        ]
        return accesses

    def try_every_pair(when: str) -> Steps[None]:
        before = yield from used()
        loaded = yield from load_every_pair(cards, ids)
        wrong = yield from pairs_that_do_not_reach(cards, ids, loaded)
        for handles in loaded:
            for card, handle in zip(cards, handles, strict=True):
                yield from card.unload(handle)
        pairs = len(cards) * (len(cards) - 1)
        yield from say(
            f"{when}: reached {pairs - len(wrong)} of {pairs} pairs, and "
            f"{card_name(first)} sent {card_name(second)} "
            f"{(yield from used()) - before} accesses"
        )

    yield from fabric.bring_up(ids)
    yield from try_every_pair("brought up")
    yield from say(
        f"fault: {card_name(first)}'s forwarder holds its link to "
        f"{card_name(second)} down"
    )
    yield from faults.hold_down(first, port)
    yield from mend()
    yield from try_every_pair("mended")
    yield from fabric.hold_down(first, second)
    yield from mend()
    yield from try_every_pair("held down")
    yield from fabric.let_up(first, second)
    yield from mend()
    yield from try_every_pair("let up")
