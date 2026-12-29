"""🐧 Where test_accelerator_users.py's users have their card in the QEMU guest.

It takes the place of users_play.py there. The card is behind its Linux
driver, and the runtime's `Card` has one of its data channels, so the card has
one more than a test asks for.
"""

import pytest

import socpuppet as sp
from socpuppet.accel import open_card
from socpuppet.boards.accelerator_card import DEVICE_ID
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.user_space import UserSpaceHost

#: Longer than the card takes to start a run it is sent, on the wall here.
LONG_ENOUGH = sp.ms(300)

(_ADDRESS,) = functions(device=DEVICE_ID)
_HOST = UserSpaceHost()
#: Where the host has the card's registers, mapped until the guest is done.
REGISTERS = _HOST.place(SysfsFunction(_ADDRESS))


@pytest.fixture
def play():
    """Plays `steps(card)`, the host's, to their end. Returns what they
    return. A test that is of another card than this one is not run here
    (tools/guest/run_the_users_tests.py)."""

    def run(steps):
        card = open_card("/dev/accel/accel0")
        try:
            return _HOST.carry_out(steps(card))
        finally:
            _HOST.carry_out(card.close())

    return run
