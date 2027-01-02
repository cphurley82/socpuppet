"""A model split over a few linked cards, for the tests of what becomes of it
when something goes wrong on one of them.

Each card has a part of a sum, and they add their parts up over the scale-up
link, so each needs all the others.
"""

import struct

import socpuppet as sp
from card_programs import FLOAT
from crashing_cards import LONG_ENOUGH, PATIENCE
from socpuppet import tensor_operations
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.collectives import finish_together

#: The cards' IDs, for as many as there are.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)


def on_linked_cards(steps, *, cards, operations=None, telemetry=False):
    """Runs `steps(cards, ids, placed)` as the host of so many cards, linked
    and with their IDs, each with 🎭 the stand-in for its firmware. Returns what
    they return. `placed` has 🧵 each card as it is placed on the board, and
    `operations` are more that their engines can do."""
    ids = IDS[:cards]
    returned = []

    def host():
        up = yield from bring_up_the_cards()
        switch = yield from bring_up_the_switch()
        yield from sp.FabricManager(switch, up).bring_up(ids)
        returned.append((yield from steps(up, ids, board.cards)))

    board = accelerator(
        host=host,
        firmware=[scripted_firmware().script for _ in ids],
        cards=cards,
        scale_up=True,
        errors=telemetry,
        telemetry=telemetry,
        operations={**tensor_operations.OPERATIONS, **(operations or {})},
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=PATIENCE)
    assert returned, "The host's script did not get to its end."
    return returned[0]


def adding_up_together(rank, ids, *, first=None):
    """The image of rank `rank`'s program of a split model: each card answers
    with the sum of what they were all given. Its first step is the operation
    `first`, if it is given one."""
    program = sp.Program()
    part = program.input(FLOAT)
    if first is not None:
        program.step(first, [part], part)
    communicator = sp.Communicator(program, rank=rank, ids=ids, capacity=64)
    program.output(communicator.all_reduce(part))
    return program.image()


def run_with_the_last_one_late(cards, handles, inputs):
    """Run a group's programs, the last a while after the others. Returns
    their outputs."""
    *early, late = zip(cards, handles, inputs, strict=True)
    jobs = []
    for card, handle, input_ in early:
        jobs.append((yield from card.execute(handle, input_, FLOAT)))
    yield sp.wait(LONG_ENOUGH)
    card, handle, input_ = late
    jobs.append((yield from card.execute(handle, input_, FLOAT)))
    return (yield from finish_together(cards, jobs))


def floats(*numbers):
    """Each of `numbers` as the card takes it."""
    return [struct.pack("<f", number) for number in numbers]
