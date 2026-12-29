"""What a host can count on from a card that reports its errors.

An error is something that went wrong inside the card: it is counted, a
record of it goes in the event ring, and one the card cannot go on from ends
it until the host resets it (docs/models/card-errors.md). 🧵 Python has the
card's memory go wrong, and 🎭 scripts play the host: the runtime has the
card's control channel, a `ChannelHost` each data channel, and an `EventHost`
the errors.

Every test runs with each kind of card whose firmware reports errors
(card_kinds.py): so far the two that 🎭 the stand-in for the firmware plays.
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import STAND_IN, STAND_IN_FROM_HOST, programs_of
from card_programs import FLOAT, adding, exporting, waiting_for_nobody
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
from socpuppet.boards.scripted_host import MSI_BASE, RAM_BASE, RAM_SIZE
from socpuppet.msi_host import MsiHost
from socpuppet.regs import (
    accelerator_event,
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    accelerator_rings,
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
#: Longer than any firmware takes to answer, or to look for errors.
LONG_ENOUGH = sp.ms(1)
#: How many errors the memory's log has room for.
LOG_HOLDS = 8
NO_SUCH_PROGRAM = 1234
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
    other: ChannelHost
    platform: sp.Platform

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


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST])
def programs(request, firmware):
    """What a card that reports its errors runs, and where from."""
    # Some of the tests reset the card.
    return programs_of(request.param, firmware, from_rom=True)


@pytest.fixture
def on_a_card(programs):
    """Runs `steps(rig)` as the host of a card that is up. Returns what they
    return, and the platform, which has recorded all that the card sent."""

    def run(steps, *, slots=4):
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
        board.platform.build()
        programs.load(board.platform, board.card)
        play_until(board.platform, returned)
        return returned[0], board.platform

    return run


def play_until(platform, returned):
    """Run `platform` until the host's script has `returned` something."""
    # Far more than any firmware needs, and it still ends a run that would
    # never finish.
    platform.run_until(lambda: bool(returned), timeout=sp.ms(100))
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


class TestACardThatReportsItsErrors:
    def test_says_so_in_its_identity(self, on_a_card):
        def steps(rig):
            return (yield from rig.card.identify())

        identity, _ = on_a_card(steps)

        assert (
            identity.interface_version
            == accelerator_identity.INTERFACE_VERSION_SIXTH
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
            Event(1, MEMORY, CONTAINED, where=where, channel=1, request=7)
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
            yield sp.wait(LONG_ENOUGH)
            return (yield from rig.one.take_responses())

        responses, _ = on_a_card(steps)

        assert responses == []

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

    def test_are_counted_once_each_when_it_happens_again(self, on_a_card):
        errors = LOG_HOLDS + self.MORE

        def steps(rig):
            for _ in range(2):
                for _ in range(errors):
                    rig.inject(NOBODYS, corrected=True)
                yield sp.wait(LONG_ENOUGH)
            return (yield from rig.events.count(MEMORY, CORRECTED))

        count, _ = on_a_card(steps)

        assert count == 2 * errors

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
            Event(1, ENGINE, CONTAINED, where=1, channel=2, request=9)
        ]
        assert count == 1


@pytest.fixture
def on_the_second_of_two_linked_cards(programs):
    """Runs `steps(card, events, fabric)` as the host of two cards on a
    switch, once their links are up. The first two are the second card's, on
    the switch's port 1: the runtime's card, and its errors' host, whose ring
    is enabled. The fabric's manager can hold its link down."""

    def run(steps):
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
            events = EventHost(registers=card_registers(1), memory=EVENTS_AT)
            yield from events.enable()
            returned.append((yield from steps(cards[1], events, fabric)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            firmware=[programs.script for _ in range(2)],
            boot=programs.boot,
            cards=2,
            scale_up=True,
            errors=True,
        )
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
        def steps(card, events, fabric):
            yield from fabric.hold_down(1)
            return (
                (yield from events.next_records()),
                (yield from events.count(LINK, CONTAINED)),
            )

        records, count = on_the_second_of_two_linked_cards(steps)

        assert records == [Event(1, LINK, CONTAINED, where=1)]
        assert count == 1

    def test_is_recorded_once_though_it_was_up_again_at_once(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(card, events, fabric):
            yield from fabric.hold_down(1)
            yield from fabric.let_up(1)
            yield sp.wait(LONG_ENOUGH)
            is_up = (yield from card.identify()).link_up
            return is_up, (yield from events.take_records())

        is_up, records = on_the_second_of_two_linked_cards(steps)

        assert is_up
        assert records == [Event(1, LINK, CONTAINED, where=1)]

    def test_is_recorded_with_the_run_that_failed_by_it(
        self, on_the_second_of_two_linked_cards
    ):
        def steps(card, events, fabric):
            handle = yield from card.load(waiting_for_nobody())
            job = yield from card.execute(handle, bytes(16), 16)
            yield sp.wait(LONG_ENOUGH)
            yield from fabric.hold_down(1)
            return (yield from events.next_records()), job.id

        records, request = on_the_second_of_two_linked_cards(steps)

        assert records == [
            Event(1, LINK, CONTAINED, where=1, channel=0, request=request)
        ]
