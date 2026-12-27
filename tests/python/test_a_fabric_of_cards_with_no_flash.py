"""🧵 A blade's cards boot from their host, and its fabric manager sees to it.

Four cards with no flash and the switch that joins them, in one kernel, and
the host's script: 🎭 stand-ins all. The host reads its cards' images afresh
at each boot, so what a card is booted with can go bad under it.

After each fault every card that is there reads a word of every other's
memory and writes one there, by the scale-up link: a fabric that is whole.
"""

import pytest

from bad_images import damaged
from cpu_with_a_watchdog import ACpuWithAWatchdog
from socpuppet import CardBootRefused, CardsDidNotBoot, FabricManager, s
from socpuppet.accelerator_host import reset_through_its_register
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


class TestABladeWithACardThatRefusesToBootAfterItsReset:
    def test_the_host_is_told_which_card_and_what_it_said(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = with_a_damaged_firmware()
            yield from blade.reset(UNLUCKY)
            with pytest.raises(CardsDidNotBoot) as failure:
                yield from blade.fabric.mend_until_whole()
            return failure.value

        failure = on_a_blade(steps)

        assert list(failure.errors) == [UNLUCKY]
        refusal = failure.errors[UNLUCKY]
        assert isinstance(refusal, CardBootRefused)
        assert "bad CRC" in refusal.boot_log
        assert f"card {UNLUCKY}" in str(failure)
        assert refusal.boot_log in str(failure)

    def test_the_others_go_on_without_it(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = with_a_damaged_firmware()
            yield from blade.reset(UNLUCKY)
            yield from blade.fabric.mend()
            return (
                yield from do_not_reach(
                    without(UNLUCKY, blade.cards), without(UNLUCKY, IDS)
                )
            )

        assert on_a_blade(steps) == []

    def test_once_the_host_s_image_is_mended_the_next_mend_brings_it_in(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = with_a_damaged_firmware()
            yield from blade.reset(UNLUCKY)
            yield from blade.fabric.mend()
            blade.images = scripted_images()
            yield from blade.fabric.mend_until_whole()
            return (yield from do_not_reach(blade.cards))

        assert on_a_blade(steps) == []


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

    def reset(self, number):
        """The fault: card `number` is reset behind the runtime's back."""
        yield from reset_through_its_register(card_registers(number))

    def bite(self, number):
        """The fault: the watchdog of card `number`'s CPU bites it."""
        yield from self._cpus[number].bitten(card_registers(number))


def with_a_damaged_firmware():
    """What the host has once its file of the cards' firmware is damaged."""
    good = scripted_images()
    return good._replace(firmware=damaged(good.firmware))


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


def without(number, each):
    """`each` card's, but card `number`'s."""
    return [one for card, one in enumerate(each) if card != number]


def do_not_reach(cards, ids=IDS):
    """The pairs of `cards`, by place, whose first does not reach the other
    by the scale-up link."""
    loaded = yield from load_every_pair(cards, ids)
    return (yield from pairs_that_do_not_reach(cards, ids, loaded))
