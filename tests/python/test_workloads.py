"""🧵 `socpuppet.workloads`: what a workload that shares a card leaves behind.

The blade's tests have the workloads at work (test_blade.py). Here is what
those would not notice. The cards' firmware is 🎭 the Python stand-in
throughout.
"""

import pytest

import socpuppet as sp
from card_programs import adding
from socpuppet import transformer
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    card_registers,
    scripted_firmware,
)
from socpuppet.transformer import PROMPT, TOKENS
from socpuppet.workloads import Instances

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
