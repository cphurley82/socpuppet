"""🧵 Collectives across the scale-up link: four cards combine their parts.

    host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

Each card runs a program that a `sp.Communicator` has written its
collectives into, and the host runs the four together. The cards carry the
collectives out among themselves, over the link, with no host in the way.

Every test runs twice: with 🎭 the Python stand-in for the cards'
firmware, and with the Zephyr application on each card's own CPU.
"""

import contextlib

import numpy as np
import pytest

import socpuppet as sp
from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet import boot_image, tensor_operations
from socpuppet.boards import boot
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.boards.cpu_kit import BOOT_FLASH_BASE
from socpuppet.boards.scripted_host import (
    PCIE_WINDOW_BASE,
    ROOT_PORT_WINDOW_SIZE,
)
from socpuppet.collectives import (
    finish_together,
    run_together,
    start_together,
)
from socpuppet.regs import accelerator_response, accelerator_rings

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
INPUTS = [part.tobytes() for part in PARTS]
#: What every card's all-reduce of PARTS gives.
SUMS = ((PARTS[0] + PARTS[1]) + PARTS[2]) + PARTS[3]
#: The rank whose program fails, and the rank that is reset.
FAILING = 2
RESET_CARD = 2
#: An operation the engine's standard table has not.
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1


@pytest.fixture(params=["a script for firmware", "Zephyr for firmware"])
def four_cards_steps(request, firmware):
    """Runs `steps(cards, fabric)` as the host, on a fabric its fabric
    manager has brought up with IDS. Returns what the steps return.

    With `from_rom`, Zephyr's cards start in their boot ROMs, which copy
    the firmware from flash each time a card starts: a test that resets a
    card needs it (see test_accelerator_contract.py).
    """
    image = firmware(IMAGE) if request.param == "Zephyr for firmware" else None

    def run(steps, *, from_rom=False):
        returned = []

        def host():
            cards = yield from bring_up_the_cards()
            switch = yield from bring_up_the_switch()
            fabric = sp.FabricManager(switch, cards)
            yield from fabric.bring_up(IDS)
            returned.append((yield from steps(cards, fabric)))

        board = accelerator(
            host=host,
            cards=CARDS,
            scale_up=True,
            firmware=(
                None
                if image
                else [scripted_firmware().script for _ in range(CARDS)]
            ),
            boot=boot.from_rom if image and from_rom else None,
        )
        board.platform.build()
        for card in board.cards if image else ():
            if from_rom:
                board.platform.load_elf(
                    firmware(ROM_FOR_A_32_BIT_CPU), via=card.cpu.socket
                )
                board.platform.poke(
                    BOOT_FLASH_BASE, boot_image.wrap(image), via=card.cpu.socket
                )
            else:
                board.platform.load_elf(image, via=card.cpu.socket)
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value

    return run


@pytest.fixture
def four_cards_run(four_cards_steps):
    """Runs the program `program_of(rank)` gives on each of the four cards,
    each on its own input, together, `times` times over: on a fabric
    brought up with IDS. Returns each card's output of the last run, by
    rank."""

    def run(program_of, inputs, output_length, times=1):
        def steps(cards, fabric):
            handles = yield from loading(cards, program_of)
            for _ in range(times):
                outputs = yield from run_together(
                    cards, handles, inputs, [output_length] * CARDS
                )
            return outputs

        return four_cards_steps(steps)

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


@pytest.mark.platform
class TestWhenOneCardsRunFails:
    def test_the_others_are_stopped_and_each_cards_outcome_is_told(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, failing_on_rank(FAILING))
            try:
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            except sp.CollectiveError as error:
                return error
            return None

        error = four_cards_steps(steps)

        assert isinstance(error, sp.CollectiveError)
        statuses = [outcome.status for outcome in error.outcomes]
        assert statuses == [
            accelerator_response.STATUS_ABORTED,
            accelerator_response.STATUS_ABORTED,
            accelerator_response.STATUS_ENGINE_FAULT,
            accelerator_response.STATUS_ABORTED,
        ]

    def test_the_group_loaded_again_gives_the_sums(self, four_cards_steps):
        def steps(cards, fabric):
            handles = yield from loading(cards, failing_on_rank(FAILING))
            with contextlib.suppress(sp.CollectiveError):
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            for card, handle in zip(cards, handles, strict=True):
                yield from card.unload(handle)
            handles = yield from loading(cards, all_reducing)
            return (
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            )

        outputs = four_cards_steps(steps)

        assert outputs == [SUMS.tobytes()] * CARDS


@pytest.mark.platform
class TestWhenACardWasResetBehindTheRuntimesBack:
    def test_nothing_is_started_and_the_error_names_the_card(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from reset_behind_its_back(RESET_CARD)
            try:
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            except sp.StaleHandle as error:
                return str(error)
            return None

        error = four_cards_steps(steps, from_rom=True)

        assert error is not None
        assert f"card {RESET_CARD}" in error

    def test_with_its_program_loaded_again_the_group_runs(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from reset_behind_its_back(RESET_CARD)
            with contextlib.suppress(sp.StaleHandle):
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            # What the fabric manager does for a card that comes back.
            yield from cards[RESET_CARD].assign_id(IDS[RESET_CARD])
            handles[RESET_CARD] = yield from cards[RESET_CARD].load(
                all_reducing(RESET_CARD).image()
            )
            return (
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            )

        outputs = four_cards_steps(steps, from_rom=True)

        assert outputs == [SUMS.tobytes()] * CARDS


@pytest.mark.platform
class TestWhenACardIsResetInTheMiddleOfTheGroupsRuns:
    def test_its_run_is_lost_to_the_reset_and_every_other_card_stops(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            return (
                yield from resetting_a_card_in_the_middle(RESET_CARD, handles)(
                    cards, fabric
                )
            )

        outcomes = four_cards_steps(steps, from_rom=True)

        assert isinstance(outcomes[RESET_CARD], sp.CardWasReset)
        # 💡 Whether another card had finished before the reset depends
        # on the moment: each finished, or stopped saying why.
        assert all(
            isinstance(outcome, bytes | sp.AcceleratorError)
            for rank, outcome in enumerate(outcomes)
            if rank != RESET_CARD
        )

    def test_with_the_fabric_mended_and_the_programs_loaded_again_it_runs(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from resetting_a_card_in_the_middle(RESET_CARD, handles)(
                cards, fabric
            )
            yield from fabric.mend()
            for card, handle in zip(cards, handles, strict=True):
                # The reset card holds its program no more.
                with contextlib.suppress(sp.StaleHandle):
                    yield from card.unload(handle)
            handles = yield from loading(cards, all_reducing)
            return (
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            )

        outputs = four_cards_steps(steps, from_rom=True)

        assert outputs == [SUMS.tobytes()] * CARDS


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


def loading(cards, program_of):
    """Steps that load the program `program_of(rank)` gives on each card,
    and return the handles, by rank."""
    handles = []
    for rank, card in enumerate(cards):
        handles.append((yield from card.load(program_of(rank).image())))
    return handles


def reset_behind_its_back(rank):
    """Steps that reset a card as someone other than its runtime would:
    through its register, not its `Card`. The board puts card n's
    registers at the start of root port n's window."""
    yield sp.write32(
        PCIE_WINDOW_BASE
        + rank * ROOT_PORT_WINDOW_SIZE
        + accelerator_rings.RESET,
        accelerator_rings.RESET_CARD,
    )


def resetting_a_card_in_the_middle(rank, handles):
    """Steps that start the all-reduce loaded as `handles` on every card,
    reset card `rank` behind its runtime's back, and return how each
    card's run ended."""

    def steps(cards, fabric):
        jobs = yield from start_together(
            cards, handles, INPUTS, [LENGTH] * CARDS
        )
        yield from reset_behind_its_back(rank)
        try:
            yield from finish_together(cards, jobs)
        except sp.CollectiveError as error:
            return error.outcomes
        raise AssertionError("Every run finished, the reset card's too.")

    return steps


def failing_on_rank(failing):
    """A program_of for the group whose rank `failing`'s program fails at
    its first step, before it sends anything; the others all-reduce."""

    def program_of(rank):
        if rank != failing:
            return all_reducing(rank)
        program = sp.Program()
        part = program.input(LENGTH)
        program.step(NO_SUCH_OPERATION, [part], part)
        communicator = sp.Communicator(program, rank=rank, ids=IDS)
        program.output(communicator.all_reduce(part))
        return program

    return program_of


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
