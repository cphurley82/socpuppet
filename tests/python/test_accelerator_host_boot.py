"""🧵 The runtime boots a card that has no flash, from its host.

The runtime hands the card's ROM a loader, serves the loader the card's
firmware, keeps what both of them say, and then enables the card as it
does any other (docs/models/accelerator-card.md, "A boot from the host").
Here the host is scripted, and 🎭 the stand-in for the card's firmware
plays its ROM and its loader first. What passes between the two sides is
the frontend's contract (test_accelerator_boot_contract.py).
"""

import numpy as np
import pytest

import socpuppet as sp
from accelerator_mlp import OUTPUT_LENGTH, a_small_mlp, an_input, from_floats
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host

pytestmark = pytest.mark.platform


def play(steps, *, boot=from_host):
    """Plays `steps`, the host's, to their end, on a board with one card.

    Returns what they return.
    """
    returned = []

    def host():
        returned.append((yield from steps))

    board = accelerator(
        host=host, firmware=scripted_firmware().script, boot=boot
    )
    board.platform.build()
    # The scripts take next to no simulated time: a second ends a boot that
    # is stuck.
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
    assert returned, "The host's script did not get to its end."
    return returned[0]


def the_answer_of(card, mlp, x):
    """Steps that load the network's program into the card and run it."""
    handle = yield from card.load(mlp.program.image())
    return (yield from card.run(handle, x, OUTPUT_LENGTH))


class TestWhenTheHostBringsUpACardThatBootsFromIt:
    def test_the_card_runs_a_program_as_numpy_does(self):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))
