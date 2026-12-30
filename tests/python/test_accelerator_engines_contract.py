"""What a host can count on from a card with several engines.

Two runs may be under way at once, each on an engine of its own
(docs/models/card-engines.md). 🎭 Scripts play the host: the runtime has the
card's control channel, and a `ChannelHost` each of its data channels.

💡 The engine takes simulated time only over a step that waits. So a run that a
test wants under way is of a program that waits for a word, and 🧵 Python,
which can write to the card's memory, has it go on.

Every test runs with each kind of card (card_kinds.py): with 🎭 the stand-in
for a card's firmware (python/socpuppet/accelerator_firmware.py) and with the
real thing, the Zephyr application in firmware/accelerator.
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import (
    CARD_KINDS,
    programs_of,
    taking_its_time,
)
from card_programs import (
    FLOAT,
    adding,
    adding_up,
    waiting_for_a_word,
    waiting_for_nobody,
)
from channel_host import MEMORY_SIZE as CHANNELS_SHARE
from channel_host import (
    SLOTS,
    ChannelHost,
    enable_the_card,
    start_on_activations,
)
from socpuppet.accelerator_messages import Request
from socpuppet.boards.accelerator import (
    MEMORY_BASE,
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
)
from socpuppet.boards.accelerator_card import MOST_ENGINES, engine_base
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import (
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    tensor_descriptor,
    tensor_engine,
)

pytestmark = pytest.mark.platform

OK = accelerator_response.STATUS_OK
ABORTED = accelerator_response.STATUS_ABORTED
BAD_HANDLE = accelerator_response.STATUS_BAD_HANDLE
BAD_ENTRY = accelerator_response.STATUS_BAD_ENTRY
BAD_LENGTH = accelerator_response.STATUS_BAD_LENGTH
ACTIVATED = accelerator_response.STATUS_ACTIVATED
MEMORY_ERROR = accelerator_response.STATUS_MEMORY_ERROR
NO_ENGINE = accelerator_response.STATUS_NO_ENGINE
LINK_DOWN = accelerator_response.STATUS_LINK_DOWN
#: The runtime has the first half of the host's memory, and the data channels
#: the second.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one that it is to stop.
LONG_ENOUGH = sp.ms(1)
#: When, after a run has started, the host does what the firmware may hear at
#: any place in its loop: over longer than the loop takes to go round.
MOMENTS_OF_A_ROUND = [sp.us(moment) for moment in range(0, 400, 20)]
#: When, after a run was sent, a link goes down: from before a firmware that
#: takes a microsecond over each thing it does has heard of the run until after
#: it has started it.
MOMENTS_OF_A_START = [sp.us(moment) for moment in range(0, 120, 2)]
#: The IDs of a few runs in a row, on a channel that has sent a few requests.
A_FEW_TRIES = range(10, 30)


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
    """Runs `steps(rig)` as the host of a card with so many `engines` that is
    up. Returns what they return, and the platform, which has recorded all
    that the card sent the host. The card reports its `errors` if told, and
    with a `quantum` no CPU runs further ahead of the host than that
    (`Platform.quantum`). A card with a CPU boots from its ROM, since a test
    may reset it."""

    def run(steps, *, engines, errors=False, quantum=None):
        returned = []
        programs = programs_of(request.param, firmware, from_rom=True)
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=RUNTIMES_MEMORY
            )
            channels = the_channels_of(card_registers(0))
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
            errors=errors,
            trace=True,
        )
        if quantum is not None:
            board.platform.quantum = quantum
        board.platform.build()
        programs.load(board.platform, board.card)
        play_until(board.platform, returned)
        return returned[0], board.platform

    return run


@pytest.fixture(params=CARD_KINDS)
def on_a_linked_card(request, firmware):
    """Runs `steps(rig, fabric)` as the host of two cards on a switch, once
    their links are up. The rig is the second card's, on the switch's port 1,
    and has two engines. `fabric` can hold its link down. Returns what the
    steps return. 🎭 The stand-in takes some time over what it does."""

    def run(steps):
        returned = []
        programs = programs_of(request.param, firmware)
        images = programs.images()
        script = programs.script and taking_its_time(programs.script)

        def host():
            cards = yield from bring_up_the_cards(
                images=images, memory_size=RUNTIMES_MEMORY
            )
            fabric = sp.FabricManager((yield from bring_up_the_switch()), cards)
            while not (yield from cards[1].identify()).link_up:
                yield sp.wait(sp.us(1))
            channels = the_channels_of(card_registers(1))
            for channel in channels:
                yield from channel.enable()
            rig = Rig(cards[1], *channels, board.cards[1], board.platform)
            returned.append((yield from steps(rig, fabric)))

        board = accelerator(
            host=host,
            firmware=script and [script, script],
            boot=programs.boot,
            cards=2,
            channels=3,
            engines=2,
            scale_up=True,
        )
        board.platform.build()
        for card in board.cards:
            programs.load(board.platform, card)
        play_until(board.platform, returned)
        return returned[0]

    return run


def the_channels_of(registers):
    """The three data channels of the card at `registers`."""
    return [
        ChannelHost(
            number,
            registers=registers,
            memory=CHANNELS_AT + number * CHANNELS_SHARE,
        )
        for number in (1, 2, 3)
    ]


def play_until(platform, returned):
    """Run `platform` until the host's script has `returned` something."""
    # A second is far more than any firmware needs, and still ends a run that
    # would never finish.
    platform.run_until(lambda: bool(returned), timeout=sp.s(1))
    assert returned, "The host's script did not get to its end."


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def loaded(channel, image, *, id_=1):
    """Load `image` on `channel`, as request `id_`. Returns its handle."""
    response = yield from channel.load(image, id_=id_)
    assert response.status == OK
    return response.handle


def activated(channel, program, *, id_):
    """Activate `program`, a handle of `channel`'s, as request `id_`. Returns
    the answer."""
    answer = yield from channel.activate(program, id_=id_)
    assert answer.status == OK
    return answer


def loaded_and_activated(channel, image, *, id_=1):
    """Load `image` on `channel` and activate it, as request `id_` and the
    next. Returns the activation's handle."""
    program = yield from loaded(channel, image, id_=id_)
    return (yield from activated(channel, program, id_=id_ + 1)).handle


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


def a_question(id_):
    """A request that a card answers at once, and that needs no engine: there
    is no program 0 to unload."""
    return Request(opcode=accelerator_request.OPCODE_UNLOAD, id=id_)


def a_run(channel, id_, *, of, length=FLOAT, entry=0):
    """A request on `channel` for a run of what the handle `of` names, with
    an input and an output of `length` bytes."""
    buffer = channel.buffer._replace(length=length)
    return Request(
        opcode=accelerator_request.OPCODE_EXECUTE,
        id=id_,
        handle=of,
        from_host=buffer,
        to_host=buffer,
        entry=entry,
    )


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


def ids_answered(channel, count):
    """The IDs of the next `count` responses on `channel`, in order."""
    ids = []
    while len(ids) < count:
        ids += [each.id for each in (yield from channel.take_responses())]
        yield sp.wait(sp.us(1))
    return ids


def fill_its_ring(channel, *, first_id):
    """Have the card answer as many questions on `channel` as its response
    ring has room for, and leave them there. Returns their IDs."""
    ids = list(range(first_id, first_id + SLOTS - 1))
    yield from channel.send(*(a_question(id_) for id_ in ids))
    yield from channel.until_it_has(len(ids))
    return ids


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


class TestAnActivate:
    @pytest.mark.parametrize("engines", [1, 2, 16])
    def test_sets_aside_an_engine_that_no_other_activation_has(
        self, on_a_card, engines
    ):
        def steps(rig):
            sets = []
            for id_ in range(1, 2 * engines, 2):
                program = yield from loaded(rig.one, adding(1), id_=id_)
                answer = yield from activated(rig.one, program, id_=id_ + 1)
                sets.append(answer.engines)
            return sets

        sets, _ = on_a_card(steps, engines=engines)

        assert sorted(sets) == [1 << number for number in range(engines)]

    def test_says_which_engine_its_runs_will_be_on(self, on_a_card):
        def steps(rig):
            yield from loaded_and_activated(rig.other, adding(1))
            program = yield from loaded(rig.one, waiting_for_a_word(1))
            answer = yield from activated(rig.one, program, id_=2)
            engine = yield from start(rig, rig.one, answer.handle, id_=3)
            return answer.engines, engine

        (engines, engine), _ = on_a_card(steps, engines=3)

        assert engines == 1 << engine

    def test_gives_a_handle_that_nothing_else_has(self, on_a_card):
        def steps(rig):
            handles = []
            for channel in (rig.one, rig.other):
                for id_ in (1, 3):
                    program = yield from loaded(channel, adding(1), id_=id_)
                    answer = yield from activated(channel, program, id_=id_ + 1)
                    handles += [program, answer.handle]
            return handles

        handles, _ = on_a_card(steps, engines=4)

        assert 0 not in handles
        assert len(set(handles)) == 8

    @pytest.mark.parametrize("named", ["nothing", "an activation"])
    def test_of_what_is_no_program_is_refused(self, on_a_card, named):
        def steps(rig):
            activation = yield from loaded_and_activated(rig.one, adding(1))
            handle = {"nothing": 0, "an activation": activation}[named]
            return (yield from rig.one.activate(handle, id_=3)).status

        status, _ = on_a_card(steps, engines=2)

        assert status == BAD_HANDLE


class TestARunThatIsToBeRefusedForTwoReasons:
    # Which of the two a host is told is the same on every card, and each here
    # goes before the other. A handle that names no program leaves the program
    # nothing to be refused for, so it has no pair with most of the others.
    @pytest.mark.parametrize(
        ("of", "how", "is_aborted", "told"),
        [
            pytest.param(
                "nothing",
                {},
                True,
                ABORTED,
                id="aborted, before that there is no such program",
            ),
            pytest.param(
                "the activated program",
                {},
                True,
                ABORTED,
                id="aborted, before that the program is activated",
            ),
            pytest.param(
                "nothing",
                {},
                False,
                BAD_HANDLE,
                id="no such program, before that there is no engine",
            ),
            pytest.param(
                "the activated program",
                {},
                False,
                ACTIVATED,
                id="the program is activated, before that it has gone bad",
            ),
            pytest.param(
                "the activation",
                {"entry": 1},
                False,
                MEMORY_ERROR,
                id="the program has gone bad, before that it has no such entry",
            ),
            pytest.param(
                "the other program",
                {"entry": 1, "length": 2 * FLOAT},
                False,
                BAD_ENTRY,
                id="no such entry, before that the input is too long",
            ),
            pytest.param(
                "the other program",
                {"length": 2 * FLOAT},
                False,
                BAD_LENGTH,
                id="the input is too long, before that there is no engine",
            ),
        ],
    )
    def test_is_refused_for_the_first(
        self, on_a_card, of, how, is_aborted, told
    ):
        # The card's one engine belongs to an activation, whose program has
        # gone bad. Another program is loaded beside it.
        def steps(rig):
            other = yield from loaded(rig.one, adding(1))
            program = yield from loaded(rig.one, waiting_for_a_word(1), id_=2)
            activation = (yield from activated(rig.one, program, id_=3)).handle
            engine = yield from start(rig, rig.one, activation, id_=4)
            rig.spoil_what_runs_on(engine)
            yield from rig.one.next_response()
            handle = {
                "nothing": 0,
                "the activated program": program,
                "the activation": activation,
                "the other program": other,
            }[of]
            if is_aborted:
                yield from rig.one.abort(5)
            answer = yield from rig.one.ask(a_run(rig.one, 5, of=handle, **how))
            return answer.status

        status, _ = on_a_card(steps, engines=1, errors=True)

        assert status == told


class TestARunOnAnActivation:
    def test_gives_its_programs_output(self, on_a_card):
        def steps(rig):
            activation = yield from loaded_and_activated(rig.one, adding(1))
            yield from start(rig, rig.one, activation, id_=3)
            return (yield from answer_to(rig.one, 3))

        output, _ = on_a_card(steps, engines=1)

        assert output == 1.5

    def test_waits_for_the_one_before_it_though_another_engine_is_idle(
        self, on_a_card
    ):
        def steps(rig):
            activation = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            engine = yield from start(rig, rig.one, activation, id_=3)
            yield from start(rig, rig.one, activation, id_=4)
            meanwhile = (yield from answers(rig.one)), rig.running() == {engine}
            yield from rig.let_go_on(engine)
            yield from answer_to(rig.one, 3)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from answer_to(rig.one, 4))

        (meanwhile, output), _ = on_a_card(steps, engines=2)

        assert meanwhile == ([], True)
        assert output == 1.5

    def test_is_under_way_while_one_on_another_channels_is_done(
        self, on_a_card
    ):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            adds = yield from loaded_and_activated(rig.other, adding(10))
            engine = yield from start(rig, rig.one, waits, id_=3)
            yield from start(rig, rig.other, adds, id_=3)
            first = yield from answer_to(rig.other, 3)
            yield from rig.let_go_on(engine)
            return first, (yield from answer_to(rig.one, 3))

        outputs, _ = on_a_card(steps, engines=2)

        assert outputs == (10.5, 1.5)


class TestWhileAProgramIsActivated:
    @pytest.mark.parametrize(
        "opcode",
        [
            accelerator_request.OPCODE_EXECUTE,
            accelerator_request.OPCODE_UNLOAD,
            accelerator_request.OPCODE_ACTIVATE,
        ],
        ids=["to run it", "to unload it", "to activate it again"],
    )
    def test_a_request_that_names_the_program_is_refused(
        self, on_a_card, opcode
    ):
        def steps(rig):
            program = yield from loaded(rig.one, adding(1))
            yield from activated(rig.one, program, id_=2)
            answer = yield from rig.one.ask(
                Request(opcode=opcode, id=3, handle=program)
            )
            return answer.status

        status, _ = on_a_card(steps, engines=2)

        assert status == ACTIVATED

    def test_its_activation_is_no_program_to_unload(self, on_a_card):
        def steps(rig):
            activation = yield from loaded_and_activated(rig.one, adding(1))
            return (yield from rig.one.unload(activation, id_=3)).status

        status, _ = on_a_card(steps, engines=2)

        assert status == BAD_HANDLE

    def test_another_program_of_its_channel_is_run_as_ever(self, on_a_card):
        def steps(rig):
            yield from loaded_and_activated(rig.one, adding(1))
            other = yield from loaded(rig.one, adding(10), id_=3)
            yield from start(rig, rig.one, other, id_=4)
            return (yield from answer_to(rig.one, 4))

        output, _ = on_a_card(steps, engines=2)

        assert output == 10.5


class TestAnActivationOnAChannelItWasNotAskedForOn:
    @pytest.mark.parametrize(
        "opcode",
        [
            accelerator_request.OPCODE_EXECUTE,
            accelerator_request.OPCODE_DEACTIVATE,
        ],
        ids=["to run it", "to deactivate it"],
    )
    def test_is_none_there_and_still_runs_on_its_own(self, on_a_card, opcode):
        def steps(rig):
            activation = yield from loaded_and_activated(rig.one, adding(1))
            refused = yield from rig.other.ask(
                Request(opcode=opcode, id=1, handle=activation)
            )
            yield from start(rig, rig.one, activation, id_=3)
            return refused.status, (yield from answer_to(rig.one, 3))

        (status, output), _ = on_a_card(steps, engines=2)

        assert status == BAD_HANDLE
        assert output == 1.5

    def test_cannot_be_made_of_anothers_program(self, on_a_card):
        def steps(rig):
            program = yield from loaded(rig.one, adding(1))
            return (yield from rig.other.activate(program, id_=1)).status

        status, _ = on_a_card(steps, engines=2)

        assert status == BAD_HANDLE


class TestADeactivate:
    def test_leaves_the_program_with_what_it_kept(self, on_a_card):
        def steps(rig):
            program = yield from loaded(rig.one, adding_up())
            before = yield from activated(rig.one, program, id_=2)
            yield from start(rig, rig.one, before.handle, id_=3)
            yield from answer_to(rig.one, 3)
            yield from rig.one.deactivate(before.handle, id_=4)
            after = yield from activated(rig.one, program, id_=5)
            yield from start(rig, rig.one, after.handle, id_=6)
            return (yield from answer_to(rig.one, 6))

        total, _ = on_a_card(steps, engines=1)

        assert total == 0.5 + 0.5

    @pytest.mark.parametrize(
        "opcode",
        [
            accelerator_request.OPCODE_EXECUTE,
            accelerator_request.OPCODE_DEACTIVATE,
        ],
        ids=["to run it", "to deactivate it again"],
    )
    def test_makes_the_activations_handle_nobodys(self, on_a_card, opcode):
        def steps(rig):
            program = yield from loaded(rig.one, adding(1))
            old = yield from activated(rig.one, program, id_=2)
            yield from rig.one.deactivate(old.handle, id_=3)
            # The engine and the program are another activation's now.
            yield from activated(rig.one, program, id_=4)
            answer = yield from rig.one.ask(
                Request(opcode=opcode, id=5, handle=old.handle)
            )
            return answer.status

        status, _ = on_a_card(steps, engines=1)

        assert status == BAD_HANDLE

    def test_lets_the_program_be_run_by_its_own_name_and_unloaded(
        self, on_a_card
    ):
        def steps(rig):
            program = yield from loaded(rig.one, adding(1))
            activation = yield from activated(rig.one, program, id_=2)
            yield from rig.one.deactivate(activation.handle, id_=3)
            yield from start(rig, rig.one, program, id_=4)
            output = yield from answer_to(rig.one, 4)
            return output, (yield from rig.one.unload(program, id_=5)).status

        done, _ = on_a_card(steps, engines=1)

        assert done == (1.5, OK)

    @pytest.mark.parametrize("named", ["nothing", "a program"])
    def test_of_what_is_no_activation_is_refused(self, on_a_card, named):
        def steps(rig):
            program = yield from loaded(rig.one, adding(1))
            handle = {"nothing": 0, "a program": program}[named]
            return (yield from rig.one.deactivate(handle, id_=2)).status

        status, _ = on_a_card(steps, engines=1)

        assert status == BAD_HANDLE


class TestWhenActivationsHaveEveryEngine:
    def test_another_activate_is_refused_until_one_is_given_back(
        self, on_a_card
    ):
        def steps(rig):
            first = yield from loaded_and_activated(rig.one, adding(1))
            program = yield from loaded(rig.other, adding(10))
            refused = yield from rig.other.activate(program, id_=2)
            yield from rig.one.deactivate(first, id_=3)
            granted = yield from rig.other.activate(program, id_=3)
            return refused.status, granted.status

        done, _ = on_a_card(steps, engines=1)

        assert done == (NO_ENGINE, OK)

    def test_a_run_that_names_a_program_is_refused(self, on_a_card):
        def steps(rig):
            yield from loaded_and_activated(rig.one, adding(1))
            program = yield from loaded(rig.other, adding(10))
            yield from start(rig, rig.other, program, id_=2)
            return (yield from answers(rig.other))

        answered, _ = on_a_card(steps, engines=1)

        assert answered == [(2, NO_ENGINE)]

    def test_a_run_that_waited_for_the_last_of_them_is_refused_then(
        self, on_a_card
    ):
        def steps(rig):
            yield from loaded_and_activated(rig.third, adding(1))
            adds = yield from loaded(rig.third, adding(1), id_=3)
            wanted = yield from loaded(rig.other, adding(1))
            waits = yield from loaded(rig.one, waiting_for_a_word(1))
            for id_ in A_FEW_TRIES:
                engine = yield from start(rig, rig.one, waits, id_=id_)
                yield from start(rig, rig.third, adds, id_=id_)
                meanwhile = yield from answers(rig.third)
                # The run and the ACTIVATE both want the engine that is idle in
                # a moment, and the card may give it to either.
                yield from rig.let_go_on(engine)
                activation = yield from rig.other.activate(wanted, id_=id_)
                answered = yield from answers(rig.third)
                if activation.status == OK:
                    return meanwhile, answered == [(id_, NO_ENGINE)]
                assert answered == [(id_, OK)]
                yield from answer_to(rig.one, id_)
            raise AssertionError("The run was given the engine every time.")

        (meanwhile, is_refused), _ = on_a_card(steps, engines=2)

        assert meanwhile == []
        assert is_refused

    def test_runs_that_wait_to_borrow_keep_their_turn_whatever_activations_do(
        self, on_a_card
    ):
        def steps(rig):
            activation = yield from loaded_and_activated(rig.third, adding(1))
            adds = yield from loaded(rig.one, adding(1))
            others = yield from loaded(rig.other, adding(1))
            waits = yield from start_to_wait(rig, rig.one, id_=3)
            yield from rig.one.start(adds, a_float(0.5), id_=4)
            yield from start(rig, rig.other, others, id_=2)
            # An engine was lent to the first channel last, so the next is the
            # other's to borrow. This run borrows none.
            yield from start(rig, rig.third, activation, id_=3)
            yield from answer_to(rig.third, 3)
            yield from rig.let_go_on(waits)
            yield from rig.one.until_it_has(2)
            yield from rig.other.until_it_has(1)
            # The first two answers on the first channel were to its loads,
            # and the third to the run that waited.
            return rig.other.responses, slot_of(rig.one.responses, 3)

        (of_the_other, second_of_one), platform = on_a_card(steps, engines=2)

        assert (
            writes_to(platform, of_the_other)[-1]
            < writes_to(platform, second_of_one)[0]
        )


class TestAnActivateWhileTheLastEngineIsOnARun:
    def test_is_refused_at_once_and_may_be_asked_for_again(self, on_a_card):
        def steps(rig):
            program = yield from loaded(rig.other, adding(1))
            engine = yield from start_to_wait(rig, rig.one, id_=2)
            refused = yield from rig.other.activate(program, id_=2)
            yield from rig.let_go_on(engine)
            yield from answer_to(rig.one, 2)
            granted = yield from rig.other.activate(program, id_=3)
            return refused.status, granted.status

        done, _ = on_a_card(steps, engines=1)

        assert done == (NO_ENGINE, OK)


class TestWhatTheCardSaysOfItsEngines:
    @pytest.mark.parametrize("engines", [1, 16])
    def test_is_how_many_it_has_and_that_all_are_idle_at_first(
        self, on_a_card, engines
    ):
        def steps(rig):
            return (yield from rig.card.identify())

        identity, _ = on_a_card(steps, engines=engines)

        assert (identity.engines, identity.idle_engines) == (engines, engines)

    def test_counts_as_idle_none_that_has_an_activation_or_a_run(
        self, on_a_card
    ):
        idle_with = {}

        def steps(rig):
            def count(what):
                yield sp.wait(LONG_ENOUGH)
                identity = yield from rig.card.identify()
                idle_with[what] = identity.idle_engines

            activation = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            yield from count("an activation")
            borrowed = yield from start_to_wait(rig, rig.other, id_=2)
            yield from count("and a run that borrows")
            its_own = yield from start(rig, rig.one, activation, id_=3)
            yield from count("and a run on the activation")
            yield from rig.let_go_on(borrowed)
            yield from count("and the one that borrowed over")
            yield from rig.let_go_on(its_own)
            yield from count("and the other over")
            yield from answer_to(rig.one, 3)
            yield from rig.one.deactivate(activation, id_=4)
            yield from count("nothing")

        on_a_card(steps, engines=3)

        assert idle_with == {
            "an activation": 2,
            "and a run that borrows": 1,
            "and a run on the activation": 1,
            "and the one that borrowed over": 2,
            "and the other over": 2,
            "nothing": 3,
        }

    @pytest.mark.parametrize("errors", [False, True])
    def test_comes_with_the_interface_that_has_activations(
        self, on_a_card, errors
    ):
        def steps(rig):
            return (yield from rig.card.identify())

        identity, _ = on_a_card(steps, engines=1, errors=errors)

        assert (
            identity.interface_version
            >= accelerator_identity.INTERFACE_VERSION_SEVENTH
        )


class TestWhatIsSentAfterARunOnAnActivation:
    def test_is_answered_first_if_it_needs_nothing_that_the_run_has(
        self, on_a_card
    ):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            adds = yield from loaded_and_activated(rig.one, adding(10), id_=3)
            engine = yield from start(rig, rig.one, waits, id_=5)
            yield from start(rig, rig.one, adds, id_=6)
            yield from rig.one.send(a_question(7))
            meanwhile = yield from answers(rig.one)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from answers(rig.one))

        (meanwhile, after), _ = on_a_card(steps, engines=2)

        assert meanwhile == [(6, OK), (7, BAD_HANDLE)]
        assert after == [(5, OK)]

    def test_waits_behind_a_second_run_on_the_same_activation(self, on_a_card):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            engine = yield from start(rig, rig.one, waits, id_=3)
            yield from start(rig, rig.one, waits, id_=4)
            yield from rig.one.send(a_question(5))
            meanwhile = yield from answers(rig.one)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from answers(rig.one)), rig.running()

        (meanwhile, after, running), _ = on_a_card(steps, engines=1)

        assert meanwhile == []
        # The second is under way, and so it holds up nothing any more.
        assert after == [(3, OK), (5, BAD_HANDLE)]
        assert running == {0}

    def test_is_refused_at_once_though_it_is_a_run_on_the_same_activation(
        self, on_a_card
    ):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            engine = yield from start(rig, rig.one, waits, id_=3)
            yield from rig.one.send(
                a_run(rig.one, 4, of=waits, length=2 * FLOAT)
            )
            meanwhile = yield from answers(rig.one)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from answers(rig.one))

        (meanwhile, after), _ = on_a_card(steps, engines=1)

        assert meanwhile == [(4, BAD_LENGTH)]
        assert after == [(3, OK)]

    def test_waits_behind_the_activations_deactivate_which_stops_nothing(
        self, on_a_card
    ):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            engine = yield from start(rig, rig.one, waits, id_=3)
            yield from rig.one.send(
                Request(
                    opcode=accelerator_request.OPCODE_DEACTIVATE,
                    id=4,
                    handle=waits,
                ),
                a_question(5),
            )
            meanwhile = yield from answers(rig.one)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from answers(rig.one))

        (meanwhile, after), _ = on_a_card(steps, engines=1)

        assert meanwhile == []
        assert after == [(3, OK), (4, OK), (5, BAD_HANDLE)]


class TestWhileARunOnAnActivationIsUnderWay:
    def test_its_slot_in_the_request_ring_is_free_and_a_waiting_runs_is_not(
        self, on_a_card
    ):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            yield from start(rig, rig.one, waits, id_=3)
            while_it_runs = yield from rig.one.slots_taken()
            yield from start(rig, rig.one, waits, id_=4)
            return while_it_runs, (yield from rig.one.slots_taken())

        (while_it_runs, with_another_behind_it), _ = on_a_card(steps, engines=1)

        assert while_it_runs == 0
        assert with_another_behind_it == 1


class TestWhatIsSentAfterARunThatNamesAProgram:
    def test_waits_until_the_run_is_answered_though_it_needs_no_engine(
        self, on_a_card
    ):
        def steps(rig):
            engine = yield from start_to_wait(rig, rig.one, id_=2)
            yield from rig.one.send(a_question(3))
            meanwhile = yield from answers(rig.one)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from ids_answered(rig.one, 2))

        done, _ = on_a_card(steps, engines=2)

        assert done == ([], [2, 3])

    def test_waits_though_it_is_a_run_on_an_activation(self, on_a_card):
        def steps(rig):
            adds = yield from loaded_and_activated(rig.one, adding(1), id_=10)
            engine = yield from start_to_wait(rig, rig.one, id_=12)
            yield from start(rig, rig.one, adds, id_=13)
            meanwhile = yield from answers(rig.one)
            yield from rig.let_go_on(engine)
            return meanwhile, (yield from ids_answered(rig.one, 2))

        done, _ = on_a_card(steps, engines=2)

        assert done == ([], [12, 13])


class TestWhenTheAnswersToRunsHaveNoRoomInTheirRing:
    def test_the_engine_that_a_run_borrowed_is_idle_all_the_same(
        self, on_a_card
    ):
        def steps(rig):
            adds = yield from loaded(rig.one, adding(1))
            program = yield from loaded(rig.other, adding(1))
            asked = yield from fill_its_ring(rig.one, first_id=2)
            yield from start(rig, rig.one, adds, id_=100)
            activation = yield from rig.other.activate(program, id_=2)
            answered = yield from ids_answered(rig.one, len(asked) + 1)
            return activation.status, answered == [*asked, 100]

        (status, are_all_answered), _ = on_a_card(steps, engines=1)

        assert status == OK
        assert are_all_answered

    def test_each_is_kept_and_holds_up_its_own_channel_alone(self, on_a_card):
        def steps(rig):
            engines = []
            for id_ in (1, 4):
                activation = yield from loaded_and_activated(
                    rig.one, waiting_for_a_word(1), id_=id_
                )
                engines.append(
                    (yield from start(rig, rig.one, activation, id_=id_ + 2))
                )
            asked = yield from fill_its_ring(rig.one, first_id=7)
            for engine in reversed(engines):
                yield from rig.let_go_on(engine)
                yield sp.wait(LONG_ENOUGH)
            yield from rig.one.send(a_question(100))
            others = yield from rig.other.ask(a_question(1))
            answered = yield from ids_answered(rig.one, len(asked) + 3)
            return others.id, answered == [*asked, 6, 3, 100]

        done, _ = on_a_card(steps, engines=2)

        assert done == (1, True)

    def test_as_many_are_kept_as_a_channel_can_be_owed(self, on_a_card):
        # One of a run on each engine of the biggest card, and one of a
        # request that needs no engine.
        def steps(rig):
            runs = yield from start_on_activations(
                rig.one, MOST_ENGINES, waiting_for_a_word(1), a_float(0.5)
            )
            yield sp.wait(LONG_ENOUGH)
            under_way = rig.running()
            asked = yield from fill_its_ring(rig.one, first_id=100)
            yield from rig.one.send(a_question(200))
            yield sp.wait(LONG_ENOUGH)
            yield from rig.one.abort(runs[-1])
            yield sp.wait(LONG_ENOUGH)
            left = rig.running()
            # The engines have stopped, but the card may not have seen to
            # each yet. It has once it answers twice elsewhere: it looks at
            # every engine between one answer and the next.
            for id_ in (1, 2):
                yield from rig.other.ask(a_question(id_))
            answered = yield from ids_answered(
                rig.one, len(asked) + 1 + len(runs)
            )
            return under_way, left, answered, [*asked, 200], runs

        (under_way, left, answered, asked, runs), _ = on_a_card(
            steps, engines=MOST_ENGINES
        )

        assert (under_way, left) == (set(range(MOST_ENGINES)), set())
        assert answered[: len(asked)] == asked
        assert sorted(answered[len(asked) :]) == runs


class TestWhenAChannelAborts:
    def test_its_runs_up_to_that_one_end_whichever_activation_they_are_on(
        self, on_a_card
    ):
        def steps(rig):
            for id_ in (1, 4, 7):
                activation = yield from loaded_and_activated(
                    rig.one, waiting_for_a_word(1), id_=id_
                )
                last = yield from start(rig, rig.one, activation, id_=id_ + 2)
            yield from rig.one.abort(6)
            answered = yield from answers(rig.one)
            return sorted(answered), rig.running() == {last}

        (answered, only_the_last_is_left), _ = on_a_card(steps, engines=3)

        assert answered == [(3, ABORTED), (6, ABORTED)]
        assert only_the_last_is_left

    def test_its_activation_stays(self, on_a_card):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            yield from start(rig, rig.one, waits, id_=3)
            yield from rig.one.abort(3)
            aborted = yield from answers(rig.one)
            engine = yield from start(rig, rig.one, waits, id_=4)
            yield from rig.let_go_on(engine)
            return aborted, (yield from answer_to(rig.one, 4))

        done, _ = on_a_card(steps, engines=1)

        assert done == ([(3, ABORTED)], 1.5)

    def test_a_run_that_waits_for_its_activation_ends_too(self, on_a_card):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            for id_ in (3, 4):
                yield from start(rig, rig.one, waits, id_=id_)
            yield from rig.one.abort(4)
            return sorted((yield from answers(rig.one))), rig.running()

        (answered, running), _ = on_a_card(steps, engines=1)

        assert answered == [(3, ABORTED), (4, ABORTED)]
        assert running == set()

    def test_a_later_run_on_the_same_activation_is_begun(self, on_a_card):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            for id_ in (3, 4):
                yield from start(rig, rig.one, waits, id_=id_)
            yield from rig.one.abort(3)
            return (yield from answers(rig.one)), rig.running()

        (answered, running), _ = on_a_card(steps, engines=1)

        assert answered == [(3, ABORTED)]
        assert running == {0}


class TestWhenAChannelWithActivationsIsDisabled:
    def test_its_engines_are_idle_and_its_programs_gone(self, on_a_card):
        def steps(rig):
            for id_ in (1, 4):
                waits = yield from loaded_and_activated(
                    rig.one, waiting_for_a_word(1), id_=id_
                )
                yield from start(rig, rig.one, waits, id_=id_ + 2)
            yield from loaded_and_activated(rig.one, adding(1), id_=7)
            before = len(rig.running())
            yield from rig.one.disable()
            return before, rig.running(), (yield from rig.card.identify())

        (before, running, identity), _ = on_a_card(steps, engines=4)

        assert (before, running) == (2, set())
        assert (identity.idle_engines, identity.programs) == (4, 0)

    def test_the_runs_and_activations_of_others_stay(self, on_a_card):
        def steps(rig):
            for channel in (rig.one, rig.other):
                waits = yield from loaded_and_activated(
                    channel, waiting_for_a_word(1)
                )
                others = yield from start(rig, channel, waits, id_=3)
            thirds = yield from start_to_wait(rig, rig.third, id_=2)
            yield from rig.one.disable()
            still = rig.running() == {others, thirds}
            yield from rig.let_go_on(others)
            yield from rig.let_go_on(thirds)
            yield from answer_to(rig.third, 2)
            yield from answer_to(rig.other, 3)
            again = yield from start(rig, rig.other, waits, id_=4)
            return still, again == others

        (still_running, runs_again), _ = on_a_card(steps, engines=3)

        assert still_running
        assert runs_again

    def test_its_handles_are_nobodys_when_it_is_enabled_again(self, on_a_card):
        def steps(rig):
            activation = yield from loaded_and_activated(rig.one, adding(1))
            yield from rig.one.disable()
            yield from rig.one.enable()
            return (yield from rig.one.deactivate(activation, id_=1)).status

        status, _ = on_a_card(steps, engines=1)

        assert status == BAD_HANDLE

    @pytest.mark.parametrize("busy", [(0,), (1,), (0, 1)])
    def test_it_is_let_go_of_only_once_each_of_its_engines_has_stopped(
        self, on_a_card, busy
    ):
        def steps(rig):
            were_running = []
            for moment in MOMENTS_OF_A_ROUND:
                activations = []
                for id_ in (1, 3):
                    activations.append(
                        (
                            yield from loaded_and_activated(
                                rig.one, waiting_for_a_word(1), id_=id_
                            )
                        )
                    )
                for id_, which in enumerate(busy, start=5):
                    yield from start(rig, rig.one, activations[which], id_=id_)
                assert len(rig.running()) == len(busy)
                yield sp.wait(moment)
                yield from rig.one.start_to_disable()
                while (yield from rig.one.is_releasing()):
                    yield sp.wait(sp.ns(10))
                were_running.append(rig.running())
                yield from rig.one.enable()
            return were_running

        # The card's CPU keeps in step with the host, or it would have done
        # what comes after its word by the time the host heard it.
        were_running, _ = on_a_card(steps, engines=2, quantum=sp.ns(10))

        assert not any(were_running)


class TestWhenAChannelIsDisabledWhileARunOfItsWaitsForAnEngine:
    def test_the_run_is_gone_when_the_channel_is_enabled_again(self, on_a_card):
        def steps(rig):
            yield from start_to_wait(rig, rig.other, id_=2)
            adds = yield from loaded(rig.one, adding(1))
            yield from start(rig, rig.one, adds, id_=2)
            yield from rig.one.disable()
            yield from rig.one.enable()
            yield from rig.one.send(a_question(3))
            return (yield from answers(rig.one))

        answered, _ = on_a_card(steps, engines=1)

        assert answered == [(3, BAD_HANDLE)]


class TestWhenTheWholeCardIsDisabled:
    def test_every_channels_activations_go_with_it(self, on_a_card):
        def steps(rig):
            for channel in (rig.one, rig.other):
                waits = yield from loaded_and_activated(
                    channel, waiting_for_a_word(1)
                )
                yield from start(rig, channel, waits, id_=3)
            before = len(rig.running())
            yield from rig.card.close()
            yield from enable_the_card(card_registers(0))
            after = rig.running()
            yield from rig.one.enable()
            return before, after, (yield from rig.one.identify(id_=1))

        (before, after, identity), _ = on_a_card(steps, engines=3)

        assert (before, after) == (2, set())
        assert (identity.idle_engines, identity.programs) == (3, 0)


class TestWhenTheCardIsReset:
    def test_every_engine_is_idle_and_no_handle_from_before_is_known(
        self, on_a_card
    ):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            yield from start(rig, rig.one, waits, id_=3)
            yield from start_to_wait(rig, rig.other, id_=2)
            before = len(rig.running())
            yield from rig.card.reset()
            after = rig.running()
            identity = yield from rig.card.identify()
            yield from rig.one.enable()
            stale = yield from rig.one.deactivate(waits, id_=1)
            return before, after, identity.idle_engines, stale.status

        (before, after, idle, status), _ = on_a_card(steps, engines=3)

        assert (before, after) == (2, set())
        assert idle == 3
        assert status == BAD_HANDLE


class TestWhenAProgramsMemoryGoesBad:
    def test_activating_it_is_refused(self, on_a_card):
        def steps(rig):
            program = yield from loaded(rig.one, waiting_for_a_word(1))
            engine = yield from start(rig, rig.one, program, id_=2)
            rig.spoil_what_runs_on(engine)
            yield from rig.one.next_response()
            return (yield from rig.one.activate(program, id_=3)).status

        status, _ = on_a_card(steps, engines=2, errors=True)

        assert status == MEMORY_ERROR

    def test_its_activations_run_ends_and_no_others_does(self, on_a_card):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            engine = yield from start(rig, rig.one, waits, id_=3)
            others = yield from start_to_wait(rig, rig.other, id_=2)
            rig.spoil_what_runs_on(engine)
            return (yield from answers(rig.one)), rig.running() == {others}

        (ended, the_others_goes_on), _ = on_a_card(
            steps, engines=2, errors=True
        )

        assert ended == [(3, MEMORY_ERROR)]
        assert the_others_goes_on

    def test_a_later_run_on_its_activation_is_refused(self, on_a_card):
        def steps(rig):
            waits = yield from loaded_and_activated(
                rig.one, waiting_for_a_word(1)
            )
            engine = yield from start(rig, rig.one, waits, id_=3)
            rig.spoil_what_runs_on(engine)
            yield from rig.one.next_response()
            yield from start(rig, rig.one, waits, id_=4)
            return (yield from answers(rig.one))

        answered, _ = on_a_card(steps, engines=1, errors=True)

        assert answered == [(4, MEMORY_ERROR)]

    def test_it_is_mended_by_loading_and_activating_it_again(self, on_a_card):
        def steps(rig):
            image = waiting_for_a_word(1)
            program = yield from loaded(rig.one, image)
            activation = yield from activated(rig.one, program, id_=2)
            engine = yield from start(rig, rig.one, activation.handle, id_=3)
            rig.spoil_what_runs_on(engine)
            yield from rig.one.next_response()
            yield from rig.one.deactivate(activation.handle, id_=4)
            yield from rig.one.unload(program, id_=5)
            again = yield from loaded_and_activated(rig.one, image, id_=6)
            engine = yield from start(rig, rig.one, again, id_=8)
            yield from rig.let_go_on(engine)
            return (yield from answer_to(rig.one, 8))

        output, _ = on_a_card(steps, engines=1, errors=True)

        assert output == 1.5


class TestWhenTheCardsLinkGoesDown:
    def test_a_run_that_waits_is_told_though_another_is_started_just_then(
        self, on_a_linked_card
    ):
        def steps(rig, fabric):
            waits = yield from loaded(rig.one, waiting_for_nobody())
            adds = yield from loaded(rig.other, adding(1))
            statuses = []
            for id_, moment in enumerate(MOMENTS_OF_A_START, start=2):
                yield from rig.one.start(waits, bytes(16), id_=id_)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.other.start(adds, a_float(0.5), id_=id_)
                yield sp.wait(moment)
                yield from fabric.hold_down(1)
                statuses += [
                    status for _, status in (yield from answers(rig.one))
                ]
                yield from fabric.let_up(1)
                yield from answers(rig.other)
            return statuses

        statuses = on_a_linked_card(steps)

        assert statuses == [LINK_DOWN] * len(MOMENTS_OF_A_START)

    def test_every_run_that_waits_is_told(self, on_a_linked_card):
        def steps(rig, fabric):
            for channel in (rig.one, rig.other):
                yield from start_to_wait(rig, channel, id_=2)
            before = rig.running()
            yield from fabric.hold_down(1)
            return (
                before,
                (yield from answers(rig.one)),
                (yield from answers(rig.other)),
            )

        before, ones, others = on_a_linked_card(steps)

        assert before == {0, 1}
        assert (ones, others) == ([(2, LINK_DOWN)], [(2, LINK_DOWN)])
