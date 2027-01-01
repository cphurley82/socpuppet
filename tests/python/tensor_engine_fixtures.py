"""The fixtures of the tensor engine's contract: a card, for each engine.

The contract's test files name this module in their `pytest_plugins`. The
engines are in tensor_engines.py, and the card in card_with_an_engine.py.
"""

import resource
import sys

import pytest

from card_with_an_engine import CardWithAnEngine
from tensor_engines import ENGINES


def skip_unless_it_is_here(engine):
    """Skip the test if this machine or this build has not got `engine`."""
    missing = engine.missing()
    if missing is not None:
        pytest.skip(f"{engine.name} is not here: {missing}")


def skip_unless_it_has_what_is_needed(request, engine):
    """Skip the test if `engine` lacks what that is marked to need."""
    lacking = [
        why
        for marker in request.node.iter_markers("engine_needs")
        for needed in marker.args
        if (why := engine.lacks(needed))
    ]
    if lacking:
        pytest.skip("; ".join(lacking))


@pytest.fixture(scope="class", params=ENGINES, ids=lambda engine: engine.name)
def engine_here(request):
    """Each engine under the contract. One that this machine or this build
    has not got is skipped, with why."""
    skip_unless_it_is_here(request.param)
    # 💡 A `platform` test's process is its own, so the limit ends with it.
    # Only Linux holds a process to it.
    if sys.platform == "linux":
        _, most = resource.getrlimit(resource.RLIMIT_DATA)
        resource.setrlimit(
            resource.RLIMIT_DATA, (request.param.memory_limit, most)
        )
    return request.param


@pytest.fixture
def engine(request, engine_here):
    """The same, once it is known to have what the test is marked to need.

    A test marked as one this engine is known to fail is expected to.
    """
    skip_unless_it_has_what_is_needed(request, engine_here)
    for marker in request.node.iter_markers("engine_fails"):
        name, why = marker.args
        if name == engine_here.name:
            request.node.add_marker(pytest.mark.xfail(reason=why, strict=True))
    return engine_here


@pytest.fixture
def card(engine):
    """A card with the engine, for one test."""
    return CardWithAnEngine(engine)


@pytest.fixture
def joined_card(engine):
    """The same, and another card across a scale-up link that is up."""
    card = CardWithAnEngine(engine, joined=True)
    card.play(card.join())
    return card


@pytest.fixture(scope="class")
def _card_of_the_class(engine_here):
    return CardWithAnEngine(engine_here)


@pytest.fixture
def shared_card(engine, _card_of_the_class):
    """One card for every test of a class marked `platform(scope="class")`.

    For tests that each have a list carried out and leave nothing behind
    that the next would notice.
    """
    return _card_of_the_class
