"""🧵 Collectives across the scale-up link: four cards combine their parts.

    host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

Each card runs a program that a `sp.Communicator` has written its
collectives into, and the host runs the four together. The cards carry the
collectives out among themselves, over the link, with no host in the way.

Every test runs twice: with 🎭 the Python stand-in for the cards'
firmware, and with the Zephyr application on each card's own CPU.
"""

import numpy as np
import pytest

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.collectives import run_together

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
CARDS = 4
#: The accelerator IDs the fabric manager gives the cards, by rank.
IDS = [0x0A, 0x2B, 0x3C, 0x4D]
#: Each card's part: four floats of its own.
PARTS = [
    np.array([1.5, -2.0, 1e-3, 7.0], dtype=np.float32) * (rank + 1) ** 3
    for rank in range(CARDS)
]
FLOATS = len(PARTS[0])
LENGTH = PARTS[0].nbytes


@pytest.fixture(params=["a script for firmware", "Zephyr for firmware"])
def four_cards_run(request, firmware):
    """Runs the program `program_of(rank)` gives on each of the four cards,
    each on its own input, together, `times` times over: on a fabric
    brought up with IDS. Returns each card's output of the last run, by
    rank."""
    image = firmware(IMAGE) if request.param == "Zephyr for firmware" else None

    def run(program_of, inputs, output_length, times=1):
        returned = []

        def host():
            cards = yield from bring_up_the_cards()
            switch = yield from bring_up_the_switch()
            yield from sp.FabricManager(switch, cards).bring_up(IDS)
            handles = []
            for rank, card in enumerate(cards):
                handles.append((yield from card.load(program_of(rank).image())))
            for _ in range(times):
                outputs = yield from run_together(
                    cards, handles, inputs, [output_length] * CARDS
                )
            returned.append(outputs)

        board = accelerator(
            host=host,
            cards=CARDS,
            scale_up=True,
            firmware=(
                None
                if image
                else [scripted_firmware().script for _ in range(CARDS)]
            ),
        )
        board.platform.build()
        if image:
            for card in board.cards:
                board.platform.load_elf(image, via=card.cpu.socket)
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        (outputs,) = returned
        return outputs

    return run


@pytest.mark.platform
class TestAnAllReduceAcrossFourCards:
    def test_every_card_has_the_sum_of_every_cards_part_added_in_rank_order(
        self, four_cards_run
    ):
        outputs = four_cards_run(
            all_reducing, [part.tobytes() for part in PARTS], LENGTH
        )

        in_rank_order = ((PARTS[0] + PARTS[1]) + PARTS[2]) + PARTS[3]
        assert outputs == [in_rank_order.tobytes()] * CARDS

    def test_run_again_it_gives_the_same_sums(self, four_cards_run):
        outputs = four_cards_run(
            all_reducing, [part.tobytes() for part in PARTS], LENGTH, times=3
        )

        in_rank_order = ((PARTS[0] + PARTS[1]) + PARTS[2]) + PARTS[3]
        assert outputs == [in_rank_order.tobytes()] * CARDS

    def test_twice_in_one_program_each_sum_is_its_own(self, four_cards_run):
        outputs = four_cards_run(
            all_reducing_and_then_all_reducing_twice_as_much,
            [part.tobytes() for part in PARTS],
            2 * LENGTH,
        )

        once = ((PARTS[0] + PARTS[1]) + PARTS[2]) + PARTS[3]
        twice = [part + part for part in PARTS]
        twice = ((twice[0] + twice[1]) + twice[2]) + twice[3]
        assert outputs == [once.tobytes() + twice.tobytes()] * CARDS


@pytest.mark.platform
class TestASendAndAReceive:
    def test_what_one_card_sends_is_what_the_next_receives(
        self, four_cards_run
    ):
        outputs = four_cards_run(
            passing_on, [part.tobytes() for part in PARTS], LENGTH
        )

        assert outputs == [
            PARTS[0].tobytes(),
            PARTS[0].tobytes(),
            PARTS[1].tobytes(),
            PARTS[2].tobytes(),
        ]


class TestACommunicator:
    def test_sending_one_peer_more_than_its_capacity_is_refused(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)

        with pytest.raises(ValueError, match=r"32 bytes.*capacity of 16"):
            communicator.send(program.scratch(32), peer=1)

    def test_receiving_more_than_its_capacity_from_one_peer_is_refused(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)

        with pytest.raises(ValueError, match=r"32 bytes.*capacity of 16"):
            communicator.receive(32, peer=1)


def all_reducing(rank):
    """A program whose output is the all-reduce of its input."""
    program = sp.Program()
    part = program.input(LENGTH)
    communicator = sp.Communicator(program, rank=rank, ids=IDS)
    program.output(communicator.all_reduce(part))
    return program


def all_reducing_and_then_all_reducing_twice_as_much(rank):
    """A program whose output is the all-reduce of its input, then the
    all-reduce of twice its input."""
    program = sp.Program()
    part = program.input(LENGTH)
    both = program.scratch(2 * LENGTH)
    communicator = sp.Communicator(program, rank=rank, ids=IDS)
    program.step(
        tensor_operations.COPY,
        [communicator.all_reduce(part)],
        program.part(both, 0, LENGTH),
    )
    doubled = program.scratch(LENGTH)
    program.step(
        tensor_operations.ADD, [part, part], doubled, parameters=(1, FLOATS)
    )
    program.step(
        tensor_operations.COPY,
        [communicator.all_reduce(doubled)],
        program.part(both, LENGTH, LENGTH),
    )
    program.output(both)
    return program


def passing_on(rank):
    """A program in which each rank but the last sends its input to the
    next, and whose output is what it received, or rank 0's own input."""
    program = sp.Program()
    mine = program.input(LENGTH)
    communicator = sp.Communicator(program, rank=rank, ids=IDS)
    if rank + 1 < CARDS:
        communicator.send(mine, peer=rank + 1)
    program.output(
        mine if rank == 0 else communicator.receive(LENGTH, peer=rank - 1)
    )
    return program
