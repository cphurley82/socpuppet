"""🧵 Where test_accelerator_users.py's users have their card: a scripted host.

The card is of each kind there is (card_kinds.py). In the QEMU guest a module
of the same name takes this one's place, users_play_in_a_guest.py, and the
card there is behind its Linux driver.
"""

import pytest

import socpuppet as sp
from card_kinds import CARD_KINDS, programs_of
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.scripted_host import RAM_SIZE

#: Longer than the card takes to start a run it is sent.
LONG_ENOUGH = sp.ms(1)
#: Where the host has the card's registers.
REGISTERS = card_registers(0)


@pytest.fixture(params=CARD_KINDS)
def play(request, firmware):
    """Plays `steps(card)`, the host's, to their end, on a board whose card
    has so many data channels. The runtime has `memory_size` bytes of the
    host's memory. `with_a_clock`, the steps are given one too, a function that
    says the simulated time. Returns what the steps return."""
    # Some of the steps reset the card.
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(steps, *, channels=2, memory_size=RAM_SIZE, with_a_clock=False):
        returned = []

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=memory_size
            )
            clock = [lambda: board.platform.time] if with_a_clock else []
            returned.append((yield from steps(card, *clock)))

        board = accelerator(
            host=host,
            firmware=programs.script,
            boot=programs.boot,
            channels=channels,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        # The runtime gives a card a second to let go of a channel, and no
        # test has it wait so long more than twice.
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(5))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run
