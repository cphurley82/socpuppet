"""What a card of several engines says of its errors, and whom they stop.

The rule of the card's errors holds for each engine alone: what one workload
lost, no other notices (docs/models/card-engines.md, "When something goes
wrong"). 🎭 Scripts play the host: a `ChannelHost` for each of the card's two
data channels, and an `EventHost` for its event ring.

💡 The engine takes simulated time only over a step that waits. So a run that a
test wants under way is of a program that waits for a word nobody writes. A
program that waits uses the card's link, though: a run of one that does not is
under way for long only if its engine hangs, which an operation here has it do.

Every test runs with each kind of card (card_kinds.py): with 🎭 the stand-in
for a card's firmware (python/socpuppet/accelerator_firmware.py) and with the
real thing, the Zephyr application in firmware/accelerator.
"""

import itertools
import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import CARD_KINDS, programs_of, taking_its_time
from card_programs import FLOAT, adding, waiting_for_a_word
from channel_host import MEMORY_SIZE as CHANNELS_SHARE
from channel_host import ChannelHost
from event_host import EventHost, leaving_the_errors_to_the_test
from socpuppet import tensor_operations
from socpuppet.boards.accelerator import (
    MEMORY_BASE,
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
)
from socpuppet.boards.accelerator_card import engine_base
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import (
    accelerator_response,
    tensor_descriptor,
    tensor_engine,
)

pytestmark = pytest.mark.platform

OK = accelerator_response.STATUS_OK
ABORTED = accelerator_response.STATUS_ABORTED
LINK_DOWN = accelerator_response.STATUS_LINK_DOWN
MEMORY_ERROR = accelerator_response.STATUS_MEMORY_ERROR
#: The runtime has the first half of the host's memory, and the rest is the
#: data channels' and the event ring's.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
EVENTS_AT = CHANNELS_AT + 3 * CHANNELS_SHARE
ENGINES = 3
#: The two cards' addresses on the link. The tests are of the second.
THE_OTHER_CARD, THIS_CARD = 1, 2
#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one that it is to stop.
LONG_ENOUGH = sp.ms(1)
#: How long after a run was sent the link goes down, or after that comes up
#: again: from before a firmware has heard of the one until after it has seen to
#: it. 🎭 The stand-in here takes a microsecond over each thing it does, some 80
#: to start a run, and the real firmware about as long.
MOMENTS = [sp.us(moment) for moment in range(0, 120, 2)]
#: Moments all over a round of the firmware's, which sees after each thing in
#: turn: the real one's takes some 200 microseconds, most of it asleep. They are
#: close enough for one to fall between its look at the link and its look at the
#: runs, which are about five apart.
MOMENTS_OF_A_ROUND = [sp.ns(moment) for moment in range(0, 220_000, 1_130)]
#: As far as a CPU may run ahead of the host, for a test of what the host does
#: just between two things that the firmware does. With the usual quantum the
#: firmware has done both before the host has its turn.
A_SHORT_QUANTUM = sp.us(1)
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1
#: An operation that the engine never comes back from, and that an ABORT does not
#: end either: how a run that waits for nobody is under way for long.
HANGS = NO_SUCH_OPERATION + 1


class Rig(NamedTuple):
    """What the steps of a test have to work with: a card on a switch."""

    #: Its two data channels, 1 and 2, and its event ring, all enabled.
    one: ChannelHost
    other: ChannelHost
    events: EventHost
    #: What manages the switch, whose port 1 the card's link is on.
    fabric: sp.FabricManager
    #: 🧵 The card as it is placed on its board, and the platform.
    placed: object
    platform: sp.Platform

    def running(self):
        """Which engines have a run now, by number."""
        return {
            number
            for number in range(ENGINES)
            if self._engine(number, tensor_engine.STATUS)
            & tensor_engine.STATUS_BUSY
        }

    def spoil_what_runs_on(self, number):
        """Have the memory of the program whose run engine `number` has go
        bad: the steps the engine was given are in it."""
        steps = self._engine(number, tensor_engine.LIST_ADDRESS)
        self.placed.memory_errors.inject(steps - MEMORY_BASE, corrected=False)

    def let_go_on(self, number):
        """Have the run on engine `number`, whose first step waits for a word,
        go on, and wait until the engine is done. The next run waits again."""
        cpu = self.placed.cpu.socket
        steps = self._engine(number, tensor_engine.LIST_ADDRESS)
        word = self.platform.peek32(
            steps + tensor_descriptor.OPERAND_ADDRESS, via=cpu
        )
        self.platform.poke32(word, 1, via=cpu)
        while number in self.running():
            yield sp.wait(sp.ns(10))
        self.platform.poke32(word, 0, via=cpu)

    def refuse_a_step_of(self, number):
        """Have the link refuse the step that the run on engine `number` has
        after its wait, and be up again at once."""
        yield from self.fabric.hold_down(1)
        yield from self.let_go_on(number)
        yield from self.fabric.let_up(1)

    def _engine(self, number, register):
        """A register of engine `number`, as a debugger sees it."""
        return self.platform.peek32(
            engine_base(number) + register, via=self.placed.cpu.socket
        )


@pytest.fixture(params=CARD_KINDS)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of two cards on a switch, once each
    can reach the other, and returns what they return. The rig is the second card's,
    which has `ENGINES` engines and reports its errors. 🎭 The stand-in takes
    some time over what it does. With a `quantum`, no CPU runs further ahead
    of the host than that (`Platform.quantum`)."""

    def run(steps, *, quantum=None):
        returned = []
        programs = programs_of(request.param, firmware)
        images = programs.images()

        def host():
            cards = yield from bring_up_the_cards(
                images=images, memory_size=RUNTIMES_MEMORY
            )
            fabric = sp.FabricManager((yield from bring_up_the_switch()), cards)
            yield from fabric.bring_up([THE_OTHER_CARD, THIS_CARD])
            # Long enough for the firmware to have seen it too.
            yield sp.wait(LONG_ENOUGH)
            registers = card_registers(1)
            channels = [
                ChannelHost(
                    number,
                    registers=registers,
                    memory=CHANNELS_AT + number * CHANNELS_SHARE,
                )
                for number in (1, 2)
            ]
            events = EventHost(registers=registers, memory=EVENTS_AT)
            for each in (*channels, events):
                yield from each.enable()
            rig = Rig(*channels, events, fabric, board.cards[1], board.platform)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            firmware=[
                # Each card has a script of its own, or none.
                (script := programs.script) and taking_its_time(script)
                for _ in range(2)
            ],
            boot=programs.boot,
            cards=2,
            channels=2,
            engines=ENGINES,
            scale_up=True,
            errors=True,
            operations={
                **tensor_operations.OPERATIONS,
                HANGS: lambda operands, parameters: sp.EngineFailure.HUNG,
            },
        )
        if quantum is not None:
            board.platform.quantum = quantum
        board.platform.build()
        for card in board.cards:
            programs.load(board.platform, card)
        # A second is far more than any firmware needs, and still ends a run
        # that would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(1))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def failing_at_step_1():
    """The image of a program whose second step no engine can do."""
    program = sp.Program()
    x = program.input(FLOAT)
    y = program.scratch(FLOAT)
    program.step(tensor_operations.RELU, [x], y)
    program.step(NO_SUCH_OPERATION, [y], x)
    program.output(x)
    return program.image()


def writes_another_card(program):
    program.step(
        tensor_operations.RELU,
        [program.scratch(FLOAT)],
        program.peer(THE_OTHER_CARD, 0, FLOAT),
    )


def waiting_and_then(then):
    """The image of a program whose first step waits for a word that no card
    writes, and after that has what `then` puts in it."""
    program = sp.Program()
    x = program.input(FLOAT)
    word = program.constant(bytes(4))
    program.wait_for(word, at_least=1, seen=program.scratch(4))
    then(program)
    program.output(x)
    return program.image()


def hanging(then=lambda program: None):
    """The image of a program whose first step hangs its engine. What `then`
    puts in it after that is never got to."""
    program = sp.Program()
    x = program.input(FLOAT)
    program.step(HANGS, [x], x)
    then(program)
    program.output(x)
    return program.image()


def activated(channel, image, *, id_):
    """Load `image` on `channel` and activate it, as request `id_` and the
    next. Returns the activation's handle, and the number of its engine."""
    program = yield from channel.load(image, id_=id_)
    answer = yield from channel.activate(program.handle, id_=id_ + 1)
    assert answer.status == OK
    return answer.handle, answer.engines.bit_length() - 1


def start_to_wait(rig, channel, *, id_):
    """`start_for_long` a run that waits for a word that nobody writes."""
    return (
        yield from start_for_long(rig, channel, waiting_for_a_word(1), id_=id_)
    )


def start_for_long(rig, channel, image, *, id_):
    """Have a run of `image`, which does not end by itself, under way on an
    activation of its own, on `channel`: the load is request `id_`, and the run
    two later. Returns the run's ID, and the number of the engine it is on."""
    activation, engine = yield from activated(channel, image, id_=id_)
    yield from channel.start(activation, a_float(0.5), id_=id_ + 2)
    yield sp.wait(LONG_ENOUGH)
    assert engine in rig.running()
    return id_ + 2, engine


class TestTheRecordOfAStepThatAnEngineCouldNotDo:
    def test_names_the_engine_that_the_run_was_on(self, on_a_card):
        def steps(rig):
            runs = []
            for id_ in (1, 4, 7):
                fails, engine = yield from activated(
                    rig.one, failing_at_step_1(), id_=id_
                )
                runs.append((id_ + 2, engine))
                yield from rig.one.start(fails, a_float(1), id_=id_ + 2)
                yield from rig.one.next_response()
            return runs, (yield from rig.events.take_records())

        runs, records = on_a_card(steps)

        assert {engine for _, engine in runs} == set(range(ENGINES))
        assert [(each.request, each.engine) for each in records] == runs


class TestTheRecordOfAnErrorInAProgramsMemory:
    def test_names_the_engine_that_a_run_of_the_program_was_on(self, on_a_card):
        def steps(rig):
            runs = []
            for id_ in (1, 4, 7):
                runs.append((yield from start_to_wait(rig, rig.other, id_=id_)))
            _, engine = runs[-1]
            rig.spoil_what_runs_on(engine)
            return runs, (yield from rig.events.next_records())

        runs, [record] = on_a_card(steps)

        assert {engine for _, engine in runs} == set(range(ENGINES))
        assert (record.request, record.engine) == runs[-1]


class TestTheRecordOfTheLinkGoingDown:
    def test_names_the_run_on_the_lowest_numbered_engine_that_it_failed(
        self, on_a_card
    ):
        def steps(rig):
            activations = []
            for id_ in (1, 3, 5):
                activations.append(
                    (
                        yield from activated(
                            rig.one, waiting_for_a_word(1), id_=id_
                        )
                    )
                )
            # The run on the lowest engine is the last one that was sent.
            activations.sort(key=lambda each: each[1], reverse=True)
            for id_, (waits, _) in enumerate(activations, start=7):
                yield from rig.one.start(waits, a_float(0.5), id_=id_)
            yield sp.wait(LONG_ENOUGH)
            running = rig.running()
            yield from rig.fabric.hold_down(1)
            yield sp.wait(LONG_ENOUGH)
            return running, (yield from rig.events.take_records())

        running, [record] = on_a_card(steps)

        assert running == set(range(ENGINES))
        assert (record.engine, record.request) == (0, 9)

    def test_names_the_failed_run_though_another_is_started_just_then(
        self, on_a_card
    ):
        def steps(rig):
            # On the lower engine, so that it would be named if it counted.
            adds, _ = yield from activated(rig.other, adding(1), id_=1)
            waits, engine = yield from activated(
                rig.one, waiting_for_a_word(1), id_=1
            )
            failed, named = [], []
            for id_, moment in enumerate(MOMENTS, start=3):
                yield from rig.one.start(waits, a_float(0.5), id_=id_)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.other.start(adds, a_float(0.5), id_=id_)
                yield sp.wait(moment)
                yield from rig.fabric.hold_down(1)
                yield sp.wait(LONG_ENOUGH)
                [record] = yield from rig.events.take_records()
                failed.append((1, id_, engine))
                named.append((record.channel, record.request, record.engine))
                yield from rig.fabric.let_up(1)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.one.take_responses()
                yield from rig.other.take_responses()
            return failed, named

        failed, named = on_a_card(steps)

        assert named == failed

    def test_names_a_run_only_if_that_is_stopped_however_brief_it_is(
        self, on_a_card
    ):
        def steps(rig):
            waits, _ = yield from activated(
                rig.one, waiting_for_a_word(1), id_=1
            )
            outcomes = set()
            for id_, moment in enumerate(MOMENTS, start=3):
                yield from rig.one.start(waits, a_float(0.5), id_=id_)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.fabric.hold_down(1)
                yield sp.wait(moment)
                yield from rig.fabric.let_up(1)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.one.abort(id_)
                response = yield from rig.one.next_response()
                [record] = yield from rig.events.take_records()
                named = {id_: "the run", 0: "none"}.get(record.request)
                outcomes.add((named, response.status))
            return outcomes

        assert on_a_card(steps) == {("the run", LINK_DOWN), ("none", ABORTED)}

    def test_names_a_run_whose_step_was_refused_though_it_is_up_again_at_once(
        self, on_a_card
    ):
        def steps(rig):
            waits, engine = yield from activated(
                rig.one, waiting_and_then(writes_another_card), id_=1
            )
            failed, named = [], []
            for id_, moment in enumerate(MOMENTS_OF_A_ROUND, start=3):
                yield from rig.one.start(waits, a_float(0.5), id_=id_)
                yield sp.wait(LONG_ENOUGH + moment)
                yield from rig.refuse_a_step_of(engine)
                response = yield from rig.one.next_response()
                yield sp.wait(LONG_ENOUGH)
                [record] = yield from rig.events.take_records()
                failed.append((id_, engine, LINK_DOWN))
                named.append((record.request, record.engine, response.status))
            return failed, named

        failed, named = on_a_card(steps, quantum=A_SHORT_QUANTUM)

        assert named == failed

    def test_does_not_name_a_run_for_what_the_link_refused_the_one_before_it(
        self, on_a_card
    ):
        def steps(rig):
            waits, engine = yield from activated(
                rig.one, waiting_and_then(writes_another_card), id_=1
            )
            outcomes = set()
            for id_, moment in zip(itertools.count(3, 2), MOMENTS):
                yield from rig.one.start(waits, a_float(0.5), id_=id_)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.refuse_a_step_of(engine)
                refused = yield from rig.one.next_response()
                assert refused.status == LINK_DOWN
                yield sp.wait(LONG_ENOUGH)
                yield from rig.events.take_records()
                yield from rig.one.start(waits, a_float(0.5), id_=id_ + 1)
                yield sp.wait(moment)
                # It is up again before any firmware can look.
                yield from rig.fabric.hold_down(1)
                yield from rig.fabric.let_up(1)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.one.abort(id_ + 1)
                response = yield from rig.one.next_response()
                [record] = yield from rig.events.take_records()
                named = {id_ + 1: "the run", 0: "none"}.get(record.request)
                outcomes.add((named, response.status))
            return outcomes

        outcomes = on_a_card(steps, quantum=A_SHORT_QUANTUM)

        assert outcomes == {("none", ABORTED)}


def exports(program):
    program.export(FLOAT)


def waits(program):
    program.wait_for(
        program.constant(bytes(4)), at_least=1, seen=program.scratch(4)
    )


def reads_another_card(program):
    program.step(
        tensor_operations.RELU,
        [program.peer(THE_OTHER_CARD, 0, FLOAT)],
        program.scratch(FLOAT),
    )


class TestWhenTheLinkGoesDownUnderARun:
    # Of a run on an engine that hangs, the record is all there is to see: it
    # names a run that failed, and the engine goes on hanging in any case.
    @pytest.mark.parametrize(
        "uses_it", [exports, waits, reads_another_card, writes_another_card]
    )
    def test_it_is_named_as_failed_if_its_program_uses_the_link(
        self, on_a_card, uses_it
    ):
        def steps(rig):
            run = yield from start_for_long(
                rig, rig.one, hanging(uses_it), id_=1
            )
            yield from rig.fabric.hold_down(1)
            [record] = yield from rig.events.next_records()
            return run, (record.request, record.engine)

        run, named = on_a_card(steps)

        assert named == run

    def test_it_is_named_though_the_step_that_does_is_in_another_entry(
        self, on_a_card
    ):
        program = sp.Program()
        x = program.input(FLOAT)
        program.step(HANGS, [x], x)
        program.output(x)
        program.entry()
        x = program.input(FLOAT)
        waits(program)
        program.output(x)

        def steps(rig):
            run = yield from start_for_long(
                rig, rig.one, program.image(), id_=1
            )
            yield from rig.fabric.hold_down(1)
            [record] = yield from rig.events.next_records()
            return run, (record.request, record.engine)

        run, named = on_a_card(steps)

        assert named == run

    def test_it_is_not_what_failed_if_its_program_does_not_use_the_link(
        self, on_a_card
    ):
        def steps(rig):
            # On a lower engine, so that it would be named if it had failed.
            _, spared = yield from start_for_long(
                rig, rig.one, hanging(), id_=1
            )
            run = yield from start_to_wait(rig, rig.other, id_=1)
            _, engine = run
            assert spared < engine
            yield from rig.fabric.hold_down(1)
            [record] = yield from rig.events.next_records()
            ended = yield from rig.other.next_response()
            return run, (record.request, record.engine), ended.status

        run, named, status = on_a_card(steps)

        assert (named, status) == (run, LINK_DOWN)

    def test_it_is_nobodys_error_if_no_program_uses_the_link(self, on_a_card):
        def steps(rig):
            yield from start_for_long(rig, rig.one, hanging(), id_=1)
            yield from rig.fabric.hold_down(1)
            [record] = yield from rig.events.next_records()
            return record.channel, record.request, record.engine

        assert on_a_card(steps) == (None, 0, None)


def its_memory_goes_bad(rig, run):
    _, engine = run
    yield from ()
    rig.spoil_what_runs_on(engine)


def the_link_goes_down(rig, run):
    yield from rig.fabric.hold_down(1)


def its_host_aborts_it(rig, run):
    id_, _ = run
    yield from rig.one.abort(id_)


class TestARunThatThereAreTwoReasonsToStop:
    # Bad memory is the worst, then the link, and the host's wish the least.
    # Both are so at once, or as good as: no firmware has an engine stop in the
    # time between, so whichever came first, they are so by the time it stops.
    @pytest.mark.parametrize(
        "in_turn",
        [lambda *reasons: reasons, lambda *reasons: reversed(reasons)],
        ids=["the worse first", "the worse last"],
    )
    @pytest.mark.parametrize(
        ("worse", "other", "status"),
        [
            pytest.param(
                its_memory_goes_bad,
                the_link_goes_down,
                MEMORY_ERROR,
                id="its memory goes bad and the link goes down",
            ),
            pytest.param(
                its_memory_goes_bad,
                its_host_aborts_it,
                MEMORY_ERROR,
                id="its memory goes bad and its host aborts it",
            ),
            pytest.param(
                the_link_goes_down,
                its_host_aborts_it,
                LINK_DOWN,
                id="the link goes down and its host aborts it",
            ),
        ],
    )
    def test_ends_with_the_worse(
        self, on_a_card, worse, other, status, in_turn
    ):
        def steps(rig):
            run = yield from start_to_wait(rig, rig.one, id_=1)
            for reason in in_turn(worse, other):
                yield from reason(rig, run)
            return (yield from rig.one.next_response()).status

        assert on_a_card(steps) == status
