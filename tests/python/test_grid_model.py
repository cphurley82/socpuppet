"""🧵 A model on the grid: the chips share a transformer, and answer a prompt.

    card  ══ card1       each chip has a part of every layer, and they add
     ║        ║          their parts up along each row, and then down each
    card2 ══ card3       column, so that no chip forwards for another

The board is `socpuppet.boards.grid_model`'s (docs/grid.md): the grid, and
a head node that has its chips answer a prompt with the small transformer
of `socpuppet.transformer`. The answer must be numpy's, which is one
card's too (tests/python/test_transformer.py), whatever the grid's size and
wherever it is placed.

🎓 What crossed the links says how the chips shared the work. An all-reduce
has a chip send its part and an atomic that says it is there:

- by rows and then columns, to each of its neighbours, `rows + columns - 2`
  of them, and nothing is forwarded;
- every to every, to each of the other `rows * columns - 1`, most of which
  are neither in its row nor in its column, and a chip between forwards
  what is for them.

Each run's wall time, and what crossed the links, go into the test report
(`report`): no test asserts on a wall time. All are free-running.
"""

import functools
import time

import numpy as np
import pytest

import socpuppet as sp
from grid_talk import (
    A_GRID_IS_STUCK,
    ACCESSES_A_PART,
    ALL_REDUCES,
    EACH_WAY,
    PART,
    Sent,
    the_answer,
    the_head_node_is_done,
    the_head_node_said,
    what_was_sent,
)
from socpuppet import transformer
from socpuppet.accelerator_messages import WORD
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.grid import grid
from socpuppet.boards.grid_model import grid_model
from socpuppet.boards.scripted_host import say
from socpuppet.collectives import run_together
from socpuppet.transformer import PROMPT, TOKENS

#: The chips' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: With a key-value cache on the chips, a run is one token's, and there is
#: one for each token of the prompt and for each of the answer's but the
#: last; a part is one position's.
ALL_REDUCES_WITH_A_CACHE = (len(PROMPT) + TOKENS - 1) * transformer.LAYERS * 2
PART_WITH_A_CACHE = transformer.WIDTH * 4 + WORD.size


@pytest.fixture(scope="module")
def numpy_s_answer():
    """The tokens plain numpy answers the prompt with, as letters."""
    model = transformer.Transformer()
    tokens = model.generate(transformer.encode(PROMPT), TOKENS)
    return transformer.decode(tokens)


@pytest.fixture(scope="module")
def numpy_s_logits():
    """The logits plain numpy works out for the prompt, one after another."""
    return transformer.Transformer().logits(transformer.encode(PROMPT)).ravel()


@pytest.fixture
def the_grid(record_property):
    """Runs the model on a grid on `cores` cores, and reports what came of
    it and its wall time. Returns what its head node said."""

    def run(rows, columns, cores=1, card_image=None, **arguments):
        started = time.perf_counter()
        board_run = sp.run_on_cores(
            grid_model,
            cores=cores,
            until=the_head_node_is_done,
            timeout=A_GRID_IS_STUCK,
            rows=rows,
            columns=columns,
            card_image=card_image,
            **arguments,
        )
        wall = time.perf_counter() - started
        said = the_head_node_said(board_run.transcript)
        how = ", ".join(f"{name}={value}" for name, value in arguments.items())
        record_property(
            "report",
            f"🧦 a model on a grid of {rows} by {columns}, on {cores} "
            f"core{'s' if cores > 1 else ''}, chips on "
            f"{'Zephyr' if card_image else 'the stand-in'}"
            f"{f', {how}' if how else ''}: {wall:.2f} s by the wall clock\n"
            + what_crossed(said),
        )
        return said

    return run


@pytest.fixture
def the_logits(record_property, numpy_s_logits):
    """Runs one step of the model on the prompt, on a 4 by 4 grid. Returns
    each chip's logits, and reports how far they are from numpy's."""

    def run(every_to_every):
        board_run = sp.run_on_cores(
            grid_saying_its_logits,
            cores=1,
            until=the_head_node_is_done,
            timeout=A_GRID_IS_STUCK,
            rows=4,
            columns=4,
            every_to_every=every_to_every,
        )
        logits = [
            np.frombuffer(
                bytes.fromhex(line.removeprefix("logits ")), dtype="<f4"
            )
            for line in the_head_node_said(board_run.transcript)
            if line.startswith("logits ")
        ]
        furthest = max(
            (abs(each - numpy_s_logits).max() for each in logits), default=0
        )
        record_property(
            "report",
            "🧦 the logits of a 4 by 4 grid, added up "
            f"{'every to every' if every_to_every else 'by rows and columns'}: "
            f"at most {furthest:.1e} from numpy's, of up to "
            f"{abs(numpy_s_logits).max():.1f}",
        )
        return logits

    return run


@pytest.mark.platform
class TestAModelSplitAcrossEveryChipOfAGrid:
    @pytest.mark.parametrize(
        ("rows", "columns", "cores"),
        [
            pytest.param(2, 2, 1, id="2 by 2, in one kernel"),
            pytest.param(2, 2, 5, id="2 by 2, a core for each"),
            pytest.param(2, 4, 1, id="2 by 4, in one kernel"),
            pytest.param(4, 4, 1, id="4 by 4, in one kernel"),
            pytest.param(4, 4, 8, id="4 by 4, on eight"),
            pytest.param(8, 8, 1, id="8 by 8, in one kernel"),
        ],
    )
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, the_grid, numpy_s_answer, rows, columns, cores
    ):
        said = the_grid(rows, columns, cores=cores)

        assert the_answer(said) == [numpy_s_answer]

    @pytest.mark.parametrize(
        ("rows", "columns", "cores"),
        [
            pytest.param(2, 2, 1, id="2 by 2, in one kernel"),
            pytest.param(4, 4, 1, id="4 by 4, in one kernel"),
            pytest.param(4, 4, 8, id="4 by 4, on eight"),
            # 64 CPUs, their memories and their firmware are 2 GiB.
            pytest.param(
                8, 8, 1, marks=pytest.mark.long, id="8 by 8, in one kernel"
            ),
        ],
    )
    def test_answers_it_with_the_same_tokens_on_zephyr(
        self, the_grid, firmware, numpy_s_answer, rows, columns, cores
    ):
        said = the_grid(
            rows, columns, cores=cores, card_image=str(firmware(IMAGE))
        )

        assert the_answer(said) == [numpy_s_answer]


@pytest.mark.platform
@pytest.mark.parametrize(
    "every_to_every",
    [
        pytest.param(False, id="by rows and columns"),
        pytest.param(True, id="every to every"),
    ],
)
class TestTheLogitsOfAFourByFourGrid:
    def test_are_the_same_on_every_chip_to_the_last_bit(
        self, the_logits, every_to_every
    ):
        logits = the_logits(every_to_every)

        assert len(logits) == 16
        assert len({each.tobytes() for each in logits}) == 1

    def test_are_numpy_s_within_a_tolerance(
        self, the_logits, numpy_s_logits, every_to_every
    ):
        # 🎓 The chips add their parts in another order than one card's
        # multiply does, so the last bits differ. The tolerance is the
        # blade's (test_transformer.py); the report has how far they are.
        first, *_ = the_logits(every_to_every)

        assert first == pytest.approx(numpy_s_logits, rel=1e-4, abs=1e-4)


@pytest.mark.platform
class TestWhatCrossesTheLinksOfAFourByFourGrid:
    def test_by_rows_and_then_columns_each_neighbour_is_sent_each_part_and_none_is_forwarded(
        self, the_grid
    ):
        sent = what_was_sent(the_grid(4, 4))

        # Sixteen chips with three neighbours along the row and three
        # along the column.
        assert list(sent.values()) == [EACH_WAY] * (16 * 6)

    def test_every_to_every_a_column_s_links_carry_mostly_what_is_forwarded(
        self, the_grid
    ):
        sent = what_was_sent(the_grid(4, 4, every_to_every=True))

        # Along the row first: a row's link carries a chip's parts for the
        # four chips of the far one's column, and a column's link carries
        # its row's four chips' parts for one, three of them forwarded.
        one_pair = ALL_REDUCES * ACCESSES_A_PART
        along_a_row = sent[card_name(0), card_name(1)]
        down_a_column = sent[card_name(0), card_name(4)]
        assert (along_a_row.accesses, along_a_row.forwarded) == (
            4 * one_pair,
            0,
        )
        assert (down_a_column.accesses, down_a_column.forwarded) == (
            4 * one_pair,
            3 * one_pair,
        )


@pytest.mark.platform
class TestAnEightByEightGridWithARowOnEachOfEightCores:
    # 🎓 Sixty-five SoCs on eight cores are the head node and row 0, and
    # then a row to a process: every link of a column joins two processes.
    @pytest.mark.parametrize(
        "chips_run",
        [
            pytest.param("the stand-in"),
            pytest.param("Zephyr", marks=pytest.mark.long),
        ],
    )
    def test_answers_the_prompt_with_numpy_s_tokens_and_no_chip_forwards(
        self, the_grid, firmware, numpy_s_answer, chips_run
    ):
        card_image = str(firmware(IMAGE)) if chips_run == "Zephyr" else None

        said = the_grid(8, 8, cores=8, card_image=card_image)

        assert the_answer(said) == [numpy_s_answer]
        # Sixty-four chips with seven neighbours along the row and seven
        # along the column.
        assert list(what_was_sent(said).values()) == [EACH_WAY] * (64 * 14)


@pytest.mark.platform
class TestAModelWithACacheOnTheChipsOfAGrid:
    @pytest.mark.parametrize(
        ("rows", "columns", "cores", "split"),
        [
            pytest.param(4, 4, 1, "tensor parallel", id="4 by 4"),
            pytest.param(4, 4, 8, "tensor parallel", id="4 by 4, on eight"),
            pytest.param(8, 8, 1, "tensor parallel", id="8 by 8"),
            pytest.param(2, 2, 1, "pipeline parallel", id="2 by 2, a pipeline"),
        ],
    )
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, the_grid, numpy_s_answer, rows, columns, cores, split
    ):
        said = the_grid(rows, columns, cores=cores, split=split, cache=True)

        assert the_answer(said) == [numpy_s_answer]

    def test_answers_it_with_the_same_tokens_on_zephyr(
        self, the_grid, firmware, numpy_s_answer
    ):
        said = the_grid(4, 4, card_image=str(firmware(IMAGE)), cache=True)

        assert the_answer(said) == [numpy_s_answer]

    def test_each_neighbour_is_sent_one_position_s_part_where_it_was_sent_the_context_s(
        self, the_grid
    ):
        sent = what_was_sent(the_grid(4, 4, cache=True))

        each_way = Sent(
            accesses=ALL_REDUCES_WITH_A_CACHE * ACCESSES_A_PART,
            bytes=ALL_REDUCES_WITH_A_CACHE * PART_WITH_A_CACHE,
            forwarded=0,
            forwarded_bytes=0,
        )
        # Sixteen chips with three neighbours along the row and three
        # along the column. More parts than without a cache, for the
        # prompt's tokens are a run each now, and each a thirty-second the
        # size.
        assert list(sent.values()) == [each_way] * (16 * 6)


@pytest.mark.platform
class TestAModelSplitAsAPipelineAcrossATwoByTwoGrid:
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, the_grid, numpy_s_answer
    ):
        said = the_grid(2, 2, split="pipeline parallel")

        assert the_answer(said) == [numpy_s_answer]

    def test_the_chip_between_forwards_what_goes_from_one_row_s_end_to_the_next(
        self, the_grid
    ):
        said = the_grid(2, 2, split="pipeline parallel")

        # card1, at the end of row 0, hands its activations to card2, at
        # the start of row 1: along the row to card, and down to card2.
        forwarded = {
            link: (sent.forwarded, sent.forwarded_bytes)
            for link, sent in what_was_sent(said).items()
            if sent.forwarded
        }
        assert forwarded == {
            (card_name(0), card_name(2)): (
                TOKENS * ACCESSES_A_PART,
                TOKENS * PART,
            )
        }


def grid_saying_its_logits(board, *, every_to_every, **arguments):
    """A grid whose head node runs `saying_its_logits`."""
    grid(
        board,
        script=functools.partial(
            saying_its_logits, every_to_every=every_to_every
        ),
        **arguments,
    )


def saying_its_logits(cards, fabric, ids, *, every_to_every):
    """A head node's script: one step of the model on the prompt, and each
    chip's logits, as hexadecimal digits."""
    yield from fabric.bring_up(ids)
    programs = transformer.programs(
        "tensor parallel",
        transformer.Transformer(),
        ids,
        columns=None if every_to_every else fabric.columns,
    )
    handles = []
    for card, program in zip(cards, programs, strict=True):
        handles.append((yield from card.load(program.image())))
    outputs = yield from run_together(
        cards,
        handles,
        [transformer.context(transformer.encode(PROMPT))] * len(cards),
        [program.output_length for program in programs],
    )
    for output in outputs:
        yield from say(f"logits {output.hex()}")


def what_crossed(said):
    """What crossed every link in all, and the first chip's, for a reader."""
    sent = what_was_sent(said).values()
    accesses, bytes_, forwarded, forwarded_bytes = (
        sum(each) for each in zip(*sent, strict=True)
    )
    return "\n".join(
        [
            f"   tokens {', '.join(the_answer(said))}",
            f"   over {len(sent) // 2} links, both ways: {accesses} "
            f"accesses, {bytes_} bytes, of which forwarded {forwarded} "
            f"accesses, {forwarded_bytes} bytes",
            *(
                f"   {line}"
                for line in said
                if line.startswith(f"sent {card_name(0)} to ")
            ),
        ]
    )
