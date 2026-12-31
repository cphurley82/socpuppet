"""🧵 Where test_accelerator_activations.py's users have their card: a scripted
host.

The card is of each kind there is (card_kinds.py). In the QEMU guest a module
of the same name takes this one's place, activations_play_in_a_guest.py, and the
card there is behind its Linux driver.
"""

from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import CARD_KINDS, ZEPHYR, programs_of
from engines_at_work import EnginesAtWork
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)

#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one.
LONG_ENOUGH = sp.ms(1)
#: Where the host has the card's registers.
REGISTERS = card_registers(0)


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    card: sp.Card
    engines: EnginesAtWork
    #: Whether the card boots real firmware from its ROM at each reset, which
    #: takes many times longer than anything else a test has it do.
    slow_to_boot: bool

    def user(self, whose):
        """A user of the card, one of `USERS`."""
        if whose == "the card's":
            return self.card
        return (yield from self.card.open_channel())


@pytest.fixture(params=CARD_KINDS)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card that has two data channels and
    so many `engines`. Returns what they return."""
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(steps, *, engines=2):
        returned = []

        def host():
            card = yield from bring_up_the_card(images=images)
            engines_at_work = EnginesAtWork(board.card, board.platform)
            rig = Rig(card, engines_at_work, request.param == ZEPHYR)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host,
            firmware=programs.script,
            boot=programs.boot,
            channels=2,
            engines=engines,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(20))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run
