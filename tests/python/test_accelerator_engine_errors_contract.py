"""What a card of several engines says of its errors, and whom they stop.

The rule of the card's errors holds for each engine alone: what one workload
lost, no other notices (docs/models/card-engines.md, "When something goes
wrong"). 🎭 Scripts play the host: a `ChannelHost` for each of the card's two
data channels, and an `EventHost` for its event ring.

💡 The engine takes simulated time only over a step that waits. So a run that a
test wants under way is of a program that waits for a word nobody writes.

Every test runs with each kind of card (card_kinds.py): with 🎭 the stand-in
for a card's firmware (python/socpuppet/accelerator_firmware.py) and with the
real thing, the Zephyr application in firmware/accelerator.
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import CARD_KINDS, programs_of, taking_its_time
from card_programs import FLOAT, waiting_for_a_word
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
#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one that it is to stop.
LONG_ENOUGH = sp.ms(1)
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1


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

    def _engine(self, number, register):
        """A register of engine `number`, as a debugger sees it."""
        return self.platform.peek32(
            engine_base(number) + register, via=self.placed.cpu.socket
        )


@pytest.fixture(params=CARD_KINDS)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of two cards on a switch, once their
    links are up, and returns what they return. The rig is the second card's,
    which has `ENGINES` engines and reports its errors. 🎭 The stand-in takes
    some time over what it does."""

    def run(steps):
        returned = []
        programs = programs_of(request.param, firmware)
        images = programs.images()

        def host():
            cards = yield from bring_up_the_cards(
                images=images, memory_size=RUNTIMES_MEMORY
            )
            fabric = sp.FabricManager((yield from bring_up_the_switch()), cards)
            while not (yield from cards[1].identify()).link_up:
                yield sp.wait(sp.us(1))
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
        )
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


def activated(channel, image, *, id_):
    """Load `image` on `channel` and activate it, as request `id_` and the
    next. Returns the activation's handle, and the number of its engine."""
    program = yield from channel.load(image, id_=id_)
    answer = yield from channel.activate(program.handle, id_=id_ + 1)
    assert answer.status == OK
    return answer.handle, answer.engines.bit_length() - 1


def start_to_wait(rig, channel, *, id_):
    """Have a run on an activation of its own wait for a word that nobody
    writes, on `channel`: a load is request `id_`, and the run two later.
    Returns the run's ID, and the number of the engine it is on."""
    waits, engine = yield from activated(
        channel, waiting_for_a_word(1), id_=id_
    )
    yield from channel.start(waits, a_float(0.5), id_=id_ + 2)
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
    # The worse of the two comes first, by less than any firmware takes to have
    # an engine stop. So it is so by the time the run ends, whichever of them
    # the firmware hears of first.
    @pytest.mark.parametrize(
        ("worse", "other", "status"),
        [
            pytest.param(
                its_memory_goes_bad,
                the_link_goes_down,
                MEMORY_ERROR,
                id="its memory has gone bad, before that the link is down",
            ),
            pytest.param(
                its_memory_goes_bad,
                its_host_aborts_it,
                MEMORY_ERROR,
                id="its memory has gone bad, before that it is aborted",
            ),
            pytest.param(
                the_link_goes_down,
                its_host_aborts_it,
                LINK_DOWN,
                id="the link is down, before that it is aborted",
            ),
        ],
    )
    def test_ends_with_the_worse(self, on_a_card, worse, other, status):
        def steps(rig):
            run = yield from start_to_wait(rig, rig.one, id_=1)
            yield from worse(rig, run)
            yield from other(rig, run)
            return (yield from rig.one.next_response()).status

        assert on_a_card(steps) == status
