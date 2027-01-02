"""The card that the crashes' suites run on, of each kind there is.

Their test files name this module in their `pytest_plugins`. What is around
the card is in crashing_cards.py, and the engines are in tensor_engines.py.
"""

from typing import NamedTuple

import pytest

import card_kinds
from crashing_cards import (
    SPAMS_SHARE,
    SPAMS_SHARE_ON_A_CPU,
    a_card_of,
)
from tensor_engine_fixtures import (
    skip_unless_it_has_what_is_needed,
    skip_unless_it_is_here,
)
from tensor_engines import DSP_ENGINE, STAND_IN, EngineUnderContract


class CrashingCard(NamedTuple):
    """A kind of card to crash an engine of."""

    #: What its firmware is, and where from (card_kinds.py).
    kind: str
    engine: EngineUnderContract

    @property
    def name(self):
        """What the tests' names call it."""
        if self.engine is STAND_IN:
            return self.kind
        return f"{self.kind}, over {self.engine.name}"


#: 💡 A card with DSP engines is of each firmware's first kind only. Where the
#: firmware comes from is nothing to its engines.
CRASHING_CARDS = [
    *(
        CrashingCard(kind, STAND_IN)
        for kind in card_kinds.KINDS_THAT_CONTAIN_A_CRASH
    ),
    CrashingCard(card_kinds.STAND_IN, DSP_ENGINE),
    CrashingCard(card_kinds.ZEPHYR, DSP_ENGINE),
]


@pytest.fixture(params=CRASHING_CARDS, ids=lambda card: card.name)
def crashing_card(request):
    """The kind of card that the test runs on."""
    return request.param


@pytest.fixture
def spams_share(crashing_card):
    """How much later another user's answer may come, beside a workload that
    crashes."""
    if crashing_card.kind in card_kinds.KINDS_WITH_A_CPU:
        return SPAMS_SHARE_ON_A_CPU
    return SPAMS_SHARE


@pytest.fixture
def on_a_card(request, crashing_card, firmware):
    """Runs `steps(rig)` as the host of a card (`a_card_of`). One whose
    engines lack what the test is marked to need is skipped, with why."""
    kind, engine = crashing_card
    skip_unless_it_is_here(engine)
    skip_unless_it_has_what_is_needed(request, engine)
    return a_card_of(kind, firmware, engine)
