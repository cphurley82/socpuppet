"""🧵 vLLM serving a prompt from the simulated cards, through socpuppet's plugin.

    the operator: the fabric up ══ vfio-user ══ the simulation's process:
    vLLM's workers, one a rank   ══ vfio-user ══  four cards, 🎭 the switch

The blade's four cards and its switch are served from a process of their
own (`serve_in_a_process`). The operator, this process, brings the fabric
up first, as a blade's fabric manager does before anything runs on it,
and keeps the switch to read its counters (`socpuppet_vllm.vfio_user`).
Then vLLM serves a model split four ways, in a process of its own,
through the plugin: each of its workers is a rank, a vfio-user client of
its own card, and the model is vLLM's own, its weights sharded by vLLM,
its all-reduces carried out by the cards. It must answer with plain
vLLM's tokens on the CPU: stories42M's (`vllm_serving.REFERENCE`), on 🎭
the stand-in for the cards' firmware and on their Zephyr firmware, with
its tokens, its times on the wall and what crossed the scale-up link in
the test report; and a seeded tiny Llama's, on the stand-in. They need
vLLM and a build with libvfio-user.
"""

import contextlib
import tempfile

import pytest
import torch

from socpuppet import _core

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

import transformers
from socpuppet_vllm import cards
from socpuppet_vllm.vfio_user import the_fabric_up

from socpuppet import stories
from socpuppet.boards.blade import CARDS, IDS
from socpuppet.boards.guest_accelerator import serve_in_a_process
from vllm_serving import (
    PROMPT,
    REFERENCE,
    STORIES42M,
    generate,
    generate_on_the_cpu,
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
MiB = 1024 * 1024
#: Each card's memory, and each worker's memory its card's DMA reaches:
#: room for its quarter of stories42M, 40 MB, whole, as a load copies it.
CARD_MEMORY = 256 * MiB
SHARED = 96 * MiB


@contextlib.contextmanager
def the_cards(card_image=None):
    """🧵 The blade's cards served, the fabric up, and how vLLM finds them.

    Yields what vLLM's environment needs to be told, and the fabric, to
    read what crossed the link.
    """
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=CARDS,
            card_image=card_image,
            scale_up=True,
            memory_size=CARD_MEMORY,
        ) as served,
        the_fabric_up(served.sockets, IDS) as fabric,
    ):
        yield (
            {
                cards.WHERE: f"vfio-user:{directory}",
                cards.SHARED_MEMORY: str(SHARED),
            },
            fabric,
        )


def crossed(fabric):
    """What each card sent across the link, in words."""
    return ", ".join(
        f"card{rank} {each.writes} writes of {each.bytes} bytes"
        for rank, each in enumerate(fabric.traffic())
    )


@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
def test_vllm_serves_the_prompt_from_four_cards_with_its_cpu_tokens(
    firmware, cards_run, record_property
):
    model = stories.fetch_stories42m(STORIES42M)
    card_image = firmware(IMAGE) if cards_run == "Zephyr" else None

    with the_cards(card_image) as (environment, fabric):
        answered = generate(
            model, tensor_parallel=CARDS, environment=environment
        )
        traffic = crossed(fabric)

    record_property("report", report(cards_run, answered, traffic))
    assert answered["tokens"] == REFERENCE


def report(cards_run, answered, traffic):
    """The run in words: its tokens, its times and what crossed the link."""
    return (
        f"🧦 vLLM on four cards, {cards_run}: {PROMPT!r} → "
        f"{answered['tokens']} {answered['text']!r}, the engine started in "
        f"{answered['started']:.1f} s (the cards' programs compiled and "
        f"loaded) and answered in {answered['answered']:.1f} s; across the "
        f"link {traffic}"
    )


def seeded_tiny_llama(into):
    """A Llama of seeded random weights, with no tokenizer.

    Its 8 query heads and 4 key-value heads split four ways, so that two
    of a card's queries share its key-value head (grouped-query
    attention), and its output layer is its own, not the embedding's:
    two things stories42M has not.
    """
    torch.manual_seed(0)
    config = transformers.LlamaConfig(
        vocab_size=256,
        hidden_size=256,
        intermediate_size=512,
        num_hidden_layers=2,
        num_attention_heads=8,
        num_key_value_heads=4,
        max_position_embeddings=64,
        tie_word_embeddings=False,
        # Weights far from 0, so that no two tokens come close to a tie.
        initializer_range=0.2,
        dtype=torch.float32,
    )
    transformers.LlamaForCausalLM(config).save_pretrained(into)
    return into


def test_vllm_serves_a_seeded_tiny_llama_from_four_cards_as_on_the_cpu(
    tmp_path,
):
    model = seeded_tiny_llama(tmp_path / "tiny")
    prompt = [1, 2, 3, 4, 5]
    on_the_cpu = generate_on_the_cpu(model, prompt_tokens=prompt)

    with the_cards() as (environment, _):
        on_the_cards = generate(
            model,
            tensor_parallel=CARDS,
            environment=environment,
            prompt_tokens=prompt,
        )

    assert on_the_cards["tokens"] == on_the_cpu["tokens"]
