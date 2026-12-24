"""🧵 vLLM serving a prompt from a grid of sixteen simulated cards.

    the operator: the fabric up ══ vfio-user ══ the simulation's process:
    vLLM's workers, one a rank   ══ vfio-user ══  sixteen cards, 4 by 4,
                                                   each joined to its row
                                                   and column, no switch

A grid's cards are served from a process of their own
(`serve_in_a_process`). The operator, this process, brings the
fabric up with the grid's fabric manager and lets the cards go
(`socpuppet_vllm.vfio_user.the_grid_up`). Then vLLM serves a model split
sixteen ways, in a process of its own, through the plugin: each of its
sixteen workers is a rank, a vfio-user client of its own card, and the
cards add their parts up along each row and then down each column. It
must answer with plain vLLM's tokens on the CPU
(`vllm_serving.SMOL_LLAMA_220M_REFERENCE`), every card must have sent
its part to each of its six neighbours, and none must have passed
anything on for another. On 🎭 the stand-in for the cards' firmware and on
their Zephyr firmware, with the tokens, the times on the wall and what
crossed the links in the test report. They need vLLM and a build with
libvfio-user.

The model is smol_llama-220M-GQA, whose 32 heads split sixteen ways:
vLLM refuses to split stories42M's 8 so.
"""

import contextlib
import tempfile
from types import SimpleNamespace

import pytest

from socpuppet import _core

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

from socpuppet_vllm import cards
from socpuppet_vllm.vfio_user import the_grid_up

from socpuppet import llama
from socpuppet.boards.grid import FIRST_ID
from socpuppet.boards.guest_accelerator import serve_in_a_process
from vllm_serving import (
    PROMPT,
    SMOL_LLAMA_220M,
    SMOL_LLAMA_220M_AT_ONCE,
    SMOL_LLAMA_220M_REFERENCE,
    STEPS,
    generate,
    generate_at_once,
    runs_of_one_request,
    runs_the_cards_said,
    sent_to_each_peer,
)

pytestmark = [
    pytest.mark.skipif(
        not _core.has_vfio_user,
        reason="🐧 this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
    ),
    pytest.mark.long,
]

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
ROWS, COLUMNS = 4, 4
CARDS = ROWS * COLUMNS
IDS = [FIRST_ID + number for number in range(CARDS)]
MiB = 1024 * 1024
#: Each card's memory, and each worker's memory its card's DMA reaches:
#: room for its sixteenth of the model, a program of 56 MB, whole, as a
#: load copies it.
CARD_MEMORY = 128 * MiB
SHARED = 64 * MiB


@contextlib.contextmanager
def the_grid(firmware, cards_run):
    """🧵 The grid's cards served, the fabric up, and how vLLM finds them.

    `told` is what vLLM's environment needs to be told, and `fabric` the
    operator's.
    """
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            rows=ROWS,
            columns=COLUMNS,
            card_image=firmware(IMAGE) if cards_run == "Zephyr" else None,
            memory_size=CARD_MEMORY,
        ) as served,
        the_grid_up(served.sockets, IDS, columns=COLUMNS) as fabric,
    ):
        yield SimpleNamespace(
            told={
                cards.WHERE: f"vfio-user:{directory}",
                cards.SHARED_MEMORY: str(SHARED),
            },
            fabric=fabric,
        )


# 💡 The prompt in one run from the caches, and the whole context: a prompt
# in several runs is held to its counts on the blade's four cards.
@pytest.mark.parametrize("step", ["from pages", "of the whole context"])
@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
def test_vllm_serves_the_prompt_from_a_grid_of_sixteen_with_its_cpu_tokens(
    firmware, cards_run, step, record_property
):
    model = llama.fetch_smol_llama_220m(SMOL_LLAMA_220M)

    with the_grid(firmware, cards_run) as grid:
        answered = generate(
            model,
            tensor_parallel=CARDS,
            environment={**grid.told, **STEPS[step].told},
        )
        sent = grid.fabric.traffic()

    record_property(
        "report", report(f"{cards_run}, a step {step}", answered, sent)
    )
    assert answered["tokens"] == SMOL_LLAMA_220M_REFERENCE
    assert_each_card_sent_its_six_neighbours(
        sent,
        sent_to_each_peer(
            model,
            runs_of_one_request(answered, step),
            rows=ROWS,
            columns=COLUMNS,
        ),
    )


@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
def test_vllm_serves_five_prompts_asked_at_once_from_a_grid_of_sixteen_in_fewer_runs_than_one_after_another(
    firmware, cards_run, record_property
):
    model = llama.fetch_smol_llama_220m(SMOL_LLAMA_220M)
    asked = SMOL_LLAMA_220M_AT_ONCE

    with the_grid(firmware, cards_run) as grid:
        answered = generate_at_once(
            model, list(asked), tensor_parallel=CARDS, environment=grid.told
        )
        sent = grid.fabric.traffic()

    runs = runs_the_cards_said(answered)
    record_property(
        "report",
        f"🧦 vLLM on a {ROWS} by {COLUMNS} grid, {cards_run}, {len(asked)} "
        f"prompts at once: answered in {answered[0]['answered']:.1f} s, in "
        f"{len(runs)} runs, {answered[0]['runs']} as positions, answers "
        f"and how many; across the links "
        f"{sum(each.bytes for each in sent)} bytes",
    )
    assert [each["tokens"] for each in answered] == list(asked.values())
    # 💡 One after another, each request is a run for its prompt and one
    # for each token after it but the last: 40 runs. Together it is the
    # first's eight steps and the fifth's eight after them, a run each,
    # and two more at most for a step of more slots than a run's eight:
    # the prompts are of 6, 5, 4, 8 and 4 tokens to this model too, so
    # the count is the blade's (`test_vllm_on_cards.py`), whichever of
    # them vLLM's scheduler had heard of by its first step.
    assert len(runs) <= 2 * len(SMOL_LLAMA_220M_REFERENCE) + 2
    # And nothing crossed the links but what those runs send.
    assert_each_card_sent_its_six_neighbours(
        sent, sent_to_each_peer(model, runs, rows=ROWS, columns=COLUMNS)
    )


def assert_each_card_sent_its_six_neighbours(sent, each_peer):
    """Every card sent each of its six neighbours every part, and passed
    none on: its own along its row, and its row's down its column, their
    sum or, of the logits, each one's share. `each_peer` is what a card
    sends one (`sent_to_each_peer`)."""
    assert len(sent) == CARDS * (ROWS + COLUMNS - 2)
    assert sum(each.forwarded for each in sent) == 0, sent
    along_a_row = [
        each
        for each in sent
        if each.card // COLUMNS == each.neighbour // COLUMNS
    ]
    down_a_column = [each for each in sent if each not in along_a_row]
    assert {(each.writes, each.bytes) for each in along_a_row} == {
        (each_peer.parts, each_peer.bytes_to_one_of_its_row)
    }
    assert {(each.writes, each.bytes) for each in down_a_column} == {
        (each_peer.parts, each_peer.bytes_to_one_of_its_column)
    }


def report(cards_run, answered, sent):
    """The run in words: its tokens, its times and what crossed the links."""
    accesses = sum(each.reads + each.writes + each.atomics for each in sent)
    return (
        f"🧦 vLLM on a {ROWS} by {COLUMNS} grid, {cards_run}: {PROMPT!r} → "
        f"{answered['tokens']} {answered['text']!r}, the engine started in "
        f"{answered['started']:.1f} s (the cards' programs compiled and "
        f"loaded) and answered in {answered['answered']:.1f} s; across the "
        f"{len(sent)} ways of the links {accesses} accesses of "
        f"{sum(each.bytes for each in sent)} bytes, of which passed on "
        f"{sum(each.forwarded for each in sent)}"
    )
