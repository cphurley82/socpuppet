"""🧵 A small transformer of ours: in numpy, on one card, and split across four.

    host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

The model is `socpuppet.transformer`'s, with weights from a seed and a
vocabulary of letters. numpy answers the prompt with no simulator at all,
and the cards must answer it with the same tokens: one card alone, the
four split layer by layer (tensor parallel) and the four as a pipeline.
The cards have 🎭 the Python stand-in for their firmware here;
tests/python/test_blade.py runs the same on the Zephyr firmware, and
placed onto cores.
"""

import numpy as np
import pytest

import socpuppet as sp
from socpuppet import transformer
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.collectives import run_together

PROMPT = "the puppet show begins"
#: How many tokens each answer has: as many as fit after the prompt.
TOKENS = 8
CARDS = 4
#: The accelerator IDs the fabric manager gives the cards, by rank.
IDS = [0x0A, 0x2B, 0x3C, 0x4D]


@pytest.fixture(scope="module")
def model():
    return transformer.Transformer(seed=transformer.SEED)


@pytest.fixture(scope="module")
def numpy_s_answer(model):
    return model.generate(transformer.encode(PROMPT), TOKENS)


class TestTheSmallTransformer:
    def test_its_vocabulary_spells_a_prompt_and_spells_it_back(self):
        assert transformer.decode(transformer.encode(PROMPT)) == PROMPT

    def test_split_layer_by_layer_across_a_number_of_cards_that_does_not_share_its_heads_is_refused(
        self, model
    ):
        with pytest.raises(ValueError, match=r"3 cards.*4 heads"):
            model.split_layer_by_layer(rank=0, ids=IDS[:3])

    def test_split_layer_by_layer_across_more_cards_than_a_block_has_units_is_refused(
        self, model
    ):
        with pytest.raises(ValueError, match=r"128 cards.*64 units"):
            model.split_layer_by_layer(rank=0, ids=range(128))

    def test_split_a_way_there_is_not_is_refused(self, model):
        with pytest.raises(ValueError, match=r"'spam'.*'tensor parallel'"):
            transformer.programs("spam", model, IDS)

    def test_split_as_a_pipeline_across_a_number_of_cards_that_does_not_share_its_layers_is_refused(
        self, model
    ):
        with pytest.raises(ValueError, match=r"3 cards.*4 layers"):
            model.split_as_a_pipeline(rank=0, ids=IDS[:3])


@pytest.mark.platform
class TestOneCard:
    def test_answers_the_prompt_with_the_tokens_numpy_gives(
        self, model, numpy_s_answer
    ):
        def host():
            card = (yield from bring_up_the_cards())[0]
            return (
                yield from transformer.answer(
                    [card],
                    [model.one_card()],
                    transformer.encode(PROMPT),
                    TOKENS,
                )
            )

        assert run_on_one_card(host) == numpy_s_answer


@pytest.mark.platform
class TestFourCardsSplitLayerByLayer:
    def test_answer_the_prompt_with_the_tokens_numpy_gives(
        self, model, numpy_s_answer
    ):
        def host(cards):
            return (
                yield from transformer.answer(
                    cards,
                    [
                        model.split_layer_by_layer(rank=rank, ids=IDS)
                        for rank in range(CARDS)
                    ],
                    transformer.encode(PROMPT),
                    TOKENS,
                )
            )

        assert run_on_four_cards(host) == numpy_s_answer

    def test_every_card_works_out_the_same_logits_to_the_last_bit(self, model):
        outputs = run_on_four_cards(first_logits_of(model, layer_by_layer))

        assert len(set(outputs)) == 1

    def test_their_logits_are_numpys_within_a_tolerance(self, model):
        # 🎓 The cards add their parts in another order than one card's
        # multiply does, so the last bits differ.
        outputs = run_on_four_cards(first_logits_of(model, layer_by_layer))

        numpy_s = model.logits(transformer.encode(PROMPT))
        for output in outputs:
            assert as_logits(output) == pytest.approx(
                numpy_s, rel=1e-4, abs=1e-4
            )


@pytest.mark.platform
class TestFourCardsSplitAsAPipeline:
    def test_answer_the_prompt_with_the_tokens_numpy_gives(
        self, model, numpy_s_answer
    ):
        def host(cards):
            return (
                yield from transformer.answer(
                    cards,
                    [
                        model.split_as_a_pipeline(rank=rank, ids=IDS)
                        for rank in range(CARDS)
                    ],
                    transformer.encode(PROMPT),
                    TOKENS,
                )
            )

        assert run_on_four_cards(host) == numpy_s_answer


def layer_by_layer(model, rank):
    return model.split_layer_by_layer(rank=rank, ids=IDS)


def first_logits_of(model, split):
    """A host's steps that run one step of the model, split as `split`
    says, on the prompt, and return each card's output."""

    def host(cards):
        programs = [split(model, rank) for rank in range(CARDS)]
        handles = []
        for card, program in zip(cards, programs, strict=True):
            handles.append((yield from card.load(program.image())))
        return (
            yield from run_together(
                cards,
                handles,
                [transformer.context(transformer.encode(PROMPT))] * CARDS,
                [program.output_length for program in programs],
            )
        )

    return host


def as_logits(output):
    """A card's logits, a row for each position of the context."""
    return np.frombuffer(output, dtype="<f4").reshape(
        transformer.CONTEXT, len(transformer.VOCABULARY)
    )


def run_on_one_card(host):
    """Runs `host`, a script, on a board of one card, and returns what it
    returns."""
    returned = []

    def script():
        returned.append((yield from host()))

    board = accelerator(host=script, firmware=scripted_firmware().script)
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
    (value,) = returned
    return value


def run_on_four_cards(host):
    """Runs `host(cards)`, a script, on four cards on a scale-up link with
    the fabric brought up, and returns what it returns."""
    returned = []

    def script():
        cards = yield from bring_up_the_cards()
        switch = yield from bring_up_the_switch()
        yield from sp.FabricManager(switch, cards).bring_up(IDS)
        returned.append((yield from host(cards)))

    board = accelerator(
        host=script,
        cards=CARDS,
        scale_up=True,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
    (value,) = returned
    return value
