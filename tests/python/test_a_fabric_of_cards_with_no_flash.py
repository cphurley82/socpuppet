"""🧵 A blade's cards boot from their host, and its fabric manager sees to it.

Four cards with no flash and the switch that joins them, in one kernel, and
the host's script: 🎭 stand-ins all. The host reads its cards' images afresh
at each boot, so what a card is booted with can go bad under it.

After each fault every card that is there reads a word of every other's
memory and writes one there, by the scale-up link: a fabric that is whole.
"""

import pytest

from cpu_with_a_watchdog import ACpuWithAWatchdog
from socpuppet import FabricManager, s
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_images,
    wait_for_an_interrupt,
)
from socpuppet.boards.blade import CARDS, IDS
from socpuppet.boards.boot import from_host
from socpuppet.boards.grid import load_every_pair, pairs_that_do_not_reach
from socpuppet.fabric_manager import CardBooted, FabricMarked

pytestmark = pytest.mark.platform

#: The card something happens to.
UNLUCKY = 2


class TestABladeWithACardWhoseCpuStartsAgainByItself:
    def test_it_is_booted_again_and_reaches_every_other(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            yield from blade.bite(UNLUCKY)
            said = yield from blade.fabric.mend_until_whole()
            return said, (yield from do_not_reach(blade.cards))

        said, unreached = on_a_blade(steps)

        assert CardBooted(UNLUCKY) in said
        assert said[-1] == FabricMarked(ready=True)
        assert unreached == []


class ABlade:
    """🎭 What a host's script has of the blade: its cards, opened, and their
    fabric manager, which has not brought the fabric up."""

    def __init__(self, cpus):
        self._cpus = cpus
        #: What the host has to boot a card with, by now.
        self.images = scripted_images()

    def open(self):
        self.cards = yield from bring_up_the_cards(images=lambda: self.images)
        switch = yield from bring_up_the_switch()
        self.fabric = FabricManager(
            switch, self.cards, interrupt=wait_for_an_interrupt
        )

    def bite(self, number):
        """The fault: the watchdog of card `number`'s CPU bites it."""
        yield from self._cpus[number].bitten(card_registers(number))


def on_a_blade(steps):
    """Plays `steps`, the host's, given `ABlade`. Returns what they return."""
    returned = []
    cpus = [ACpuWithAWatchdog() for _ in range(CARDS)]
    blade = ABlade(cpus)

    def host():
        yield from blade.open()
        returned.append((yield from steps(blade)))

    board = accelerator(
        host=host,
        cards=CARDS,
        scale_up=True,
        firmware=[cpu.script for cpu in cpus],
        boot=from_host,
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=s(60))
    assert returned, "The host's script did not get to its end."
    return returned[0]


def do_not_reach(cards, ids=IDS):
    """The pairs of `cards`, by place, whose first does not reach the other
    by the scale-up link."""
    loaded = yield from load_every_pair(cards, ids)
    return (yield from pairs_that_do_not_reach(cards, ids, loaded))
