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
from card_programs import FLOAT, adding, waiting_for_nobody
from crashing_cards import (
    LONG_ENOUGH,
    OPERATIONS_THAT_FAIL_TOO,
    PATIENCE,
    a_float,
)
from linked_cards import (
    adding_up_together,
    floats,
    on_linked_cards,
    run_with_the_last_one_late,
)
from old_card import firmware_that_speaks
from scripts import going_on, play, with_a_say
from socpuppet.accelerator_host import (
    PcieCardDriver,
    reset_through_its_register,
)
from socpuppet.accelerator_telemetry import TelemetryPage
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.collectives import load_together, run_together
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
#: An address in the card's memory that its firmware keeps its own notes at.
#: Gone wrong, it is the card's death.
THE_FIRMWARES = 0x100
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
    #: 🧵 The card as it is placed on its board, and its telemetry page as a
    #: test reads it.
    placed: object
    page: TelemetryHost
    #: What its host boots it with, if it does.
    images: object

    @property
    def sensors(self):
        """🧵 The card's sensors."""
        return self.placed.sensors


@pytest.fixture(params=KINDS_THAT_LOOK_AT_THEIR_SENSORS)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card with sensors, which has looked
    at them once, and returns what they return. Without `telemetry` it has
    none. Its CPU plays `played_by`, if given, and `say` has a say in what the
    host is told (`scripts.with_a_say`)."""
    # Some of the tests reset the card.
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(steps, *, telemetry=True, played_by=None, say=None):
        returned = []

        def host():
            card = yield from bring_up_the_card(images=images)
            page = TelemetryHost(registers=card_registers(0))
            rig = Rig(card, board.card, page, images)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host if say is None else with_a_say(host, say),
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


class TestAWarningLimitThatTheHostSets:
    @pytest.mark.parametrize(
        ("sensor", "wanted", "in_force"),
        [
            ("engines", 80.0, 80.0),
            ("engines", 80.25, 80.25),
            ("engines", 95.1, 95.0),
            ("engines", float("inf"), 95.0),
            ("engines", 0, 1.0),
            ("engines", -40.0, 1.0),
            ("board", 50.0, 50.0),
            ("memory", 50.0, 50.0),
            ("power", 120.0, 100.0),
            ("power", 0.5, 1.0),
        ],
    )
    def test_is_in_force_by_the_time_the_host_hears_what_it_got(
        self, on_a_card, sensor, wanted, in_force
    ):
        def steps(rig):
            got = yield from rig.card.set_warning(sensor, wanted)
            return got, (yield from rig.card.telemetry())

        got, said = on_a_card(steps)

        assert got == in_force
        assert getattr(said, sensor).warning == in_force

    def test_leaves_the_others_alone(self, on_a_card):
        def steps(rig):
            before = yield from rig.card.telemetry()
            yield from rig.card.set_warning("engines", 80.0)
            return before, (yield from rig.card.telemetry())

        before, after = on_a_card(steps)

        for sensor in ("board", "memory", "power"):
            assert getattr(after, sensor).warning == (
                getattr(before, sensor).warning
            )

    @pytest.mark.parametrize(
        "going_down",
        [
            pytest.param(lambda rig: rig.card.reset(), id="reset"),
            pytest.param(
                lambda rig: reset_through_its_register(card_registers(0)),
                id="reset by somebody else",
            ),
            pytest.param(lambda rig: dying(rig), id="died"),
        ],
    )
    def test_is_in_force_again_once_the_card_is_back(
        self, on_a_card, going_down
    ):
        def steps(rig):
            yield from rig.card.set_warning("engines", 80.0)
            yield from rig.card.set_warning("power", 50.0)
            yield from going_down(rig)
            # Its next use brings it back.
            yield from rig.card.identify()
            said = yield from rig.card.telemetry()
            return said, rig.card.life

        said, life = on_a_card(steps)

        assert life == 1
        assert (said.engines.warning, said.power.warning) == (80.0, 50.0)
        assert said.memory.warning == 85.0

    def test_can_be_set_just_after_somebody_else_has_reset_the_card(
        self, on_a_card
    ):
        def steps(rig):
            yield from reset_through_its_register(card_registers(0))
            return (yield from rig.card.set_warning("engines", 80.0))

        assert on_a_card(steps) == 80.0

    def test_is_in_force_before_the_card_can_be_given_a_run(self, on_a_card):
        page = TelemetryHost(registers=card_registers(0))
        seen = []

        def look_as_it_is_ready(operation, answer):
            if (
                operation
                == sp.read32(card_registers(0) + accelerator_rings.STATUS)
                and answer & accelerator_rings.STATUS_READY
            ):
                seen.append((yield from page.sensor(ENGINES)).warning)
            return answer

        def steps(rig):
            yield from rig.card.set_warning("engines", 80.0)
            seen.clear()
            yield from rig.card.reset()

        on_a_card(steps, say=look_as_it_is_ready)

        assert set(seen) == {80_000}

    def test_of_a_host_that_has_gone_is_not_the_next_ones(self, on_a_card):
        def steps(rig):
            yield from rig.card.set_warning("engines", 80.0)
            yield from rig.card.close()
            card = yield from bring_up_the_card(images=rig.images)
            return (yield from card.telemetry()).engines.warning

        assert on_a_card(steps) == 90.0

    @pytest.mark.parametrize("has_asked", [False, True])
    def test_is_the_last_that_was_asked_for_if_two_ask_at_once(
        self, on_a_card, has_asked
    ):
        """💡 The steps of two users of the runtime, of which one is put aside
        as it asks the card, or once it has asked."""

        def steps(rig):
            first = rig.card.set_warning("engines", 80.0)
            operation = yield from put_aside_at_a_write(first)
            if has_asked:
                operation = first.send((yield operation))
            last = yield from rig.card.set_warning("engines", 60.0)
            got = yield from going_on(first, operation)
            said = yield from rig.card.telemetry()
            return got, last, said.engines.warning

        assert on_a_card(steps) == (60.0, 60.0, 60.0)

    def test_is_what_it_was_if_the_card_is_reset_before_it_is_asked(
        self, on_a_card
    ):
        """💡 The steps are put aside just before they read how high the limit
        may be, and that is 0 on a page that a reset has cleared."""

        def steps(rig):
            yield from rig.card.set_warning("engines", 80.0)
            setting = rig.card.set_warning("engines", 60.0)
            operation = next(setting)
            while not reads_the_highest_warning(operation):
                operation = setting.send((yield operation))
            yield from reset_through_its_register(card_registers(0))
            with pytest.raises(sp.NoTelemetry, match="reset"):
                yield from going_on(setting, operation)
            yield from rig.card.identify()
            return (yield from rig.card.telemetry()).engines.warning

        assert on_a_card(steps) == 80.0

    def test_is_refused_for_a_sensor_that_no_card_has(self, on_a_card):
        def steps(rig):
            with pytest.raises(ValueError, match="board, engines, memory"):
                yield from rig.card.set_warning("spam", 80.0)

        on_a_card(steps)

    def test_is_refused_if_it_is_no_number(self, on_a_card):
        def steps(rig):
            with pytest.raises(ValueError, match="not a number"):
                yield from rig.card.set_warning("engines", float("nan"))

        on_a_card(steps)

    def test_that_the_card_does_not_take_is_an_error(self):
        registers = the_page_of_a_card()

        with pytest.raises(
            TimeoutError, match="did not take a warning limit for board"
        ):
            play(
                a_driver().set_warning("board", 50.0),
                a_bus_of(registers),
            )

    def test_is_given_up_if_the_card_is_reset_meanwhile(self, on_a_card):
        def steps(rig):
            setting = rig.card.set_warning("engines", 80.0)
            operation = yield from put_aside_at_a_write(setting)
            yield from reset_through_its_register(card_registers(0))
            with pytest.raises(sp.CardWasReset):
                yield from going_on(setting, operation)
            # It is what the runtime wants all the same.
            yield from rig.card.identify()
            return (yield from rig.card.telemetry()).engines.warning

        assert on_a_card(steps) == 80.0


class TestWhenTheCardIsTooHot:
    @pytest.fixture(params=["the card", "a channel"])
    def user_of(self, request):
        """Steps that give a user of the card: the card's own, or another."""

        def user_of(rig):
            if request.param == "the card":
                return rig.card
            return (yield from rig.card.open_channel())

        return user_of

    def test_a_run_under_way_ends_at_the_step_it_had_got_to(
        self, on_a_card, user_of
    ):
        def steps(rig):
            user = yield from user_of(rig)
            handle = yield from user.load(waiting_for_nobody(at_step=2))
            # Before that no run begins.
            yield from rig.page.wait_until_it_has_looked(1)
            job = yield from user.execute(handle, bytes(16), 16)
            yield sp.wait(LONG_ENOUGH)
            rig.sensors.engines.celsius = 100.0
            return (yield from failure_of(user.wait(job)))

        failure = on_a_card(steps)

        assert (failure.step, failure.was_refused) == (2, False)
        assert "stopped" in str(failure)

    def test_a_run_that_comes_then_is_refused(self, on_a_card, user_of):
        def steps(rig):
            user = yield from user_of(rig)
            handle = yield from user.load(adding(1))
            rig.sensors.engines.celsius = 100.0
            yield from rig.page.wait_for_looks()
            return (yield from failure_of(user.run(handle, a_float(1), FLOAT)))

        failure = on_a_card(steps)

        assert (failure.step, failure.was_refused) == (None, True)
        assert "refused" in str(failure)

    def test_what_was_loaded_runs_again_once_it_has_cooled(
        self, on_a_card, user_of
    ):
        def steps(rig):
            user = yield from user_of(rig)
            handle = yield from user.load(adding(1))
            running = yield from user.activate(handle)
            rig.sensors.engines.celsius = 100.0
            yield from rig.page.wait_for_looks()
            yield from failure_of(user.run(running, a_float(1), FLOAT))
            rig.sensors.engines.celsius = 95.0
            yield from until_it_is_too_hot(rig.card, False)
            return (yield from user.run(running, a_float(1), FLOAT))

        assert on_a_card(steps) == a_float(2)


class TestWhenOneCardOfASplitModelIsTooHot:
    def test_the_group_is_right_again_once_all_its_programs_are_loaded_again(
        self,
    ):
        """💡 The others have begun, and sent each other their parts, before
        their host hears that the hot card does nothing. Each has counted a part
        that it never took. Were the programs run again as they are once the
        card has cooled, one would take that for the part of a card that is
        late."""

        def steps(cards, ids, placed):
            images = [adding_up_together(rank, ids) for rank in range(len(ids))]
            handles = yield from load_together(cards, images)
            placed[1].sensors.engines.celsius = 100.0
            yield from until_it_is_too_hot(cards[1], True)
            with pytest.raises(sp.CollectiveError) as failure:
                yield from run_together(
                    cards, handles, floats(1, 10, 100, 1000), [FLOAT] * 4
                )
            placed[1].sensors.engines.celsius = 20.0
            yield from until_it_is_too_hot(cards[1], False)
            for card, handle in zip(cards, handles, strict=True):
                yield from card.unload(handle)
            handles = yield from load_together(cards, images)
            sums = yield from run_with_the_last_one_late(
                cards, handles, floats(2, 20, 200, 2000)
            )
            return str(failure.value), sums

        told, sums = on_linked_cards(steps, cards=4, telemetry=True)

        assert "card 1's run was refused, its card being too hot" in told
        assert sums == floats(2222, 2222, 2222, 2222)


class TestACardWithNoTelemetry:
    def test_has_no_limits_to_set(self, on_a_card):
        def steps(rig):
            with pytest.raises(sp.NoTelemetry, match="telemetry=True"):
                yield from rig.card.set_warning("engines", 80.0)

        on_a_card(steps, telemetry=False)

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


def until_it_is_too_hot(card, is_so):
    """Wait until the engines of `card` are past their critical limit, or back
    from it."""
    while (yield from card.telemetry()).engines.past_critical != is_so:
        yield sp.wait(LONG_ENOUGH)


def failure_of(steps):
    """The CardTooHot that `steps` raise."""
    with pytest.raises(sp.CardTooHot) as failure:
        yield from steps
    return failure.value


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
            (accelerator_telemetry.SENSOR_WARNING_HIGHEST, 80_000),
        )
    }


def dying(rig):
    """Have the card's memory go wrong where its firmware keeps its notes."""
    rig.placed.memory_errors.inject(THE_FIRMWARES, corrected=False)
    yield sp.wait(LONG_ENOUGH)


def put_aside_at_a_write(steps):
    """Do `steps` up to their first write of a register. Returns that, which is
    not done."""
    operation = next(steps)
    while operation.kind != "write32":
        operation = steps.send((yield operation))
    return operation


def reads_the_highest_warning(operation):
    """Whether `operation` reads how high the engines' limit can be set."""
    return operation.kind == "read32" and operation.operands[0] % PAGE == (
        accelerator_telemetry.SENSOR
        + ENGINES * accelerator_telemetry.SENSOR_STRIDE
        + accelerator_telemetry.SENSOR_WARNING_HIGHEST
    )


def a_driver():
    """The runtime's driver for a card whose registers are at 0."""
    return PcieCardDriver(
        registers=0,
        memory=0x8000_0000,
        memory_size=0x1_0000,
        interrupt=sp.MsiHost(receiver=0x0200_0000).wait,
    )


def a_bus_of(registers):
    """Registers that hold what is written there, and do nothing else."""

    def bus(operation):
        if operation.kind == "write32":
            at, value = operation.operands
            registers[at] = value
        if operation.kind == "read32":
            return registers.get(operation.operands[0], 0)
        return None

    return bus
