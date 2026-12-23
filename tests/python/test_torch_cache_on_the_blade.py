"""🧵 A Llama with a key-value cache, compiled by PyTorch for four cards.

    PyTorch ══ 🎭 a scripted host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

The model is the tiny Llama (`socpuppet.llama.tiny`), split layer by
layer across the blade's four cards (`llama.tensor_parallel`), each part
with transformers' own static cache (`llama.WithACache`) and compiled by
`torch.compile` with the cards' backend (`socpuppet.torch_backend`). So
each card keeps the keys and values of its own heads, a run is one
token's, and the answer must be PyTorch's on the CPU.

💡 PyTorch is in this process, and so is the simulation: the backend's
host is the board's scripted host, which carries out each thing PyTorch
asks while the simulation runs on (`InTheSimulation`). So this needs no
build with libvfio-user, as tests/python/test_torch_on_cards.py does.
The cards run 🎭 the stand-in for their firmware, and Zephyr.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

import socpuppet as sp  # noqa: E402
from greedy import pytorchs_answer  # noqa: E402
from socpuppet import llama  # noqa: E402
from socpuppet.accelerator_messages import WORD  # noqa: E402
from socpuppet.boards.accelerator import (  # noqa: E402
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.boards.cpu_kit import load_firmware  # noqa: E402
from socpuppet.torch_backend import CardGroup  # noqa: E402

pytestmark = [
    pytest.mark.usefixtures("fresh_dynamo"),
    pytest.mark.platform,
    pytest.mark.long,
]

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
CARDS = 4
#: The accelerator IDs the fabric manager gives the cards, by rank.
IDS = [0x0A, 0x2B, 0x3C, 0x4D]
#: 💡 Two layers, where the tiny Llama has four: a card's part, weights and
#: all, goes through its share of the scripted host's one MiB of memory.
LAYERS = 2
#: How many all-reduces a run has: one after each layer's two blocks.
ALL_REDUCES_A_RUN = LAYERS * 2


@pytest.fixture(params=["the stand-in", "Zephyr"])
def the_blade(request, firmware):
    """A host for PyTorch's backend on a board of four cards, with the
    fabric up: the host, its cards and the fabric manager."""
    host = InTheSimulation()
    image = firmware(IMAGE) if request.param == "Zephyr" else None
    board = accelerator(
        host=host.script,
        cards=CARDS,
        scale_up=True,
        firmware=(
            None
            if image
            else [scripted_firmware().script for _ in range(CARDS)]
        ),
    )
    board.platform.build()
    if image:
        for card in board.cards:
            load_firmware(board.platform, image, via=card.cpu.socket)
    host.platform = board.platform
    cards = host.carry_out(bring_up_the_cards())
    fabric = sp.FabricManager(host.carry_out(bring_up_the_switch()), cards)
    host.carry_out(fabric.bring_up(IDS))
    return host, cards, fabric


class TestATinyLlamaWithACacheSplitAcrossFourCards:
    def test_answers_the_prompt_with_pytorchs_tokens(self, the_blade):
        host, cards, _ = the_blade
        model = llama.tiny(layers=LAYERS)
        prompt = llama.encode(llama.PROMPT)
        logits_of = split_with_a_cache(model, host, cards)

        answer = llama.answer_from_a_cache(logits_of, prompt, llama.TOKENS)

        assert answer == pytorchs_answer(model, prompt)

    def test_each_card_sends_each_other_one_positions_part_after_every_block(
        self, the_blade
    ):
        host, cards, fabric = the_blade
        model = llama.tiny(layers=LAYERS)
        prompt = llama.encode(llama.PROMPT)
        logits_of = split_with_a_cache(model, host, cards)
        before = host.carry_out(fabric.traffic())

        llama.answer_from_a_cache(logits_of, prompt, llama.TOKENS)

        runs = len(prompt) + llama.TOKENS - 1
        sends = runs * ALL_REDUCES_A_RUN * (CARDS - 1)
        # One position's numbers, as 32-bit floats, and an atomic on a word
        # that says they are there.
        part = model.config.hidden_size * 4 + WORD.size
        assert (
            sent_since(before, host, fabric) == [(sends, sends * part)] * CARDS
        )


def sent_since(before, host, fabric):
    """Each card's writes across the link since `before`, and their bytes
    with the atomics', by the switch's counters."""
    return [
        (now.writes - was.writes, now.bytes - was.bytes)
        for now, was in zip(
            host.carry_out(fabric.traffic()), before, strict=True
        )
    ]


def split_with_a_cache(model, host, cards):
    """The logits of `model`, split layer by layer across `cards`, each
    part with a cache and compiled for its card: the last card's, for a
    token and its position."""
    group = CardGroup(host, cards, IDS)
    parts = [
        llama.WithACache(llama.tensor_parallel(model, rank=rank, ranks=CARDS))
        for rank in range(CARDS)
    ]
    group.compile(parts, torch.tensor([[0]]), torch.tensor([0]))
    return lambda token, position: group(token, position)[-1]


class InTheSimulation:
    """🎭 A host for PyTorch's backend that is the board's scripted host.

    `carry_out(steps)` hands the steps to the host's script, and runs the
    simulation until the script has carried them out: so PyTorch, in this
    process, drives the cards of a platform in this process too.
    """

    def __init__(self):
        self.platform = None
        self._asked = []
        self._answered = []

    def script(self):
        """The scripted host's: whatever is asked, as it is asked."""
        while True:
            if self._asked:
                self._answered.append((yield from self._asked.pop()))
            else:
                yield sp.wait(sp.us(1))

    def carry_out(self, steps):
        self._asked.append(steps)
        self.platform.run_until(
            lambda: bool(self._answered), timeout=sp.ms(1000)
        )
        assert self._answered, "The host's script did not carry the steps out."
        (answer,) = self._answered
        self._answered.clear()
        return answer
