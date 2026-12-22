"""🧵 The torch.compile backend's bookkeeping, with 🎭 cards that only listen.

`socpuppet.torch_backend` loads what it lowers on a card, through a
host. Here the host and the cards are stand-ins that keep what they are
told and answer with zeros, so what is checked is what the backend asks
of them, not what the cards work out: that is tests/python/
test_torch_on_cards.py's.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

from socpuppet.errors import StaleHandle  # noqa: E402
from socpuppet.lowering import LoweringError, receive, send  # noqa: E402
from socpuppet.torch_backend import CardBackend, CardGroup  # noqa: E402

pytestmark = pytest.mark.usefixtures("fresh_dynamo")


class TestACardBackend:
    def test_given_a_second_shape_refuses_it_as_it_runs_one_program(self):
        backend = CardBackend(Host(), Card())
        model = torch.compile(
            Function(lambda x: x * 2),
            backend=backend,
            dynamic=False,
            fullgraph=True,
        )
        model(torch.ones(3))

        with pytest.raises(Exception, match="one program"):
            model(torch.ones(4))

    def test_when_its_card_was_reset_loads_the_program_again_and_runs_it(self):
        card = Card()
        backend = CardBackend(Host(), card)
        model = torch.compile(
            Function(lambda x: x * 2),
            backend=backend,
            dynamic=False,
            fullgraph=True,
        )
        model(torch.ones(3))
        card.reset()

        backend.load_again()

        assert model(torch.ones(3)).tolist() == [0, 0, 0]

    def test_that_loads_again_leaves_the_card_one_program(self):
        card = Card()
        backend = CardBackend(Host(), card)
        model = torch.compile(
            Function(lambda x: x * 2),
            backend=backend,
            dynamic=False,
            fullgraph=True,
        )
        model(torch.ones(3))

        backend.load_again()

        assert len(card.loaded) == 1


class TestACardGroup:
    def test_refuses_parts_whose_collectives_pass_different_amounts(self):
        cards = [Card(), Card()]
        group = CardGroup(Host(), cards, ids=(0x0A, 0x2B))
        parts = [
            Function(lambda x: send(x, 1)),
            Function(lambda x: receive([8], 0)[:4] + x),
        ]

        with pytest.raises(LoweringError, match="cut alike"):
            group.compile(parts, torch.ones(4))

    def test_that_refuses_its_parts_leaves_nothing_on_the_cards(self):
        cards = [Card(), Card()]
        group = CardGroup(Host(), cards, ids=(0x0A, 0x2B))
        parts = [
            Function(lambda x: send(x, 1)),
            Function(lambda x: receive([8], 0)[:4] + x),
        ]

        with pytest.raises(LoweringError):
            group.compile(parts, torch.ones(4))

        assert [card.loaded for card in cards] == [set(), set()]


class Function(torch.nn.Module):
    """A function, as a module of no weights."""

    def __init__(self, function):
        super().__init__()
        self.function = function

    def forward(self, x):
        return self.function(x)


class Card:
    """🎭 A card that keeps which programs it has, and answers with zeros.

    It refuses the handle of a program it has not got. Each call is what the host is then asked to carry out.
    """

    def __init__(self):
        self.loaded = set()
        self._handles = iter(range(1, 100))

    def load(self, image):
        handle = next(self._handles)
        self.loaded.add(handle)
        return handle

    def reset(self):
        self.loaded.clear()

    def unload(self, handle):
        self._refuse_unless_loaded(handle)
        self.loaded.discard(handle)

    def run(self, handle, given, output_length):
        self._refuse_unless_loaded(handle)
        return bytes(output_length)

    def _refuse_unless_loaded(self, handle):
        if handle not in self.loaded:
            raise StaleHandle(f"The card has no program {handle}.")


class Host:
    """🎭 A host that carries out what it is asked by handing it back."""

    def carry_out(self, steps):
        return steps
