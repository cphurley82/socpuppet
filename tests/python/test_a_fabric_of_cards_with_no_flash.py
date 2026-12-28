"""🧵 Cards boot from their host, and their fabric's manager sees to it.

Four cards with no flash, on a blade's switch or in a grid of 2 by 2, in one
kernel, and the host's script: 🎭 stand-ins all. The host reads its cards'
images afresh at each boot, so what a card is booted with can go bad under
it.

After each fault every card that is there reads a word of every other's
memory and writes one there, by the scale-up link: a fabric that is whole.
"""

import pytest

from bad_images import with_a_damaged_firmware
from cpu_with_a_watchdog import ACpuWithAWatchdog
from socpuppet import (
    CardsDidNotBoot,
    FabricManager,
    run_on_cores,
    s,
    us,
    wait,
)
from socpuppet.accelerator_boot import images_in
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_images,
    wait_for_an_interrupt,
)
from socpuppet.boards.accelerator_card import CardPrograms
from socpuppet.boards.blade import CARDS, IDS
from socpuppet.boards.boot import from_host
from socpuppet.boards.grid import (
    grid,
    load_every_pair,
    pairs_that_do_not_reach,
)
from socpuppet.boards.scripted_host import WINDOWS_FOR_EVERY_BUS
from socpuppet.fabric_manager import (
    CardBooted,
    CardDidNotBoot,
    CardTakenOut,
    FabricMarked,
)

pytestmark = pytest.mark.platform

#: The card something happens to.
UNLUCKY = 2

#: How much simulated time a script is given before it is called stuck: far
#: more than any here takes, which is some milliseconds.
STUCK = s(60)


class TestABladeWithACardWhoseCpuStartsAgainByItself:
    def test_it_is_booted_again_and_reaches_every_other(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            yield from blade.bite(UNLUCKY)
            said = yield from blade.fabric.mend_until_whole()
            return said, (yield from do_not_reach(blade.cards))

        said, unreached = on_a_blade(steps)

        assert CardBooted(UNLUCKY) in said
        assert unreached == []

    def test_it_is_said_to_be_in_its_rom_and_not_to_have_lost_its_id(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            yield from blade.bite(UNLUCKY)
            return (yield from blade.fabric.mend_until_whole())

        said = " / ".join(str(event) for event in on_a_blade(steps))

        assert f"saw card {UNLUCKY} back in its ROM" in said
        assert "lose its ID" not in said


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
        assert "bad CRC" in refusal.boot_log
        assert f"card {UNLUCKY}" in str(failure)
        assert refusal.boot_log in str(failure)

    def test_the_host_is_told_what_the_mend_saw_and_did(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = with_a_damaged_firmware()
            yield from blade.reset(UNLUCKY)
            with pytest.raises(CardsDidNotBoot) as failure:
                yield from blade.fabric.mend_until_whole()
            return failure.value.events

        events = on_a_blade(steps)

        assert CardTakenOut(UNLUCKY) in events
        assert events[-1] == FabricMarked(ready=True)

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

    def test_held_out_on_purpose_it_is_no_longer_what_is_wrong(self):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            port = yield from the_port_that_goes_down(
                blade.fabric, lambda: blade.reset(UNLUCKY)
            )
            blade.images = with_a_damaged_firmware()
            yield from blade.fabric.mend()
            yield from blade.fabric.hold_down(port)
            yield from blade.fabric.mend_until_whole()
            return (
                yield from do_not_reach(
                    without(UNLUCKY, blade.cards), without(UNLUCKY, IDS)
                )
            )

        assert on_a_blade(steps) == []


class TestABladeWhoseHostCannotReadItsImagesAfterACardsReset:
    def test_the_host_is_told_of_the_card_and_the_others_go_on(self, tmp_path):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = images_in(tmp_path)
            yield from blade.reset(UNLUCKY)
            with pytest.raises(CardsDidNotBoot) as failure:
                yield from blade.fabric.mend_until_whole()
            return failure.value, (
                yield from do_not_reach(
                    without(UNLUCKY, blade.cards), without(UNLUCKY, IDS)
                )
            )

        failure, unreached = on_a_blade(steps)

        assert list(failure.errors) == [UNLUCKY]
        assert str(tmp_path) in str(failure)
        assert unreached == []


class TestABladeWhoseHostCannotReadItsImagesAfterACpuStartsAgainByItself:
    # Nothing resets the card, so its link stays up, with only its ROM there.
    def test_the_card_is_left_out_and_the_others_go_on(self, tmp_path):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = images_in(tmp_path)
            yield from blade.bite(UNLUCKY)
            said = yield from blade.fabric.mend()
            return said, (
                yield from do_not_reach(
                    without(UNLUCKY, blade.cards), without(UNLUCKY, IDS)
                )
            )

        said, unreached = on_a_blade(steps)

        assert [
            each.card for each in said if isinstance(each, CardDidNotBoot)
        ] == [UNLUCKY]
        assert said[-1] == FabricMarked(ready=True)
        assert unreached == []

    def test_it_is_brought_in_once_they_are_there(self, tmp_path):
        def steps(blade):
            yield from blade.fabric.bring_up(IDS)
            blade.images = images_in(tmp_path)
            yield from blade.bite(UNLUCKY)
            yield from blade.fabric.mend()
            scripted_images().write_to(tmp_path)
            yield from blade.fabric.mend_until_whole()
            return (yield from do_not_reach(blade.cards))

        assert on_a_blade(steps) == []


class TestAGridWithAChipWhoseCpuStartsAgainByItself:
    def test_it_is_booted_again_and_reaches_every_other(self, on_a_grid):
        def steps(grid):
            yield from grid.bite(UNLUCKY)
            yield from grid.fabric.mend_until_whole()
            return (yield from do_not_reach(grid.cards, grid.ids))

        assert on_a_grid(steps) == []


class TestAGridWithAChipThatRefusesToBootAfterItsReset:
    def test_the_host_is_told_which_and_the_others_reach_each_other(
        self, on_a_grid
    ):
        def steps(grid):
            grid.images = with_a_damaged_firmware()
            yield from grid.reset(UNLUCKY)
            with pytest.raises(CardsDidNotBoot) as failure:
                yield from grid.fabric.mend_until_whole()
            return failure.value, (
                yield from do_not_reach(
                    without(UNLUCKY, grid.cards), without(UNLUCKY, grid.ids)
                )
            )

        failure, unreached = on_a_grid(steps)

        assert list(failure.errors) == [UNLUCKY]
        assert "bad CRC" in failure.errors[UNLUCKY].boot_log
        assert unreached == []

    def test_booted_since_by_a_program_that_uses_it_it_is_brought_in(
        self, on_a_grid
    ):
        def steps(grid):
            grid.images = with_a_damaged_firmware()
            yield from grid.reset(UNLUCKY)
            yield from grid.fabric.mend()
            grid.images = scripted_images()
            yield from grid.cards[UNLUCKY].recover()
            yield from grid.fabric.mend_until_whole()
            return (yield from do_not_reach(grid.cards, grid.ids))

        assert on_a_grid(steps) == []


class ABlade:
    """🎭 What a host's script has of the blade: its cards, opened, and their
    fabric manager, which has not brought the fabric up."""

    def __init__(self, cpus):
        self._cpus = cpus
        #: What the host has to boot a card with, by now.
        self.images = scripted_images()

    def open(self):
        self.cards = yield from bring_up_the_cards(images=self._newest)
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

    def _newest(self):
        """What the host reads as it boots a card: `images`, or what they
        are by now if they are a function."""
        return self.images() if callable(self.images) else self.images


def the_port_that_goes_down(fabric, fault):
    """Steps that carry out `fault`, and find which port's link it takes
    down."""
    before = yield from fabric.links()
    yield from fault()
    after = before
    while after == before:
        yield wait(us(1))
        after = yield from fabric.links()
    return next(
        port for port, up in enumerate(before) if up and not after[port]
    )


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
    board.platform.run_until(lambda: bool(returned), timeout=STUCK)
    assert returned, "The host's script did not get to its end."
    return returned[0]


def without(number, each):
    """`each` card's, but card `number`'s."""
    return [one for card, one in enumerate(each) if card != number]


class AGrid:
    """🎭 What the head node's script has of a grid of 2 by 2, whose fabric
    is up."""

    def __init__(self):
        self.cpus = []
        #: What the head node has to boot a chip with, by now.
        self.images = scripted_images()

    def reset(self, number):
        """The fault: chip `number` is reset behind the runtime's back."""
        yield from reset_through_its_register(self._registers(number))

    def bite(self, number):
        """The fault: the watchdog of chip `number`'s CPU bites it."""
        yield from self.cpus[number].bitten(self._registers(number))

    def _registers(self, number):
        return card_registers(number, window=WINDOWS_FOR_EVERY_BUS.memory)


@pytest.fixture
def on_a_grid(monkeypatch):
    """Plays steps, the head node's, given `AGrid`, and returns what they
    return. The board is the real one (`socpuppet.boards.grid`), but for its
    chips' CPUs, which have watchdogs, and for its images, the show's."""
    show = AGrid()
    returned = []

    class Programs(CardPrograms):
        @property
        def script(self):
            show.cpus.append(ACpuWithAWatchdog())
            return show.cpus[-1].script

        def images(self):
            return lambda: show.images

    monkeypatch.setattr("socpuppet.boards.grid.CardPrograms", Programs)

    def play(steps):
        def head_node(cards, fabric, ids):
            show.cards, show.fabric, show.ids = cards, fabric, ids
            yield from fabric.bring_up(ids)
            returned.append((yield from steps(show)))

        monkeypatch.setitem(HEAD_NODE, "script", head_node)
        run_on_cores(
            a_grid, cores=1, until=lambda _: bool(returned), timeout=STUCK
        )
        assert returned, "The head node's script did not get to its end."
        return returned[0]

    return play


#: What the head node of `a_grid` runs, its "script". 💡 A board that is
#: placed is a module's own function, and is given nothing but JSON.
HEAD_NODE = {}


def a_grid(board):
    grid(board, rows=2, columns=2, boots_from_host=True, **HEAD_NODE)


def do_not_reach(cards, ids=IDS):
    """The pairs of `cards`, by place, whose first does not reach the other
    by the scale-up link."""
    loaded = yield from load_every_pair(cards, ids)
    return (yield from pairs_that_do_not_reach(cards, ids, loaded))
