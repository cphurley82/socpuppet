"""🧵 PyTorch on a grid of simulated cards: one model, split sixteen ways.

    this process: PyTorch ══ vfio-user ══ the simulation's process:
     CardGroup(..., columns=4)             sixteen cards, 4 by 4, no switch

The cards are a grid's, served from a process of their own
(`serve_a_grid_in_a_process`), and this process is their head node, a
vfio-user client (`socpuppet.vfio_user.connect_to_the_grid`), with the
fabric brought up by `sp.GridFabricManager`. The tiny Llama
(`socpuppet.llama.tiny`) is split layer by layer across all sixteen and
compiled with `socpuppet.torch_backend`. Told how many cards are in a row,
the cards add their parts up along each row and then down each column, so
they must answer with the tokens PyTorch gives on the CPU, and no card
must pass on anything for another. On 🎭 the stand-in for the cards'
firmware and on their Zephyr firmware; what crossed the links goes into
the test report. They need PyTorch and a build with libvfio-user.
"""

import contextlib
import tempfile

import pytest

from socpuppet import _core

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

from greedy import answered, context, pytorchs_answer  # noqa: E402
from socpuppet import llama  # noqa: E402
from socpuppet.boards.grid import FIRST_ID  # noqa: E402
from socpuppet.boards.served_grid import (  # noqa: E402
    serve_a_grid_in_a_process,
)
from socpuppet.grid_fabric_manager import GridFabricManager  # noqa: E402
from socpuppet.torch_backend import CardGroup  # noqa: E402
from socpuppet.vfio_user import connect_to_the_grid  # noqa: E402

pytestmark = [
    pytest.mark.skipif(
        not _core.has_vfio_user,
        reason="🐧 this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
    ),
    pytest.mark.usefixtures("fresh_dynamo"),
    pytest.mark.long,
]

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
ROWS, COLUMNS = 4, 4
CARDS = ROWS * COLUMNS
IDS = [FIRST_ID + number for number in range(CARDS)]
#: How much of the shared memory each card's driver is given: room for its
#: sixteenth of the tiny Llama, whole, as a load copies it.
SHARE = 4 * 1024 * 1024


@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
class TestAModelSplitAcrossAGridOfFourByFour:
    def test_answers_with_pytorchs_tokens_and_no_card_passes_anything_on(
        self, firmware, cards_run, record_property
    ):
        model, prompt = llama.tiny(), llama.encode(llama.PROMPT)
        parts = [
            llama.tensor_parallel(model, rank=rank, ranks=CARDS)
            for rank in range(CARDS)
        ]

        with (
            the_grid(firmware, cards_run) as (grid, fabric),
            on_every_card(grid, parts, columns=fabric.columns) as logits_of,
        ):
            answer, differences = answered(model, prompt, logits_of)
            sent = grid.host.carry_out(fabric.traffic())

        record_property("report", report(cards_run, answer, differences, sent))
        assert answer == pytorchs_answer(model, prompt)
        assert len(sent) == CARDS * (ROWS + COLUMNS - 2)
        assert sum(each.forwarded for each in sent) == 0
        assert all(each.writes > 0 for each in sent)


@contextlib.contextmanager
def the_grid(firmware, cards_run):
    """The grid's cards, served, connected and their fabric brought up."""
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_a_grid_in_a_process(
            directory,
            rows=ROWS,
            columns=COLUMNS,
            card_image=firmware(IMAGE) if cards_run == "Zephyr" else None,
        ) as served,
        connect_to_the_grid(served.sockets, memory_per_card=SHARE) as grid,
    ):
        fabric = GridFabricManager(grid.forwarders, grid.cards, columns=COLUMNS)
        grid.host.carry_out(fabric.bring_up(IDS))
        yield grid, fabric


@contextlib.contextmanager
def on_every_card(grid, parts, *, columns):
    """The logits of a model split into `parts`, one on each card: the
    last card's."""
    group = CardGroup(grid.host, grid.cards, IDS, columns=columns)
    group.compile(parts, context())
    try:
        yield lambda tokens: group(tokens)[-1]
    finally:
        group.unload()


def report(cards_run, answer, differences, sent):
    """The run in words: its tokens, and what crossed the links."""
    return (
        f"🧦 the tiny Llama by torch.compile, tensor parallel across a "
        f"{ROWS} by {COLUMNS} grid, on {cards_run}: tokens {answer}, "
        f"logits within {max(differences):.2g} of PyTorch's; across the {len(sent)} ways of the links "
        f"{sum(each.reads + each.writes + each.atomics for each in sent)} "
        f"accesses of {sum(each.bytes for each in sent)} bytes, of which "
        f"passed on {sum(each.forwarded for each in sent)}"
    )
