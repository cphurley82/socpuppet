"""🧵 A small transformer of ours: in numpy, on one card, and split across four.

    host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

The model is `socpuppet.transformer`'s, with weights from a seed and a
vocabulary of letters. numpy answers the prompt with no simulator at all,
and the cards must answer it with the same tokens: one card alone, the
four split layer by layer (tensor parallel) and the four as a pipeline.
Each is there twice: every run on the whole context, and with a key-value
cache on the cards, a run a token, which must change no token.
The cards have 🎭 the Python stand-in for their firmware here;
tests/python/test_blade.py runs the same on the Zephyr firmware, and
placed onto cores.
"""

import numpy as np
import pytest

import socpuppet as sp
from fake_card import ADriverThatSaysWhatItIsAsked, AReadyFabric, OnlyLoads
from scripts import nothing_on_the_bus, play
from socpuppet import transformer
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.collectives import run_together
from socpuppet.regs import accelerator_response

PROMPT = "the puppet show begins"
#: How many tokens each answer has: as many as fit after the prompt.
TOKENS = 8
#: How many of them a request has answered with when it is taken up again.
FIRST_TOKENS = 3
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


class TestWhenAHostAnswersWithFourCards:
    def test_every_card_is_sent_its_program_before_any_is_waited_for(
        self, model
    ):
        asked = []
        cards = [
            sp.Card(ADriverThatSaysWhatItIsAsked(rank, asked))
            for rank in range(CARDS)
        ]
        for card in cards:
            card.fabric = AReadyFabric()

        # These cards load and do nothing else: the scene ends where the
        # host goes on to run what it loaded.
        with pytest.raises(OnlyLoads):
            play(
                transformer.answer(
                    cards,
                    [layer_by_layer(model, rank) for rank in range(CARDS)],
                    transformer.encode(PROMPT),
                    TOKENS,
                ),
                nothing_on_the_bus,
            )

        assert asked == [
            *(f"card {rank} is sent a load" for rank in range(CARDS)),
            *(f"card {rank} is waited for" for rank in range(CARDS)),
        ]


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


class TestAnAnswerAskedOfLoadedPrograms:
    def test_of_more_tokens_than_the_context_has_positions_is_refused(self):
        prompt = transformer.encode(PROMPT)
        too_many = transformer.CONTEXT - len(prompt) + 1

        steps = transformer.answer_with([], [], [], prompt, too_many)

        with pytest.raises(
            ValueError,
            match=rf"{len(prompt)} tokens.*{too_many}.*{transformer.CONTEXT} positions",
        ):
            next(steps)

    def test_of_more_tokens_than_a_cache_has_positions_is_refused(self):
        prompt = transformer.encode(PROMPT)
        too_many = transformer.CONTEXT - len(prompt) + 1

        steps = transformer.answer_with(
            [], [], [], prompt, too_many, cache=True
        )

        with pytest.raises(
            ValueError,
            match=rf"{len(prompt)} tokens.*{too_many}.*{transformer.CONTEXT} positions",
        ):
            next(steps)

    def test_told_the_cache_holds_the_whole_prompt_is_refused(self):
        prompt = transformer.encode(PROMPT)

        steps = transformer.answer_with(
            [], [], [], prompt, 1, cache=True, cached=len(prompt)
        )

        with pytest.raises(
            ValueError, match=rf"hold {len(prompt)} .* {len(prompt)} tokens"
        ):
            next(steps)


@pytest.mark.platform
class TestOneCardWithACache:
    def test_answers_the_prompt_with_the_tokens_numpy_gives(
        self, model, numpy_s_answer
    ):
        def host():
            card = (yield from bring_up_the_cards())[0]
            return (
                yield from transformer.answer(
                    [card],
                    [model.one_card(cache=True)],
                    transformer.encode(PROMPT),
                    TOKENS,
                    cache=True,
                )
            )

        assert run_on_one_card(host) == numpy_s_answer

    def test_answers_a_second_prompt_as_numpy_does_whatever_the_first_left_in_the_cache(
        self, model, numpy_s_answer
    ):
        # Longer than the prompt and its answer: it leaves a row at every
        # position they go to.
        longer = transformer.encode("an earlier and a longer request")

        def host():
            answer_to = yield from answering_from_a_cache(model)
            yield from answer_to(longer, 1)
            return (yield from answer_to(transformer.encode(PROMPT), TOKENS))

        assert run_on_one_card(host) == numpy_s_answer

    def test_taken_up_again_with_its_cache_whole_answers_the_rest_as_numpy_does(
        self, model, numpy_s_answer
    ):
        prompt = transformer.encode(PROMPT)

        def host():
            answer_to = yield from answering_from_a_cache(model)
            first = yield from answer_to(prompt, FIRST_TOKENS)
            so_far = [*prompt, *first]
            rest = yield from answer_to(
                so_far, TOKENS - FIRST_TOKENS, cached=len(so_far) - 1
            )
            return [*first, *rest]

        assert run_on_one_card(host) == numpy_s_answer

    def test_given_a_prompt_and_asked_for_no_tokens_fills_the_cache_for_the_next(
        self, model, numpy_s_answer
    ):
        prompt = transformer.encode(PROMPT)

        def host():
            answer_to = yield from answering_from_a_cache(model)
            nothing = yield from answer_to(prompt, 0)
            answer = yield from answer_to(
                prompt, TOKENS, cached=len(prompt) - 1
            )
            return nothing, answer

        assert run_on_one_card(host) == ([], numpy_s_answer)

    def test_a_token_at_a_position_past_the_context_fails_the_run(self, model):
        def host():
            card = (yield from bring_up_the_cards())[0]
            program = model.one_card(cache=True)
            handle = yield from card.load(program.image())
            failure = yield from failure_of(
                card.run(
                    handle,
                    transformer.token_at(1, transformer.CONTEXT),
                    program.output_length,
                )
            )
            return failure.status

        assert run_on_one_card(host) == accelerator_response.STATUS_ENGINE_FAULT


@pytest.mark.platform
class TestFourCardsWithACache:
    @pytest.mark.parametrize("split", transformer.SPLITS)
    def test_answer_the_prompt_with_the_tokens_numpy_gives(
        self, model, numpy_s_answer, split
    ):
        def host(cards):
            return (
                yield from transformer.answer(
                    cards,
                    transformer.programs(split, model, IDS, cache=True),
                    transformer.encode(PROMPT),
                    TOKENS,
                    cache=True,
                )
            )

        assert run_on_four_cards(host) == numpy_s_answer

    @pytest.mark.parametrize("split", transformer.SPLITS)
    def test_their_logits_after_the_prompt_are_numpys_within_a_tolerance(
        self, model, split
    ):
        # 💡 The tokens are a blunt check, for a wrong mix of the values
        # often leaves the likeliest token as it was: the logits are not.
        prompt = transformer.encode(PROMPT)

        output = run_on_four_cards(logits_after_the_prompt_of(model, split))

        assert np.frombuffer(output, dtype="<f4") == pytest.approx(
            model.logits(prompt)[len(prompt) - 1], rel=1e-4, abs=1e-4
        )


def answering_from_a_cache(model):
    """Steps that load the model on the one card, with a cache, and return
    `answer_to(prompt, count, cached=0)`: steps that answer with it, as
    `transformer.answer_with` does."""
    card = (yield from bring_up_the_cards())[0]
    program = model.one_card(cache=True)
    handle = yield from card.load(program.image())

    def answer_to(prompt, count, cached=0):
        return (
            yield from transformer.answer_with(
                [card],
                [handle],
                [program.output_length],
                prompt,
                count,
                cache=True,
                cached=cached,
            )
        )

    return answer_to


def logits_after_the_prompt_of(model, split):
    """A host's steps that run the prompt through the four cards, a token a
    run, with a cache, the model split as `split` says, and return the last
    card's output of the last run."""

    def host(cards):
        programs = transformer.programs(split, model, IDS, cache=True)
        handles = []
        for card, program in zip(cards, programs, strict=True):
            handles.append((yield from card.load(program.image())))
        for position, token in enumerate(transformer.encode(PROMPT)):
            outputs = yield from run_together(
                cards,
                handles,
                [transformer.token_at(token, position)] * CARDS,
                [program.output_length for program in programs],
            )
        return outputs[-1]

    return host


def failure_of(steps):
    """Steps that carry out `steps` and return the AcceleratorError they
    raise, or fail if they raise none."""
    try:
        yield from steps
    except sp.AcceleratorError as error:
        return error
    raise AssertionError("The card did what it was asked, and should not.")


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
