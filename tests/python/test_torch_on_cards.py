"""🧵 PyTorch on the simulated cards: torch.compile, with the cards' backend.

    this process: PyTorch ══ vfio-user ══ the simulation's process:
     torch.compile(model,                   four cards, 🎭 the switch
       backend=CardBackend(...))

The cards are the blade's four and its switch, served from a process of
their own (`serve_in_a_process`), and this process is their host, as a
vfio-user client (`socpuppet.vfio_user.connect_to_the_blade`), with the
fabric brought up by `sp.FabricManager`. PyTorch compiles a language
model for them with `socpuppet.torch_backend`, on one card, and split
across four as a pipeline and layer by layer; each must answer the prompt
with the tokens PyTorch gives on the CPU, greedily.

The models are the tiny Llama (`socpuppet.llama.tiny`) and SmolLM2-135M,
which is fetched from the Hugging Face Hub into build/ the first time
(`socpuppet.llama.fetch_smollm2`). Each runs on 🎭 the stand-in for the
cards' firmware and on their Zephyr firmware. The largest difference in
logits, what crossed the scale-up link and the time on the wall go into
the test report. They need PyTorch and a build with libvfio-user, and
take seconds each, SmolLM2 most of a minute.
"""

import contextlib
import tempfile
import time
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from socpuppet import _core

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

from transformers import AutoTokenizer  # noqa: E402

from greedy import answered, context, pytorchs_answer  # noqa: E402
from socpuppet import llama  # noqa: E402
from socpuppet.boards.blade import CARDS, IDS  # noqa: E402
from socpuppet.boards.guest_accelerator import serve_in_a_process  # noqa: E402
from socpuppet.fabric_manager import FabricManager  # noqa: E402
from socpuppet.torch_backend import CardBackend, CardGroup  # noqa: E402
from socpuppet.vfio_user import connect_to_the_blade  # noqa: E402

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
#: Where SmolLM2's files are kept, once fetched.
SMOLLM2 = Path(__file__).parents[2] / "build" / "models" / "SmolLM2-135M"
MiB = 1024 * 1024

FIRMWARE = pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
#: Each way to split the model, by name: what makes card `rank`'s part.
SPLITS = {
    "tensor parallel": llama.tensor_parallel,
    "pipeline parallel": llama.pipeline_stage,
}


class LanguageModel(NamedTuple):
    """A model to compile, and what the blade needs to run it."""

    name: str
    model: Any
    #: The prompt, as the model's tokens, and how to read tokens.
    prompt: list[int]
    decode: Any
    #: For one card and for four: each card's memory, and how much of the
    #: shared memory each card's driver is given, room for its program
    #: whole, as a load copies it.
    room: dict[int, tuple[int, int]]


@pytest.fixture(scope="module", params=["the tiny Llama", "SmolLM2-135M"])
def language_model(request):
    """Each model, and what it needs of the blade.

    SmolLM2's program is 538 MB on one card and takes 640 MB of its
    memory; on each of four, at most 229 MB, taking 304 MB.
    """
    if request.param == "the tiny Llama":
        return LanguageModel(
            request.param,
            llama.tiny(),
            llama.encode(llama.PROMPT),
            llama.decode,
            {1: (16 * MiB, 4 * MiB), CARDS: (16 * MiB, 4 * MiB)},
        )
    directory = llama.fetch_smollm2(SMOLLM2)
    tokenizer = AutoTokenizer.from_pretrained(directory)
    return LanguageModel(
        request.param,
        llama.smollm2(directory),
        tokenizer(SMOLLM2_PROMPT).input_ids,
        tokenizer.decode,
        {1: (1024 * MiB, 640 * MiB), CARDS: (512 * MiB, 256 * MiB)},
    )


#: What SmolLM2 is asked.
SMOLLM2_PROMPT = "The puppet show begins"


@FIRMWARE
class TestAModelCompiledForOneCard:
    def test_answers_the_prompt_with_pytorchs_tokens(
        self, firmware, cards_run, language_model, report
    ):
        model, prompt = language_model.model, language_model.prompt

        with (
            the_blade(firmware, cards_run, language_model, 1) as (blade, _),
            on_one_card(blade, model) as logits_of,
        ):
            answer, differences = answered(model, prompt, logits_of)

        report(
            f"{language_model.name} by torch.compile, one card, on {cards_run}",
            language_model,
            answer,
            differences,
        )
        assert answer == pytorchs_answer(model, prompt)


@FIRMWARE
@pytest.mark.parametrize("split", ["tensor parallel", "pipeline parallel"])
class TestAModelSplitAcrossFourCards:
    def test_answers_the_prompt_with_pytorchs_tokens(
        self, firmware, cards_run, split, language_model, report
    ):
        model, prompt = language_model.model, language_model.prompt
        parts = [
            SPLITS[split](model, rank=rank, ranks=CARDS)
            for rank in range(CARDS)
        ]

        with (
            the_blade(firmware, cards_run, language_model, CARDS) as (
                blade,
                fabric,
            ),
            on_four_cards(blade, parts) as logits_of,
        ):
            answer, differences = answered(model, prompt, logits_of)
            sent = blade.host.carry_out(fabric.traffic())

        report(
            f"{language_model.name} by torch.compile, {split} across "
            f"{CARDS} cards, on {cards_run}",
            language_model,
            answer,
            differences,
            sent,
        )
        assert answer == pytorchs_answer(model, prompt)


@FIRMWARE
class TestAModelWholeOnACardOfASplitOnes:
    def test_both_answer_the_prompt_with_pytorchs_tokens_turn_about(
        self, firmware, cards_run
    ):
        model, prompt = llama.tiny(), llama.encode(llama.PROMPT)
        parts = [
            llama.tensor_parallel(model, rank=rank, ranks=CARDS)
            for rank in range(CARDS)
        ]

        with (
            a_blade_of_two_users(firmware, cards_run) as (blade, spam, eggs),
            on_four_cards(blade, parts, spam, activates=True) as split_ones,
            on_one_card(blade, model, eggs, activates=True) as whole_ones,
        ):
            answers = turn_about(prompt, split_ones, whole_ones)

        assert answers == [pytorchs_answer(model, prompt)] * 2


@pytest.fixture
def report(record_property):
    """Puts what a test saw in the test report, with its time on the wall.

    The time is from the test's start, once its model is loaded.
    """
    began = time.monotonic()

    def reported(what, language_model, answer, differences, sent=()):
        traffic = ", ".join(
            f"card{rank or ''} {each.writes} writes of {each.bytes} bytes"
            for rank, each in enumerate(sent)
        )
        record_property(
            "report",
            f"🧦 {what}: tokens {answer} "
            f"({language_model.decode(answer)!r}), logits within "
            f"{max(differences):.2g} of PyTorch's, in "
            f"{time.monotonic() - began:.0f} s on the wall"
            + (f"; across the link {traffic}" if traffic else ""),
        )

    return reported


@contextlib.contextmanager
def the_blade(firmware, cards_run, language_model, cards):
    """The blade's cards and switch, served, connected and brought up."""
    card_image = firmware(IMAGE) if cards_run == "Zephyr" else None
    memory_size, share = language_model.room[cards]
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=cards,
            card_image=card_image,
            scale_up=True,
            memory_size=memory_size,
        ) as served,
        connect_to_the_blade(served.sockets, memory_per_card=share) as blade,
    ):
        fabric = FabricManager(blade.switch, blade.cards)
        blade.host.carry_out(fabric.bring_up(IDS[:cards]))
        yield blade, fabric


#: The card both users of `a_blade_of_two_users` are on.
SHARED = 2


@contextlib.contextmanager
def a_blade_of_two_users(firmware, cards_run):
    """The blade, its cards with two channels and two engines each, and the
    channels of two users: spam's, one of each card, and eggs's of one."""
    share = 4 * MiB
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=CARDS,
            card_image=firmware(IMAGE) if cards_run == "Zephyr" else None,
            scale_up=True,
            channels=2,
            engines=2,
        ) as served,
        connect_to_the_blade(served.sockets, memory_per_card=share) as blade,
    ):
        carry_out = blade.host.carry_out
        carry_out(FabricManager(blade.switch, blade.cards).bring_up(IDS))
        spam = [carry_out(card.open_channel()) for card in blade.cards]
        yield blade, spam, carry_out(blade.cards[SHARED].open_channel())


def turn_about(prompt, *models):
    """What each of `models` answers `prompt` with, a token of each in turn."""
    answers = [[] for _ in models]
    for _ in range(llama.TOKENS):
        for answer, logits_of in zip(answers, models, strict=True):
            answer += llama.answer(logits_of, [*prompt, *answer], 1)
    return answers


@contextlib.contextmanager
def on_one_card(blade, model, card=None, *, activates=False):
    """The logits of `model`, compiled for `card`, or the blade's first."""
    backend = CardBackend(
        blade.host, card or blade.cards[0], activates=activates
    )
    compiled = torch.compile(
        model, backend=backend, dynamic=False, fullgraph=True
    )

    def logits_of(tokens):
        with torch.no_grad():
            return compiled(tokens).logits

    try:
        yield logits_of
    finally:
        backend.unload()


@contextlib.contextmanager
def on_four_cards(blade, parts, cards=None, *, activates=False):
    """The logits of a model split into `parts`, one on each card, or on each
    of `cards`, a user's channels: the last card's."""
    group = CardGroup(
        blade.host, cards or blade.cards, IDS, activates=activates
    )
    group.compile(parts, context())
    try:
        yield lambda tokens: group(tokens)[-1]
    finally:
        group.unload()
