"""🧵 What the runtime does as its card has errors.

An error is something that went wrong inside the card
(docs/models/card-errors.md). Here the host is scripted, 🧵 Python has the
card's memory go wrong, and 🎭 the stand-in for the card's firmware answers,
on a card that boots itself and on one that its host boots. What the card owes
its host is the errors' contract (test_accelerator_errors_contract.py).
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import STAND_IN, STAND_IN_FROM_HOST, programs_of
from card_programs import FLOAT, adding
from socpuppet.boards.accelerator import (
    ENGINE_BASE,
    MEMORY_BASE,
    accelerator,
    bring_up_the_card,
)
from socpuppet.regs import (
    tensor_engine,
)

#: Longer than the card takes to start a run, or to look for errors.
LONG_ENOUGH = sp.ms(1)
#: How long a test's steps have, unless they are to wait for longer.
PATIENCE = sp.ms(300)


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    card: sp.Card
    platform: sp.Platform
    #: 🧵 The card as it is placed on its board.
    placed: object

    def inject(self, address, *, corrected=False):
        """Have the card's memory go wrong at `address`, now."""
        self.placed.memory_errors.inject(address, corrected=corrected)

    def where_the_last_run_was(self):
        """An address in the memory of the program that the card ran last:
        that of its steps, which are in its image."""
        steps = self.platform.peek32(
            ENGINE_BASE + tensor_engine.LIST_ADDRESS,
            via=self.placed.cpu.socket,
        )
        return steps - MEMORY_BASE


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST])
def programs(request, firmware):
    """What a card that reports its errors runs, and where from."""
    # Some of the steps reset the card.
    return programs_of(request.param, firmware, from_rom=True)


@pytest.fixture
def on_a_card(programs):
    """Runs `steps(rig)`, the host's, to their end, on a card that is up.
    Returns what they return."""

    def run(steps):
        returned = []
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(images=images)
            rig = Rig(card, board.platform, board.card)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host,
            firmware=programs.script,
            boot=programs.boot,
            channels=2,
            errors=True,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(returned), timeout=PATIENCE)
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def failure_of(steps, error):
    """Do `steps`, which are to raise `error`. Returns what was raised."""
    with pytest.raises(error) as failure:
        yield from steps
    return failure.value


def one_more_than(user, number):
    """Have `user`, a card's or a channel's, load a program and run it."""
    handle = yield from user.load(adding(1))
    return (yield from user.run(handle, a_float(number), FLOAT))


@pytest.mark.platform
class TestWhenAProgramsMemoryGoesBad:
    def test_its_user_is_told_to_load_it_again_and_that_mends_it(
        self, on_a_card
    ):
        def steps(rig):
            channel = yield from rig.card.open_channel()
            handle = yield from channel.load(adding(1))
            yield from channel.run(handle, a_float(1), FLOAT)
            rig.inject(rig.where_the_last_run_was())
            error = yield from failure_of(
                channel.run(handle, a_float(1), FLOAT), sp.CardMemoryError
            )
            yield from channel.unload(handle)
            return error, (yield from one_more_than(channel, 1))

        error, answer = on_a_card(steps)

        assert "Load the program again" in str(error)
        assert answer == a_float(2)
