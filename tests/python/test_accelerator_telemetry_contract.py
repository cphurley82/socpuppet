"""What a host can count on from the firmware of a card that has sensors.

It looks at each of them ten times a second and writes what they say in the
telemetry page. Past a warning limit it says so, and past a critical one it
stops its runs and takes no more until it has cooled
(docs/models/card-telemetry.md). 🧵 Python heats the card, and 🎭 scripts play
the host: a `ChannelHost` each data channel, an `EventHost` the errors, and a
`TelemetryHost` the page.

Every test runs with each kind of card whose firmware looks at its sensors
(card_kinds.py). 🚧 Those are the two that 🎭 the stand-in plays: the Zephyr
firmware is held to this too once it does.
"""

import itertools
import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import KINDS_THAT_LOOK_AT_THEIR_SENSORS, programs_of
from card_programs import (
    FLOAT,
    adding,
    exporting,
    waiting_for_a_word,
    waiting_for_nobody,
)
from channel_host import MEMORY_SIZE as CHANNELS_SHARE
from channel_host import ChannelHost, disable_the_card, start_on_activations
from crashing_cards import OPERATIONS_THAT_FAIL_TOO, crashed, crashing
from event_host import EventHost, leaving_the_errors_to_the_test
from scripts import with_a_say
from socpuppet.accelerator_messages import Event, Request
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.accelerator_card import FRONTEND_BASE, SENSORS_BASE
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    accelerator_rings,
    accelerator_telemetry,
    i2c_controller,
)
from telemetry_host import TelemetryHost

pytestmark = pytest.mark.platform

OK = accelerator_response.STATUS_OK
TOO_HOT = accelerator_response.STATUS_TOO_HOT
CRASHED = accelerator_response.STATUS_CRASHED
NOT_STARTED = accelerator_response.DETAIL_NOT_STARTED
SENSOR = accelerator_event.SOURCE_SENSOR
CORRECTED = accelerator_event.SEVERITY_CORRECTED
CONTAINED = accelerator_event.SEVERITY_CONTAINED
#: The sensors' numbers.
BOARD, ENGINES, MEMORY, POWER = range(4)
ALL = (BOARD, ENGINES, MEMORY, POWER)
VALID = accelerator_telemetry.SENSOR_STATE_VALID
WARNING = accelerator_telemetry.SENSOR_STATE_WARNING
CRITICAL = accelerator_telemetry.SENSOR_STATE_CRITICAL
FAULT = accelerator_telemetry.SENSOR_STATE_FAULT
#: How many looks a sensor has missed when it has a fault, and how long there
#: is between two.
MISSES_OF_A_FAULT = 3
LOOK_EVERY = sp.ms(100)
#: How much longer a request may take while the bus is stuck: a few ticks of
#: 100 us of the real firmware's, by which its loop sleeps.
A_LITTLE = sp.us(300)
#: The card's own warning limit for its engines, the highest the host can
#: have, and the lowest.
OWN_WARNING, HIGHEST_WARNING, LOWEST_WARNING = 90_000, 95_000, 1_000
#: The runtime has the first half of the host's memory, and the rest is the
#: data channels' and the event ring's.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
EVENTS_AT = CHANNELS_AT + 3 * CHANNELS_SHARE
REGISTERS = card_registers(0)
#: A handle that no program has.
NO_SUCH_PROGRAM = 1234
#: How many requests a channel keeps waiting, to keep the card busy.
A_FEW = 8
#: More errors than any test here makes.
SLOTS = 16


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    #: The runtime's card, and 🧵 the card's sensors.
    card: sp.Card
    sensors: object
    telemetry: TelemetryHost
    #: Its errors' host, and its two data channels', which are all enabled.
    events: EventHost
    one: ChannelHost
    other: ChannelHost
    platform: sp.Platform
    #: The port of the card's own CPU, to look at its bus through.
    cpu: object

    def bus_is_busy(self):
        """Whether the sensors' bus is in the middle of a transfer, which this
        looks at as a debugger does."""
        status = self.platform.peek32(
            SENSORS_BASE + i2c_controller.STATUS, via=self.cpu
        )
        return bool(status & i2c_controller.STATUS_BUSY)

    def errors(self):
        """How many errors the card has had."""
        return (yield from self.events.get("ERROR_SEQUENCE"))

    def enable(self):
        """Enable the event ring and the channels, as after a reset."""
        yield from self.events.enable()
        yield from self.one.enable()
        yield from self.other.enable()


@pytest.fixture(params=KINDS_THAT_LOOK_AT_THEIR_SENSORS)
def programs(request, firmware):
    """What a card that looks at its sensors runs, and where from."""
    # Some of the tests reset the card.
    return programs_of(request.param, firmware, from_rom=True)


@pytest.fixture
def on_a_card(programs):
    """Runs `steps(rig)` as the host of a card that is up. Returns what they
    return, and the platform, which has recorded all that the card sent.

    `set_up(sensors)` is done before the card's power is on, and `say` has a
    say in what the host is told (`scripts.with_a_say`). `look_on(peek)` is
    done at every moment that something happens at, each a microsecond or less
    after the last. `peek(address)` is a word as the card's own CPU sees it."""

    def run(
        steps=nothing_more,
        *,
        engines=1,
        set_up=lambda sensors: None,
        say=None,
        look_on=None,
    ):
        returned = []
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(
                memory_size=RUNTIMES_MEMORY, images=images
            )
            rig = Rig(
                card,
                board.card.sensors,
                TelemetryHost(registers=REGISTERS),
                EventHost(registers=REGISTERS, memory=EVENTS_AT, slots=SLOTS),
                *(
                    ChannelHost(
                        number,
                        registers=REGISTERS,
                        memory=CHANNELS_AT + number * CHANNELS_SHARE,
                    )
                    for number in (1, 2)
                ),
                board.platform,
                board.card.cpu.socket,
            )
            yield from rig.enable()
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(
                host if say is None else with_a_say(host, say)
            ),
            firmware=programs.script,
            channels=2,
            errors=True,
            telemetry=True,
            engines=engines,
            boot=programs.boot,
            trace=True,
            operations=OPERATIONS_THAT_FAIL_TOO,
        )
        if look_on is not None:
            board.platform.quantum = sp.us(1)
        set_up(board.card.sensors)
        board.platform.build()
        programs.load(board.platform, board.card)

        def is_over():
            if look_on is not None:
                look_on(
                    lambda address: board.platform.peek32(
                        address, via=board.card.cpu.socket
                    )
                )
            return bool(returned)

        # Far longer than any test here needs, and it ends one that would
        # never finish.
        board.platform.run_until(is_over, timeout=sp.s(5))
        assert returned, "The host's script did not get to its end."
        return returned[0], board.platform

    return run


def nothing_more(rig):
    """The steps of a test of what happens as the card comes up."""
    yield from ()


def run_on(channel, handle, number, *, id_):
    """Run the program `handle` on `channel`, with `number`. Returns the
    response, and the output as a float."""
    yield from channel.start(handle, struct.pack("<f", number), id_=id_)
    response = yield from channel.next_response()
    return response, struct.unpack("<f", (yield from channel.output(FLOAT)))[0]


def place_of_the_write_to(platform, addresses):
    """Where in the trace the card first wrote to one of the host's
    `addresses`."""
    return next(
        place
        for place, record in enumerate(platform.trace)
        if record.command == "write" and record.address in addresses
    )


def warm(sensors):
    """Well below every limit, and each sensor at its own."""
    sensors.board.celsius = 31.5
    sensors.engines.celsius = -5.5
    sensors.memory.celsius = 42.125
    sensors.power.watts = 60.0


class TestTheTelemetryPage:
    def test_has_the_kinds_and_the_limits_before_the_card_says_it_is_ready(
        self, on_a_card
    ):
        page = TelemetryHost(registers=REGISTERS)
        seen = []

        def look_as_it_is_ready(operation, answer):
            if (
                operation == sp.read32(REGISTERS + accelerator_rings.STATUS)
                and answer & accelerator_rings.STATUS_READY
                and not seen
            ):
                seen.append((yield from page.get("LOOK_EVERY")))
                for number in ALL:
                    words = yield from page.sensor(number)
                    seen.append(words._replace(state=None, reading=None)[:])
            return answer

        on_a_card(say=look_as_it_is_ready)

        temperature = accelerator_telemetry.SENSOR_KIND_TEMPERATURE
        power = accelerator_telemetry.SENSOR_KIND_POWER
        assert seen == [
            100,
            (temperature, None, None, 0, 70_000, 80_000, 85_000, 5_000),
            (temperature, None, None, 0, 90_000, 95_000, 100_000, 5_000),
            (temperature, None, None, 0, 85_000, 90_000, 95_000, 5_000),
            (power, None, None, 0, 75_000, 100_000, 0, 5_000),
        ]

    def test_has_all_of_a_sensor_once_it_has_its_warning_limit(
        self, on_a_card, programs
    ):
        """A host takes a card whose `WARNING` is 0 for one whose firmware has
        not started, and one whose `LOOKS` is."""
        seen = []

        def look_on(peek):
            page = the_page(peek)
            if not seen or page != seen[-1]:
                seen.append(page)

        on_a_card(
            lambda rig: rig.telemetry.wait_until_it_has_looked(1),
            look_on=look_on,
        )

        whole = seen[-1]
        assert whole.looks > 0
        for page in seen:
            for number in ALL:
                if page.warnings[number] != 0:
                    assert page.the_rest[number] == whole.the_rest[number]
            if page.looks != 0:
                assert page == whole
        if programs.script is None:
            # ⚠️ Or nobody looked while it was being filled in. 🎭 A script
            # does that in no time.
            assert any(
                any(page.the_rest[BOARD]) and not any(page.warnings)
                for page in seen
            )

    def test_has_what_every_sensor_says_in_thousandths(self, on_a_card):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            said = []
            for number in ALL:
                words = yield from rig.telemetry.sensor(number)
                said.append((words.state, words.reading))
            return said

        said, _ = on_a_card(steps, set_up=warm)

        assert said == [
            (VALID, 31_500),
            (VALID, -5_500),
            (VALID, 42_125),
            (VALID, 60_000),
        ]

    def test_says_that_no_reading_is_there_until_one_is(self, on_a_card):
        page = TelemetryHost(registers=REGISTERS)
        seen = []

        def look(operation, answer):
            if operation == sp.read32(REGISTERS + accelerator_rings.STATUS):
                words = yield from page.sensor(ENGINES)
                seen.append((words.state, words.reading))
            return answer

        def steps(rig):
            while not (yield from rig.telemetry.get("LOOKS")):
                yield sp.read32(REGISTERS + accelerator_rings.STATUS)
                yield sp.wait(sp.us(20))
            yield sp.read32(REGISTERS + accelerator_rings.STATUS)

        on_a_card(steps, set_up=warm, say=look)

        assert seen[0] == (0, 0)
        assert seen[-1] == (VALID, -5_500)
        # In between it is the one or the other, or a reading that is there
        # before its `STATE` says so.
        assert set(seen) <= {(0, 0), (0, -5_500), (VALID, -5_500)}

    @pytest.mark.parametrize("has_a_host", [True, False])
    def test_is_looked_after_ten_times_a_second_with_a_host_or_without(
        self, on_a_card, has_a_host
    ):
        def steps(rig):
            if not has_a_host:
                yield from disable_the_card(REGISTERS)
            yield from rig.telemetry.wait_for_looks()
            before = yield from rig.telemetry.get("LOOKS")
            yield sp.wait(5 * LOOK_EVERY)
            return (yield from rig.telemetry.get("LOOKS")) - before

        looks, _ = on_a_card(steps)

        # As many as there is time for, or one less: they are not in step.
        assert looks in (4, 5)

    def test_comes_with_the_interface_that_has_telemetry(self, on_a_card):
        def steps(rig):
            return (yield from rig.card.identify())

        identity, _ = on_a_card(steps)

        assert (
            identity.interface_version
            >= accelerator_identity.INTERFACE_VERSION_NINTH
        )


class TestPastTheWarningLimit:
    def test_the_card_says_so_once_and_has_a_record_of_it(self, on_a_card):
        def steps(rig):
            rig.sensors.engines.celsius = 91.5
            records = yield from rig.events.next_records()
            words = yield from rig.telemetry.sensor(ENGINES)
            yield from rig.telemetry.wait_for_looks(2)
            return (
                records,
                words.state,
                words.reading,
                (yield from rig.errors()),
                (yield from rig.events.count(SENSOR, CORRECTED)),
            )

        (records, state, reading, errors, count), _ = on_a_card(steps)

        assert records == [
            Event(1, SENSOR, CORRECTED, where=ENGINES, reading=91_500)
        ]
        # The page says the same by the time the host hears of it.
        assert (state, reading) == (VALID | WARNING, 91_500)
        assert errors == count == 1

    def test_it_is_back_once_it_has_fallen_by_the_hysteresis(self, on_a_card):
        seen = []

        def steps(rig):
            for celsius in (90.0, 85.125, 89.0, 85.0, 89.875, 90.0):
                rig.sensors.engines.celsius = celsius
                yield from rig.telemetry.wait_for_looks()
                words = yield from rig.telemetry.sensor(ENGINES)
                seen.append(
                    (
                        celsius,
                        bool(words.state & WARNING),
                        (yield from rig.errors()),
                    )
                )

        on_a_card(steps)

        assert seen == [
            # At the limit is past it.
            (90.0, True, 1),
            (85.125, True, 1),
            (89.0, True, 1),
            # Back, of which nobody is told.
            (85.0, False, 1),
            (89.875, False, 1),
            (90.0, True, 2),
        ]

    def test_runs_go_on(self, on_a_card):
        def steps(rig):
            rig.sensors.engines.celsius = 99.0
            yield from rig.events.wait_for_errors(1)
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            response, output = yield from run_on(rig.one, handle, 1.0, id_=2)
            return response.status, output

        answer, _ = on_a_card(steps)

        assert answer == (OK, 2.0)

    def test_it_is_no_worse_however_much_the_card_draws(self, on_a_card):
        def steps(rig):
            rig.sensors.power.watts = 400.0
            yield from rig.events.wait_for_errors(1)
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            response, _ = yield from run_on(rig.one, handle, 1.0, id_=2)
            words = yield from rig.telemetry.sensor(POWER)
            return response.status, words.state

        answer, _ = on_a_card(steps)

        assert answer == (OK, VALID | WARNING)


class TestPastACriticalLimit:
    def test_a_jump_past_both_limits_is_both_errors(self, on_a_card):
        def steps(rig):
            rig.sensors.memory.celsius = 96.0
            records = yield from rig.events.next_records(2)
            words = yield from rig.telemetry.sensor(MEMORY)
            return (
                records,
                words.state,
                (yield from rig.events.count(SENSOR, CONTAINED)),
            )

        (records, state, contained), _ = on_a_card(steps)

        assert records == [
            Event(1, SENSOR, CORRECTED, where=MEMORY, reading=96_000),
            Event(2, SENSOR, CONTAINED, where=MEMORY, reading=96_000),
        ]
        assert state == VALID | WARNING | CRITICAL
        assert contained == 1

    def test_a_run_is_stopped_and_the_host_hears_of_the_error_first(
        self, on_a_card
    ):
        def steps(rig):
            handle = (
                yield from rig.one.load(waiting_for_nobody(at_step=2), id_=1)
            ).handle
            yield from rig.one.start(handle, bytes(16), id_=7)
            yield from rig.telemetry.wait_for_looks()
            rig.sensors.engines.celsius = 100.0
            response = yield from rig.one.next_response()
            return (
                response,
                (yield from rig.events.next_records(2)),
                rig.events.ring,
                rig.one.responses,
            )

        (response, records, ring, responses), platform = on_a_card(steps)

        assert (response.id, response.status, response.detail) == (
            7,
            TOO_HOT,
            2,
        )
        [contained] = [
            record for record in records if record.severity == CONTAINED
        ]
        assert contained == Event(
            2,
            SENSOR,
            CONTAINED,
            where=ENGINES,
            channel=1,
            request=7,
            engine=0,
            reading=100_000,
        )
        # The load's answer is in the first slot, and the run's in the next.
        answer = responses[accelerator_response.SIZE]
        last_record = ring[accelerator_event.SIZE]
        assert place_of_the_write_to(
            platform, [last_record]
        ) < place_of_the_write_to(platform, [answer])

    def test_every_run_is_stopped_and_the_lowest_engines_is_named(
        self, on_a_card
    ):
        def steps(rig):
            first, second = yield from start_on_activations(
                rig.other, 2, waiting_for_a_word(1), bytes(FLOAT)
            )
            rig.sensors.board.celsius = 90.0
            yield from rig.other.until_it_has(2)
            responses = yield from rig.other.take_responses()
            records = yield from rig.events.next_records(2)
            return (first, second), responses, records

        (runs, responses, records), _ = on_a_card(steps, engines=2)

        assert {(each.id, each.status) for each in responses} == {
            (run, TOO_HOT) for run in runs
        }
        assert [
            (record.channel, record.request, record.engine)
            for record in records
        ] == [(None, 0, None), (2, runs[0], 0)]

    def test_a_run_is_refused_until_it_has_cooled_and_then_goes_as_it_was(
        self, on_a_card
    ):
        answers = []

        def steps(rig):
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            for id_, celsius in enumerate((100.0, 95.125, 95.0), start=2):
                rig.sensors.engines.celsius = celsius
                yield from rig.telemetry.wait_for_looks()
                response, output = yield from run_on(
                    rig.one, handle, 1.0, id_=id_
                )
                answers.append((response.status, response.detail))
            return output, (yield from rig.errors())

        (output, errors), _ = on_a_card(steps)

        assert answers == [
            (TOO_HOT, NOT_STARTED),
            (TOO_HOT, NOT_STARTED),
            (OK, 0),
        ]
        assert output == 2.0
        # The crossings, and none for the refusals.
        assert errors == 2

    def test_every_other_request_is_answered_as_ever(self, on_a_card):
        def steps(rig):
            rig.sensors.engines.celsius = 110.0
            yield from rig.events.wait_for_errors(2)
            loaded = yield from rig.one.load(adding(1), id_=1)
            activated = yield from rig.one.activate(loaded.handle, id_=2)
            stopped = yield from rig.one.deactivate(activated.handle, id_=3)
            unloaded = yield from rig.one.unload(loaded.handle, id_=4)
            identity = yield from rig.one.identify(id_=5)
            return [
                each.status for each in (loaded, activated, stopped, unloaded)
            ], identity.programs

        (statuses, programs_held), _ = on_a_card(steps)

        assert statuses == [OK] * 4
        assert programs_held == 0

    def test_a_mistake_is_what_a_run_is_refused_for_though_it_is_too_hot(
        self, on_a_card
    ):
        def steps(rig):
            rig.sensors.engines.celsius = 110.0
            yield from rig.events.wait_for_errors(2)
            response, _ = yield from run_on(
                rig.one, NO_SUCH_PROGRAM, 1.0, id_=1
            )
            return response.status

        status, _ = on_a_card(steps)

        # To wait until it has cooled would be no help.
        assert status == accelerator_response.STATUS_BAD_HANDLE

    def test_a_run_has_crashed_if_its_engine_does_not_stop_for_the_heat(
        self, on_a_card
    ):
        def steps(rig):
            image = crashing(sp.EngineFailure.DEAF)
            handle = (yield from rig.one.load(image, id_=1)).handle
            yield from rig.one.start(handle, bytes(FLOAT), id_=2)
            yield from rig.telemetry.wait_for_looks()
            rig.sensors.engines.celsius = 110.0
            return (yield from rig.one.next_response()).status

        status, _ = on_a_card(steps)

        assert status == CRASHED

    def test_a_crash_is_what_a_run_is_refused_for_though_it_is_too_hot(
        self, on_a_card
    ):
        def steps(rig):
            activation = yield from crashed(rig.one)
            rig.sensors.engines.celsius = 110.0
            # The crash, and both of the limits.
            yield from rig.events.wait_for_errors(3)
            response, _ = yield from run_on(
                rig.one, activation.handle, 1.0, id_=4
            )
            return response.status, response.detail

        answer, _ = on_a_card(steps)

        # It has to be restarted, however cool the card is.
        assert answer == (CRASHED, NOT_STARTED)


class TestASensorThatFallsSilent:
    def test_has_a_fault_after_three_looks_which_is_an_error_with_no_reading(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            rig.sensors.engines.answers = False
            fell_silent = yield sp.now()
            records = yield from rig.events.next_records()
            looks = ((yield sp.now()) - fell_silent) / LOOK_EVERY
            words = yield from rig.telemetry.sensor(ENGINES)
            others = yield from rig.telemetry.sensor(MEMORY)
            yield from rig.telemetry.wait_for_looks(MISSES_OF_A_FAULT)
            return (
                records,
                looks,
                words.state,
                others.state,
                (yield from rig.errors()),
            )

        (records, looks, state, others, errors), _ = on_a_card(steps)

        assert records == [
            Event(1, SENSOR, CORRECTED, where=ENGINES, reading=None)
        ]
        assert round(looks) == MISSES_OF_A_FAULT
        assert (state, others) == (FAULT, VALID)
        assert errors == 1

    def test_leaves_the_bus_free_after_the_look(self, on_a_card):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            # The last that is asked.
            rig.sensors.power.answers = False
            yield from rig.telemetry.wait_for_looks()
            return rig.bus_is_busy()

        is_busy, _ = on_a_card(steps)

        assert not is_busy

    def test_keeps_its_reading_if_it_misses_only_two(self, on_a_card):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            rig.sensors.engines.answers = False
            # One that it answered, and the two that it misses.
            yield from rig.telemetry.wait_until_it_has_looked(3)
            words = yield from rig.telemetry.sensor(ENGINES)
            rig.sensors.engines.answers = True
            yield from rig.telemetry.wait_for_looks(MISSES_OF_A_FAULT)
            return words.state, (yield from rig.errors())

        (state, errors), _ = on_a_card(steps)

        assert state == VALID
        assert errors == 0

    def test_has_a_reading_again_when_it_answers_and_nobody_is_told(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            rig.sensors.power.answers = False
            yield from rig.events.wait_for_errors(1)
            rig.sensors.power.answers = True
            rig.sensors.power.watts = 45.0
            yield from rig.telemetry.wait_for_looks()
            words = yield from rig.telemetry.sensor(POWER)
            return words.state, words.reading, (yield from rig.errors())

        (state, reading, errors), _ = on_a_card(steps)

        assert (state, reading) == (VALID, 45_000)
        assert errors == 1

    def test_is_past_no_limit_so_a_card_it_held_too_hot_runs_again(
        self, on_a_card
    ):
        def steps(rig):
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            rig.sensors.engines.celsius = 110.0
            yield from rig.events.wait_for_errors(2)
            rig.sensors.engines.answers = False
            yield from rig.events.wait_for_errors(3)
            response, _ = yield from run_on(rig.one, handle, 1.0, id_=2)
            return response.status

        status, _ = on_a_card(steps)

        assert status == OK


class TestTheSensorsOfABusyCard:
    def test_are_looked_at_though_it_always_has_a_request_to_do(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            before = yield from rig.telemetry.get("LOOKS")
            yield from keep_it_busy(rig, for_=6 * LOOK_EVERY)
            return (
                (yield from rig.telemetry.get("LOOKS")) - before,
                (yield from states_of(rig)),
                (yield from rig.errors()),
            )

        (looks, states, errors), _ = on_a_card(steps)

        # As many as there is time for, or one less.
        assert looks >= 6 - 1
        assert states == [VALID] * len(ALL)
        assert errors == 0

    @pytest.mark.parametrize(
        ("exports", "count"),
        [(384 * 1024, 40), (4 * 1024 * 1024, 6)],
        ids=["15 ms", "160 ms"],
    )
    def test_are_looked_at_between_two_requests_that_take_it_long(
        self, on_a_card, programs, exports, count
    ):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            before = yield from rig.telemetry.get("LOOKS")
            began = yield sp.now()
            yield from load_one_after_the_other(
                rig.one,
                # 🎓 The card clears what a program exports.
                exporting(exports).image(),
                count=count,
            )
            took = (yield sp.now()) - began
            looks = (yield from rig.telemetry.get("LOOKS")) - before
            yield from rig.telemetry.wait_for_looks()
            return (
                took,
                looks,
                (yield from states_of(rig)),
                (yield from rig.errors()),
            )

        (took, looks, states, errors), _ = on_a_card(steps)

        if programs.script is None:
            # ⚠️ Or a CPU was not held up. 🎭 A script clears in no time.
            assert took > 2 * MISSES_OF_A_FAULT * LOOK_EVERY
            assert looks >= MISSES_OF_A_FAULT
        assert states == [VALID] * len(ALL)
        assert errors == 0


class TestASensorThatIsSilentFromTheStart:
    def test_has_a_fault_until_the_card_is_reset_though_it_answers_later(
        self, on_a_card
    ):
        seen = []

        def note(rig):
            words = yield from rig.telemetry.sensor(POWER)
            seen.append(words.state)

        def steps(rig):
            yield from rig.events.wait_for_errors(1)
            rig.sensors.power.answers = True
            yield from rig.telemetry.wait_for_looks()
            yield from note(rig)
            yield from rig.card.reset()
            yield from rig.telemetry.wait_until_it_has_looked(1)
            yield from note(rig)

        def set_up(sensors):
            sensors.power.answers = False

        on_a_card(steps, set_up=set_up)

        assert seen == [FAULT, VALID]

    def test_has_a_fault_for_as_long_if_it_was_the_bus_that_was_stuck(
        self, on_a_card
    ):
        def set_up(sensors):
            sensors.board.holds_the_clock = True

        def steps(rig):
            yield from rig.events.wait_for_errors(len(ALL))
            rig.sensors.board.holds_the_clock = False
            yield from rig.telemetry.wait_for_looks()
            return (yield from states_of(rig))

        states, _ = on_a_card(steps, set_up=set_up)

        assert states == [FAULT] * len(ALL)


class TestABusThatIsStuck:
    def test_is_a_fault_of_every_sensor_and_an_error_of_each(self, on_a_card):
        def steps(rig):
            yield from stick_the_bus(rig)
            return (
                (yield from rig.events.next_records(len(ALL))),
                (yield from states_of(rig)),
            )

        (records, states), _ = on_a_card(steps)

        assert records == [
            Event(1 + number, SENSOR, CORRECTED, where=number, reading=None)
            for number in ALL
        ]
        assert states == [FAULT] * len(ALL)

    def test_holds_up_neither_runs_nor_looks(self, on_a_card):
        def steps(rig):
            yield from stick_the_bus(rig)
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            response, _ = yield from run_on(rig.one, handle, 1.0, id_=2)
            # A look that hears nothing is a look.
            before = yield from rig.telemetry.get("LOOKS")
            yield sp.wait(3 * LOOK_EVERY)
            return (
                response.status,
                (yield from rig.telemetry.get("LOOKS")) - before,
            )

        (status, looks), _ = on_a_card(steps)

        assert status == OK
        assert looks in (2, 3)

    def test_makes_no_load_run_or_abort_take_longer(self, on_a_card):
        def steps(rig):
            ids = itertools.count(1)
            yield from rig.telemetry.wait_until_it_has_looked(1)
            alone = yield from longest_of_each(rig, ids)
            yield from stick_the_bus(rig)
            return alone, (yield from longest_of_each(rig, ids))

        (alone, stuck), _ = on_a_card(steps)

        assert stuck.load <= alone.load + A_LITTLE
        assert stuck.run <= alone.run + A_LITTLE
        assert stuck.abort <= alone.abort + A_LITTLE

    def test_has_every_reading_again_once_it_is_let_go(self, on_a_card):
        def steps(rig):
            yield from stick_the_bus(rig)
            yield from rig.events.wait_for_errors(len(ALL))
            rig.sensors.board.holds_the_clock = False
            yield from rig.telemetry.wait_for_looks()
            return (yield from states_of(rig)), (yield from rig.errors())

        (states, errors), _ = on_a_card(steps)

        assert states == [VALID] * len(ALL)
        assert errors == len(ALL)

    def test_has_no_reading_from_before_it_was_stuck_once_it_is_let_go(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            # In the middle of a look, which has heard from the board's.
            rig.sensors.board.celsius = 40.0
            while (yield from rig.telemetry.sensor(BOARD)).reading != 40_000:
                yield sp.wait(sp.us(20))
            rig.sensors.power.holds_the_clock = True
            yield from rig.events.wait_for_errors(len(ALL))
            rig.sensors.board.celsius = 50.0
            # In the middle of another, if the firmware is one that waits a
            # while for the bus.
            yield sp.wait(LOOK_EVERY - sp.ms(20))
            rig.sensors.power.holds_the_clock = False
            while True:
                words = yield from rig.telemetry.sensor(BOARD)
                if words.state != FAULT:
                    return words.state, words.reading
                yield sp.wait(sp.us(20))

        said, _ = on_a_card(steps, set_up=warm)

        assert said == (VALID, 50_000)


class TestAWarningLimitThatTheHostAsksFor:
    @pytest.mark.parametrize(
        ("number", "asked", "in_force"),
        [
            (ENGINES, 80_000, 80_000),
            (ENGINES, HIGHEST_WARNING, HIGHEST_WARNING),
            (ENGINES, HIGHEST_WARNING + 1, HIGHEST_WARNING),
            (ENGINES, 0x7FFF_FFFF, HIGHEST_WARNING),
            (ENGINES, LOWEST_WARNING - 1, LOWEST_WARNING),
            (ENGINES, -40_000, LOWEST_WARNING),
            (POWER, 100_001, 100_000),
            (POWER, 999, 1_000),
        ],
    )
    def test_is_in_force_at_once_or_the_nearest_that_makes_sense(
        self, on_a_card, number, asked, in_force
    ):
        def steps(rig):
            yield from rig.telemetry.wait_for_looks()
            yield from rig.telemetry.ask_for_a_warning(number, asked)
            # Far sooner than the next look.
            yield sp.wait(sp.ms(1))
            words = yield from rig.telemetry.sensor(number)
            return words.warning

        warning, _ = on_a_card(steps)

        assert warning == in_force

    def test_is_the_cards_own_again_once_it_asks_for_0(self, on_a_card):
        seen = []

        def steps(rig):
            for asked in (80_000, 0):
                yield from rig.telemetry.ask_for_a_warning(ENGINES, asked)
                yield sp.wait(sp.ms(1))
                words = yield from rig.telemetry.sensor(ENGINES)
                seen.append(words.warning)

        on_a_card(steps)

        assert seen == [80_000, OWN_WARNING]

    def test_is_crossed_by_the_last_reading_with_no_look_between(
        self, on_a_card
    ):
        def steps(rig):
            rig.sensors.engines.celsius = 85.0
            yield from rig.telemetry.wait_for_looks()
            looks = yield from rig.telemetry.get("LOOKS")
            yield from rig.telemetry.ask_for_a_warning(ENGINES, 80_000)
            records = yield from rig.events.next_records()
            return records, (yield from rig.telemetry.get("LOOKS")) - looks

        (records, looks), _ = on_a_card(steps)

        assert records == [
            Event(1, SENSOR, CORRECTED, where=ENGINES, reading=85_000)
        ]
        assert looks == 0

    def test_is_not_crossed_again_by_a_reading_that_was_past_the_old_one(
        self, on_a_card
    ):
        def steps(rig):
            rig.sensors.engines.celsius = 91.0
            yield from rig.events.wait_for_errors(1)
            yield from rig.telemetry.ask_for_a_warning(ENGINES, 80_000)
            yield from rig.telemetry.wait_for_looks()
            return (yield from rig.errors())

        errors, _ = on_a_card(steps)

        assert errors == 1

    @pytest.mark.parametrize(
        ("raised_to", "is_past"), [(94_000, True), (95_000, False)]
    )
    def test_is_back_from_if_it_is_raised_by_enough(
        self, on_a_card, raised_to, is_past
    ):
        def steps(rig):
            rig.sensors.engines.celsius = 90.0
            yield from rig.events.wait_for_errors(1)
            yield from rig.telemetry.ask_for_a_warning(ENGINES, raised_to)
            yield sp.wait(sp.ms(1))
            words = yield from rig.telemetry.sensor(ENGINES)
            return bool(words.state & WARNING), (yield from rig.errors())

        seen, _ = on_a_card(steps)

        assert seen == (is_past, 1)

    def test_is_forgotten_by_a_reset(self, on_a_card):
        seen = []

        def note(rig):
            words = yield from rig.telemetry.sensor(ENGINES)
            seen.append((words.warning_asked, words.warning))

        def steps(rig):
            yield from rig.telemetry.ask_for_a_warning(ENGINES, 80_000)
            yield sp.wait(sp.ms(1))
            yield from note(rig)
            yield from rig.card.reset()
            yield from note(rig)

        on_a_card(steps)

        assert seen == [(80_000, 80_000), (0, OWN_WARNING)]

    def test_is_in_force_once_the_card_is_ready_if_it_was_asked_for_before(
        self, on_a_card
    ):
        page = TelemetryHost(registers=REGISTERS)
        seen = []

        def ask_before_it_is_enabled(operation, answer):
            # The host has just said where its ring is, and enables the card
            # after that.
            if operation.operands[:1] == (
                REGISTERS + accelerator_rings.REQUEST_BASE_LOW,
            ):
                yield from page.ask_for_a_warning(ENGINES, 80_000)
            if (
                operation == sp.read32(REGISTERS + accelerator_rings.STATUS)
                and answer & accelerator_rings.STATUS_READY
                and not seen
            ):
                seen.append((yield from page.sensor(ENGINES)).warning)
            return answer

        on_a_card(say=ask_before_it_is_enabled)

        assert seen == [80_000]


class TestBeforeTheFirstLookIsOver:
    def test_a_run_waits_for_it(self, on_a_card):
        def steps(rig):
            yield from rig.card.reset()
            yield from rig.enable()
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            yield from rig.one.start(handle, struct.pack("<f", 1.0), id_=2)
            as_sent = yield from rig.telemetry.get("LOOKS")
            response = yield from rig.one.next_response()
            return (
                as_sent,
                response.status,
                (yield from rig.telemetry.get("LOOKS")),
            )

        (as_sent, status, as_answered), _ = on_a_card(steps)

        assert as_sent == 0, "This is too late to ask."
        assert status == OK
        assert as_answered == 1

    def test_a_card_that_was_reset_too_hot_starts_nothing(self, on_a_card):
        def steps(rig):
            rig.sensors.engines.celsius = 110.0
            yield from rig.card.reset()
            yield from rig.enable()
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            as_sent = yield from rig.telemetry.get("LOOKS")
            response, _ = yield from run_on(rig.one, handle, 1.0, id_=2)
            return as_sent, response.status, response.detail

        (as_sent, *answer), _ = on_a_card(steps)

        assert as_sent == 0, "This is too late to ask."
        assert answer == [TOO_HOT, NOT_STARTED]

    def test_a_run_that_its_host_stops_meanwhile_was_aborted(self, on_a_card):
        def steps(rig):
            yield from rig.card.reset()
            yield from rig.enable()
            handle = (yield from rig.one.load(adding(1), id_=1)).handle
            yield from rig.one.start(handle, struct.pack("<f", 1.0), id_=2)
            yield from rig.one.abort(2)
            response = yield from rig.one.next_response()
            return response.status, (yield from rig.telemetry.get("LOOKS"))

        (status, looks), _ = on_a_card(steps)

        assert status == accelerator_response.STATUS_ABORTED
        assert looks == 0

    def test_a_run_is_stopped_at_once_though_the_bus_is_stuck(self, on_a_card):
        def steps(rig):
            rig.sensors.board.holds_the_clock = True
            yield from rig.card.reset()
            yield from rig.enable()
            waits = yield from rig.one.load(waiting_for_nobody(), id_=1)
            yield from rig.one.start(waits.handle, bytes(16), id_=2)
            yield sp.wait(sp.ms(1))
            asked = yield sp.now()
            yield from rig.one.abort(2)
            response = yield from rig.one.next_response()
            return response.status, (yield sp.now()) - asked

        (status, took), _ = on_a_card(steps)

        assert status == accelerator_response.STATUS_ABORTED
        assert took <= sp.ms(1)


class TestACardThatIsResetInTheMiddleOfALook:
    def test_hears_from_every_sensor_again(self, on_a_card):
        def steps(rig):
            yield from rig.telemetry.wait_until_it_has_looked(1)
            looks = yield from rig.telemetry.get("LOOKS")
            rig.sensors.board.celsius = 50.0
            while (yield from rig.telemetry.sensor(BOARD)).reading != 50_000:
                yield sp.wait(sp.us(20))
            looks = (yield from rig.telemetry.get("LOOKS")) - looks
            yield from rig.card.reset()
            yield from rig.telemetry.wait_until_it_has_looked(1)
            return looks, (yield from states_of(rig))

        (looks, states), _ = on_a_card(steps)

        assert looks == 0, "The look was over when the reset came."
        assert states == [VALID] * len(ALL)


def stick_the_bus(rig):
    """Have a sensor hold the bus's clock low, once every one has answered."""
    yield from rig.telemetry.wait_until_it_has_looked(1)
    rig.sensors.board.holds_the_clock = True


class Page(NamedTuple):
    """What a host may go by before the first look."""

    looks: int
    #: Of each sensor: its warning limit, and its kind and other limits.
    warnings: tuple[int, ...]
    the_rest: tuple[tuple[int, ...], ...]


def the_page(peek):
    """The telemetry page as it is now, looked at with `peek`."""
    at = FRONTEND_BASE + accelerator_frontend.SIZE
    sensors = [
        at
        + accelerator_telemetry.SENSOR
        + number * accelerator_telemetry.SENSOR_STRIDE
        for number in ALL
    ]
    return Page(
        looks=peek(at + accelerator_telemetry.LOOKS),
        warnings=tuple(
            peek(each + accelerator_telemetry.SENSOR_WARNING)
            for each in sensors
        ),
        the_rest=tuple(
            tuple(
                peek(each + offset)
                for offset in (
                    accelerator_telemetry.SENSOR_KIND,
                    accelerator_telemetry.SENSOR_CRITICAL,
                    accelerator_telemetry.SENSOR_WARNING_HIGHEST,
                    accelerator_telemetry.SENSOR_HYSTERESIS,
                )
            )
            for each in sensors
        ),
    )


class Times(NamedTuple):
    """How long each of these took, from when it was asked for."""

    load: int
    run: int
    abort: int


def longest_of_each(rig, ids):
    """Load, run, and abort a run, over and over until a look that has begun
    since is over. Returns the longest of each. `ids` are the requests'."""
    last = (yield from rig.telemetry.get("LOOKS")) + 2
    times = []
    while (yield from rig.telemetry.get("LOOKS")) < last:
        times.append((yield from times_of_each(rig, ids)))
    return Times(*(max(each) for each in zip(*times, strict=True)))


def times_of_each(rig, ids):
    """Load a program, run it, and abort a run of another: their `Times`."""
    asked = yield sp.now()
    adds = yield from rig.one.load(adding(1), id_=next(ids))
    load = (yield sp.now()) - asked
    asked = yield sp.now()
    yield from run_on(rig.one, adds.handle, 1.0, id_=next(ids))
    run = (yield sp.now()) - asked
    waits = yield from rig.one.load(waiting_for_nobody(), id_=next(ids))
    id_ = next(ids)
    yield from rig.one.start(waits.handle, bytes(16), id_=id_)
    # Until it is at it.
    yield sp.wait(sp.ms(1))
    asked = yield sp.now()
    yield from rig.one.abort(id_)
    yield from rig.one.next_response()
    abort = (yield sp.now()) - asked
    for program in (adds, waits):
        yield from rig.one.unload(program.handle, id_=next(ids))
    return Times(load, run, abort)


def keep_it_busy(rig, *, for_):
    """Have requests wait on both channels for so long, each of them for a
    program that is not there."""
    ids = itertools.count(1)
    began = yield sp.now()
    while (yield sp.now()) - began < for_:
        for channel in (rig.one, rig.other):
            yield from channel.take_responses()
            waiting = yield from channel.slots_taken()
            yield from channel.send(
                *(
                    Request(
                        opcode=accelerator_request.OPCODE_UNLOAD,
                        id=next(ids),
                        handle=NO_SUCH_PROGRAM,
                    )
                    for _ in range(A_FEW - waiting)
                )
            )
        # A CPU does not do a few in that.
        yield sp.wait(sp.us(20))


def load_one_after_the_other(channel, image, *, count):
    """Load `image` and unload it again, so many times."""
    ids = itertools.count(1)
    for _ in range(count):
        program = yield from channel.load(image, id_=next(ids))
        assert program.status == OK
        yield from channel.unload(program.handle, id_=next(ids))


def states_of(rig):
    """The `STATE` of each sensor."""
    states = []
    for number in ALL:
        states.append((yield from rig.telemetry.sensor(number)).state)
    return states
