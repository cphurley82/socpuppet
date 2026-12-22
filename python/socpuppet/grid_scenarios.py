"""🧵 What goes wrong on the grid, done to it by its head node.

The grid's own of `socpuppet.blade_scenarios.Faults`: behind the back of the
fabric manager, which is told nothing and has to find out
(docs/grid.md#when-things-go-wrong).
"""

from __future__ import annotations

from collections.abc import Sequence

from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.fabric_manager import FabricRegisters
from socpuppet.grid_fabric_manager import hold_link_down, let_link_up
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
