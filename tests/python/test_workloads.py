"""🧵 `socpuppet.workloads`: what a workload that shares a card leaves behind.

The blade's tests have the workloads at work (test_blade.py). Here is what
those would not notice. The cards' firmware is 🎭 the Python stand-in
throughout.
"""

import pytest

import socpuppet as sp
from card_programs import adding, take_an_engine_of
from socpuppet import transformer
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    card_registers,
    scripted_firmware,
)
from socpuppet.regs import accelerator_response
from socpuppet.transformer import PROMPT, TOKENS
from socpuppet.workloads import Group, Instances

CARDS = 2


@pytest.fixture
def on_two_cards():
    """Runs `steps(cards)` as the host of two cards that have an engine and a
    data channel each. Returns what they return."""

    def run(steps):
        returned = []

        def host():
            cards = yield from bring_up_the_cards()
            returned.append((yield from steps(cards)))

        board = accelerator(
            host=host,
            cards=CARDS,
            firmware=[scripted_firmware().script for _ in range(CARDS)],
            channels=1,
        )
        board.platform.build()
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


@pytest.mark.platform
class TestInstancesOfAModel:
    def test_one_refused_an_engine_leaves_its_channel_for_the_next_try(
        self, on_two_cards
    ):
        model = transformer.Transformer()
        prompt = transformer.encode(PROMPT)

        def steps(cards):
            handle = yield from cards[0].load(adding(1))
            the_only_engine = yield from cards[0].activate(handle)
            eggs = Instances(cards, model.one_card())
            with pytest.raises(sp.NoEngine):
                yield from eggs.start(0)
            yield from cards[0].deactivate(the_only_engine)
            # A card has one data channel: it is free, or there is none.
            yield from eggs.start(0)
            return (yield from eggs.answer(0, prompt, TOKENS))

        answer = on_two_cards(steps)

        assert answer == model.generate(prompt, TOKENS)

    def test_one_that_cannot_answer_is_named_by_its_card(self, on_two_cards):
        def steps(cards):
            eggs = Instances(cards, transformer.Transformer().one_card())
            yield from eggs.start(1)
            yield from reset_through_its_register(card_registers(1))
            with pytest.raises(sp.StaleHandle) as failure:
                yield from eggs.answer(1, transformer.encode(PROMPT), TOKENS)
            return failure.value.__notes__

        notes = on_two_cards(steps)

        assert notes == ["It was the instance on card 1."]


@pytest.mark.platform
class TestAGroupThatSharesItsCards:
    def test_has_an_engine_again_of_a_card_that_was_reset(self, on_two_cards):
        def steps(cards):
            whole = transformer.Transformer().one_card()
            group = Group(cards, shares=True)
            yield from group.load([whole] * CARDS)
            yield from reset_through_its_register(card_registers(1))
            yield from cards[1].recover()
            after_the_reset = yield from cards[1].identify()
            yield from group.load_one(1, whole)
            loaded_again = yield from cards[1].identify()
            return after_the_reset.idle_engines, loaded_again.idle_engines

        after_the_reset, loaded_again = on_two_cards(steps)

        assert (after_the_reset, loaded_again) == (1, 0)

    def test_refused_an_engine_gives_its_programs_back_by_unloading(
        self, on_two_cards
    ):
        def steps(cards):
            group = Group(cards, shares=True)
            yield from take_an_engine_of(cards[1])
            before = yield from programs_and_engines(cards)
            with pytest.raises(sp.NoEngine, match="Card 1"):
                yield from group.load(whole_models())
            yield from group.unload()
            return before, (yield from programs_and_engines(cards))

        before, after = on_two_cards(steps)

        assert after == before

    def test_refused_an_engine_it_once_had_gives_its_programs_back_too(
        self, on_two_cards
    ):
        def steps(cards):
            group = Group(cards, shares=True)
            yield from group.load(whole_models())
            yield from group.unload()
            yield from take_an_engine_of(cards[1])
            before = yield from programs_and_engines(cards)
            with pytest.raises(sp.NoEngine):
                yield from group.load(whole_models())
            yield from group.unload()
            return before, (yield from programs_and_engines(cards))

        before, after = on_two_cards(steps)

        assert after == before

    def test_can_unload_and_load_again_after_a_card_would_not_load_its_program(
        self, on_two_cards
    ):
        def steps(cards):
            group = Group(cards, shares=True)
            yield from group.load(whole_models())
            yield from group.unload()
            with pytest.raises(sp.AcceleratorError) as refusal:
                yield from group.load([whole_models()[0], with_no_steps()])
            yield from group.unload()
            yield from group.load(whole_models())
            return refusal.value.status, (
                yield from programs_and_engines(cards)
            )

        status, after = on_two_cards(steps)

        assert status == accelerator_response.STATUS_BAD_PROGRAM
        assert [idle for _, idle in after] == [0, 0]

    def test_refused_an_engine_does_not_load_one_cards_program_alone(
        self, on_two_cards
    ):
        def steps(cards):
            group = Group(cards, shares=True)
            yield from take_an_engine_of(cards[1])
            with pytest.raises(sp.NoEngine):
                yield from group.load(whole_models())
            before = yield from programs_and_engines(cards)
            with pytest.raises(
                ValueError, match="nothing to run on its other cards"
            ):
                yield from group.load_one(0, whole_models()[0])
            return before, (yield from programs_and_engines(cards))

        before, after = on_two_cards(steps)

        assert after == before

    def test_refused_an_engine_after_a_reset_does_not_load_one_alone_either(
        self, on_two_cards
    ):
        def steps(cards):
            group = Group(cards, shares=True)
            yield from group.load(whole_models())
            for number, card in enumerate(cards):
                yield from reset_through_its_register(card_registers(number))
                yield from card.recover()
            yield from take_an_engine_of(cards[1])
            with pytest.raises(sp.NoEngine):
                yield from group.load(whole_models())
            with pytest.raises(ValueError, match="nothing to run"):
                yield from group.load_one(0, whole_models()[0])
            return (yield from programs_and_engines(cards))

        # Each card has the program that `load` left it, and card 1 its own
        # user's.
        assert on_two_cards(steps) == [(1, 1), (2, 0)]

    @pytest.mark.parametrize("shares", [True, False])
    def test_that_was_unloaded_does_not_load_one_cards_program_alone(
        self, on_two_cards, shares
    ):
        def steps(cards):
            group = Group(cards, shares=shares)
            yield from group.load(whole_models())
            yield from group.unload()
            with pytest.raises(ValueError, match="nothing to run"):
                yield from group.load_one(0, whole_models()[0])
            return (yield from programs_and_engines(cards))

        assert on_two_cards(steps) == [(0, 1)] * CARDS


def whole_models():
    """A program for each of the two cards."""
    return [transformer.Transformer().one_card()] * CARDS


def with_no_steps():
    """A program that no card will load."""
    program = sp.Program()
    program.output(program.input(4))
    return program


def programs_and_engines(cards):
    """How many programs each card holds, and how many engines are idle."""
    found = []
    for card in cards:
        identity = yield from card.identify()
        found.append((identity.programs, identity.idle_engines))
    return found
