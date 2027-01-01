"""What a card saves of an engine's crash, and when the host may have it.

The dump goes straight into the host's memory, if the host has given room for
one, and is whole before the host hears of the crash
(docs/models/card-crashes.md, "The crash dump"). Who is told what else is in
test_accelerator_crashes_contract.py, and the host in front of both is in
crashing_cards.py.

Every test runs with each kind of card whose firmware contains a crash, and
with each kind of engine (crashing_card_fixtures.py).
"""

import itertools

import pytest

import socpuppet as sp
from card_programs import FLOAT, adding
from crash_dumps import Section, take_apart
from crashing_cards import (
    CRASHED,
    CRASHES_AT,
    FAILS,
    LONG_ENOUGH,
    NO_SUCH_OPERATION,
    OK,
    a_float,
    activated,
    crash_again,
    crashed,
    crashing,
    engine_of,
    load_a_big_one,
)
from event_host import SLOTS, EventHost
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import Request, word
from socpuppet.boards.accelerator import card_registers
from socpuppet.boards.accelerator_card import engine_base
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import (
    accelerator_dump,
    accelerator_dump_section,
    accelerator_event,
    accelerator_request,
    tensor_descriptor,
    tensor_engine,
)
from tensor_engines import BREAKABLE

pytest_plugins = ["crashing_card_fixtures"]
pytestmark = pytest.mark.platform

HUNG = accelerator_event.ENGINE_CRASH_HUNG
TRAPPED = accelerator_event.ENGINE_CRASH_TRAPPED
RETIRED = accelerator_event.ENGINE_CRASH_RETIRED
REGISTERS = accelerator_dump_section.KIND_REGISTERS
DESCRIPTORS = accelerator_dump_section.KIND_DESCRIPTORS
OPERAND_0 = accelerator_dump_section.KIND_OPERAND_0
OPERAND_1 = accelerator_dump_section.KIND_OPERAND_1
OPERAND_2 = accelerator_dump_section.KIND_OPERAND_2
RESULT = accelerator_dump_section.KIND_RESULT
#: Moments from when a run is sent until after its engine has crashed, is mended
#: and has its dump written and told of. 🎭 That takes the stand-in 0.2 ms, and a
#: firmware on a CPU about a millisecond more.
MOMENTS_OF_A_CRASH = [sp.us(moment) for moment in range(0, 1500, 14)]
#: What a host writes over the event ring and the start of the room behind it,
#: which is as far as the dump of `crashing` goes.
THE_HOSTS_OWN = b"spam" * 1024


def dump_of(rig, record):
    """The dump that goes with `record`, taken apart."""
    assert record.dump
    return take_apart((yield sp.read(rig.events.room.start, record.dump)))


def crashed_with_a_dump(rig, image, *, id_=1):
    """Have a workload of spam's, `image`, crash with room for its dump.
    Returns the record, and the dump."""
    yield from rig.events.give_room()
    program = yield from load_a_big_one(rig.spam, image, id_=id_)
    activation = yield from rig.spam.activate(program, id_=id_ + 1)
    yield from rig.spam.start(activation.handle, a_float(1), id_=id_ + 2)
    assert (yield from rig.spam.next_response()).status == CRASHED
    [record] = yield from rig.events.take_records()
    return record, (yield from dump_of(rig, record))


class TestTheDumpOfACrash:
    def test_says_what_crashed_and_whose_it_was(self, on_a_card):
        def steps(rig):
            yield from rig.events.give_room()
            # An error before it, so that the crash is not the first.
            refused = yield from activated(
                rig.eggs, crashing(operation=NO_SUCH_OPERATION)
            )
            yield from rig.eggs.start(refused.handle, a_float(1), id_=3)
            yield from rig.events.next_records()
            program = yield from rig.spam.load(crashing(), id_=1)
            activation = yield from rig.spam.activate(program.handle, id_=2)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            [record] = yield from rig.events.next_records()
            dump = yield from dump_of(rig, record)
            return dump.header, record, program, activation

        header, record, program, activation = on_a_card(steps)

        assert record.sequence == 2
        expected = {
            "LENGTH": record.dump,
            "REASON": TRAPPED,
            "ENGINE": engine_of(activation),
            "STEP": CRASHES_AT,
            "STEPS": CRASHES_AT + 2,
            "CHANNEL": 1,
            "REQUEST": 3,
            "PROGRAM": program.handle,
            "ACTIVATION": activation.handle,
            "ERROR": record.sequence,
            "MISSED": 0,
        }
        assert {name: header[name] for name in expected} == expected

    def test_says_how_long_the_cards_cpu_had_been_up(self, on_a_card):
        def steps(rig):
            times = []
            for id_ in (1, 4):
                _, dump = yield from crashed_with_a_dump(
                    rig, crashing(), id_=id_
                )
                times.append((dump.header["TIME_LOW"], (yield sp.now())))
                yield sp.wait(sp.ms(20))
            return times, dump.header["TIME_HIGH"]

        [(first, seen), (second, seen_next)], high = on_a_card(steps)

        # The host and the simulation were up before it.
        assert 0 < first < seen // sp.us(1)
        between = (seen_next - seen) // sp.us(1)
        assert abs(second - first - between) < LONG_ENOUGH // sp.us(1)
        assert high == 0

    def test_counts_that_time_anew_once_the_card_is_reset(self, on_a_card):
        def steps(rig):
            yield sp.wait(sp.ms(50))
            reset_at = yield sp.now()
            yield from rig.card.reset()
            yield from rig.open_again()
            _, dump = yield from crashed_with_a_dump(rig, crashing())
            return dump.header["TIME_LOW"], (yield sp.now()) - reset_at

        said, since_the_reset = on_a_card(steps)

        assert 0 < said <= since_the_reset // sp.us(1)

    def test_of_a_program_that_was_not_activated_names_no_activation(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.give_room()
            program = yield from rig.spam.load(crashing(), id_=1)
            yield from rig.spam.start(program.handle, a_float(1), id_=2)
            [record] = yield from rig.events.next_records()
            return (yield from dump_of(rig, record))

        assert on_a_card(steps).header["ACTIVATION"] == 0

    def test_has_the_engines_registers_from_before_its_reset(self, on_a_card):
        def steps(rig):
            yield from rig.events.give_room()
            activation = yield from activated(
                rig.spam, crashing(sp.EngineFailure.HUNG)
            )
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(LONG_ENOUGH)
            engine = engine_of(activation)
            registers = rig.registers_of(engine)
            [record] = yield from rig.events.next_records()
            return engine, registers, (yield from dump_of(rig, record))

        engine, registers, dump = on_a_card(steps)

        assert (
            word(registers, tensor_engine.STATUS) == tensor_engine.STATUS_BUSY
        )
        assert dump.sections[REGISTERS] == Section(
            engine_base(engine), registers, len(registers)
        )

    @pytest.mark.parametrize(
        ("crashes_at", "first", "last"),
        [
            pytest.param(20, 12, 27, id="in the middle"),
            pytest.param(2, 0, 9, id="near its start"),
            pytest.param(38, 30, 39, id="near its end"),
        ],
    )
    def test_has_the_steps_around_the_one_it_crashed_at(
        self, on_a_card, crashes_at, first, last
    ):
        def steps(rig):
            program = sp.Program()
            x = program.input(FLOAT)
            for step in range(40):
                # Each is told from the others by a parameter.
                operation = (
                    FAILS[sp.EngineFailure.TRAPPED]
                    if step == crashes_at
                    else tensor_operations.COPY
                )
                program.step(operation, [x], x, parameters=(step,))
            program.output(x)
            _, dump = yield from crashed_with_a_dump(rig, program.image())
            section = dump.sections[DESCRIPTORS]
            return section, rig.peek(section.address, len(section.data))

        section, in_memory = on_a_card(steps)

        size = tensor_descriptor.SIZE
        assert [
            word(section.data, at + tensor_descriptor.PARAMETER)
            for at in range(0, len(section.data), size)
        ] == list(range(first, last + 1))
        assert section.data == in_memory
        assert section.whole == 40 * size

    def test_counts_the_steps_from_the_start_of_the_runs_entry(self, on_a_card):
        def steps(rig):
            program = sp.Program()
            for operation in (
                tensor_operations.COPY,
                FAILS[sp.EngineFailure.TRAPPED],
            ):
                if operation != tensor_operations.COPY:
                    program.entry()
                x = program.input(FLOAT)
                program.step(tensor_operations.RELU, [x], x)
                program.step(operation, [x], x)
                program.output(x)
            yield from rig.events.give_room()
            load = yield from rig.spam.load(program.image(), id_=1)
            buffer = rig.spam.buffer._replace(length=FLOAT)
            response = yield from rig.spam.ask(
                Request(
                    opcode=accelerator_request.OPCODE_EXECUTE,
                    id=2,
                    handle=load.handle,
                    from_host=buffer,
                    to_host=buffer,
                    entry=1,
                )
            )
            [record] = yield from rig.events.take_records()
            return response, record, (yield from dump_of(rig, record))

        response, record, dump = on_a_card(steps)

        assert (response.detail, record.where, dump.header["STEP"]) == (1, 1, 1)
        assert dump.header["STEPS"] == 2
        operations = [
            word(dump.sections[DESCRIPTORS].data, at)
            for at in (0, tensor_descriptor.SIZE)
        ]
        assert operations == [
            tensor_operations.RELU,
            FAILS[sp.EngineFailure.TRAPPED],
        ]

    def test_has_the_start_of_each_tensor_of_the_step(self, on_a_card):
        tensors = {
            OPERAND_0: bytes(range(256)) * 20,
            OPERAND_1: b"spam" * 25,
            OPERAND_2: b"eggs",
            RESULT: b"what was there before" * 4,
        }

        def steps(rig):
            program = sp.Program()
            x = program.input(FLOAT)
            *operands, result = (
                program.constant(data) for data in tensors.values()
            )
            program.step(FAILS[sp.EngineFailure.TRAPPED], operands, result)
            program.output(x)
            return (yield from crashed_with_a_dump(rig, program.image()))

        _, dump = on_a_card(steps)

        for kind, data in tensors.items():
            section = dump.sections[kind]
            assert section.data == data[:4096]
            assert section.whole == len(data)

    def test_has_no_tensor_of_a_step_that_the_engine_could_not_say(
        self, on_a_card
    ):
        def steps(rig):
            program = sp.Program()
            x = program.input(FLOAT)
            program.step(FAILS[sp.EngineFailure.NONSENSE], [x], x)
            for step in range(1, 20):
                program.step(tensor_operations.COPY, [x], x, parameters=(step,))
            program.output(x)
            return (yield from crashed_with_a_dump(rig, program.image()))

        _, dump = on_a_card(steps)

        assert dump.header["STEP"] == accelerator_dump.STEP_UNKNOWN
        assert set(dump.sections) == {REGISTERS, DESCRIPTORS}
        steps_in_it = dump.sections[DESCRIPTORS].data
        assert len(steps_in_it) == 16 * tensor_descriptor.SIZE
        assert word(steps_in_it, 0) == FAILS[sp.EngineFailure.NONSENSE]

    @pytest.mark.engine_needs(BREAKABLE)
    def test_leaves_out_a_tensor_of_another_cards(self, on_a_card):
        def steps(rig):
            program = sp.Program()
            x = program.input(FLOAT)
            program.step(
                tensor_operations.ADD,
                [x, program.peer(1, 0, FLOAT)],
                program.peer(1, 0, FLOAT),
                parameters=(1, 1),
            )
            program.output(x)
            yield from rig.events.give_room()
            activation = yield from activated(rig.spam, program.image())
            # It does not get as far as the other card.
            rig.placed.engines[engine_of(activation)].broken = True
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(LONG_ENOUGH)
            # ⚠️ Where they are on the other card is in the program's own
            # memory on this one.
            rig.engines.put_its_tensors_among_its_steps(engine_of(activation))
            [record] = yield from rig.events.next_records()
            return (yield from dump_of(rig, record))

        dump = on_a_card(steps)

        assert set(dump.sections) == {REGISTERS, DESCRIPTORS, OPERAND_0}
        assert dump.sections[OPERAND_0].data == a_float(1)

    @pytest.mark.parametrize(
        # Further than its memory is long, either way.
        "moved_by",
        [-0x1000, 0x40_0000],
        ids=["before it", "after it"],
    )
    @pytest.mark.engine_needs(BREAKABLE)
    def test_leaves_out_a_tensor_that_is_not_in_the_programs_memory(
        self, on_a_card, moved_by
    ):
        def steps(rig):
            yield from rig.events.give_room()
            activation = yield from activated(rig.spam, adding(1))
            engine = engine_of(activation)
            rig.placed.engines[engine].broken = True
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(LONG_ENOUGH)
            # 🎭 As an engine that runs wild might: its step is written over.
            rig.engines.move_an_operand(engine, by=moved_by)
            [record] = yield from rig.events.next_records()
            return (yield from dump_of(rig, record))

        dump = on_a_card(steps)

        assert set(dump.sections) == {
            REGISTERS,
            DESCRIPTORS,
            OPERAND_1,
            RESULT,
        }

    def test_is_of_what_was_there_though_the_next_run_was_asked_for(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.give_room()
            program = yield from rig.spam.load(crashing(), id_=1)
            buffer = rig.spam.buffer._replace(length=FLOAT)
            yield sp.write(buffer.address, a_float(1) + a_float(7))
            first = Request(
                opcode=accelerator_request.OPCODE_EXECUTE,
                id=2,
                handle=program.handle,
                from_host=buffer,
                to_host=buffer,
            )
            second = first._replace(
                id=3, from_host=buffer._replace(address=buffer.address + FLOAT)
            )
            yield from rig.spam.send(first, second)
            records = yield from rig.events.next_records(2)
            [of_the_first] = [each for each in records if each.request == 2]
            return (yield from dump_of(rig, of_the_first))

        dump = on_a_card(steps)

        assert dump.sections[OPERAND_0].data == a_float(1)

    def test_is_waited_for_by_a_restart(self, on_a_card):
        def steps(rig):
            yield from rig.events.give_room()
            program = yield from load_a_big_one(
                rig.spam, crashing_on_big_tensors(), id_=1
            )
            activation = yield from rig.spam.activate(program, id_=2)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            # ⚠️ The first of it to be written is what follows its header.
            first = rig.events.room.start + accelerator_dump.SIZE
            while (yield sp.read32(first)) == 0:
                yield sp.wait(sp.us(1))
            assert (yield from rig.events.get("EVENT_TAIL")) == 0
            yield from rig.spam.send(
                Request(
                    opcode=accelerator_request.OPCODE_ACTIVATE,
                    id=4,
                    handle=activation.handle,
                )
            )
            yield from rig.spam.until_it_has(2)
            return (yield from rig.spam.take_responses())

        responses = on_a_card(steps)

        assert [(each.id, each.status) for each in responses] == [
            (3, CRASHED),
            (4, OK),
        ]


def crashing_on_big_tensors(failure=sp.EngineFailure.TRAPPED):
    """The image of a program whose first step has its engine fail, and has
    four tensors of more than goes in a dump."""
    program = sp.Program()
    x = program.input(FLOAT)
    *operands, result = (program.scratch(3 * 4096) for _ in range(4))
    program.step(FAILS[failure], operands, result)
    program.output(x)
    return program.image()


class TestTheRoomForADump:
    def test_is_the_hosts_again_as_it_sees_the_record_and_not_before(
        self, on_a_card
    ):
        def steps(rig):
            events = rig.events
            yield from events.give_room()
            activation = yield from activated(rig.spam, crashing())
            tail = yield from events.get("EVENT_TAIL")
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            looks = []
            while (yield from events.get("EVENT_TAIL")) == tail:
                looks.append((yield from events.has_given_room()))
                yield sp.wait(sp.ns(100))
            # The record has come this instant.
            is_the_cards = yield from events.has_given_room()
            [record] = yield from events.take_records()
            dump = yield sp.read(events.room.start, record.dump)
            yield sp.wait(LONG_ENOUGH)
            later = yield sp.read(events.room.start, record.dump)
            take_apart(dump)
            return looks, is_the_cards, dump == later

        looks, is_the_cards, was_whole = on_a_card(steps)

        # The tail may have moved between the last look at it and at the room.
        assert all(looks[:-1])
        assert not is_the_cards
        assert was_whole

    def test_is_not_written_to_unless_the_host_has_given_it(self, on_a_card):
        def steps(rig):
            room = rig.events.room
            yield sp.write(room.start, b"spam" * (len(room) // 4))
            yield from crashed(rig.spam)
            [record] = yield from rig.events.take_records()
            return record, (yield sp.read(room.start, len(room)))

        record, room = on_a_card(steps)

        assert (record.crash, record.dump) == (TRAPPED, 0)
        assert room == b"spam" * (len(room) // 4)

    def test_is_for_one_dump_until_it_is_given_again(self, on_a_card):
        def steps(rig):
            yield from rig.events.give_room()
            activation = yield from crashed(rig.spam)
            [first] = yield from rig.events.take_records()
            dump = yield from dump_of(rig, first)
            yield from crash_again(rig, activation, id_=4)
            [second] = yield from rig.events.take_records()
            return second, dump == (yield from dump_of(rig, first))

        second, is_still_there = on_a_card(steps)

        assert (second.crash, second.dump) == (TRAPPED, 0)
        assert is_still_there

    def test_has_in_it_how_many_crashes_went_without_since_the_last(
        self, on_a_card
    ):
        def steps(rig):
            missed = []
            activation = yield from crashed(rig.spam)
            id_ = 4
            yield from rig.events.take_records()
            for without in (1, 0):
                for _ in range(without):
                    id_ = yield from crash_again(rig, activation, id_=id_)
                    yield from rig.events.take_records()
                yield from rig.events.give_room()
                id_ = yield from crash_again(rig, activation, id_=id_)
                [record] = yield from rig.events.take_records()
                dump = yield from dump_of(rig, record)
                missed.append(dump.header["MISSED"])
            return missed

        assert on_a_card(steps) == [2, 0]

    def test_is_for_one_of_two_engines_that_crash_together(self, on_a_card):
        def steps(rig):
            yield from rig.events.give_room()
            activations = []
            for channel in (rig.spam, rig.eggs):
                activations.append((yield from activated(channel, crashing())))
            for channel, each in zip(
                (rig.spam, rig.eggs), activations, strict=True
            ):
                yield from channel.start(each.handle, a_float(1), id_=3)
            records = yield from rig.events.next_records(2)
            [with_dump] = [each for each in records if each.dump]
            dump = yield from dump_of(rig, with_dump)
            answers = []
            for channel in (rig.spam, rig.eggs):
                answers.append((yield from channel.next_response()).status)
            return records, with_dump, dump, answers

        records, with_dump, dump, answers = on_a_card(steps)

        assert {each.channel for each in records} == {1, 2}
        assert {each.crash for each in records} == {TRAPPED}
        assert dump.header["CHANNEL"] == with_dump.channel
        assert answers == [CRASHED, CRASHED]

    def test_is_not_for_a_crash_while_an_earlier_ones_is_written(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.events.give_room()
            hangs = sp.EngineFailure.HUNG
            long = yield from load_a_big_one(
                rig.spam, crashing_on_big_tensors(hangs), id_=1
            )
            ours = yield from rig.spam.activate(long, id_=2)
            theirs = []
            for id_ in (1, 3):
                theirs.append(
                    (yield from activated(rig.eggs, crashing(hangs), id_=id_))
                )
            # Each is found as long after it began as the others. So one of
            # eggs's is told, and then there is another, all before spam's has
            # its dump.
            yield from rig.spam.start(ours.handle, a_float(1), id_=3)
            for id_, each in enumerate(theirs, start=5):
                yield from rig.eggs.start(each.handle, a_float(1), id_=id_)
                yield sp.wait(sp.us(140))
            records = yield from rig.events.next_records(3)
            [with_dump] = [each for each in records if each.dump]
            order = [each.channel for each in records]
            return order, (yield from dump_of(rig, with_dump)).header["CHANNEL"]

        order, whose = on_a_card(steps, engines=3)

        # ⚠️ Or the first of them was not written for long enough.
        assert order == [2, 2, 1]
        assert whose == 1

    def test_is_still_the_cards_after_a_record_that_had_no_slot(
        self, on_a_card
    ):
        def steps(rig):
            activation = yield from crashed(rig.spam)
            id_ = 4
            # A ring has room for one record fewer than it has slots.
            for _ in range(SLOTS - 2):
                id_ = yield from crash_again(rig, activation, id_=id_)
            yield from rig.events.give_room()
            id_ = yield from crash_again(rig, activation, id_=id_)
            lost = yield from rig.events.get("EVENTS_LOST")
            is_the_cards = yield from rig.events.has_given_room()
            yield from rig.events.take_records()
            yield from crash_again(rig, activation, id_=id_)
            [record] = yield from rig.events.take_records()
            return lost, is_the_cards, (yield from dump_of(rig, record))

        lost, is_the_cards, dump = on_a_card(steps)

        assert lost == 1
        assert is_the_cards
        assert dump.header["MISSED"] == SLOTS

    def test_is_let_go_of_with_the_ring_however_much_is_written(
        self, on_a_card
    ):
        def steps(rig):
            events = rig.events
            activation = yield from activated(rig.spam, crashing())
            outcomes = set()
            for id_, moment in zip(
                itertools.count(3, 2), MOMENTS_OF_A_CRASH, strict=False
            ):
                yield from events.give_room()
                lost_before = yield from events.get("EVENTS_LOST")
                yield from rig.spam.start(
                    activation.handle, a_float(1), id_=id_
                )
                yield sp.wait(moment)
                yield from events.disable()
                # The host has other use for its memory now.
                yield sp.write(events.ring.start, THE_HOSTS_OWN)
                answer = yield from rig.spam.next_response()
                yield sp.wait(LONG_ENOUGH)
                is_untouched = (
                    yield sp.read(events.ring.start, len(THE_HOSTS_OWN))
                ) == THE_HOSTS_OWN
                lost = (yield from events.get("EVENTS_LOST")) - lost_before
                outcomes.add((answer.status, is_untouched, lost))
                yield from events.enable()
                yield from rig.spam.activate(activation.handle, id_=id_ + 1)
            return outcomes

        outcomes = on_a_card(steps)

        # The record was there already, or it has none.
        assert outcomes == {(CRASHED, True, 0), (CRASHED, True, 1)}

    def test_has_no_dump_if_the_card_cannot_reach_it(self, on_a_card):
        def steps(rig):
            # The ring is the last thing in the host's memory.
            at = RAM_BASE + RAM_SIZE - len(rig.events.ring)
            events = EventHost(registers=card_registers(0), memory=at)
            yield from rig.events.disable()
            yield from events.enable()
            yield from events.give_room()
            yield from crashed(rig.spam)
            [record] = yield from events.take_records()
            return record, (yield from events.has_given_room())

        record, is_still_the_cards = on_a_card(steps)

        assert (record.crash, record.dump) == (TRAPPED, 0)
        assert is_still_the_cards


class TestAPieceOfADump:
    def test_is_no_more_than_4_kib(self, on_a_card):
        # So that no other user's copy waits for more than that.
        def steps(rig):
            record, _ = yield from crashed_with_a_dump(
                rig, crashing_on_big_tensors()
            )
            return record, rig.events.room, rig.platform

        record, room, platform = on_a_card(steps, trace=True)

        written = [
            len(each.data)
            for each in platform.trace
            if each.command == "write" and each.address in room
        ]
        assert sum(written) == record.dump > 4 * 4096
        assert max(written) <= 4096


@pytest.mark.engine_needs(BREAKABLE)
class TestTheLastEngineOfACardThatIsSlow:
    def test_is_given_up_only_once_its_crash_has_been_told(self, on_a_card):
        def steps(rig):
            yield from rig.events.give_room()
            program = yield from load_a_big_one(
                rig.spam, crashing_on_big_tensors(), id_=1
            )
            activation = yield from rig.spam.activate(program, id_=2)
            rig.placed.engines[engine_of(activation)].broken = True
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            records = yield from rig.events.next_records(2)
            return [(each.crash, each.dump > 0) for each in records]

        # 🎭 Three tries are over sooner than the dump is written.
        told = on_a_card(steps, engines=1, each_takes=sp.ms(4))

        assert told == [(HUNG, True), (RETIRED, False)]
