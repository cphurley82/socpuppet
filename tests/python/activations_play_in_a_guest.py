"""🐧 Where test_accelerator_activations.py's users have their card in the QEMU
guest.

It takes the place of activations_play.py there. The card is behind its Linux
driver, and the runtime's `Card` has one of its data channels, so the card has
one more than a test asks for.
"""

from typing import NamedTuple

import pytest

import socpuppet as sp
import users_play
from socpuppet.accel import open_card

LONG_ENOUGH = users_play.LONG_ENOUGH
REGISTERS = users_play.REGISTERS


class NoDebugger:
    """What EnginesAtWork (engines_at_work.py) is where the simulation is: it
    looks into the card as a debugger does, and here is only its host."""

    def __getattr__(self, name):
        pytest.skip("it looks into the card as a debugger does")


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    card: sp.Card
    engines: NoDebugger

    def user(self, whose):
        """A user of the card, itself or one with a file of its own."""
        if whose == "the card's":
            return self.card
        return (yield from self.card.open_channel())


@pytest.fixture
def on_a_card():
    """Runs `steps(rig)` with the guest's card, if it has so many `engines`.
    Returns what they return."""

    def run(steps, *, engines=2):
        card = open_card("/dev/accel/accel0")
        try:
            has = users_play.HOST.carry_out(card.identify()).engines
            if has != engines:
                pytest.skip(f"it is of a card of {engines}, and here is {has}")
            return users_play.HOST.carry_out(steps(Rig(card, NoDebugger())))
        finally:
            users_play.HOST.carry_out(card.close())

    return run
