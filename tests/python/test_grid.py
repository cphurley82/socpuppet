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

🎓 From those counters alone a test can tell which way everything went. An
access from one chip to another crosses a link of its own row first, and
then, if the other is in another row, a link of a column. So of a grid of
R rows and C columns:

- a **row's link** carries, one way, what its chip has for the far chip
  and for the R - 1 others of the far chip's column: R pairs' accesses,
  none of them forwarded, since a row's link is always the first;
- a **column's link** carries what its chip has for the far chip, and what
  the C - 1 others of its chip's row have for it, which its chip only
  forwards: C pairs' accesses, C - 1 of them forwarded.

Were any access to go another way, or by three links, some link would have
carried more than that and another less.

Each run's wall time goes into the test report (`report`): no test asserts
on one. All are free-running.
"""

import time

import pytest

import socpuppet as sp
from grid_talk import (
    Sent,
    the_head_node_is_done,
    the_head_node_said,
    what_was_sent,
)
from socpuppet import tensor_operations
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.grid import MOST_CHIPS, grid, neighbours_of
from socpuppet.boards.scripted_host import say

#: The chips' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: What a chip does to another: it reads a word of its memory, and writes one.
ACCESSES_A_PAIR = 2
BYTES_AN_ACCESS = 4
#: How long a run may take, of the head node's simulated time, before it is
#: called stuck. An 8 by 8 grid with a process for each SoC takes two of
#: these seconds here, since the head node's clock runs on while it waits
#: for another process, and a slower machine lets it run on further.
STUCK = sp.ms(60_000)


@pytest.fixture
def the_grid(record_property):
    """Runs a grid on `cores` cores and reports what came of it, and its
    wall time. Returns what its head node said, line by line."""

    def run(rows, columns, cores=1, card_image=None, board=grid):
        started = time.perf_counter()
        board_run = sp.run_on_cores(
            board,
            cores=cores,
            until=the_head_node_is_done,
            timeout=STUCK,
            rows=rows,
            columns=columns,
            card_image=card_image,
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


def what_was_reached(said):
    """How many pairs were, and any that was not, as the head node says it."""
    return [line for line in said if line.startswith(("reached", "wrong"))]


def every_pair(rows, columns):
    """What it says if each chip read and wrote every other's word right."""
    chips = rows * columns
    pairs = chips * (chips - 1)
    return [f"reached {pairs} of {pairs} pairs"]


def by_the_rule(rows, columns):
    """What every chip sends each neighbour, once each has reached every
    other, if everything goes along the row first and then the column."""

    def sent(pairs, forwarded):
        accesses, passed_on = (
            each * ACCESSES_A_PAIR for each in (pairs, forwarded)
        )
        return Sent(
            accesses,
            accesses * BYTES_AN_ACCESS,
            passed_on,
            passed_on * BYTES_AN_ACCESS,
        )

    on_a_row, on_a_column = sent(rows, 0), sent(columns, columns - 1)
    chips = range(rows * columns)
    return {
        (card_name(one), card_name(other)): on_a_row
        if one // columns == other // columns
        else on_a_column
        for one in chips
        for other in chips
        if one != other
        and (
            one // columns == other // columns
            or one % columns == other % columns
        )
    }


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
