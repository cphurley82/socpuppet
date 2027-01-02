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
from card_kinds import (
    KINDS_THAT_LOOK_AT_THEIR_SENSORS,
    STAND_IN,
    programs_of,
)
from crashing_cards import OPERATIONS_THAT_FAIL_TOO, PATIENCE
from old_card import firmware_that_speaks
from scripts import play
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.accelerator_telemetry import TelemetryPage
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.regs import (
    accelerator_identity,
    accelerator_rings,
    accelerator_telemetry,
)
from telemetry_host import TelemetryHost

pytestmark = pytest.mark.platform


EIGHTH = accelerator_identity.INTERFACE_VERSION_EIGHTH
NINTH = accelerator_identity.INTERFACE_VERSION_NINTH
VALID = accelerator_telemetry.SENSOR_STATE_VALID
#: How many looks a sensor has missed when it has a fault.
MISSES_OF_A_FAULT = 3
#: The number of the engines' sensor.
ENGINES = 1
#: Where the telemetry page of the card of `the_page_of_a_card` is, and its
#: first sensor.
PAGE = 0x1000
A_SENSOR = PAGE + accelerator_telemetry.SENSOR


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


class TestWhatTheSensorsSay:
    def test_is_in_degrees_and_watts_with_the_limits_in_force(self, on_a_card):
        def steps(rig):
            rig.sensors.board.celsius = 31.5
            rig.sensors.engines.celsius = -5.5
            rig.sensors.memory.celsius = 42.125
            rig.sensors.power.watts = 60.0
            yield from rig.page.wait_for_looks()
            return (yield from rig.card.telemetry())

        said = on_a_card(steps)

        assert said.board == a_temperature(31.5, warning=70.0, critical=85.0)
        assert said.engines == a_temperature(-5.5, warning=90.0, critical=100.0)
        assert said.memory == a_temperature(42.125, warning=85.0, critical=95.0)
        assert said.power == sp.CardPower(
            watts=60.0,
            warning=75.0,
            highest_warning=100.0,
            hysteresis=5.0,
            past_warning=False,
            silent=False,
        )

    def test_comes_with_how_often_the_card_has_looked(self, on_a_card):
        def steps(rig):
            before = yield from rig.card.telemetry()
            yield from rig.page.wait_for_looks()
            return before, (yield from rig.card.telemetry())

        before, after = on_a_card(steps)

        assert after.looks > before.looks

    @pytest.mark.parametrize(
        ("celsius", "past"),
        [
            pytest.param([89.0], (False, False), id="below both"),
            pytest.param([90.0], (True, False), id="at the warning limit"),
            pytest.param([100.0], (True, True), id="at the critical one"),
            pytest.param([100.0, 96.0], (True, True), id="not back yet"),
        ],
    )
    def test_says_which_limits_it_is_past_as_the_card_has_it(
        self, on_a_card, celsius, past
    ):
        def steps(rig):
            for degrees in celsius:
                rig.sensors.engines.celsius = degrees
                yield from rig.page.wait_for_looks()
            return (yield from rig.card.telemetry()).engines

        engines = on_a_card(steps)

        assert (engines.past_warning, engines.past_critical) == past

    def test_says_that_the_card_draws_too_much(self, on_a_card):
        def steps(rig):
            rig.sensors.power.watts = 75.0
            yield from rig.page.wait_for_looks()
            return (yield from rig.card.telemetry()).power

        assert on_a_card(steps).past_warning

    def test_is_nothing_if_a_sensor_does_not_answer(self, on_a_card):
        def steps(rig):
            rig.sensors.memory.answers = False
            rig.sensors.power.answers = False
            yield from rig.page.wait_for_looks(MISSES_OF_A_FAULT)
            return (yield from rig.card.telemetry())

        said = on_a_card(steps)

        assert (said.memory.celsius, said.memory.silent) == (None, True)
        assert (said.power.watts, said.power.silent) == (None, True)
        assert not said.board.silent

    def test_is_nothing_before_the_card_has_looked(self, on_a_card):
        def steps(rig):
            yield from rig.card.reset()
            return (yield from rig.card.telemetry())

        said = on_a_card(steps)

        assert said.looks == 0, "This is too late to ask."
        assert (said.board.celsius, said.board.silent) == (None, False)
        assert said.board.warning == 70.0

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param((VALID, 50_000), (0, 0), id="a reset"),
            pytest.param((0, 0), (VALID, 50_000), id="the first look"),
        ],
    )
    @pytest.mark.parametrize("when", ["STATE", "READING"])
    def test_is_never_the_0_of_a_page_with_no_reading(
        self, before, after, when
    ):
        """💡 What changes the page comes just after its first sensor's `when`
        is read."""
        registers = the_page_of_a_card()
        state_and_reading = (
            A_SENSOR + accelerator_telemetry.SENSOR_STATE,
            A_SENSOR + accelerator_telemetry.SENSOR_READING,
        )
        registers |= zip(state_and_reading, before, strict=True)
        was_read = A_SENSOR + getattr(accelerator_telemetry, f"SENSOR_{when}")

        def bus(operation):
            at = operation.operands[0]
            value = registers.get(at, 0)
            if at == was_read:
                registers.update(zip(state_and_reading, after, strict=True))
            return value

        telemetry = play(TelemetryPage(registers=0).read(), bus)

        assert telemetry.board.celsius in (None, 50.0)

    def test_is_refused_if_a_reset_clears_the_page_meanwhile(self):
        registers = the_page_of_a_card()

        def bus(operation):
            at = operation.operands[0]
            if at == PAGE + accelerator_telemetry.LOOKS:
                registers.clear()
            return registers.get(at, 0)

        with pytest.raises(sp.NoTelemetry, match="reset"):
            play(TelemetryPage(registers=0).read(), bus)


class TestACardWithNoTelemetry:
    def test_says_how_to_have_some(self, on_a_card):
        def steps(rig):
            with pytest.raises(sp.NoTelemetry, match="telemetry=True"):
                yield from rig.card.telemetry()

        on_a_card(steps, telemetry=False)

    @pytest.mark.parametrize("on_a_card", [STAND_IN], indirect=True)
    def test_may_be_one_whose_firmware_is_from_before_there_was_any(
        self, on_a_card
    ):
        def steps(rig):
            with pytest.raises(sp.NoTelemetry, match=f"version {NINTH}"):
                yield from rig.card.telemetry()

        on_a_card(steps, played_by=firmware_that_speaks(EIGHTH).script)


class TestACardWhoseSensorsMeasureSomethingElse:
    def test_is_not_taken_for_one_that_the_runtime_knows(self):
        """💡 Its watts would be told as degrees."""
        registers = the_page_of_a_card()
        registers[A_SENSOR + accelerator_telemetry.SENSOR_KIND] = (
            accelerator_telemetry.SENSOR_KIND_POWER
        )

        with pytest.raises(sp.NoTelemetry):
            play(
                TelemetryPage(registers=0).read(),
                lambda operation: registers.get(operation.operands[0], 0),
            )


class TestWhenSomebodyElseHasJustResetTheCard:
    def test_there_is_nothing_to_read_until_its_firmware_is_up(self, on_a_card):
        def steps(rig):
            yield from reset_through_its_register(card_registers(0))
            with pytest.raises(sp.NoTelemetry, match="reset"):
                yield from rig.card.telemetry()

        on_a_card(steps)

    def test_a_limit_is_never_the_0_of_a_page_half_filled_in(self):
        """💡 The firmware says what its sensors are before it says what
        their limits are."""
        registers = the_page_of_a_card()
        registers[
            A_SENSOR
            + ENGINES * accelerator_telemetry.SENSOR_STRIDE
            + accelerator_telemetry.SENSOR_WARNING
        ] = 0

        with pytest.raises(sp.NoTelemetry):
            play(
                TelemetryPage(registers=0).read(),
                lambda operation: registers.get(operation.operands[0], 0),
            )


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


def a_temperature(celsius, *, warning, critical):
    """What a sensor says that is well below its limits."""
    return sp.CardTemperature(
        celsius=celsius,
        warning=warning,
        highest_warning=critical - 5.0,
        critical=critical,
        hysteresis=5.0,
        past_warning=False,
        past_critical=False,
        silent=False,
    )


def the_page_of_a_card():
    """The registers of a card at 0 that has a telemetry page, with the kinds
    of sensor that a card has: what each holds, by its address."""
    kinds = [accelerator_telemetry.SENSOR_KIND_TEMPERATURE] * 3 + [
        accelerator_telemetry.SENSOR_KIND_POWER
    ]
    return {accelerator_rings.TELEMETRY: PAGE} | {
        A_SENSOR
        + number * accelerator_telemetry.SENSOR_STRIDE
        + register: value
        for number, kind in enumerate(kinds)
        for register, value in (
            (accelerator_telemetry.SENSOR_KIND, kind),
            (accelerator_telemetry.SENSOR_WARNING, 70_000),
        )
    }
