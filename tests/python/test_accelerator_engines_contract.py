"""What a host can count on from a card with several engines.

Two runs may be under way at once, each on an engine of its own
(docs/models/card-engines.md). 🎭 Scripts play the host: the runtime has the
card's control channel, and a `ChannelHost` each of its data channels.

💡 The engine takes simulated time only over a step that waits. So a run that a
test wants under way is of a program that waits for a word, and 🧵 Python,
which can write to the card's memory, has it go on.

Every test runs with each kind of card whose firmware uses several engines
(card_kinds.py): so far the two that 🎭 the stand-in for the firmware plays.
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import STAND_IN, STAND_IN_FROM_HOST, programs_of
from card_programs import FLOAT, adding, waiting_for_a_word
from channel_host import MEMORY_SIZE as CHANNELS_SHARE
from channel_host import ChannelHost
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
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
#: The runtime has the first half of the host's memory, and the data channels
#: the second.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one that it is to stop.
LONG_ENOUGH = sp.ms(1)


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    #: The runtime's card, which has the control channel, and its three data
    #: channels, 1 to 3, enabled.
    card: sp.Card
    one: ChannelHost
    other: ChannelHost
    third: ChannelHost
    #: 🧵 The card as it is placed on its board, and the platform.
    placed: object
    platform: sp.Platform

    def running(self):
        """Which engines have a run now, by number."""
        return {
            number
            for number in range(len(self.placed.engines))
            if self._engine(number, tensor_engine.STATUS)
            & tensor_engine.STATUS_BUSY
        }

    def let_go_on(self, number):
        """Have the run on engine `number` go on, whose program is
        `waiting_for_a_word`, and wait until the engine is done. The next run
        of the program waits again."""
        assert number in self.running()
        steps = self._engine(number, tensor_engine.LIST_ADDRESS)
        cpu = self.placed.cpu.socket
        word = self.platform.peek32(
            steps + tensor_descriptor.OPERAND_ADDRESS, via=cpu
        )
        self.platform.poke32(word, 1, via=cpu)
        while number in self.running():
            yield sp.wait(sp.ns(10))
        self.platform.poke32(word, 0, via=cpu)

    def _engine(self, number, register):
        """A register of engine `number`, as a debugger sees it."""
        return self.platform.peek32(
            engine_base(number) + register, via=self.placed.cpu.socket
        )


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST])
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card with so many `engines` that is
    up. Returns what they return, and the platform, which has recorded all
    that the card sent the host."""

    def run(steps, *, engines):
        returned = []
        programs = programs_of(request.param, firmware)
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=RUNTIMES_MEMORY
            )
            channels = [
                ChannelHost(
                    number,
                    registers=card_registers(0),
                    memory=CHANNELS_AT + number * CHANNELS_SHARE,
                )
                for number in (1, 2, 3)
            ]
            for channel in channels:
                yield from channel.enable()
            rig = Rig(card, *channels, board.card, board.platform)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host,
            firmware=programs.script,
            boot=programs.boot,
            channels=3,
            engines=engines,
            trace=True,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        # A second is far more than any firmware needs, and still ends a run
        # that would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(1))
        assert returned, "The host's script did not get to its end."
        return returned[0], board.platform

    return run


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def loaded(channel, image, *, id_=1):
    """Load `image` on `channel`, as request `id_`. Returns its handle."""
    response = yield from channel.load(image, id_=id_)
    assert response.status == OK
    return response.handle


def start(rig, channel, handle, *, id_):
    """Send a run of what `handle` names, with 0.5, as request `id_`. When
    these steps end the card has done all that it is going to about it.
    Returns the number of the engine that it is on now, or None."""
    before = rig.running()
    yield from channel.start(handle, a_float(0.5), id_=id_)
    yield sp.wait(LONG_ENOUGH)
    return next(iter(rig.running() - before), None)


def start_to_wait(rig, channel, *, id_, adds=1.0):
    """Load a program on `channel` that waits and then adds `adds`, as request
    1, and `start` a run of it. Returns the engine it is on, or None."""
    program = yield from loaded(channel, waiting_for_a_word(adds))
    return (yield from start(rig, channel, program, id_=id_))


def answer_to(channel, id_):
    """The output of run `id_`, which the next response has to be to."""
    response = yield from channel.next_response()
    assert (response.id, response.status) == (id_, OK)
    return struct.unpack("<f", (yield from channel.output(FLOAT)))[0]


def answers(channel):
    """The ID and the status of each response that `channel` has once the card
    has had long enough."""
    yield sp.wait(LONG_ENOUGH)
    return [
        (each.id, each.status) for each in (yield from channel.take_responses())
    ]


def slot_of(responses, number):
    """Where slot `number` of the ring `responses` is in the host's memory."""
    start = responses.start + number * accelerator_response.SIZE
    return range(start, start + accelerator_response.SIZE)


def writes_to(platform, addresses):
    """Where in the trace the card wrote to one of the host's `addresses`."""
    return [
        place
        for place, record in enumerate(platform.trace)
        if record.command == "write" and record.address in addresses
    ]


class TestRunsOfProgramsOnTwoChannels:
    def test_are_under_way_at_once_and_either_may_end_first(self, on_a_card):
        def steps(rig):
            ones = yield from start_to_wait(rig, rig.one, id_=2, adds=1.0)
            others = yield from start_to_wait(rig, rig.other, id_=2, adds=10.0)
            both = rig.running()
            yield from rig.let_go_on(others)
            first = yield from answer_to(rig.other, 2)
            still = rig.running() == {ones}
            yield from rig.let_go_on(ones)
            return both, first, still, (yield from answer_to(rig.one, 2))

        (both, first, still, second), _ = on_a_card(steps, engines=2)

        assert both == {0, 1}
        assert still
        assert (first, second) == (10.5, 1.5)

    def test_leave_no_engine_taken_when_they_have_ended(self, on_a_card):
        def steps(rig):
            yield from start_to_wait(rig, rig.one, id_=2)
            adds = yield from loaded(rig.other, adding(1))
            for id_ in range(2, 5):
                yield from start(rig, rig.other, adds, id_=id_)
                yield from answer_to(rig.other, id_)
            yield from start_to_wait(rig, rig.third, id_=2)
            return rig.running()

        running, _ = on_a_card(steps, engines=2)

        assert running == {0, 1}


class TestARunOfAProgramWhenNoEngineIsIdle:
    def test_waits_until_one_is_and_then_is_done(self, on_a_card):
        def steps(rig):
            yield from start_to_wait(rig, rig.one, id_=2)
            others = yield from start_to_wait(rig, rig.other, id_=2)
            adds = yield from loaded(rig.third, adding(1))
            yield from start(rig, rig.third, adds, id_=2)
            meanwhile = yield from answers(rig.third)
            yield from rig.let_go_on(others)
            return meanwhile, (yield from answer_to(rig.third, 2))

        (meanwhile, output), _ = on_a_card(steps, engines=2)

        assert meanwhile == []
        assert output == 1.5

    def test_can_be_aborted_and_no_run_under_way_is(self, on_a_card):
        def steps(rig):
            yield from start_to_wait(rig, rig.one, id_=2)
            yield from start_to_wait(rig, rig.other, id_=2)
            yield from start_to_wait(rig, rig.third, id_=2)
            yield from rig.third.abort(2)
            return (yield from answers(rig.third)), rig.running()

        (answered, still), _ = on_a_card(steps, engines=2)

        assert answered == [(2, ABORTED)]
        assert still == {0, 1}

    @pytest.mark.parametrize("busy", [0, 1])
    def test_takes_turns_with_other_channels(self, on_a_card, busy):
        def steps(rig):
            channels = [rig.one, rig.other]
            many, single = channels[busy], channels[1 - busy]
            yield from start_to_wait(rig, rig.third, id_=2)
            adds = yield from loaded(many, adding(1))
            others = yield from loaded(single, adding(1))
            waits = yield from start_to_wait(rig, many, id_=3)
            for id_ in (4, 5):
                yield from many.start(adds, a_float(0.5), id_=id_)
            yield from start(rig, single, others, id_=2)
            yield from rig.let_go_on(waits)
            yield from many.until_it_has(3)
            yield from single.until_it_has(1)
            # The first two answers on the one with many were to its loads, and
            # the third to the run that waited.
            second_of_many = slot_of(many.responses, 4)
            return single.responses, second_of_many

        (of_single, second_of_many), platform = on_a_card(steps, engines=2)

        # The one with many may go first, and not twice.
        assert (
            writes_to(platform, of_single)[-1]
            < writes_to(platform, second_of_many)[0]
        )
