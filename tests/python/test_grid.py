"""🧵 The grid: accelerator chips in rows and columns, and one head node.

    column 0     1        2
    card  ══ card1 ══ card2      every chip is joined to every chip of its
     ║        ║        ║         row and of its column, and beneath a PCIe
    card3 ══ card4 ══ card5      switch of the head node's

The board is `socpuppet.boards.grid`'s (docs/grid.md), a SoC for each chip
and one for the head node. The head node's script brings the fabric up and
has every chip read a word of every other's memory and write one there; it
says how many pairs that reached, and then what each chip sent each of its
neighbours, by the forwarders' counters.

🎓 From those counters alone a test can tell which way everything went:
`grid_talk` has the rule.

Each run's wall time goes into the test report (`report`): no test asserts
on one. All are free-running.
"""

import re
import struct
import time

import pytest

import socpuppet as sp
from a_card_in_trouble import (
    COOL,
    RAN_WELL,
    UNLUCKY,
    WARM,
    the_cards_of,
    what_each_card_says,
    with_a_crash,
    with_a_warm_card,
    with_an_error,
)
from card_kinds import (
    CARD_KINDS,
    KINDS_THAT_CONTAIN_A_CRASH,
    KINDS_THAT_LOOK_AT_THEIR_SENSORS,
)
from card_programs import FLOAT, adding
from card_with_a_cpu import boots_from_its_host
from fake_card import ADriverThatSaysWhatItIsAsked, AReadyFabric
from grid_talk import (
    BYTES_AN_ACCESS,
    by_the_rule,
    every_pair,
    the_head_node_is_done,
    the_head_node_said,
    what_was_reached,
    what_was_sent,
)
from scripts import nothing_on_the_bus, play
from socpuppet import tensor_operations, transformer
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.grid import (
    MOST_CHIPS,
    grid,
    load_every_pair,
    neighbours_of,
    pairs_that_do_not_reach,
)
from socpuppet.boards.scripted_host import say
from socpuppet.transformer import PROMPT, TOKENS
from socpuppet.workloads import Group, Instances, answer_around

#: The chips' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: How many chips a grid of 2 by 2 has.
CHIPS = 4
#: How long a run may take, of the head node's simulated time, before it is
#: called stuck. An 8 by 8 grid with a process for each SoC takes two of
#: these seconds here, since the head node's clock runs on while it waits
#: for another process, and a slower machine lets it run on further.
STUCK = sp.ms(60_000)


@pytest.fixture
def the_grid(record_property):
    """Runs a grid on `cores` cores and reports what came of it, and its
    wall time. Returns what its head node said, line by line."""

    def run(rows, columns, cores=1, card_image=None, board=grid, **more):
        started = time.perf_counter()
        board_run = sp.run_on_cores(
            board,
            cores=cores,
            until=the_head_node_is_done,
            timeout=STUCK,
            rows=rows,
            columns=columns,
            card_image=card_image,
            **more,
        )
        wall = time.perf_counter() - started
        said = the_head_node_said(board_run.transcript)
        record_property(
            "report", the_report(said, rows, columns, cores, card_image, wall)
        )
        return said

    return run


@pytest.mark.platform
class TestAGridOfEachSizeInOneKernel:
    @pytest.mark.parametrize(
        ("rows", "columns"), [(2, 2), (2, 3), (4, 4), (8, 8)]
    )
    def test_every_chip_reaches_every_other_along_its_row_and_then_a_column(
        self, the_grid, rows, columns
    ):
        said = the_grid(rows, columns)

        assert what_was_reached(said) == every_pair(rows, columns)
        assert what_was_sent(said) == by_the_rule(rows, columns)


@pytest.mark.platform
class TestAGridPlacedOntoCores:
    @pytest.mark.parametrize(
        ("rows", "columns", "cores"),
        [
            pytest.param(2, 2, 5, id="2 by 2, a core for each"),
            pytest.param(4, 4, 2, id="4 by 4, on two"),
            pytest.param(4, 4, 17, id="4 by 4, a core for each"),
            pytest.param(8, 8, 8, id="8 by 8, on eight"),
        ],
    )
    def test_every_chip_reaches_every_other_the_same_way_as_in_one_kernel(
        self, the_grid, rows, columns, cores
    ):
        said = the_grid(rows, columns, cores=cores)

        assert what_was_reached(said) == every_pair(rows, columns)
        assert what_was_sent(said) == by_the_rule(rows, columns)


@pytest.mark.platform
class TestAGridWhoseChipsRunZephyr:
    @pytest.mark.parametrize(
        ("rows", "columns", "cores"),
        [
            pytest.param(2, 2, 1, id="2 by 2, in one kernel"),
            pytest.param(2, 2, 5, id="2 by 2, a core for each"),
            pytest.param(4, 4, 1, id="4 by 4, in one kernel"),
            # 64 CPUs, their memories and their firmware are 2 GiB.
            pytest.param(
                8, 8, 1, marks=pytest.mark.long, id="8 by 8, in one kernel"
            ),
        ],
    )
    def test_every_chip_reaches_every_other_the_same_way_as_with_the_stand_in(
        self, the_grid, firmware, rows, columns, cores
    ):
        said = the_grid(
            rows, columns, cores=cores, card_image=str(firmware(IMAGE))
        )

        assert what_was_reached(said) == every_pair(rows, columns)
        assert what_was_sent(said) == by_the_rule(rows, columns)


@pytest.mark.platform
class TestAGridWhoseChipsBootFromTheirHost:
    # The stand-in's in one kernel, and the real programs' with a process
    # for each chip.
    @pytest.mark.parametrize(
        ("chips_run", "cores"), [("the stand-in", 1), ("Zephyr", 5)]
    )
    def test_every_chip_reaches_every_other_the_same_way_as_from_their_flash(
        self, the_grid, firmware, chips_run, cores
    ):
        said = the_grid(
            2, 2, cores=cores, **boots_from_its_host(firmware, chips_run)
        )

        assert what_was_reached(said) == every_pair(2, 2)
        assert what_was_sent(said) == by_the_rule(2, 2)


@pytest.mark.platform
class TestAGridWhoseHeadNodeIsGivenAScript:
    def test_the_script_has_the_chips_before_their_fabric_is_up(self, the_grid):
        said = the_grid(2, 2, board=grid_loading_too_soon)

        # A program that uses the links is refused until the script has
        # had the manager bring them up; and no pair of chips was tried.
        assert [line for line in said if not line.startswith("sent")] == [
            "refused",
            "loaded",
            "done",
        ]


@pytest.mark.platform
class TestAGridWhoseChipsHaveAChannelForEachOfTwoUsers:
    @pytest.mark.parametrize("chips_run", ["the stand-in", "Zephyr"])
    def test_one_has_every_chip_reach_every_other_while_one_has_a_chip_add(
        self, the_grid, firmware, chips_run
    ):
        card_image = str(firmware(IMAGE)) if chips_run == "Zephyr" else None

        said = the_grid(
            2, 2, card_image=card_image, board=grid_of_two_users, channels=2
        )

        assert what_was_reached(said) == every_pair(2, 2)
        assert what_was_sent(said) == by_the_rule(2, 2)
        assert "added 1.5" in said


@pytest.mark.platform
class TestAGridWhoseChipsHaveAnEngineForEachOfTwoUsers:
    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("chips_run", ["the stand-in", "Zephyr"])
    def test_one_has_a_chip_answer_while_the_run_of_the_other_s_waits_there(
        self, the_grid, firmware, chips_run, cores
    ):
        card_image = str(firmware(IMAGE)) if chips_run == "Zephyr" else None

        said = the_grid(
            2,
            2,
            cores=cores,
            card_image=card_image,
            board=grid_of_two_workloads,
            channels=2,
            engines=2,
        )

        by_numpy = transformer.decode(
            transformer.Transformer().generate(
                transformer.encode(PROMPT), TOKENS
            )
        )
        assert [
            line for line in said if line.startswith(("beside", "tokens"))
        ] == [
            f"beside the last chip's other user: {by_numpy}",
            f"tokens {by_numpy}",
        ]


@pytest.mark.platform
class TestAGridOneOfWhoseCardsIsInTrouble:
    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("kind", CARD_KINDS)
    def test_an_error_is_in_the_errors_of_that_card_alone(
        self, the_grid, firmware, kind, cores
    ):
        said = the_grid(
            2,
            2,
            cores=cores,
            board=grid_with_an_error,
            **the_cards_of(kind, firmware),
        )

        errors = what_each_card_says(said, CHIPS)
        assert "ENGINE CONTAINED" in errors.pop(UNLUCKY)
        assert errors == ["no errors"] * len(errors)

    @pytest.mark.parametrize("kind", KINDS_THAT_CONTAIN_A_CRASH)
    def test_a_crash_leaves_its_dump_with_that_card_alone(
        self, the_grid, firmware, kind
    ):
        said = the_grid(
            2, 2, board=grid_with_a_crash, **the_cards_of(kind, firmware)
        )

        ended = what_each_card_says(said, CHIPS)
        assert re.fullmatch(
            r"crashed, dumps of runs \[\d+\]", ended.pop(UNLUCKY)
        )
        assert ended == [RAN_WELL] * len(ended)

    @pytest.mark.parametrize("kind", KINDS_THAT_LOOK_AT_THEIR_SENSORS)
    def test_each_card_says_how_warm_it_is_itself(
        self, the_grid, firmware, kind
    ):
        said = the_grid(
            2, 2, board=grid_with_a_warm_card, **the_cards_of(kind, firmware)
        )

        warm = [str(COOL)] * CHIPS
        warm[UNLUCKY] = str(WARM)
        assert what_each_card_says(said, CHIPS) == warm


class TestWhenAHeadNodeLoadsWhatLetsEveryChipReachEveryOther:
    def test_each_of_the_two_programs_is_sent_to_every_chip_before_any_is_waited_for(
        self,
    ):
        chips = 6
        asked = []
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(chip, asked, running=True))
            for chip in range(chips)
        ]
        for card in cards:
            card.fabric = AReadyFabric()

        play(load_every_pair(cards, range(chips)), nothing_on_the_bus)

        every_chip_loads = [
            *(f"card {chip} is sent a load" for chip in range(chips)),
            *(f"card {chip} is waited for" for chip in range(chips)),
        ]
        assert asked == [
            # The program that lets the others in,
            *every_chip_loads,
            # which each chip runs, to open its window,
            *(
                line
                for chip in range(chips)
                for line in (
                    f"card {chip} is sent a run",
                    f"card {chip} is waited for",
                )
            ),
            # and then the program that reaches the others.
            *every_chip_loads,
        ]


class TestWhichNeighbourIsOnEachOfAChipsPorts:
    def test_first_its_row_s_from_the_left_then_its_column_s_from_the_top(
        self,
    ):
        #     0  1  2
        #     3  4  5
        #     6  7  8
        assert neighbours_of(4, rows=3, columns=3) == [3, 5, 1, 7]


class TestAGridOfASizeThereIsNoRoomFor:
    @pytest.mark.parametrize(
        ("rows", "columns", "says"),
        [
            pytest.param(1, 1, "at least two", id="one chip"),
            pytest.param(0, 4, "at least two", id="no rows"),
            pytest.param(16, 16, f"up to {MOST_CHIPS}", id="past the buses"),
            pytest.param(2, 32, "32 neighbours", id="past the forwarder"),
        ],
    )
    def test_is_refused_saying_how_much_there_is(self, rows, columns, says):
        with pytest.raises(ValueError, match=says):
            grid(sp.Board(), rows=rows, columns=columns)


def grid_loading_too_soon(board, **arguments):
    """A grid whose head node runs `loading_too_soon_and_then_in_time`."""
    grid(board, script=loading_too_soon_and_then_in_time, **arguments)


def grid_with_an_error(board, **arguments):
    """A grid `with_an_error` on one of its cards."""
    with_an_error(grid, board, **arguments)


def grid_with_a_crash(board, **arguments):
    """A grid `with_a_crash` on one of its cards."""
    with_a_crash(grid, board, **arguments)


def grid_with_a_warm_card(board, **arguments):
    """A grid `with_a_warm_card` on one of its cards."""
    with_a_warm_card(grid, board, **arguments)


def grid_of_two_users(board, **arguments):
    """A grid whose head node runs `two_users`."""
    grid(board, script=two_users, **arguments)


def two_users(cards, fabric, ids):
    """A head node's script: one user has a channel of every chip and tries
    every pair, and another has the last chip add meanwhile."""
    yield from fabric.bring_up(ids)
    spam = []
    for card in cards:
        spam.append((yield from card.open_channel()))
    eggs = yield from cards[-1].open_channel()
    loaded = yield from load_every_pair(spam, ids)
    adds_one = yield from eggs.load(adding(1))
    adds = yield from eggs.execute(adds_one, struct.pack("<f", 0.5), FLOAT)
    wrong = yield from pairs_that_do_not_reach(spam, ids, loaded)
    pairs = len(ids) * (len(ids) - 1)
    yield from say(f"reached {pairs - len(wrong)} of {pairs} pairs")
    (added,) = struct.unpack("<f", (yield from eggs.wait(adds)))
    yield from say(f"added {added}")


def grid_of_two_workloads(board, **arguments):
    """A grid whose head node runs `two_workloads`."""
    grid(board, script=two_workloads, **arguments)


def two_workloads(cards, fabric, ids):
    """A head node's script: one user has a model split across every chip, and
    another has all of it on the last, which it asks for an answer while a run
    of the first's waits there for the first chip."""
    yield from fabric.bring_up(ids)
    model = transformer.Transformer()
    prompt = transformer.encode(PROMPT)
    split_up = transformer.programs(
        "tensor parallel", model, ids, columns=fabric.columns
    )
    spam = Group(cards, shares=True)
    activations = yield from spam.load(split_up)
    eggs = Instances(cards, model.one_card())
    last = len(cards) - 1
    yield from eggs.start(last)

    def eggs_is_answered():
        tokens = yield from eggs.answer(last, prompt, TOKENS)
        yield from say(
            f"beside the last chip's other user: {transformer.decode(tokens)}"
        )

    tokens = yield from answer_around(
        eggs_is_answered(),
        spam.users,
        activations,
        [program.output_length for program in split_up],
        prompt,
        TOKENS,
    )
    yield from say(f"tokens {transformer.decode(tokens)}")


def loading_too_soon_and_then_in_time(cards, fabric, ids):
    """A head node's script: the first chip is given a program that reaches
    the second, before the fabric is up and after."""
    program = sp.Program()
    program.step(
        tensor_operations.COPY,
        [program.input(BYTES_AN_ACCESS)],
        program.peer(ids[1], 0, BYTES_AN_ACCESS),
    )
    program.output(program.scratch(BYTES_AN_ACCESS))
    try:
        yield from cards[0].load(program.image())
    except sp.FabricNotReady:
        yield from say("refused")
    yield from fabric.bring_up(ids)
    yield from cards[0].load(program.image())
    yield from say("loaded")


def the_report(said, rows, columns, cores, card_image, wall):
    """What a run came to, for a reader."""
    sent = what_was_sent(said)
    # The first chip's link along its row, and its link down its column.
    row_and_column = (
        f"sent {card_name(0)} to {card_name(1)}:",
        f"sent {card_name(0)} to {card_name(columns)}:",
    )
    crossed = sum(each.accesses for each in sent.values())
    forwarded = sum(each.forwarded for each in sent.values())
    return "\n".join(
        [
            f"🧦 a grid of {rows} by {columns}, on {cores} "
            f"core{'s' if cores > 1 else ''}, chips on "
            f"{'Zephyr' if card_image else 'the stand-in'}: {wall:.2f} s by "
            "the wall clock",
            *(f"   {line}" for line in said if line.startswith("reached")),
            f"   {crossed - forwarded} accesses, over {len(sent) // 2} links; "
            f"{forwarded} times a chip between forwarded one",
            *(f"   {line}" for line in said if line.startswith(row_and_column)),
        ]
    )
