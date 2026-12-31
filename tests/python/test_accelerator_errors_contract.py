"""What a host can count on from a card that reports its errors.

An error is something that went wrong inside the card: it is counted, a
record of it goes in the event ring, and one the card cannot go on from ends
it until the host resets it (docs/models/card-errors.md). 🧵 Python has the
card's memory go wrong, and 🎭 scripts play the host: the runtime has the
card's control channel, a `ChannelHost` each data channel, and an `EventHost`
the errors.

Every test runs with each kind of card whose firmware reports errors
(card_kinds.py): the two that 🎭 the stand-in for the firmware plays, and the
two that run the real thing, the Zephyr application in firmware/accelerator.
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import (
    STAND_IN,
    STAND_IN_FROM_HOST,
    ZEPHYR,
    ZEPHYR_FROM_HOST,
    programs_of,
)
from card_programs import (
    FLOAT,
    adding,
    exporting,
    of_steps,
    waiting_for_nobody,
)
from channel_host import MEMORY_SIZE as CHANNELS_SHARE
from channel_host import ChannelHost, enable_the_card
from event_host import EventHost, leaving_the_errors_to_the_test
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import Event, Request
from socpuppet.boards.accelerator import (
    ENGINE_BASE,
    MEMORY_BASE,
    MEMORY_SIZE,
    PORT_BASE,
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
)
from socpuppet.boards.accelerator_card import MEMORY_ERRORS_BASE
from socpuppet.boards.scripted_host import MSI_BASE, RAM_BASE, RAM_SIZE
from socpuppet.msi_host import MsiHost
from socpuppet.regs import (
    accelerator_event,
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    accelerator_rings,
    memory_error_log,
    scale_up_port,
    tensor_engine,
)

pytestmark = pytest.mark.platform

OK = accelerator_response.STATUS_OK
MEMORY_ERROR = accelerator_response.STATUS_MEMORY_ERROR
MEMORY = accelerator_event.SOURCE_MEMORY
LINK = accelerator_event.SOURCE_LINK
ENGINE = accelerator_event.SOURCE_ENGINE
CORRECTED = accelerator_event.SEVERITY_CORRECTED
CONTAINED = accelerator_event.SEVERITY_CONTAINED
FATAL = accelerator_event.SEVERITY_FATAL
UNKNOWN = accelerator_event.WHERE_UNKNOWN
#: The runtime has the first half of the host's memory, and the rest is the
#: data channels' and the event ring's.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
EVENTS_AT = CHANNELS_AT + 3 * CHANNELS_SHARE
#: In the firmware's own memory, and in memory that no program here has.
THE_FIRMWARES = 0
NOBODYS = MEMORY_SIZE - 16
#: Longer than any firmware takes to answer a small request, or to look for
#: errors.
LONG_ENOUGH = sp.ms(1)
#: How many errors the memory's log has room for.
LOG_HOLDS = 8
NO_SUCH_PROGRAM = 1234
#: A program that a card's CPU goes through for several `LONG_ENOUGH`s, step by
#: step, as it loads it. 🎭 A script does it in no time.
A_LONG_LOAD = of_steps(2000)
#: Past the end of the host's memory.
NOWHERE_IN_THE_HOST = RAM_BASE + 16 * RAM_SIZE
#: From before a firmware has heard of an error until after it has handed its
#: record over, a few of the card's instructions apart. The test that uses them
#: checks that they are.
MOMENTS_OF_A_REPORT = [sp.us(moment) for moment in range(0, 80, 2)]
#: The same, until long after it has seen to the error and waits for the next,
#: in less than 200 µs.
MOMENTS_UNTIL_IT_WAITS = [sp.us(moment) for moment in range(0, 400, 2)]
#: From as the link comes up until after any firmware has heard of it, which is
#: `TO_HEAR_OF_A_LINK`, a few of the card's instructions apart.
TO_HEAR_OF_A_LINK = sp.us(200)
MOMENTS_OF_A_LINK_THAT_CAME_UP = [
    sp.ns(moment) for moment in range(0, 100_000, 400)
]
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    #: The runtime's card, and 🧵 the card as it is placed on its board.
    card: sp.Card
    placed: object
    #: Its errors' host, whose ring is not enabled yet, and its two data
    #: channels', which are.
    events: EventHost
    one: ChannelHost
    other: ChannelHost | None
    platform: sp.Platform
    #: What manages the switch its link is on, if it has one.
    fabric: sp.FabricManager | None = None

    def inject(self, address, *, corrected):
        """Have the card's memory go wrong at `address`, now."""
        self.placed.memory_errors.inject(address, corrected=corrected)

    def register(self, address):
        """One of the registers on the bus of the card's own CPU, which this
        looks at as a debugger does."""
        return self.platform.peek32(address, via=self.placed.cpu.socket)

    def where_the_last_run_was(self):
        """An address in the memory of the program that the card ran last:
        that of the steps the engine was given, which are in the program's
        own memory, as its image is (docs/models/accelerator-card.md)."""
        steps = self.register(ENGINE_BASE + tensor_engine.LIST_ADDRESS)
        return steps - MEMORY_BASE


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST, ZEPHYR, ZEPHYR_FROM_HOST])
def programs(request, firmware):
    """What a card that reports its errors runs, and where from."""
    # Some of the tests reset the card.
    return programs_of(request.param, firmware, from_rom=True)


@pytest.fixture
def on_a_card(programs):
    """Runs `steps(rig)` as the host of a card that is up. Returns what they
    return, and the platform, which has recorded all that the card sent. With
    a `quantum`, no CPU runs further ahead of the host than that
    (`Platform.quantum`)."""

    def run(steps, *, slots=4, quantum=None):
        returned = []
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(
                memory_size=RUNTIMES_MEMORY, images=images
            )
            rig = Rig(
                card,
                board.card,
                EventHost(
                    registers=card_registers(0), memory=EVENTS_AT, slots=slots
                ),
                *(
                    ChannelHost(
                        number,
                        registers=card_registers(0),
                        memory=CHANNELS_AT + number * CHANNELS_SHARE,
                    )
                    for number in (1, 2)
                ),
                board.platform,
            )
            yield from rig.one.enable()
            yield from rig.other.enable()
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            firmware=programs.script,
            channels=2,
            errors=True,
            boot=programs.boot,
            trace=True,
        )
        if quantum is not None:
            board.platform.quantum = quantum
        board.platform.build()
        programs.load(board.platform, board.card)
        play_until(board.platform, returned)
        return returned[0], board.platform

    return run


def play_until(platform, returned):
    """Run `platform` until the host's script has `returned` something."""
    # Far more than any firmware needs, and it still ends a run that would
    # never finish.
    platform.run_until(lambda: bool(returned), timeout=sp.s(1))
    assert returned, "The host's script did not get to its end."


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def run_on(channel, handle, number, *, id_):
    """Run the program `handle` on `channel`, with `number`. Returns how it
    went, and what it said if it went well."""
    yield from channel.start(handle, a_float(number), id_=id_)
    response = yield from channel.next_response()
    if response.status != OK:
        return response.status
    return struct.unpack("<f", (yield from channel.output(FLOAT)))[0]


def a_program_run_once(channel):
    """Load a program that adds 1 on `channel`, and run it. Returns its
    handle. Its load is request 1, and the run request 2."""
    handle = (yield from channel.load(adding(1), id_=1)).handle
    assert (yield from run_on(channel, handle, 1.0, id_=2)) == 2.0
    return handle


def writes_to(platform, addresses):
    """Where in the trace the card wrote to one of the host's `addresses`."""
    return [
        place
        for place, record in enumerate(platform.trace)
        if record.command == "write" and record.address in addresses
    ]


def reads_of(platform, addresses):
    """Where in the trace the card read one of the host's `addresses`."""
    return [
        place
        for place, record in enumerate(platform.trace)
        if record.command == "read" and record.address in addresses
    ]


def check_that_it_was_busy(programs, was_busy_for):
    """Check that a card's firmware was at another request for long after what
    the test did, unless a script plays it, which never is."""
    assert programs.script or was_busy_for > LONG_ENOUGH, (
        "This load is too short to ask."
    )


class TestACardThatReportsItsErrors:
    def test_speaks_a_version_of_the_interface_that_has_them(self, on_a_card):
        def steps(rig):
            return (yield from rig.card.identify())

        identity, _ = on_a_card(steps)

        assert (
            identity.interface_version
            >= accelerator_identity.INTERFACE_VERSION_SIXTH
        )

    def test_has_had_none_while_all_goes_well_or_only_the_host_is_wrong(
        self, on_a_card
    ):
        def steps(rig):
            yield from a_program_run_once(rig.one)
            refused = yield from run_on(rig.one, NO_SUCH_PROGRAM, 1.0, id_=3)
            yield sp.wait(LONG_ENOUGH)
            return refused, (yield from rig.events.get("ERROR_SEQUENCE"))

        (refused, errors), _ = on_a_card(steps)

        assert refused == accelerator_response.STATUS_BAD_HANDLE
        assert errors == 0


class TestAnErrorThatTheMemoryCorrected:
    def test_is_recorded_and_counted_with_no_request_before_it(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            rig.inject(0x1234, corrected=True)
            records = yield from rig.events.next_records()
            return records, (yield from rig.events.count(MEMORY, CORRECTED))

        (records, count), _ = on_a_card(steps)

        assert records == [Event(1, MEMORY, CORRECTED, where=0x1234)]
        assert count == 1

    def test_is_counted_at_once_though_nobody_asks_the_card_anything(
        self, on_a_card
    ):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            return (yield from rig.events.count(MEMORY, CORRECTED))

        count, _ = on_a_card(steps)

        assert count == 1

    def test_interrupts_the_host_on_the_events_vector(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            vector = yield from rig.events.get("EVENT_VECTOR")
            rig.inject(0x1234, corrected=True)
            seen = 0
            while not seen:
                seen = yield from MsiHost(receiver=MSI_BASE).wait()
            return seen, 1 << vector

        (seen, events), _ = on_a_card(steps)

        assert seen == events

    def test_stops_nobody_though_it_is_in_a_programs_memory(self, on_a_card):
        def steps(rig):
            handle = yield from a_program_run_once(rig.one)
            rig.inject(rig.where_the_last_run_was(), corrected=True)
            yield from rig.events.wait_for_errors(1)
            return (yield from run_on(rig.one, handle, 5.0, id_=3))

        answer, _ = on_a_card(steps)

        assert answer == 6.0


class TestAnErrorInAProgramsMemoryThatWasNotCorrected:
    def test_is_recorded_as_a_hit_on_the_channel_that_loaded_it(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.enable()
            yield from a_program_run_once(rig.one)
            yield from a_program_run_once(rig.other)
            where = rig.where_the_last_run_was()
            rig.inject(where, corrected=False)
            return (yield from rig.events.next_records()), where

        (records, where), _ = on_a_card(steps)

        assert records == [
            Event(1, MEMORY, CONTAINED, where=where, channel=2, request=0)
        ]

    def test_has_every_run_of_it_refused_and_no_other_programs(self, on_a_card):
        def steps(rig):
            untouched = yield from a_program_run_once(rig.one)
            hit = yield from a_program_run_once(rig.other)
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            yield from rig.events.wait_for_errors(1)
            return (
                (yield from run_on(rig.other, hit, 5.0, id_=3)),
                (yield from run_on(rig.other, hit, 5.0, id_=4)),
                (yield from run_on(rig.one, untouched, 5.0, id_=3)),
            )

        answers, _ = on_a_card(steps)

        assert answers == (MEMORY_ERROR, MEMORY_ERROR, 6.0)

    def test_is_not_run_when_it_is_refused(self, on_a_card):
        def steps(rig):
            def fetches():
                return len(reads_of(rig.platform, rig.one.inputs))

            hit = yield from a_program_run_once(rig.one)
            fetched = [fetches()]
            yield from run_on(rig.one, hit, 5.0, id_=3)
            fetched.append(fetches())
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            yield from rig.events.wait_for_errors(1)
            yield from run_on(rig.one, hit, 5.0, id_=4)
            fetched.append(fetches())
            return fetched

        (before, after_a_good_run, after_a_refused_one), _ = on_a_card(steps)

        assert after_a_good_run > before
        assert after_a_refused_one == after_a_good_run

    def test_is_not_run_though_the_card_was_busy_as_the_error_came(
        self, on_a_card, programs
    ):
        def steps(rig):
            hit = yield from a_program_run_once(rig.other)
            where = rig.where_the_last_run_was()
            before = len(reads_of(rig.platform, rig.other.inputs))
            # The error comes in the middle of a load, and the run waits
            # behind that: a firmware may go from the one straight to the
            # other.
            loading = yield from rig.card.start_load(A_LONG_LOAD)
            yield sp.wait(LONG_ENOUGH)
            rig.inject(where, corrected=False)
            injected = rig.platform.time
            yield from rig.other.start(hit, a_float(5), id_=3)
            yield from rig.card.finish_load(loading)
            was_busy_for = rig.platform.time - injected
            response = yield from rig.other.next_response()
            after = len(reads_of(rig.platform, rig.other.inputs))
            return response.status, after - before, was_busy_for

        (status, fetched_since, was_busy_for), _ = on_a_card(steps)

        assert (status, fetched_since) == (MEMORY_ERROR, 0)
        check_that_it_was_busy(programs, was_busy_for)

    def test_is_over_once_the_program_is_loaded_again(self, on_a_card):
        def steps(rig):
            hit = yield from a_program_run_once(rig.one)
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            yield from rig.events.wait_for_errors(1)
            yield from rig.one.ask(
                Request(
                    opcode=accelerator_request.OPCODE_UNLOAD, id=3, handle=hit
                )
            )
            again = (yield from rig.one.load(adding(1), id_=4)).handle
            return (yield from run_on(rig.one, again, 5.0, id_=5))

        answer, _ = on_a_card(steps)

        assert answer == 6.0

    def test_ends_the_run_of_it_that_is_going_on(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            handle = (
                yield from rig.one.load(waiting_for_nobody(), id_=1)
            ).handle
            yield from rig.one.start(handle, bytes(16), id_=7)
            yield sp.wait(LONG_ENOUGH)
            where = rig.where_the_last_run_was()
            rig.inject(where, corrected=False)
            response = yield from rig.one.next_response()
            return response, (yield from rig.events.take_records()), where, rig

        (response, records, where, rig), platform = on_a_card(steps)

        assert (response.id, response.status) == (7, MEMORY_ERROR)
        assert records == [
            Event(
                1,
                MEMORY,
                CONTAINED,
                where=where,
                channel=1,
                request=7,
                engine=0,
            )
        ]
        # The record is there before the response that it explains.
        assert (
            writes_to(platform, rig.events.ring)[-1]
            < writes_to(platform, rig.one.responses)[-1]
        )

    def test_lets_the_run_of_another_program_go_on(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            yield from a_program_run_once(rig.one)
            where = rig.where_the_last_run_was()
            handle = (
                yield from rig.other.load(waiting_for_nobody(), id_=1)
            ).handle
            yield from rig.other.start(handle, bytes(16), id_=7)
            yield sp.wait(LONG_ENOUGH)
            rig.inject(where, corrected=False)
            records = yield from rig.events.next_records()
            yield sp.wait(LONG_ENOUGH)
            meanwhile = yield from rig.other.take_responses()
            yield from rig.other.abort(7)
            ending = yield from rig.other.next_response()
            return records, where, meanwhile, ending.status

        (records, where, meanwhile, status), _ = on_a_card(steps)

        assert records == [Event(1, MEMORY, CONTAINED, where=where, channel=1)]
        assert meanwhile == []
        assert status == accelerator_response.STATUS_ABORTED

    def test_shuts_the_window_other_cards_read_it_through(self, on_a_card):
        def steps(rig):
            window = PORT_BASE + scale_up_port.WINDOW_CONTROL
            handle = (
                yield from rig.one.load(exporting().image(), id_=1)
            ).handle
            yield from rig.one.start(handle, bytes(16), id_=2)
            yield from rig.one.next_response()
            before = rig.register(window)
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            yield from rig.events.wait_for_errors(1)
            return before, rig.register(window)

        windows, _ = on_a_card(steps)

        assert windows == (scale_up_port.WINDOW_CONTROL_ENABLED, 0)


class TestAnErrorInTheMemoryOfAProgramWhoseRunIsStopped:
    def test_is_what_the_run_failed_by_at_the_step_it_had_got_to(
        self, on_a_card
    ):
        def steps(rig):
            handle = (
                yield from rig.one.load(waiting_for_nobody(at_step=2), id_=1)
            ).handle
            yield from rig.one.start(handle, bytes(16), id_=7)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.one.abort(7)
            # In the same instant, before any firmware can have answered.
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            return (yield from rig.one.next_response())

        response, _ = on_a_card(steps)

        assert (response.status, response.detail) == (MEMORY_ERROR, 2)

    def test_does_not_change_that_a_run_stopped_before_it_began_was_aborted(
        self, on_a_card
    ):
        def steps(rig):
            hit = yield from a_program_run_once(rig.one)
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            yield from rig.events.wait_for_errors(1)
            yield from rig.one.abort(3)
            return (yield from run_on(rig.one, hit, 5.0, id_=3))

        status, _ = on_a_card(steps)

        assert status == accelerator_response.STATUS_ABORTED


class TestAnErrorInAProgramsMemoryAsARunOfItEnds:
    #: From before the card has the run until well after it has answered it,
    #: which takes the real firmware 0.2 ms, and longer the more engines it has.
    MOMENTS = tuple(sp.us(moment) for moment in range(0, 400, 2))
    #: The trace has when a write was over, and a CPU runs a little ahead of
    #: the host: what was sent this soon after an error was sent as it came.
    AS_IT_CAME = sp.us(2)

    def test_fails_the_run_unless_its_output_was_sent_before(self, on_a_card):
        def steps(rig):
            runs = []
            for moment in self.MOMENTS:
                handle = yield from a_program_run_once(rig.one)
                where = rig.where_the_last_run_was()
                before = len(rig.platform.trace)
                yield from rig.one.start(handle, a_float(1), id_=3)
                yield sp.wait(moment)
                rig.inject(where, corrected=False)
                injected = rig.platform.time
                response = yield from rig.one.next_response()
                sent = [
                    rig.platform.trace[place].time - injected
                    for place in writes_to(rig.platform, rig.one.outputs)
                    if place >= before
                ]
                runs.append((response.status, sent))
                yield from rig.one.ask(
                    Request(
                        opcode=accelerator_request.OPCODE_UNLOAD,
                        id=4,
                        handle=handle,
                    )
                )
            return runs

        runs, _ = on_a_card(steps, quantum=sp.us(1))

        assert all(
            sent and max(sent) < self.AS_IT_CAME
            for status, sent in runs
            if status == OK
        )
        assert {status for status, _ in runs} == {OK, MEMORY_ERROR}


class TestAnErrorThatComesAsAnotherIsReported:
    # At any moment of it, with no third to wake the firmware.
    def test_is_counted_at_once(self, on_a_card):
        def steps(rig):
            counts = []
            for moment in MOMENTS_UNTIL_IT_WAITS:
                rig.inject(NOBODYS, corrected=True)
                yield sp.wait(moment)
                rig.inject(NOBODYS, corrected=True)
                yield sp.wait(LONG_ENOUGH)
                counts.append((yield from rig.events.count(MEMORY, CORRECTED)))
            return counts

        counts, _ = on_a_card(steps, quantum=sp.us(1))

        assert counts == [
            2 * pairs for pairs in range(1, len(MOMENTS_UNTIL_IT_WAITS) + 1)
        ]


class TestAnErrorInMemoryNoProgramHasThatWasNotCorrected:
    def test_is_recorded_as_nobodys_and_stops_nobody(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            handle = yield from a_program_run_once(rig.one)
            rig.inject(NOBODYS, corrected=False)
            records = yield from rig.events.next_records()
            return records, (yield from run_on(rig.one, handle, 5.0, id_=3))

        (records, answer), _ = on_a_card(steps)

        assert records == [Event(1, MEMORY, CONTAINED, where=NOBODYS)]
        assert answer == 6.0

    def test_is_recorded_as_nobodys_though_the_one_before_hit_somebody(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.enable()
            yield from a_program_run_once(rig.one)
            rig.inject(rig.where_the_last_run_was(), corrected=False)
            [hit] = yield from rig.events.next_records()
            rig.inject(NOBODYS, corrected=False)
            [other] = yield from rig.events.next_records()
            return hit.channel, other

        (channel, other), _ = on_a_card(steps)

        assert channel == 1
        assert other == Event(2, MEMORY, CONTAINED, where=NOBODYS)


class TestAnErrorInTheFirmwaresOwnMemoryThatWasNotCorrected:
    def test_is_the_end_of_the_card_which_says_what_it_died_of(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            rig.inject(THE_FIRMWARES, corrected=False)
            records = yield from rig.events.next_records()
            status = yield from rig.events.get("STATUS")
            return (
                records,
                (yield from rig.events.get("FATAL")),
                (yield from rig.events.get("FATAL_WHERE")),
                status & accelerator_rings.STATUS_READY,
            )

        (records, fatal, where, ready), _ = on_a_card(steps)

        assert records == [Event(1, MEMORY, FATAL, where=THE_FIRMWARES)]
        assert (fatal, where, ready) == (
            accelerator_rings.FATAL_MEMORY,
            THE_FIRMWARES,
            0,
        )

    def test_leaves_the_requests_after_it_unanswered(self, on_a_card):
        def steps(rig):
            handle = yield from a_program_run_once(rig.one)
            rig.inject(THE_FIRMWARES, corrected=False)
            yield from rig.events.wait_until_it_dies()
            yield from rig.one.start(handle, a_float(1), id_=3)
            sent = len(rig.platform.trace)
            yield sp.wait(LONG_ENOUGH)
            return rig.platform.trace[sent:]

        sent_when_dead, _ = on_a_card(steps)

        assert sent_when_dead == []

    def test_is_over_once_the_host_has_reset_the_card(self, on_a_card):
        def steps(rig):
            rig.inject(THE_FIRMWARES, corrected=False)
            yield from rig.events.wait_until_it_dies()
            yield from rig.card.reset()
            fatal = yield from rig.events.get("FATAL")
            yield from rig.events.enable()
            yield from rig.one.enable()
            yield from a_program_run_once(rig.one)
            rig.inject(NOBODYS, corrected=True)
            return fatal, (yield from rig.events.next_records())

        (fatal, records), _ = on_a_card(steps)

        assert fatal == accelerator_rings.FATAL_NONE
        assert records == [Event(1, MEMORY, CORRECTED, where=NOBODYS)]


class TestMoreErrorsThanTheMemorysLogHasRoomFor:
    MORE = 3

    def test_are_all_counted_though_not_where_each_was(self, on_a_card):
        errors = LOG_HOLDS + self.MORE

        def steps(rig):
            yield from rig.events.enable()
            for word in range(errors):
                rig.inject(NOBODYS - 4 * word, corrected=True)
            return (
                (yield from rig.events.next_records(errors)),
                (yield from rig.events.count(MEMORY, CORRECTED)),
            )

        (records, count), _ = on_a_card(steps, slots=32)

        assert count == errors
        assert [record.where for record in records].count(UNKNOWN) == self.MORE

    def test_are_counted_once_each_when_it_overflows_again(self, on_a_card):
        errors = LOG_HOLDS + self.MORE

        def steps(rig):
            for _ in range(2):
                for _ in range(errors):
                    rig.inject(NOBODYS, corrected=True)
                yield sp.wait(LONG_ENOUGH)
            return (yield from rig.events.count(MEMORY, CORRECTED))

        count, _ = on_a_card(steps)

        assert count == 2 * errors

    def test_leave_the_log_with_nothing_to_say_once_they_are_counted(
        self, on_a_card
    ):
        def steps(rig):
            for _ in range(LOG_HOLDS + self.MORE):
                rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            return rig.register(MEMORY_ERRORS_BASE + memory_error_log.STATUS)

        status, _ = on_a_card(steps)

        assert status == 0

    def test_are_the_end_of_the_card_if_one_lost_was_not_corrected(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.enable()
            for _ in range(LOG_HOLDS):
                rig.inject(NOBODYS, corrected=True)
            rig.inject(NOBODYS, corrected=False)
            yield from rig.events.wait_until_it_dies()
            return (yield from rig.events.get("FATAL_WHERE"))

        where, _ = on_a_card(steps)

        assert where == UNKNOWN


class TestAnEventRingThatIsFull:
    #: One of them is always empty, so there is room for 3 records.
    SLOTS = 4

    def test_loses_records_and_no_count_and_holds_nothing_up(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            for word in range(5):
                rig.inject(NOBODYS - 4 * word, corrected=True)
            yield from rig.events.wait_for_lost_records(2)
            yield from a_program_run_once(rig.one)
            return (
                (yield from rig.events.count(MEMORY, CORRECTED)),
                (yield from rig.events.get("EVENTS_LOST")),
                (yield from rig.events.take_records()),
            )

        (count, lost, records), _ = on_a_card(steps, slots=self.SLOTS)

        assert (count, lost) == (5, 2)
        assert [record.sequence for record in records] == [1, 2, 3]

    def test_has_room_again_once_the_host_has_read_and_the_gap_in_the_numbers_shows_the_loss(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.enable()
            for word in range(5):
                rig.inject(NOBODYS - 4 * word, corrected=True)
            yield from rig.events.wait_for_lost_records(2)
            yield from rig.events.take_records()
            rig.inject(NOBODYS, corrected=True)
            return (yield from rig.events.next_records())

        [record], _ = on_a_card(steps, slots=self.SLOTS)

        assert record.sequence == 6


class TestAnEventRingTheHostHasNotEnabled:
    def test_leaves_every_error_counted_and_lost(self, on_a_card):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            yield from rig.events.wait_for_lost_records(1)
            return (
                (yield from rig.events.count(MEMORY, CORRECTED)),
                (yield from rig.events.get("EVENTS_LOST")),
            )

        counted_and_lost, _ = on_a_card(steps)

        assert counted_and_lost == (1, 1)


class TestAnEventRingWhereTheHostHasNoMemory:
    def test_leaves_every_error_counted_and_lost(self, on_a_card):
        def steps(rig):
            events = EventHost(
                registers=card_registers(0), memory=NOWHERE_IN_THE_HOST
            )
            yield from events.enable()
            rig.inject(NOBODYS, corrected=True)
            yield from events.wait_for_lost_records(1)
            yield sp.wait(LONG_ENOUGH)
            return (
                (yield from events.count(MEMORY, CORRECTED)),
                (yield from events.get("EVENTS_LOST")),
                (yield from events.get("EVENT_TAIL")),
            )

        (count, lost, tail), _ = on_a_card(steps)

        assert (count, lost, tail) == (1, 1, 0)


class TestAnEventRingTheHostHasTakenBack:
    def test_is_not_written_to_again(self, on_a_card):
        def steps(rig):
            scribble = b"\xa5" * len(rig.events.ring)
            yield from rig.events.enable()
            yield from rig.events.disable()
            yield sp.write(rig.events.ring.start, scribble)
            rig.inject(NOBODYS, corrected=True)
            yield from rig.events.wait_for_errors(1)
            yield sp.wait(LONG_ENOUGH)
            contents = yield sp.read(rig.events.ring.start, len(scribble))
            return contents, scribble

        (contents, scribble), _ = on_a_card(steps)

        assert contents == scribble

    def test_can_be_enabled_again_and_starts_from_its_first_slot(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.enable()
            rig.inject(NOBODYS, corrected=True)
            yield from rig.events.next_records()
            yield from rig.events.disable()
            yield from rig.events.enable()
            rig.inject(NOBODYS, corrected=True)
            return (
                (yield from rig.events.next_records()),
                (yield from rig.events.get("EVENT_TAIL")),
            )

        ([record], tail), _ = on_a_card(steps)

        assert (record.sequence, tail) == (2, 1)


class TestAnEventRingTheHostTakesBackDuringARun:
    # The frontend takes one word more from a firmware that has said its card
    # is dead, and it must not be about a ring that is the host's again.
    def test_leaves_the_record_of_a_fatal_error_lost(self, on_a_card):
        def steps(rig):
            yield from rig.events.enable()
            handle = (
                yield from rig.one.load(waiting_for_nobody(), id_=1)
            ).handle
            yield from rig.one.start(handle, bytes(16), id_=7)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.events.set("EVENT_CONTROL", 0)
            yield sp.wait(LONG_ENOUGH)
            rig.inject(THE_FIRMWARES, corrected=False)
            yield from rig.events.wait_until_it_dies()
            yield sp.wait(LONG_ENOUGH)
            return (yield from rig.events.get("EVENTS_LOST"))

        lost, _ = on_a_card(steps)

        assert lost == 1


class TestAnEventRingTheHostTakesBackAsAnErrorIsReported:
    # Whichever step of its report the firmware has got to.
    def test_leaves_the_error_recorded_or_lost_and_never_neither(
        self, on_a_card
    ):
        def steps(rig):
            records = []
            for moment in MOMENTS_OF_A_REPORT:
                yield from rig.events.enable()
                rig.inject(NOBODYS, corrected=True)
                yield sp.wait(moment)
                yield from rig.events.disable()
                records += yield from rig.events.take_records()
                yield sp.wait(LONG_ENOUGH)
            return (
                records,
                (yield from rig.events.get("EVENTS_LOST")),
                (yield from rig.events.count(MEMORY, CORRECTED)),
            )

        (records, lost, count), _ = on_a_card(steps, quantum=sp.us(1))

        assert len(records) + lost == count == len(MOMENTS_OF_A_REPORT)
        # Neither all of the one nor all of the other: the ring was taken
        # back in time for some, and too late for some.
        assert records
        assert lost


class TestWhenTheHostDisablesTheCard:
    def test_the_event_ring_is_let_go_of_and_the_counts_stay(self, on_a_card):
        def steps(rig):
            events = rig.events
            yield from events.enable()
            rig.inject(NOBODYS, corrected=True)
            yield from events.next_records()
            yield from events.set("CONTROL", 0)
            while (yield from events.get("EVENT_STATUS")):
                yield sp.wait(sp.us(1))
            yield from enable_the_card(card_registers(0))
            yield from events.enable()
            rig.inject(NOBODYS, corrected=True)
            return (
                (yield from events.next_records()),
                (yield from events.count(MEMORY, CORRECTED)),
            )

        ([record], count), _ = on_a_card(steps)

        assert (record.sequence, count) == (2, 2)

    def test_the_event_ring_is_not_written_to_again(self, on_a_card):
        def steps(rig):
            events = rig.events
            scribble = b"\xa5" * len(events.ring)
            yield from events.enable()
            yield from events.set("CONTROL", 0)
            while (yield from events.get("EVENT_STATUS")):
                yield sp.wait(sp.us(1))
            yield sp.write(events.ring.start, scribble)
            rig.inject(NOBODYS, corrected=True)
            yield from events.wait_for_errors(1)
            yield sp.wait(LONG_ENOUGH)
            contents = yield sp.read(events.ring.start, len(scribble))
            return contents, scribble

        (contents, scribble), _ = on_a_card(steps)

        assert contents == scribble


class TestARunThatTheEngineCouldNotDo:
    def test_is_recorded_with_its_step_and_its_request(self, on_a_card):
        program = sp.Program()
        x = program.input(FLOAT)
        y = program.scratch(FLOAT)
        program.step(tensor_operations.RELU, [x], y)
        program.step(NO_SUCH_OPERATION, [y], x)
        program.output(x)

        def steps(rig):
            yield from rig.events.enable()
            handle = (yield from rig.other.load(program.image(), id_=1)).handle
            status = yield from run_on(rig.other, handle, 1.0, id_=9)
            return (
                status,
                (yield from rig.events.take_records()),
                (yield from rig.events.count(ENGINE, CONTAINED)),
            )

        (status, records, count), _ = on_a_card(steps)

        assert status == accelerator_response.STATUS_ENGINE_FAULT
        assert records == [
            Event(
                1,
                ENGINE,
                CONTAINED,
                where=1,
                channel=2,
                request=9,
                engine=0,
            )
        ]
        assert count == 1


@pytest.fixture
def on_the_second_of_two_linked_cards(programs):
    """Runs `steps(rig)` as the host of two cards on a switch, once their
    links are up. The rig is the second card's, on the switch's port 1, and
    has one data channel. The cards report their `errors`, and its event ring
    is enabled, unless told. Its fabric's manager can hold its link down."""

    def run(steps, *, quantum=None, errors=True):
        returned = []
        images = programs.images()

        def host():
            cards = yield from bring_up_the_cards(
                memory_size=RUNTIMES_MEMORY, images=images
            )
            fabric = sp.FabricManager((yield from bring_up_the_switch()), cards)
            while not (yield from cards[1].identify()).link_up:
                yield sp.wait(sp.us(1))
            # Long enough for the firmware to have seen it too.
            yield sp.wait(LONG_ENOUGH)
            registers = card_registers(1)
            rig = Rig(
                cards[1],
                board.cards[1],
                EventHost(registers=registers, memory=EVENTS_AT),
                ChannelHost(1, registers=registers, memory=CHANNELS_AT),
                None,
                board.platform,
                fabric,
            )
            yield from rig.one.enable()
            if errors:
                yield from rig.events.enable()
                # Until the firmware is done with the event ring.
                yield sp.wait(LONG_ENOUGH)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            firmware=[programs.script for _ in range(2)],
            boot=programs.boot,
            cards=2,
            channels=1,
            scale_up=True,
            errors=errors,
        )
        if quantum is not None:
            board.platform.quantum = quantum
        board.platform.build()
        for card in board.cards:
            programs.load(board.platform, card)
        play_until(board.platform, returned)
        return returned[0]

    return run


class TestALinkThatGoesDown:
    def test_is_recorded_with_the_switchs_port_it_was_on(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            yield from rig.fabric.hold_down(1)
            return (
                (yield from rig.events.next_records()),
                (yield from rig.events.count(LINK, CONTAINED)),
            )

        records, count = on_the_second_of_two_linked_cards(steps)

        assert records == [Event(1, LINK, CONTAINED, where=1)]
        assert count == 1

    def test_is_recorded_once_though_it_was_up_again_at_once(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            yield from rig.fabric.hold_down(1)
            yield from rig.fabric.let_up(1)
            yield sp.wait(LONG_ENOUGH)
            is_up = (yield from rig.card.identify()).link_up
            return is_up, (yield from rig.events.take_records())

        is_up, records = on_the_second_of_two_linked_cards(steps)

        assert is_up
        assert records == [Event(1, LINK, CONTAINED, where=1)]

    def test_is_counted_at_once_though_nobody_asks_the_card_anything(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            yield from rig.fabric.hold_down(1)
            yield sp.wait(LONG_ENOUGH)
            return (yield from rig.events.count(LINK, CONTAINED))

        assert on_the_second_of_two_linked_cards(steps) == 1

    def test_fails_no_run_that_starts_once_it_is_down(
        self, on_the_second_of_two_linked_cards, programs
    ):
        # A firmware may go from the one request to the other with no look for
        # errors in between.
        def steps(rig):
            handle = (
                yield from rig.one.load(waiting_for_nobody(), id_=1)
            ).handle
            loading = yield from rig.card.start_load(A_LONG_LOAD)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.fabric.hold_down(1)
            went_down = rig.platform.time
            yield from rig.one.start(handle, bytes(16), id_=2)
            yield from rig.card.finish_load(loading)
            was_busy_for = rig.platform.time - went_down
            yield sp.wait(LONG_ENOUGH)
            yield from rig.one.abort(2)
            response = yield from rig.one.next_response()
            records = yield from rig.events.next_records()
            return response.status, records, was_busy_for

        status, records, was_busy_for = on_the_second_of_two_linked_cards(steps)

        assert status == accelerator_response.STATUS_ABORTED
        assert records == [Event(1, LINK, CONTAINED, where=1)]
        check_that_it_was_busy(programs, was_busy_for)

    def test_is_not_taken_for_one_that_is_up_however_soon_it_went(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            yield from rig.fabric.hold_down(1)
            yield sp.wait(TO_HEAR_OF_A_LINK)
            errors_as_it_came_up = []
            for moment in MOMENTS_OF_A_LINK_THAT_CAME_UP:
                yield from rig.fabric.let_up(1)
                yield sp.wait(moment)
                yield from rig.fabric.hold_down(1)
                yield sp.wait(TO_HEAR_OF_A_LINK)
                before = yield from rig.events.count(LINK, CONTAINED)
                yield from rig.fabric.let_up(1)
                yield sp.wait(TO_HEAR_OF_A_LINK)
                after = yield from rig.events.count(LINK, CONTAINED)
                errors_as_it_came_up.append(after - before)
                yield from rig.fabric.hold_down(1)
                yield sp.wait(TO_HEAR_OF_A_LINK)
            return errors_as_it_came_up

        errors = on_the_second_of_two_linked_cards(steps, quantum=sp.ns(100))

        assert errors == [0] * len(MOMENTS_OF_A_LINK_THAT_CAME_UP)

    def test_stops_no_run_when_it_was_down_already_and_fails_to_come_up(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            yield from rig.fabric.hold_down(1)
            yield from rig.events.next_records()
            handle = (
                yield from rig.one.load(waiting_for_nobody(), id_=1)
            ).handle
            yield from rig.one.start(handle, bytes(16), id_=2)
            yield sp.wait(LONG_ENOUGH)
            # The port trains its link again as the switch lets it up, and
            # the switch holds it down before it is done.
            yield from rig.fabric.let_up(1)
            yield from rig.fabric.hold_down(1)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.one.abort(2)
            response = yield from rig.one.next_response()
            return response.status, (yield from rig.events.take_records())

        status, records = on_the_second_of_two_linked_cards(steps)

        assert status == accelerator_response.STATUS_ABORTED
        assert records == []

    def test_is_recorded_with_the_run_that_failed_by_it(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            handle = yield from rig.card.load(waiting_for_nobody())
            job = yield from rig.card.execute(handle, bytes(16), 16)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.fabric.hold_down(1)
            return (yield from rig.events.next_records()), job.id

        records, request = on_the_second_of_two_linked_cards(steps)

        assert records == [
            Event(
                1,
                LINK,
                CONTAINED,
                where=1,
                channel=0,
                request=request,
                engine=0,
            )
        ]

    def test_is_recorded_with_the_run_that_failed_by_it_though_it_came_up_during_the_run(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            handle = yield from rig.card.load(waiting_for_nobody())
            yield from rig.fabric.hold_down(1)
            yield from rig.events.next_records()
            job = yield from rig.card.execute(handle, bytes(16), 16)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.fabric.let_up(1)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.fabric.hold_down(1)
            return (yield from rig.events.next_records()), job.id

        records, request = on_the_second_of_two_linked_cards(steps)

        assert records == [
            Event(
                2,
                LINK,
                CONTAINED,
                where=1,
                channel=0,
                request=request,
                engine=0,
            )
        ]


class TestALinkThatGoesDownOnACardThatReportsNoErrors:
    # Such a card has nobody to tell of its link, and has to forget it.
    def test_fails_no_run_that_starts_once_it_is_down(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            # A firmware with no errors to report may look at its link only as
            # it runs something, so it does while the link is up.
            yield from a_program_run_once(rig.one)
            handle = (
                yield from rig.one.load(waiting_for_nobody(), id_=3)
            ).handle
            yield from rig.fabric.hold_down(1)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.one.start(handle, bytes(16), id_=4)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.one.abort(4)
            return (yield from rig.one.next_response()).status

        status = on_the_second_of_two_linked_cards(steps, errors=False)

        assert status == accelerator_response.STATUS_ABORTED


class TestACardThatHasDied:
    # Not even an interrupt handler of its firmware's has run. One that did
    # would run for ever, since the frontend takes no more from a dead card,
    # so nothing the handler writes there quiets the line.
    def test_does_nothing_about_its_link_when_that_goes_down(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(rig):
            rig.inject(THE_FIRMWARES, corrected=False)
            yield from rig.events.wait_until_it_dies()
            yield sp.wait(LONG_ENOUGH)
            asks_to_be_told = rig.register(
                PORT_BASE + scale_up_port.INTERRUPT_ENABLE
            )
            yield from rig.fabric.hold_down(1)
            yield sp.wait(LONG_ENOUGH)
            return asks_to_be_told, (
                rig.register(PORT_BASE + scale_up_port.INTERRUPT_ENABLE),
                rig.register(PORT_BASE + scale_up_port.STATUS),
            )

        asked_to_be_told, left_as = on_the_second_of_two_linked_cards(steps)

        assert left_as == (asked_to_be_told, scale_up_port.STATUS_CHANGED)
