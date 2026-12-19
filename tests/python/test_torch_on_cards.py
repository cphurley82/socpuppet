"""🧵 PyTorch on the simulated cards: torch.compile, with the cards' backend.

    this process: PyTorch ══ vfio-user ══ the simulation's process:
     torch.compile(model,                   four cards, 🎭 the switch
       backend=CardBackend(...))

The cards are the blade's four and its switch, served from a process of
their own (`serve_in_a_process`), and this process is their host, as a
vfio-user client (`socpuppet.vfio_user.connect_to_the_blade`), with the
fabric brought up by `sp.FabricManager`. PyTorch compiles the tiny Llama
(`socpuppet.llama.tiny`) for them with `socpuppet.torch_backend`, on one
card, and split across four as a pipeline and layer by layer; each must
answer the prompt with the tokens PyTorch gives on the CPU.

Each runs on 🎭 the stand-in for the cards' firmware and on their Zephyr
firmware. The largest difference in logits, and what crossed the
scale-up link, go into the test report. They need PyTorch and a build
with libvfio-user.
"""

import contextlib
import tempfile

import pytest

from socpuppet import _core

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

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
]

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: How much of the shared memory each card's driver is given: room for its
#: program, whole, as a load copies it, and for a run's input and logits.
SHARE = 4 * 1024 * 1024

FIRMWARE = pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
#: Each way to split the model, by name: what makes card `rank`'s part.
SPLITS = {
    "tensor parallel": llama.tensor_parallel,
    "pipeline parallel": llama.pipeline_stage,
}


@FIRMWARE
class TestTheTinyModelCompiledForOneCard:
    def test_answers_the_prompt_with_pytorchs_tokens(
        self, firmware, cards_run, record_property
    ):
        model = llama.tiny()

        with the_blade(firmware, cards_run) as (blade, _):
            backend = CardBackend(blade.host, blade.cards[0])
            compiled = torch.compile(
                model, backend=backend, dynamic=False, fullgraph=True
            )
            answer, differences = answered(model, compiled_logits(compiled))
            backend.unload()

        record_property(
            "report",
            f"🧦 the tiny Llama by torch.compile, one card, on {cards_run}: "
            f"tokens {answer}, logits within {max(differences):.2g} of "
            "PyTorch's",
        )
        assert answer == pytorchs_answer(model)


@FIRMWARE
@pytest.mark.parametrize("split", ["tensor parallel", "pipeline parallel"])
class TestTheTinyModelSplitAcrossFourCards:
    def test_answers_the_prompt_with_pytorchs_tokens(
        self, firmware, cards_run, split, record_property
    ):
        model = llama.tiny()
        part_of = SPLITS[split]
        parts = [
            part_of(model, rank=rank, ranks=CARDS) for rank in range(CARDS)
        ]

        with the_blade(firmware, cards_run) as (blade, fabric):
            group = CardGroup(blade.host, blade.cards, IDS)
            group.compile(parts, context())
            answer, differences = answered(
                model, lambda tokens: group(tokens)[-1]
            )
            sent = blade.host.carry_out(fabric.traffic())
            group.unload()

        record_property(
            "report",
            f"🧦 the tiny Llama by torch.compile, {split} across "
            f"{CARDS} cards, on {cards_run}: tokens {answer}, logits within "
            f"{max(differences):.2g} of PyTorch's; across the link "
            + ", ".join(
                f"card{rank or ''} {each.writes} writes of {each.bytes} bytes"
                for rank, each in enumerate(sent)
            ),
        )
        assert answer == pytorchs_answer(model)


@contextlib.contextmanager
def the_blade(firmware, cards_run):
    """The blade's cards and switch, served, connected and brought up."""
    card_image = firmware(IMAGE) if cards_run == "Zephyr" else None
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory, cards=CARDS, card_image=card_image, scale_up=True
        ) as served,
        connect_to_the_blade(served.sockets, memory_per_card=SHARE) as blade,
    ):
        fabric = FabricManager(blade.switch, blade.cards)
        blade.host.carry_out(fabric.bring_up(IDS))
        yield blade, fabric


def answered(model, logits_of):
    """What `logits_of` answers the prompt with, and how far each run's
    logits were from PyTorch's own for `model`."""
    differences = []

    def checked(tokens):
        logits = logits_of(tokens)
        with torch.no_grad():
            expected = model(tokens).logits
        differences.append(float((logits - expected).abs().max()))
        return logits

    return llama.answer(checked, prompt(), llama.TOKENS), differences


def compiled_logits(compiled):
    """The logits of the model torch.compile made, for some tokens."""

    def logits_of(tokens):
        with torch.no_grad():
            return compiled(tokens).logits

    return logits_of


def pytorchs_answer(model):
    """The tokens PyTorch's own greedy search answers the prompt with."""
    with torch.no_grad():
        made = model.generate(
            torch.tensor([prompt()]),
            max_new_tokens=llama.TOKENS,
            min_new_tokens=llama.TOKENS,
            do_sample=False,
        )
    return made[0, len(prompt()) :].tolist()


def prompt():
    """The prompt, as the tiny model's tokens."""
    return llama.encode(llama.PROMPT)


def context():
    """A context of the length the model is compiled for: its shape."""
    return torch.zeros(1, llama.CONTEXT, dtype=torch.long)
