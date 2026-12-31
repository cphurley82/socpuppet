"""🧵 How a rank's program is put on its card: `socpuppet_vllm.program`.

A worker asks for a backend for its card, and what it is given depends on
the card and on how many ranks the model has. The card is 🎭 one in numpy,
which says how many engines it has. vLLM itself, with the same, is
test_vllm_on_cards.py's.
"""

from types import SimpleNamespace

import pytest

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

import torch
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.program import backend_for, described
from torch._dynamo.exc import BackendCompilerFailed

import numpy_card
from socpuppet.accelerator_host import Activation
from socpuppet.errors import NoEngine
from socpuppet.lowering import all_reduce
from socpuppet.regs import accelerator_response

pytestmark = pytest.mark.usefixtures("fresh_dynamo")

IDS = (0x0A, 0x2B, 0x3C, 0x4D)


class TestTheProgramOfARankWhoseCardHasSeveralEngines:
    def test_has_an_engine_of_its_own(self):
        card = CardOfEngines(2)
        backend = backend_for(opened(card), rank=0, ranks=1)

        compiled(backend, lambda x: x * 2)(torch.ones(4))

        assert described(backend)["engines"] == [1]

    def test_that_is_refused_one_is_not_compiled(self):
        card = CardOfEngines(2)
        card.has_no_idle_engine()
        backend = backend_for(opened(card), rank=0, ranks=1)

        with pytest.raises(BackendCompilerFailed, match="no idle engine"):
            compiled(backend, lambda x: x * 2)(torch.ones(4))

    def test_that_was_refused_one_as_it_was_loaded_again_is_not_loaded(self):
        card = CardOfEngines(2)
        backend = backend_for(opened(card), rank=0, ranks=1)
        compiled(backend, lambda x: x * 2)(torch.ones(4))
        card.has_no_idle_engine()

        with pytest.raises(NoEngine):
            backend.load_again()

        assert described(backend) == {
            "entries": 1,
            "loaded": False,
            "engines": [],
            "exports": False,
            "capacity": 0,
        }


class TestTheProgramOfARankWhoseCardHasOneEngine:
    def test_has_no_engine_of_its_own(self):
        card = CardOfEngines(1)
        backend = backend_for(opened(card), rank=0, ranks=1)

        compiled(backend, lambda x: x * 2)(torch.ones(4))

        assert described(backend)["engines"] == []


class TestTheProgramOfTheOnlyRankOnAFabricOfFourCards:
    def test_exports_nothing_whatever_its_graph_calls(self):
        backend = backend_for(opened(CardOfEngines(1)), rank=0, ranks=1)

        compiled(backend, lambda x: all_reduce(x * 2))(torch.ones(4))

        assert described(backend)["exports"] is False

    def test_on_a_grid_is_compiled_and_answers(self):
        # 💡 One card is no whole row, which a grid's collectives are cut by.
        backend = backend_for(
            opened(CardOfEngines(1), columns=2), rank=0, ranks=1
        )

        doubled = compiled(backend, lambda x: x * 2)(torch.ones(4))

        assert doubled.tolist() == [2.0] * 4


class TestTheProgramOfARankOfFour:
    def test_exports_what_its_peers_write_to(self):
        backend = backend_for(opened(CardOfEngines(1)), rank=1, ranks=4)

        with backend.held_back():
            compiled(backend, lambda x: all_reduce(x * 2))(torch.ones(4))

        said = described(backend)
        assert (said["exports"], said["capacity"]) == (True, 4 * 4)


class CardOfEngines(numpy_card.Card):
    """🎭 A card in numpy that says how many engines it has, and has its last
    set aside for whichever program is activated."""

    def __init__(self, engines):
        super().__init__()
        self._engines = engines
        self._has_one_idle = True

    def identify(self):
        return SimpleNamespace(engines=self._engines)

    def activate(self, handle):
        if not self._has_one_idle:
            raise NoEngine(
                "The card has no idle engine.",
                status=accelerator_response.STATUS_NO_ENGINE,
                detail=0,
            )
        return Activation(handle, life=0, engines=(self._engines - 1,))

    def deactivate(self, activation):
        pass

    def has_no_idle_engine(self):
        self._has_one_idle = False


def opened(card, *, columns=None):
    """`card`, opened, on a fabric of four."""
    return OpenCard(numpy_card.Host(), card, IDS, record=None, columns=columns)


def compiled(backend, function):
    """`function`, compiled for fixed shapes by `backend`."""

    class Model(torch.nn.Module):
        def forward(self, x):
            return function(x)

    return torch.compile(
        Model(), backend=backend, dynamic=False, fullgraph=True
    )
