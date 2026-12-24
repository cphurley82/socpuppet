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

import numpy_card  # noqa: E402
from socpuppet.errors import AcceleratorError, StaleHandle  # noqa: E402
from socpuppet.lowering import LoweringError, receive, send  # noqa: E402
from socpuppet.regs import accelerator_program, accelerator_response  # noqa: E402
from socpuppet.torch_backend import CardBackend, CardGroup  # noqa: E402

pytestmark = pytest.mark.usefixtures("fresh_dynamo")


class TestACardBackend:
    def test_given_a_second_shape_has_one_program_of_two_entries(self):
        card = Card()
        backend = CardBackend(Host(), card)
        model = compiled_by(backend, Function(lambda x: x * 2))
        model(torch.ones(3))

        model(torch.ones(4))

        assert backend.lowered.program.entries == 2
        assert len(card.loaded) == 1

    def test_runs_each_shape_from_its_own_entry_of_the_program(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, DoublingThreeAndAddingOneToFour())
        with torch.no_grad():
            model(torch.ones(3))
            model(torch.ones(4))

            four = model(torch.tensor([1.0, 2.0, 3.0, 4.0]))
            three = model(torch.tensor([1.0, 2.0, 3.0]))

        assert four.tolist() == [2.0, 3.0, 4.0, 5.0]
        assert three.tolist() == [2.0, 4.0, 6.0]

    def test_held_back_says_which_entry_the_call_was_of(self):
        backend = CardBackend(Host(), Card())
        model = compiled_by(backend, Function(lambda x: x * 2))
        model(torch.ones(3))
        model(torch.ones(4))

        with backend.held_back():
            model(torch.ones(3))

        assert backend.held_entry is backend.entries[ENTRY_OF_THREE]

    def test_given_a_shape_the_card_cannot_run_keeps_the_program_it_had(self):
        card = numpy_card.Card()
        backend = CardBackend(numpy_card.Host(), card)
        model = compiled_by(
            backend,
            Function(lambda x: torch.sin(x) if x.shape[0] == 4 else x * 2),
        )
        with torch.no_grad():
            model(torch.ones(3))
            had = set(card.loaded)

            with pytest.raises(Exception, match="no step for"):
                model(torch.ones(4))

            assert set(card.loaded) == had
            assert model(torch.ones(3)).tolist() == [2.0, 2.0, 2.0]

    def test_whose_card_will_not_load_a_second_shape_runs_the_first_still(self):
        card = WithRoomForOneEntry()
        backend = CardBackend(numpy_card.Host(), card)
        model = compiled_by(backend, Function(lambda x: x * 2))
        with torch.no_grad():
            model(torch.ones(3))

            with pytest.raises(Exception, match="no room"):
                model(torch.ones(4))

            assert len(card.loaded) == 1
            assert len(backend.entries) == 1
            assert model(torch.ones(3)).tolist() == [2.0, 2.0, 2.0]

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


class TestACardBackendWhoseModelKeepsSomething:
    def test_has_one_shapes_run_read_what_anothers_left(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, AddedUp())
        with torch.no_grad():
            model(torch.zeros(3))
            model(torch.zeros(1))

            model(torch.tensor([1.0, 2.0, 3.0]))
            total = model(torch.tensor([10.0]))

        assert total.tolist() == [11.0, 12.0, 13.0]

    def test_starts_what_it_keeps_afresh_when_a_new_shape_is_compiled(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, AddedUp())
        with torch.no_grad():
            model(torch.tensor([1.0, 2.0, 3.0]))

            total = model(torch.tensor([10.0]))

        assert total.tolist() == [10.0, 10.0, 10.0]


class TestACardBackendThatIsSealed:
    def test_refuses_a_shape_it_has_not_compiled(self):
        backend = CardBackend(Host(), Card())
        model = compiled_by(backend, Function(lambda x: x * 2))
        model(torch.ones(3))
        backend.seal()

        with pytest.raises(Exception, match="sealed"):
            model(torch.ones(4))

    def test_refuses_to_compile_again_for_a_model_that_has_changed(self):
        backend = CardBackend(Host(), Card())
        times = Times(2)
        model = compiled_by(backend, times)
        model(torch.ones(3))
        backend.seal()
        times.number = 3

        with pytest.raises(Exception, match="sealed"):
            model(torch.ones(3))

    def test_that_refuses_a_shape_keeps_what_its_program_kept_on_the_card(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, AddedUp())
        with torch.no_grad():
            model(torch.tensor([1.0, 2.0, 3.0]))
            backend.seal()
            with pytest.raises(Exception, match="sealed"):
                model(torch.tensor([10.0]))

            total = model(torch.tensor([1.0, 1.0, 1.0]))

        assert total.tolist() == [2.0, 3.0, 4.0]

    def test_runs_a_shape_it_compiled_before(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, DoublingThreeAndAddingOneToFour())
        with torch.no_grad():
            model(torch.ones(3))
            model(torch.ones(4))
            backend.seal()

            assert model(torch.ones(3)).tolist() == [2.0, 2.0, 2.0]


class TestACardGroup:
    def test_refuses_other_shapes_whose_collectives_pass_different_amounts(
        self,
    ):
        cards = [Card(), Card()]
        group = CardGroup(Host(), cards, ids=(0x0A, 0x2B))
        parts = [
            Function(lambda x: send(x, 1)),
            Function(lambda x: receive([8], 0)[: x.shape[0]] + x),
        ]
        group.compile(parts, torch.ones(8))

        with pytest.raises(LoweringError, match="cut alike"):
            group(torch.ones(4))

    def test_that_refuses_other_shapes_keeps_the_programs_it_had(self):
        cards = [Card(), Card()]
        group = CardGroup(Host(), cards, ids=(0x0A, 0x2B))
        parts = [
            Function(lambda x: send(x, 1)),
            Function(lambda x: receive([8], 0)[: x.shape[0]] + x),
        ]
        group.compile(parts, torch.ones(8))

        with pytest.raises(LoweringError):
            group(torch.ones(4))

        assert [len(card.loaded) for card in cards] == [1, 1]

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


class DoublingThreeAndAddingOneToFour(torch.nn.Module):
    """Twice its input of three numbers, or one more than its input of
    any other length: a model that does something else for each shape."""

    def forward(self, x):
        return x * 2 if x.shape[0] == 3 else x + 1


class Times(torch.nn.Module):
    """Its input times `number`, a plain attribute of the module."""

    def __init__(self, number):
        super().__init__()
        self.number = number

    def forward(self, x):
        return x * self.number


class WithRoomForOneEntry(numpy_card.Card):
    """🎭 A card in numpy that will not load a program of several entries."""

    def load(self, image):
        version = int.from_bytes(
            image[accelerator_program.VERSION :][:4], "little"
        )
        if version == accelerator_program.VERSION_THIRD:
            raise AcceleratorError(
                "The card has no room for the program.",
                status=accelerator_response.STATUS_NO_ROOM,
                detail=0,
            )
        return super().load(image)


class AddedUp(torch.nn.Module):
    """A buffer of three numbers that each call adds its input to, and
    answers with a copy of: an input of one number is added to all three.

    💡 A copy, as PyTorch answers a call that returns the buffer itself
    with this machine's buffer, which the card's runs do not keep up.
    """

    def __init__(self):
        super().__init__()
        self.register_buffer("total", torch.zeros(3))

    def forward(self, x):
        self.total.add_(x)
        return self.total.clone()


def compiled_by(backend, model):
    """`model`, as torch.compile makes it with `backend` for fixed shapes."""
    return torch.compile(model, backend=backend, dynamic=False, fullgraph=True)


#: The entry of the first shape of a model compiled for three numbers and
#: then for four.
ENTRY_OF_THREE = 0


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

    def run(self, handle, given, output_length, *, entry=0):
        self._refuse_unless_loaded(handle)
        return bytes(output_length)

    def _refuse_unless_loaded(self, handle):
        if handle not in self.loaded:
            raise StaleHandle(f"The card has no program {handle}.")


class Host:
    """🎭 A host that carries out what it is asked by handing it back."""

    def carry_out(self, steps):
        return steps
