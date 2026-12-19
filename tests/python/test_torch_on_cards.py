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
        self, firmware, cards_run, language_model, record_property
    ):
        model = language_model.model
        began = time.monotonic()

        with the_blade(firmware, cards_run, language_model, 1) as (blade, _):
            backend = CardBackend(blade.host, blade.cards[0])
            compiled = torch.compile(
                model, backend=backend, dynamic=False, fullgraph=True
            )
            answer, differences = answered(
                language_model, compiled_logits(compiled)
            )
            backend.unload()

        record_property(
            "report",
            f"🧦 {language_model.name} by torch.compile, one card, on "
            f"{cards_run}: {said(language_model, answer, differences)}, in "
            f"{time.monotonic() - began:.0f} s on the wall",
        )
        assert answer == pytorchs_answer(language_model)


@FIRMWARE
@pytest.mark.parametrize("split", ["tensor parallel", "pipeline parallel"])
class TestAModelSplitAcrossFourCards:
    def test_answers_the_prompt_with_pytorchs_tokens(
        self, firmware, cards_run, split, language_model, record_property
    ):
        part_of = SPLITS[split]
        parts = [
            part_of(language_model.model, rank=rank, ranks=CARDS)
            for rank in range(CARDS)
        ]
        began = time.monotonic()

        with the_blade(firmware, cards_run, language_model, CARDS) as (
            blade,
            fabric,
        ):
            group = CardGroup(blade.host, blade.cards, IDS)
            group.compile(parts, context())
            answer, differences = answered(
                language_model, lambda tokens: group(tokens)[-1]
            )
            sent = blade.host.carry_out(fabric.traffic())
            group.unload()

        record_property(
            "report",
            f"🧦 {language_model.name} by torch.compile, {split} across "
            f"{CARDS} cards, on {cards_run}: "
            f"{said(language_model, answer, differences)}, in "
            f"{time.monotonic() - began:.0f} s on the wall; across the link "
            + ", ".join(
                f"card{rank or ''} {each.writes} writes of {each.bytes} bytes"
                for rank, each in enumerate(sent)
            ),
        )
        assert answer == pytorchs_answer(language_model)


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


def answered(language_model, logits_of):
    """What `logits_of` answers the prompt with, and how far each run's
    logits were from PyTorch's own."""
    differences = []

    def checked(tokens):
        logits = logits_of(tokens)
        with torch.no_grad():
            expected = language_model.model(tokens).logits
        differences.append(float((logits - expected).abs().max()))
        return logits

    return (
        llama.answer(checked, language_model.prompt, llama.TOKENS),
        differences,
    )


def said(language_model, answer, differences):
    """The answer, for the report, and how near PyTorch's its logits were."""
    return (
        f"tokens {answer} ({language_model.decode(answer)!r}), logits "
        f"within {max(differences):.2g} of PyTorch's"
    )


def compiled_logits(compiled):
    """The logits of the model torch.compile made, for some tokens."""

    def logits_of(tokens):
        with torch.no_grad():
            return compiled(tokens).logits

    return logits_of


def pytorchs_answer(language_model):
    """The tokens PyTorch's own greedy search answers the prompt with."""
    prompt = language_model.prompt
    with torch.no_grad():
        made = language_model.model.generate(
            torch.tensor([prompt]),
            max_new_tokens=llama.TOKENS,
            min_new_tokens=llama.TOKENS,
            do_sample=False,
        )
    return made[0, len(prompt) :].tolist()


def context():
    """A context of the length the model is compiled for: its shape."""
    return torch.zeros(1, llama.CONTEXT, dtype=torch.long)
