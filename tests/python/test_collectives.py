"""🧵 Collectives across the scale-up link: cards combine their parts.

    host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

Each card runs a program that a `sp.Communicator` has written its
collectives into, and the host runs the four together. The cards carry the
collectives out among themselves, over the link, with no host in the way.

On a grid (`socpuppet.boards.grid`) there is no switch, and a communicator
that is told how many cards are in a row has them combine their parts by
rows and then by columns.

Every test of a run is run twice: with 🎭 the Python stand-in for the
cards' firmware, and with the Zephyr application on each card's own CPU.
"""

import contextlib

import numpy as np
import pytest

import socpuppet as sp
from card_programs import take_an_engine_of
from cast import ROM_FOR_A_32_BIT_CPU
from fake_card import (
    ADriverThatSaysWhatItIsAsked,
    AReadyFabric,
    handle_of_card,
)
from grid_talk import (
    Sent,
    the_head_node_is_done,
    the_head_node_said,
    what_was_sent,
)
from scripts import nothing_on_the_bus, play
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import WORD, word
from socpuppet.boards import boot
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.grid import grid
from socpuppet.boards.scripted_host import (
    PCIE_WINDOW_BASE,
    ROOT_PORT_WINDOW_SIZE,
    say,
)
from socpuppet.collectives import (
    activate_together,
    deactivate_together,
    finish_together,
    how_it_ended,
    load_together,
    run_together,
    start_together,
)
from socpuppet.fabric_manager import look_until
from socpuppet.regs import (
    accelerator_program,
    accelerator_response,
    accelerator_rings,
)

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
#: The second entry of `all_reducing_once_or_twice`.
TWICE = 1
#: What every card's all-reduce of PARTS gives.
SUMS = ((PARTS[0] + PARTS[1]) + PARTS[2]) + PARTS[3]
#: The rank whose program fails, the rank that is reset, and the rank that
#: will not load its program.
FAILING = 2
RESET_CARD = 2
#: Many times what a run that fails at its first step takes to end.
LONG_ENOUGH = sp.ms(10)
REFUSING = 1
#: The rank of the card that has no fabric, among cards that need none.
WITHOUT_A_FABRIC = 2
#: An operation the engine's standard table has not.
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1


@pytest.fixture(params=["the stand-in", "Zephyr"])
def four_cards_steps(request, firmware):
    """Runs `steps(cards, fabric)` as the host, on a fabric its fabric
    manager has brought up with IDS. Returns what the steps return.

    With `from_rom`, Zephyr's cards start in their boot ROMs, which copy
    the firmware from flash each time a card starts: a test that resets a
    card needs it (see test_accelerator_contract.py). Each card has so many
    `engines`, and `channels` for its users.
    """
    image = firmware(IMAGE) if request.param == "Zephyr" else None

    def run(steps, *, from_rom=False, engines=1, channels=0):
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
            engines=engines,
            channels=channels,
        )
        board.platform.build()
        for card in board.cards if image else ():
            load_firmware(
                board.platform,
                image,
                via=card.cpu.socket,
                rom=firmware(ROM_FOR_A_32_BIT_CPU) if from_rom else None,
            )
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value

    return run


#: A group is of cards, or of a user's channels of them. 🎓 A reset ends a
#: channel, but not the card's own: a user of each is told by another error.
by_cards_or_channels = pytest.mark.parametrize(
    "users_of",
    [
        pytest.param(lambda cards: the_cards_themselves(cards), id="cards"),
        pytest.param(
            lambda cards: opening_a_channel_of_each(cards), id="channels"
        ),
    ],
)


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
class TestAnAllReduceInEachOfAProgramsEntries:
    def test_each_entrys_run_gives_that_entrys_sum(self, four_cards_steps):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing_once_or_twice)
            twice = yield from run_together(
                cards,
                handles,
                INPUTS,
                [LENGTH] * CARDS,
                entries=[TWICE] * CARDS,
            )
            once = yield from run_together(
                cards, handles, INPUTS, [LENGTH] * CARDS
            )
            return once, twice

        once, twice = four_cards_steps(steps)

        doubled = [part + part for part in PARTS]
        doubled = ((doubled[0] + doubled[1]) + doubled[2]) + doubled[3]
        assert once == [SUMS.tobytes()] * CARDS
        assert twice == [doubled.tobytes()] * CARDS

    def test_each_card_runs_the_entry_it_is_told_whatever_its_number_there(
        self, four_cards_steps
    ):
        def program_of(rank):
            return all_reducing_once_or_twice(rank, twice_first=rank % 2 == 1)

        def steps(cards, fabric):
            handles = yield from loading(cards, program_of)
            return (
                yield from run_together(
                    cards,
                    handles,
                    INPUTS,
                    [LENGTH] * CARDS,
                    entries=[rank % 2 for rank in range(CARDS)],
                )
            )

        once = four_cards_steps(steps)

        assert once == [SUMS.tobytes()] * CARDS


@pytest.mark.platform
class TestAnAllGatherAcrossFourCards:
    def test_every_card_has_every_cards_part_in_rank_order(
        self, four_cards_run
    ):
        outputs = four_cards_run(all_gathering, INPUTS, CARDS * LENGTH)

        assert outputs == [b"".join(INPUTS)] * CARDS

    def test_each_card_sends_each_other_its_own_part_and_no_more(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_gathering)
            yield from run_together(
                cards, handles, INPUTS, [CARDS * LENGTH] * CARDS
            )
            return (yield from fabric.traffic())

        sent = four_cards_steps(steps)

        # To each of its three peers: a write of its part, and an atomic
        # that says it is there.
        to_three_peers = sp.LinkTraffic(
            reads=0, writes=3, atomics=3, bytes=3 * (LENGTH + WORD.size)
        )
        assert sent == [to_three_peers] * CARDS


@pytest.fixture(params=["the stand-in", "Zephyr"])
def on_a_grid(request, firmware):
    """Runs a collective of `parts_for` its cards on a grid, whose
    communicators are told its shape: an all-reduce, unless `board` is
    another's. Returns what its head node said."""
    image = str(firmware(IMAGE)) if request.param == "Zephyr" else None

    def run(*, rows, columns, board=grid_all_reducing):
        board_run = sp.run_on_cores(
            board,
            cores=1,
            until=the_head_node_is_done,
            timeout=sp.ms(1000),
            rows=rows,
            columns=columns,
            card_image=image,
        )
        return the_head_node_said(board_run.transcript)

    return run


@pytest.mark.platform
class TestAnAllReduceOnAGrid:
    def test_every_card_has_the_sum_of_the_rows_sums_to_the_same_bit(
        self, on_a_grid
    ):
        said = on_a_grid(rows=2, columns=3)

        a, b, c, d, e, f = parts_for(6)
        by_rows_and_then_columns = ((a + b) + c) + ((d + e) + f)
        assert the_sums(said) == [by_rows_and_then_columns.tobytes()] * 6

    def test_each_card_sends_its_neighbours_one_part_and_forwards_nothing(
        self, on_a_grid
    ):
        said = on_a_grid(rows=2, columns=3)

        # Two neighbours along the row and one down the column, for each of
        # six: a write of the part, and an atomic that says it is there.
        one_part = Sent(
            accesses=2,
            bytes=LENGTH + WORD.size,
            forwarded=0,
            forwarded_bytes=0,
        )
        assert list(what_was_sent(said).values()) == [one_part] * (6 * 3)

    @pytest.mark.parametrize(("rows", "columns"), [(1, 3), (3, 1)])
    def test_of_one_row_or_one_column_it_is_the_sum_in_rank_order(
        self, on_a_grid, rows, columns
    ):
        said = on_a_grid(rows=rows, columns=columns)

        a, b, c = parts_for(3)
        assert the_sums(said) == [((a + b) + c).tobytes()] * 3


@pytest.mark.platform
class TestAnAllGatherOnAGrid:
    def test_every_card_has_every_cards_part_in_rank_order(self, on_a_grid):
        said = on_a_grid(rows=2, columns=3, board=grid_all_gathering)

        every_part = b"".join(part.tobytes() for part in parts_for(6))
        assert the_gathers(said) == [every_part] * 6

    def test_each_card_sends_its_row_its_part_and_its_column_its_rows(
        self, on_a_grid
    ):
        said = on_a_grid(rows=2, columns=3, board=grid_all_gathering)

        # Each is a write and an atomic that says it is there, and nothing
        # is forwarded: a part crosses one link of a row and one of a column.
        its_part = Sent(
            accesses=2,
            bytes=LENGTH + WORD.size,
            forwarded=0,
            forwarded_bytes=0,
        )
        its_rows = Sent(
            accesses=2,
            bytes=3 * LENGTH + WORD.size,
            forwarded=0,
            forwarded_bytes=0,
        )
        # Cards 0 to 2 are the top row, and 3 to 5 the one beneath.
        along_a_row = [(0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1)]
        along_a_row += [(3, 4), (3, 5), (4, 3), (4, 5), (5, 3), (5, 4)]
        down_a_column = [(0, 3), (1, 4), (2, 5), (3, 0), (4, 1), (5, 2)]
        assert what_was_sent(said) == {
            **{between(*way): its_part for way in along_a_row},
            **{between(*way): its_rows for way in down_a_column},
        }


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


class GivesItsEngineBackTwice:
    """A user of `card` whose card refuses to take an engine back.

    It has given it back already: that is what the card refuses.
    """

    def __init__(self, card):
        self._card = card

    def activate(self, handle):
        return self._card.activate(handle)

    def deactivate(self, activation):
        yield from self._card.deactivate(activation)
        yield from self._card.deactivate(activation)


@pytest.mark.platform
class TestAGroupActivatedTogether:
    def test_its_runs_give_the_sums(self, four_cards_steps):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            activations = yield from activate_together(cards, handles)
            return (
                yield from run_together(
                    cards, activations, INPUTS, [LENGTH] * CARDS
                )
            )

        outputs = four_cards_steps(steps)

        assert outputs == [SUMS.tobytes()] * CARDS

    def test_has_an_engine_of_each_card_until_it_is_deactivated_together(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            activations = yield from activate_together(cards, handles)
            during = yield from idle_engines(cards)
            yield from deactivate_together(cards, activations)
            return during, (yield from idle_engines(cards))

        during, after = four_cards_steps(steps, engines=2)

        assert during == [1] * CARDS
        assert after == [2] * CARDS

    def test_keeps_no_engine_if_one_card_has_none_idle_which_the_error_names(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from take_an_engine_of(cards[REFUSING])
            with pytest.raises(sp.NoEngine) as refusal:
                yield from activate_together(cards, handles)
            return refusal.value, (yield from idle_engines(cards))

        refusal, idle = four_cards_steps(steps)

        assert f"Card {REFUSING}" in str(refusal)
        assert refusal.status == accelerator_response.STATUS_NO_ENGINE
        assert idle == [0 if rank == REFUSING else 1 for rank in range(CARDS)]

    def test_is_told_which_card_has_none_though_giving_back_fails_too(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from take_an_engine_of(cards[REFUSING])
            users = [GivesItsEngineBackTwice(cards[0]), *cards[1:]]
            with pytest.raises(sp.NoEngine) as refusal:
                yield from activate_together(users, handles)
            return refusal.value

        refusal = four_cards_steps(steps)

        assert f"Card {REFUSING}" in str(refusal)
        assert any("BAD_HANDLE" in note for note in refusal.__notes__)

    def test_is_told_which_card_was_reset_though_giving_back_fails_too(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from reset_behind_its_back(RESET_CARD)
            users = [GivesItsEngineBackTwice(cards[0]), *cards[1:]]
            with pytest.raises(sp.StaleHandle) as failure:
                yield from activate_together(users, handles)
            return failure.value.__notes__

        notes = four_cards_steps(steps, from_rom=True)

        assert any(f"card {RESET_CARD}" in note for note in notes)
        assert any("BAD_HANDLE" in note for note in notes)

    def test_keeps_no_engine_if_one_card_was_reset_since_it_was_loaded(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from reset_behind_its_back(RESET_CARD)
            with pytest.raises(sp.StaleHandle):
                yield from activate_together(cards, handles)
            return (yield from idle_engines(cards[:RESET_CARD]))

        idle = four_cards_steps(steps, from_rom=True)

        assert idle == [1] * RESET_CARD

    @by_cards_or_channels
    def test_is_deactivated_on_the_other_cards_though_one_was_reset(
        self, four_cards_steps, users_of
    ):
        def steps(cards, fabric):
            users = yield from users_of(cards)
            handles = yield from loading(users, all_reducing)
            activations = yield from activate_together(users, handles)
            yield from reset_behind_its_back(RESET_CARD)
            yield from deactivate_together(users, activations)
            others = [
                card for rank, card in enumerate(cards) if rank != RESET_CARD
            ]
            return (yield from idle_engines(others))

        idle = four_cards_steps(steps, from_rom=True, channels=1)

        assert idle == [1] * (CARDS - 1)

    def test_is_deactivated_on_the_other_cards_though_one_refuses(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            activations = yield from activate_together(cards, handles)
            yield from cards[REFUSING].deactivate(activations[REFUSING])
            with pytest.raises(sp.AcceleratorError) as refusal:
                yield from deactivate_together(cards, activations)
            return refusal.value.status, (yield from idle_engines(cards))

        status, idle = four_cards_steps(steps)

        assert status == accelerator_response.STATUS_BAD_HANDLE
        assert idle == [1] * CARDS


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
    @by_cards_or_channels
    def test_nothing_is_started_and_the_error_names_the_card(
        self, four_cards_steps, users_of
    ):
        def steps(cards, fabric):
            users = yield from users_of(cards)
            handles = yield from loading(users, all_reducing)
            yield from reset_behind_its_back(RESET_CARD)
            try:
                yield from run_together(
                    users, handles, INPUTS, [LENGTH] * CARDS
                )
            except sp.StaleHandle as error:
                return str(error)
            return None

        error = four_cards_steps(steps, from_rom=True, channels=1)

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
    def test_its_run_is_lost_to_the_reset_and_no_other_cards_run_is(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            return (
                yield from resetting_a_card_in_the_middle(
                    cards, handles, RESET_CARD
                )
            )

        outcomes = four_cards_steps(steps, from_rom=True)

        assert isinstance(outcomes[RESET_CARD], sp.CardWasReset)
        # 💡 Whether another card had finished before the reset depends
        # on the moment, but none was reset.
        assert not any(
            isinstance(outcome, sp.CardWasReset)
            for rank, outcome in enumerate(outcomes)
            if rank != RESET_CARD
        )

    @by_cards_or_channels
    def test_that_reset_is_told_though_another_cards_run_failed_first(
        self, four_cards_steps, users_of
    ):
        def steps(cards, fabric):
            users = yield from users_of(cards)
            handles = yield from loading(users, failing_on_rank(first))
            jobs = yield from start_together(
                users, handles, INPUTS, [LENGTH] * CARDS
            )
            failed = yield from look_until(
                lambda: users[first].finished(jobs[first]), timeout=LONG_ENOUGH
            )
            assert failed
            yield from reset_behind_its_back(RESET_CARD)
            with pytest.raises(sp.CollectiveError) as error:
                yield from finish_together(users, jobs)
            return error.value.outcomes

        # The runs are looked at by rank, so this failure is seen before the
        # reset, and the reset card is among those told to stop.
        first = 0
        outcomes = four_cards_steps(steps, from_rom=True, channels=1)

        assert (
            outcomes[first].status == accelerator_response.STATUS_ENGINE_FAULT
        )
        assert isinstance(outcomes[RESET_CARD], sp.CardWasReset)

    def test_with_the_fabric_mended_and_the_programs_loaded_again_it_runs(
        self, four_cards_steps
    ):
        def steps(cards, fabric):
            handles = yield from loading(cards, all_reducing)
            yield from resetting_a_card_in_the_middle(
                cards, handles, RESET_CARD
            )
            yield from fabric.mend()
            yield from unloading_what_is_left(cards, handles)
            handles = yield from loading(cards, all_reducing)
            return (
                yield from run_together(
                    cards, handles, INPUTS, [LENGTH] * CARDS
                )
            )

        outputs = four_cards_steps(steps, from_rom=True)

        assert outputs == [SUMS.tobytes()] * CARDS


class TestWhenAGroupsProgramsAreLoadedTogether:
    def test_every_card_is_sent_its_program_before_any_is_waited_for(self):
        asked = []
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(rank, asked))
            for rank in range(CARDS)
        ]

        play(
            load_together(cards, [reaching_no_other_card().image()] * CARDS),
            nothing_on_the_bus,
        )

        assert asked == [
            *(f"card {rank} is sent a load" for rank in range(CARDS)),
            *(f"card {rank} is waited for" for rank in range(CARDS)),
        ]

    def test_each_cards_handle_is_returned_by_rank(self):
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(rank, []))
            for rank in range(CARDS)
        ]

        handles = play(
            load_together(cards, [reaching_no_other_card().image()] * CARDS),
            nothing_on_the_bus,
        )

        assert handles == [handle_of_card(rank) for rank in range(CARDS)]


class TestWhenAGroupOnOneFabricIsLoadedProgramsThatReachOtherCards:
    def test_the_fabric_is_asked_once_whether_it_is_ready(self):
        asked = []
        fabric = AReadyFabric(asked)
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(rank, []))
            for rank in range(CARDS)
        ]
        for card in cards:
            card.fabric = fabric

        play(
            load_together(
                cards, [all_reducing(rank).image() for rank in range(CARDS)]
            ),
            nothing_on_the_bus,
        )

        # 🎓 A grid's fabric manager answers by reading a register of
        # every card, so asking it for each card would be the square of
        # the cards in reads.
        assert asked == ["the fabric is asked whether it is ready"]


class TestWhenAGroupOnTwoFabricsIsLoadedProgramsThatReachOtherCards:
    def test_each_fabric_is_asked_once_whether_it_is_ready(self):
        asked = []
        fabrics = [AReadyFabric(asked, "one"), AReadyFabric(asked, "another")]
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(rank, []))
            for rank in range(CARDS)
        ]
        for rank, card in enumerate(cards):
            card.fabric = fabrics[rank % 2]

        play(
            load_together(
                cards, [all_reducing(rank).image() for rank in range(CARDS)]
            ),
            nothing_on_the_bus,
        )

        assert sorted(asked) == [
            "another is asked whether it is ready",
            "one is asked whether it is ready",
        ]


class TestWhenOneCardOfAGroupLoadedTogetherRefusesItsProgram:
    def test_its_refusal_is_raised_once_every_card_has_been_waited_for(self):
        asked = []
        cards = [
            sp.Card(
                ADriverThatSaysWhatItIsAsked(
                    rank, asked, refusing=rank == REFUSING
                )
            )
            for rank in range(CARDS)
        ]

        with pytest.raises(sp.AcceleratorError) as refusal:
            play(
                load_together(
                    cards, [reaching_no_other_card().image()] * CARDS
                ),
                nothing_on_the_bus,
            )

        # ⚠️ A program's buffer is the host's again only once its card has
        # answered, and an answer nobody waits for would stay with the
        # card's runtime for good.
        assert refusal.value.status == accelerator_response.STATUS_BAD_PROGRAM
        assert asked[CARDS:] == [
            f"card {rank} is waited for" for rank in range(CARDS)
        ]


class TestWhenOneCardOfAGroupLoadedTogetherCannotBeSentItsProgram:
    def test_the_cards_sent_theirs_are_waited_for_and_no_other_is_sent_one(
        self,
    ):
        asked = []
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(rank, asked))
            for rank in range(CARDS)
        ]
        images = [reaching_no_other_card().image()] * CARDS
        # A program that reaches other cards is not sent to a card with
        # no fabric (FabricNotReady), and this card has none.
        images[WITHOUT_A_FABRIC] = all_reducing(WITHOUT_A_FABRIC).image()

        with pytest.raises(sp.FabricNotReady):
            play(load_together(cards, images), nothing_on_the_bus)

        sent_theirs = range(WITHOUT_A_FABRIC)
        assert asked == [
            *(f"card {rank} is sent a load" for rank in sent_theirs),
            *(f"card {rank} is waited for" for rank in sent_theirs),
        ]


@pytest.mark.platform
class TestGroupsOfOneCard:
    def test_two_have_their_programs_on_one_card_at_once(
        self, four_cards_steps
    ):
        # 🎓 A card's port has one window for what its programs export, so of
        # two programs that export anything the second is refused.
        def steps(cards, fabric):
            card = cards[0]
            image = twice_the_all_reduce(ids=IDS[:1]).image()
            spam = yield from card.load(image)
            eggs = yield from card.load(image)
            return [
                (yield from card.run(spam, INPUTS[0], LENGTH)),
                (yield from card.run(eggs, INPUTS[1], LENGTH)),
            ]

        outputs = four_cards_steps(steps)

        # A group of one's sum is its own part.
        assert outputs == [
            (2 * np.frombuffer(part, dtype="<f4")).tobytes()
            for part in INPUTS[:2]
        ]


class TestACommunicator:
    @pytest.mark.parametrize("ids", [IDS, IDS[:1]], ids=["four", "one"])
    def test_sending_to_its_own_rank_is_refused(self, ids):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=ids)

        with pytest.raises(ValueError, match=r"rank 0.*between it and itself"):
            communicator.send(program.scratch(16), peer=0)

    def test_told_of_rows_its_cards_do_not_fill_is_refused(self):
        with pytest.raises(ValueError, match=r"4 cards.*rows of 3"):
            sp.Communicator(sp.Program(), rank=0, ids=IDS, columns=3)

    def test_sending_to_a_rank_its_group_has_not_is_refused(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS)

        with pytest.raises(ValueError, match=r"rank 9.*ranks 0 to 3"):
            communicator.send(program.scratch(16), peer=9)

    def test_on_a_grid_it_exports_room_for_its_row_and_its_column_alone(self):
        capacity = 64 * 1024
        program = sp.Program()
        sp.Communicator(
            program, rank=9, ids=range(64), capacity=capacity, columns=8
        )

        # Of an 8 by 8 grid's 64 cards, a row and a column are 15, itself among them: what a
        # program exports is zeroed as it is loaded, so room for nobody
        # takes a card's firmware time.
        assert 15 * capacity < exported_by(program) < 16 * capacity

    def test_on_a_grid_sending_to_a_card_that_is_no_neighbour_is_refused(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, columns=2)

        with pytest.raises(ValueError, match=r"rank 3.*no neighbour"):
            communicator.send(program.scratch(16), peer=3)

    def test_sending_one_peer_more_than_its_capacity_is_refused(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)

        with pytest.raises(ValueError, match=r"32 bytes.*capacity of 16"):
            communicator.send(program.scratch(32), peer=1)

    def test_has_its_whole_capacity_for_each_entry_of_its_program(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)
        communicator.send(program.scratch(16), peer=1)
        communicator.receive(16, peer=1)
        program.entry()

        communicator.send(program.scratch(16), peer=1)
        communicator.receive(16, peer=1)

    def test_in_a_copy_of_its_program_writes_to_the_copy_alone(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)
        program.output(communicator.all_reduce(program.input(16)))
        before = program.image()
        copy = program.copy()
        copy.entry()

        copy.output(communicator.in_a_copy(copy).all_reduce(copy.input(16)))

        assert program.image() == before
        assert copy.image() == all_reducing_in_two_entries().image()

    def test_in_a_copy_of_its_program_has_its_whole_capacity(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)
        communicator.send(program.scratch(16), peer=1)
        copy = program.copy()
        copy.entry()

        communicator.in_a_copy(copy).send(copy.scratch(16), peer=1)

    def test_receiving_more_than_its_capacity_from_one_peer_is_refused(self):
        program = sp.Program()
        communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)

        with pytest.raises(ValueError, match=r"32 bytes.*capacity of 16"):
            communicator.receive(32, peer=1)


def reaching_no_other_card():
    """A program that reaches no other card: its output is its input."""
    program = sp.Program()
    program.output(program.input(LENGTH))
    return program


def parts_for(cards):
    """A part for each card, whose sum depends on the order they are added
    in: to the last bits, as sums of floats do."""
    return [PARTS[0] * np.float32(1.1) ** card for card in range(cards)]


def exported_by(program):
    """How many bytes of its memory `program` lets other cards reach. It
    gives the program the input and the output that an image needs."""
    program.output(program.input(WORD.size))
    return word(program.image(), accelerator_program.EXPORT_LENGTH)


def grid_all_reducing(board, **arguments):
    """A grid whose head node runs `all_reducing_on_a_grid`."""
    grid(board, script=all_reducing_on_a_grid, **arguments)


def all_reducing_on_a_grid(cards, fabric, ids):
    """A head node's script: the cards all-reduce `parts_for` them, and it
    says each one's sum, as hexadecimal digits."""
    yield from fabric.bring_up(ids)
    handles = yield from loading(
        cards, lambda rank: all_reducing(rank, ids, fabric.columns)
    )
    outputs = yield from run_together(
        cards,
        handles,
        [part.tobytes() for part in parts_for(len(cards))],
        [LENGTH] * len(cards),
    )
    for output in outputs:
        yield from say(f"sum {output.hex()}")


def grid_all_gathering(board, **arguments):
    """A grid whose head node runs `all_gathering_on_a_grid`."""
    grid(board, script=all_gathering_on_a_grid, **arguments)


def all_gathering_on_a_grid(cards, fabric, ids):
    """A head node's script: the cards all-gather `parts_for` them, and it
    says what each one has, as hexadecimal digits."""
    yield from fabric.bring_up(ids)
    handles = yield from loading(
        cards, lambda rank: all_gathering(rank, ids, fabric.columns)
    )
    outputs = yield from run_together(
        cards,
        handles,
        [part.tobytes() for part in parts_for(len(cards))],
        [len(cards) * LENGTH] * len(cards),
    )
    for output in outputs:
        yield from say(f"gathered {output.hex()}")


def between(card, neighbour):
    """A way of a grid's, as `what_was_sent` names it: from one card to
    another, by their ranks."""
    return card_name(card), card_name(neighbour)


def the_gathers(said):
    """What each card has, by rank, that `all_gathering_on_a_grid` said."""
    return [
        bytes.fromhex(line.removeprefix("gathered "))
        for line in said
        if line.startswith("gathered ")
    ]


def the_sums(said):
    """The cards' sums, by rank, that `all_reducing_on_a_grid` said."""
    return [
        bytes.fromhex(line.removeprefix("sum "))
        for line in said
        if line.startswith("sum ")
    ]


def the_cards_themselves(cards):
    """Steps that take each of `cards` as its own user."""
    yield from ()
    return cards


def opening_a_channel_of_each(cards):
    """Steps that open a user's channel of each of `cards`."""
    channels = []
    for card in cards:
        channels.append((yield from card.open_channel()))
    return channels


def idle_engines(cards):
    """Steps that ask each of `cards` how many of its engines are idle."""
    idle = []
    for card in cards:
        idle.append((yield from card.identify()).idle_engines)
    return idle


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


def resetting_a_card_in_the_middle(cards, handles, rank):
    """Steps that start the all-reduce loaded as `handles` on `cards`,
    reset card `rank` behind its runtime's back, and return how each
    card's run ended."""
    jobs = yield from start_together(cards, handles, INPUTS, [LENGTH] * CARDS)
    yield from reset_behind_its_back(rank)
    try:
        yield from finish_together(cards, jobs)
    except sp.CollectiveError as error:
        return error.outcomes
    raise AssertionError("Every run finished, the reset card's too.")


def unloading_what_is_left(cards, handles):
    """Steps that unload each card's program, but a reset card's, which
    holds it no more."""
    for card, handle in zip(cards, handles, strict=True):
        with contextlib.suppress(sp.StaleHandle):
            yield from card.unload(handle)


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


def all_reducing(rank, ids=IDS, columns=None):
    """A program whose output is the all-reduce of its input."""
    program = sp.Program()
    part = program.input(LENGTH)
    communicator = sp.Communicator(program, rank=rank, ids=ids, columns=columns)
    program.output(communicator.all_reduce(part))
    return program


def twice_the_all_reduce(ids):
    """Rank 0's program whose output is twice the all-reduce of its input.
    A group of one's all-reduce takes no step, and a program needs one."""
    program = sp.Program()
    communicator = sp.Communicator(program, rank=0, ids=ids)
    total = communicator.all_reduce(program.input(LENGTH))
    twice = program.scratch(LENGTH)
    program.step(
        tensor_operations.ADD,
        [total, total],
        twice,
        parameters=(1, LENGTH // 4),
    )
    program.output(twice)
    return program


def all_reducing_once_or_twice(rank, twice_first=False):
    """A program of two entries: the first's output is the all-reduce of
    its input, and the second's, `TWICE`, the all-reduce of twice its
    input; or the other way about, with `twice_first`. Its communicator
    has room for one of them in a run."""
    program = sp.Program()
    communicator = sp.Communicator(program, rank=rank, ids=IDS, capacity=LENGTH)

    def once():
        program.output(communicator.all_reduce(program.input(LENGTH)))

    def twice():
        part = program.input(LENGTH)
        doubled = program.scratch(LENGTH)
        program.step(
            tensor_operations.ADD, [part, part], doubled, parameters=(1, FLOATS)
        )
        program.output(communicator.all_reduce(doubled))

    first, second = (twice, once) if twice_first else (once, twice)
    first()
    program.entry()
    second()
    return program


def all_reducing_in_two_entries():
    """Rank 0's program of two entries, each of which all-reduces its
    input of 16 bytes, written with one communicator of room for 16."""
    program = sp.Program()
    communicator = sp.Communicator(program, rank=0, ids=IDS, capacity=16)
    program.output(communicator.all_reduce(program.input(16)))
    program.entry()
    program.output(communicator.all_reduce(program.input(16)))
    return program


def all_gathering(rank, ids=IDS, columns=None):
    """A program whose output is the all-gather of its input."""
    program = sp.Program()
    part = program.input(LENGTH)
    communicator = sp.Communicator(program, rank=rank, ids=ids, columns=columns)
    program.output(communicator.all_gather(part))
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


class TestWhenACardDiedUnderItsRun:
    def test_how_the_run_ended_says_so_and_of_what(self):
        died = sp.CardWasReset(
            "It died.",
            death=sp.CardDeath(accelerator_rings.FATAL_MEMORY, where=0x10),
        )

        assert how_it_ended(died) == (
            "was lost as its card died (MEMORY, at 0x10)"
        )


class TestWhenTheEngineOfACardsRunCrashed:
    @pytest.mark.parametrize(
        ("detail", "said"),
        [
            pytest.param(2, "ended CRASHED at step 2", id="at a step"),
            pytest.param(
                accelerator_response.DETAIL_UNKNOWN_STEP,
                "ended CRASHED, at a step its engine could not say",
                id="nobody knows where",
            ),
            pytest.param(
                accelerator_response.DETAIL_NOT_STARTED,
                "was refused, for a crash before it",
                id="before it",
            ),
        ],
    )
    def test_how_the_run_ended_says_where_or_that_it_had_before(
        self, detail, said
    ):
        crash = sp.WorkloadCrashed(
            "It crashed.",
            status=accelerator_response.STATUS_CRASHED,
            detail=detail,
        )

        assert how_it_ended(crash) == said


class TestWhenTheCardOfARunIsTooHot:
    @pytest.mark.parametrize(
        ("detail", "said"),
        [
            pytest.param(2, "ended TOO_HOT at step 2", id="under way"),
            pytest.param(
                accelerator_response.DETAIL_NOT_STARTED,
                "was refused, its card being too hot",
                id="before it",
            ),
        ],
    )
    def test_how_the_run_ended_says_so(self, detail, said):
        too_hot = sp.CardTooHot(
            "It is too hot.",
            status=accelerator_response.STATUS_TOO_HOT,
            detail=detail,
        )

        assert how_it_ended(too_hot) == said
