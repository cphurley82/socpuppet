"""🧵 The runtime, on a card that says how hot it is.

Its sensors are read and its warning limits set through its registers, and one
that is too hot does no runs (docs/models/card-telemetry.md). Here the host is
scripted, 🧵 Python heats the card, and 🎭 the stand-in for the card's firmware
looks at the sensors. What the card owes its host is the telemetry's contract
(test_accelerator_telemetry_contract.py), and this is what the runtime makes
of it.
"""

from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import KINDS_THAT_LOOK_AT_THEIR_SENSORS, programs_of
from crashing_cards import OPERATIONS_THAT_FAIL_TOO, PATIENCE
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from telemetry_host import TelemetryHost

pytestmark = pytest.mark.platform


class Rig(NamedTuple):
    """What the steps of a test have to work with: a card that is up."""

    card: sp.Card
    #: 🧵 The card's sensors, and its page as a test reads it.
    sensors: object
    page: TelemetryHost


@pytest.fixture(params=KINDS_THAT_LOOK_AT_THEIR_SENSORS)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card with sensors, which has looked
    at them once, and returns what they return. Without `telemetry` it has
    none. Its CPU plays `played_by`, if given."""
    # Some of the tests reset the card.
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(steps, *, telemetry=True, played_by=None):
        returned = []

        def host():
            card = yield from bring_up_the_card(images=images)
            page = TelemetryHost(registers=card_registers(0))
            returned.append(
                (yield from steps(Rig(card, board.card.sensors, page)))
            )

        board = accelerator(
            host=host,
            firmware=played_by or programs.script,
            boot=programs.boot,
            channels=2,
            errors=True,
            telemetry=telemetry,
            operations=OPERATIONS_THAT_FAIL_TOO,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(returned), timeout=PATIENCE)
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


class TestTheErrorsOfASensor:
    def test_are_counted_as_a_source_of_their_own(self, on_a_card):
        def steps(rig):
            rig.sensors.engines.celsius = 100.0
            yield from rig.page.wait_for_looks()
            return (yield from rig.card.errors()).counts

        counts = on_a_card(steps)

        assert counts == sp.ErrorCounts(
            sensor=sp.SourceCounts(corrected=1, contained=1)
        )

    def test_are_in_the_totals_after_a_reset(self, on_a_card):
        def steps(rig):
            rig.sensors.engines.celsius = 91.0
            yield from rig.page.wait_for_looks()
            rig.sensors.engines.celsius = 20.0
            yield from rig.card.reset()
            return (yield from rig.card.errors())

        errors = on_a_card(steps)

        assert errors.counts == sp.ErrorCounts()
        assert errors.totals.sensor == sp.SourceCounts(corrected=1)

    def test_have_records_that_say_which_limit_was_crossed(self, on_a_card):
        def steps(rig):
            rig.sensors.power.watts = 80.0
            rig.sensors.memory.celsius = 95.5
            yield from rig.page.wait_for_looks()
            return (yield from rig.card.errors()).records

        assert [str(record) for record in on_a_card(steps)] == [
            "error 1: SENSOR CORRECTED, memory at 95.5 C, its warning limit "
            "is 85.0 C",
            "error 2: SENSOR CONTAINED, memory at 95.5 C, its critical limit "
            "is 95.0 C",
            "error 3: SENSOR CORRECTED, card at 80.0 W, its warning limit is "
            "75.0 W",
        ]
