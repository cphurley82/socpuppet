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

from torch._dynamo.exc import BackendCompilerFailed  # noqa: E402

import numpy_card  # noqa: E402
from socpuppet.errors import (  # noqa: E402
    AcceleratorError,
    CardMemoryError,
    CardTooHot,
    ChannelLost,
    NoEngine,
    StaleHandle,
)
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

    def test_that_was_unloaded_does_not_load_again_by_itself(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, AddedUp())
        with torch.no_grad():
            model(torch.ones(3))
            backend.seal()
            backend.unload()

            with pytest.raises(RuntimeError, match="load_again"):
                model(torch.ones(3))

    def test_runs_a_shape_it_compiled_before(self):
        backend = CardBackend(numpy_card.Host(), numpy_card.Card())
        model = compiled_by(backend, DoublingThreeAndAddingOneToFour())
        with torch.no_grad():
            model(torch.ones(3))
            model(torch.ones(4))
            backend.seal()

            assert model(torch.ones(3)).tolist() == [2.0, 2.0, 2.0]


class TestACardBackendThatActivatesItsProgram:
    def test_has_an_engine_for_it_and_runs_it(self):
        card = CardWithEngines(2)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        model = compiled_by(backend, Function(lambda x: x * 2))

        answer = model(torch.ones(3))

        assert answer.tolist() == [2.0, 2.0, 2.0]
        assert card.idle_engines == 1

    def test_takes_no_engine_unless_it_is_told_to(self):
        card = CardWithEngines(2)
        model = compiled_by(
            CardBackend(numpy_card.Host(), card), Function(lambda x: x * 2)
        )

        model(torch.ones(3))

        assert card.idle_engines == 2

    def test_that_unloads_it_gives_the_engine_back(self):
        card = CardWithEngines(1)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        compiled_by(backend, Function(lambda x: x * 2))(torch.ones(3))

        backend.unload()

        assert (card.idle_engines, card.loaded) == (1, {})

    def test_has_one_engine_still_when_another_shape_is_compiled(self):
        card = CardWithEngines(2)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        model = compiled_by(backend, Function(lambda x: x * 2))
        model(torch.ones(3))

        answer = model(torch.ones(4))

        assert answer.tolist() == [2.0] * 4
        assert card.idle_engines == 1

    def test_refused_an_engine_leaves_nothing_on_the_card(self):
        card = CardWithEngines(0)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        model = compiled_by(backend, Function(lambda x: x * 2))

        with pytest.raises(BackendCompilerFailed) as failed:
            model(torch.ones(3))

        assert isinstance(failed.value.inner_exception, NoEngine)
        assert card.loaded == {}

    def test_that_lost_its_engine_to_another_runs_again_once_it_is_idle(self):
        card = CardWithEngines(1)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        model = compiled_by(backend, Function(lambda x: x * 2))
        model(torch.ones(3))
        card.is_taken_by_another_when_next_idle()
        with pytest.raises(BackendCompilerFailed):
            model(torch.ones(4))

        card.is_let_go_by_the_other()

        assert model(torch.ones(3)).tolist() == [2.0, 2.0, 2.0]

    def test_whose_channel_was_lost_unloads_without_an_error(self):
        card = CardWithEngines(1)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        compiled_by(backend, Function(lambda x: x * 2))(torch.ones(3))
        card.channel_is_lost()

        backend.unload()

        with pytest.raises(RuntimeError):
            backend.loaded()

    def test_with_no_room_for_a_shape_says_so_though_its_engine_is_gone_too(
        self,
    ):
        card = CardWithEngines(1)
        backend = CardBackend(numpy_card.Host(), card, activates=True)
        model = compiled_by(backend, Function(lambda x: x * 2))
        model(torch.ones(3))
        card.is_taken_by_another_when_next_idle()
        card.has_room_for(entries=1)

        with pytest.raises(BackendCompilerFailed, match="no room"):
            model(torch.ones(4))


class TestACardBackendWhoseRunFails:
    """Its model keeps a total, which a load of the program starts afresh."""

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(
                CardTooHot(
                    "", status=accelerator_response.STATUS_TOO_HOT, detail=1
                ),
                id="stopped as the card got too hot",
            ),
            pytest.param(
                CardMemoryError(
                    "",
                    status=accelerator_response.STATUS_MEMORY_ERROR,
                    detail=0,
                ),
                id="hit by an error of the card's memory",
            ),
        ],
    )
    def test_half_way_loads_the_program_again_once_before_the_next(
        self, failure
    ):
        card = CardThatFails()
        added = compiled_by(CardBackend(numpy_card.Host(), card), AddedUp())
        added(torch.ones(3))
        card.fails_next_with(failure)
        with pytest.raises(type(failure)):
            added(torch.ones(3))

        answers = [added(torch.ones(3)).tolist() for _ in range(2)]

        assert answers == [[1, 1, 1], [2, 2, 2]]

    def test_before_it_began_keeps_what_the_program_had(self):
        card = CardThatFails()
        added = compiled_by(CardBackend(numpy_card.Host(), card), AddedUp())
        added(torch.ones(3))
        card.fails_next_with(
            CardTooHot(
                "",
                status=accelerator_response.STATUS_TOO_HOT,
                detail=accelerator_response.DETAIL_NOT_STARTED,
            )
        )
        with pytest.raises(CardTooHot):
            added(torch.ones(3))

        assert added(torch.ones(3)).tolist() == [2, 2, 2]


class TestACardGroupThatActivatesItsPrograms:
    def test_whose_program_one_card_will_not_load_has_no_engine(self):
        cards = [CardWithEngines(1), CardWithEngines(1)]
        cards[1].has_room_for(entries=0)
        group = CardGroup(numpy_card.Host(), cards, IDS, activates=True)

        with pytest.raises(BackendCompilerFailed, match="no room"):
            group.compile(DOUBLED_BY_EACH, torch.ones(3))

        assert cards[0].idle_engines == 1

    def test_gives_back_every_other_cards_engine_though_one_card_refuses(self):
        cards = [CardWithEngines(1), CardWithEngines(1)]
        group = CardGroup(numpy_card.Host(), cards, IDS, activates=True)
        group.compile(DOUBLED_BY_EACH, torch.ones(3))
        cards[0].will_not_unload()

        with pytest.raises(AcceleratorError):
            group.unload()

        assert cards[1].idle_engines == 1

    def test_has_an_engine_of_each_card(self):
        cards = [CardWithEngines(2), CardWithEngines(2)]
        group = CardGroup(numpy_card.Host(), cards, IDS, activates=True)

        group.compile(DOUBLED_BY_EACH, torch.ones(3))

        assert [card.idle_engines for card in cards] == [1, 1]

    def test_refused_one_cards_engine_has_none_and_names_the_card(self):
        cards = [CardWithEngines(1), CardWithEngines(0)]
        group = CardGroup(numpy_card.Host(), cards, IDS, activates=True)

        with pytest.raises(NoEngine, match="Card 1"):
            group.compile(DOUBLED_BY_EACH, torch.ones(3))

        assert cards[0].idle_engines == 1
        assert [card.loaded for card in cards] == [{}, {}]

    def test_that_was_refused_can_be_compiled_once_there_is_an_engine(self):
        cards = [CardWithEngines(1), CardWithEngines(0)]
        group = CardGroup(numpy_card.Host(), cards, IDS, activates=True)
        with pytest.raises(NoEngine):
            group.compile(DOUBLED_BY_EACH, torch.ones(3))
        cards[1].is_let_go_by_the_other()

        group.compile(DOUBLED_BY_EACH, torch.ones(3))

        assert [card.idle_engines for card in cards] == [0, 0]
        assert [len(card.loaded) for card in cards] == [1, 1]

    def test_called_when_one_cards_engine_was_taken_gives_back_the_others(
        self,
    ):
        cards = [CardWithEngines(1), CardWithEngines(1)]
        group = CardGroup(numpy_card.Host(), cards, IDS, activates=True)
        group.compile(DOUBLED_BY_EACH, torch.ones(3))
        cards[1].is_taken_by_another_when_next_idle()
        group.unload()

        with pytest.raises(NoEngine, match="Card 1"):
            group(torch.ones(3))

        assert cards[0].idle_engines == 1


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


def entries_of(image):
    """How many entries the program `image` has."""

    def word(at):
        return int.from_bytes(image[at:][:4], "little")

    if word(accelerator_program.VERSION) != accelerator_program.VERSION_THIRD:
        return 1
    return word(accelerator_program.ENTRIES)


class WithRoomForOneEntry(numpy_card.Card):
    """🎭 A card in numpy that will not load a program of several entries."""

    def load(self, image):
        if entries_of(image) > 1:
            raise AcceleratorError(
                "The card has no room for the program.",
                status=accelerator_response.STATUS_NO_ROOM,
                detail=0,
            )
        return super().load(image)


class CardThatFails(numpy_card.Card):
    """🎭 A card in numpy, one of whose runs fails when it is told to."""

    _failure = None

    def fails_next_with(self, failure):
        self._failure = failure

    def run(self, handle, given, output_length, *, entry=0):
        failure, self._failure = self._failure, None
        if failure is not None:
            raise failure
        return super().run(handle, given, output_length, entry=entry)


class CardWithEngines(numpy_card.Card):
    """🎭 A card in numpy, with so many engines that are idle to begin with.

    As the card's firmware has it, a program that is activated is run by its
    activation alone, and is not unloaded.
    """

    def __init__(self, engines):
        super().__init__()
        self.idle_engines = engines
        self._activations = {}
        self._another_is_waiting = False
        self._lost = False
        self._most_entries = 16
        self._unloads = True

    def load(self, image):
        if entries_of(image) > self._most_entries:
            raise AcceleratorError(
                "The card has no room for the program.",
                status=accelerator_response.STATUS_NO_ROOM,
                detail=0,
            )
        return super().load(image)

    def activate(self, handle):
        if not self.idle_engines:
            raise NoEngine(
                "The card has no idle engine.",
                status=accelerator_response.STATUS_NO_ENGINE,
                detail=0,
            )
        self.idle_engines -= 1
        activation = self.next_handle()
        self._activations[activation] = handle
        return activation

    def deactivate(self, activation):
        self._refuse_if_lost()
        del self._activations[activation]
        self.idle_engines += 1
        if self._another_is_waiting:
            self.idle_engines -= 1

    def unload(self, handle):
        self._refuse_if_lost()
        assert handle not in self._activations.values()
        if not self._unloads:
            raise AcceleratorError(
                "The card will not unload the program.",
                status=accelerator_response.STATUS_BAD_HANDLE,
                detail=0,
            )
        super().unload(handle)

    def run(self, handle, given, output_length, *, entry=0):
        assert handle not in self._activations.values()
        program = self._activations.get(handle, handle)
        return super().run(program, given, output_length, entry=entry)

    def is_taken_by_another_when_next_idle(self):
        self._another_is_waiting = True

    def is_let_go_by_the_other(self):
        self._another_is_waiting = False
        self.idle_engines += 1

    def has_room_for(self, *, entries):
        self._most_entries = entries

    def will_not_unload(self):
        self._unloads = False

    def channel_is_lost(self):
        self._lost = True

    def _refuse_if_lost(self):
        if self._lost:
            raise ChannelLost("The card was reset, and the channel with it.")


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


#: The accelerator IDs of a group of two cards, and a part for each.
IDS = (0x0A, 0x2B)
DOUBLED_BY_EACH = [Function(lambda x: x * 2), Function(lambda x: x * 2)]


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
