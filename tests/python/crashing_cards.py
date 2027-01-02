"""🎭 A card whose engines crash, and the host in front of it, for its tests.

Scripts play the host: a `ChannelHost` for each of the card's two users, spam
and eggs, and an `EventHost` for its event ring. 💡 The crash belongs to a
program: one of its steps is an operation that has its engine fail
(`crashing`). Which engine that is, is the card's affair.

The engines are 🎭 stand-ins, or DSP engines whose firmware has operations in
it that go wrong in the same ways (tests/cpp/dsp/accidents.c).

⚠️ A firmware that misses a crash waits for ever, so every test ends once
`PATIENCE` is up, in simulated time.
"""

import itertools
import struct
from typing import NamedTuple

import socpuppet as sp
import tensor_engines
from card_kinds import (
    A_MICROSECOND,
    programs_of,
    taking_its_time,
)
from card_programs import FLOAT
from channel_host import MEMORY_SIZE as CHANNELS_SHARE
from channel_host import ChannelHost
from engines_at_work import EnginesAtWork
from event_host import EventHost, leaving_the_errors_to_the_test
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import HostBuffer, Request
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.accelerator_card import PORT_BASE, engine_base
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import (
    accelerator_dump,
    accelerator_request,
    accelerator_response,
    scale_up_port,
    tensor_descriptor,
    tensor_engine,
)
from tensor_engines import (
    DSP_ENGINE,
    STAND_IN,
    firmware_with_accidents,
)

OK = accelerator_response.STATUS_OK
CRASHED = accelerator_response.STATUS_CRASHED
#: The runtime has the first half of the host's memory, and the rest is the
#: data channels' and the event ring's.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
EVENTS_AT = CHANNELS_AT + 3 * CHANNELS_SHARE
#: Where in the host's memory the image of a long program goes, after the room
#: for a crash dump, and so many steps that it about fills what is left.
BIG_IMAGE_AT = EVENTS_AT + CHANNELS_SHARE + accelerator_dump.LENGTH_MOST
#: A step is a descriptor, and the rest of an image is less than a hundred of
#: those.
A_LOT_OF_STEPS = (
    RAM_BASE + RAM_SIZE - BIG_IMAGE_AT
) // tensor_descriptor.SIZE - 100
#: Longer than any firmware takes to do a request it is sent, or to start a
#: run.
LONG_ENOUGH = sp.ms(1)
#: How long an engine may show no sign of life before it has crashed, and the
#: most that a firmware takes to see it after that.
A_HANG = sp.ms(100)
SOON_AFTER = sp.ms(5)
#: How soon an engine's sign of life may come round to where it was.
A_BEATS_ROUND = sp.ms(200)
#: How much later than alone another user's answer may come beside a workload
#: that crashes: it may have to wait for a piece of a dump, and for what else is
#: done of a crash in one go. 💡 Each firmware has its own, since one is a script
#: and the other runs on a CPU that does ten instructions in a microsecond. What
#: was measured is in docs/models/card-crashes.md, and the bound is about twice
#: that.
SPAMS_SHARE = sp.us(100)
SPAMS_SHARE_ON_A_CPU = sp.us(400)
#: The most simulated time a test takes.
PATIENCE = sp.s(3)
#: Operations that have their engine fail, by how. Either kind of engine has
#: them under these numbers.
FAILS = {
    sp.EngineFailure.HUNG: tensor_engines.LOOP,
    sp.EngineFailure.DEAF: tensor_engines.DEAFNESS,
    # A store to where the step's first parameter says: 0, or close to it.
    sp.EngineFailure.TRAPPED: tensor_engines.STORE,
    sp.EngineFailure.NONSENSE: tensor_engines.MISCOUNT,
}
#: One that fails the first time only, and one that no engine has. ⚠️ On DSP
#: engines it is the first time on each, since each counts for itself.
FAILS_ONCE = tensor_engines.ONCE
NO_SUCH_OPERATION = 0x1FFF
#: The step at which a program of `crashing` has its engine fail.
CRASHES_AT = 2


class Rig(NamedTuple):
    """What the steps of a test have to work with: a card that is up."""

    #: Its two users' channels, 1 and 2, enabled.
    spam: ChannelHost
    eggs: ChannelHost
    #: Its event ring, enabled, or None on a card that reports no errors.
    events: EventHost | None
    #: What a debugger sees of its engines, and does to them.
    engines: EnginesAtWork
    #: 🧵 The card as it is placed on its board, and the runtime's.
    placed: object
    card: sp.Card
    platform: sp.Platform

    def peek(self, address, length):
        """What the card's CPU would read at `address`, as a debugger."""
        return self.platform.peek(address, length, via=self.placed.cpu.socket)

    def registers_of(self, engine):
        """All the registers of engine number `engine`, as `peek` has them."""
        return b"".join(
            self.peek(engine_base(engine) + register, 4)
            for register in range(0, tensor_engine.RESET + 4, 4)
        )

    def window_is_open(self):
        """Whether other cards can reach what a program here exports."""
        return bool(
            self.platform.peek32(
                PORT_BASE + scale_up_port.WINDOW_CONTROL,
                via=self.placed.cpu.socket,
            )
            & scale_up_port.WINDOW_CONTROL_ENABLED
        )

    def open_again(self):
        """Enable the channels and the event ring, after a reset."""
        for each in (self.spam, self.eggs, self.events):
            yield from each.enable()


def a_card_of(kind, firmware, engine=STAND_IN):
    """A function that runs `steps(rig)` as the host of a card of `kind`
    (card_kinds.py), once that is up, and returns what they return.

    The card has so many `engines`, each an `engine` (tensor_engines.py). It reports its `errors`, unless told not to. With `trace`, the platform
    records all that the card sends the host. 🎭 The stand-in takes some time
    over what it does: `each_takes`, over each thing."""

    def run(
        steps,
        *,
        engines=2,
        errors=True,
        each_takes=A_MICROSECOND,
        trace=False,
    ):
        returned = []
        programs = programs_of(kind, firmware, from_rom=True)
        images = programs.images()
        script = programs.script

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=RUNTIMES_MEMORY
            )
            registers = card_registers(0)
            channels = [
                ChannelHost(
                    number,
                    registers=registers,
                    memory=CHANNELS_AT + number * CHANNELS_SHARE,
                )
                for number in (1, 2)
            ]
            events = (
                EventHost(registers=registers, memory=EVENTS_AT)
                if errors
                else None
            )
            for each in (*channels, *filter(None, [events])):
                yield from each.enable()
            at_work = EnginesAtWork(board.card, board.platform)
            rig = Rig(
                *channels, events, at_work, board.card, card, board.platform
            )
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            firmware=script and taking_its_time(script, each_takes),
            boot=programs.boot,
            channels=2,
            engines=engines,
            errors=errors,
            trace=trace,
            **engines_that_fail(engine),
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        if engine is DSP_ENGINE:
            board.card.load_engine_firmware(firmware_with_accidents())
        board.platform.run_until(lambda: bool(returned), timeout=PATIENCE)
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


def failing_as(failure):
    """An operation that has its engine fail as `failure` says."""
    return lambda operands, parameters: failure


#: 🎭 What the engines here can do, and how they fail.
OPERATIONS_THAT_FAIL_TOO = {
    **tensor_operations.OPERATIONS,
    **{number: failing_as(failure) for failure, number in FAILS.items()},
}


def engines_that_fail(engine):
    """What to tell the board, for a card whose engines are each an `engine`
    and can fail."""
    if engine is DSP_ENGINE:
        return {"engines_are_dsps": True}
    return {
        "operations": {
            **OPERATIONS_THAT_FAIL_TOO,
            FAILS_ONCE: crashing_the_first_time(),
        }
    }


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def crashing(
    failure=sp.EngineFailure.TRAPPED, *, operation=None, exports=False
):
    """The image of a program that has its engine fail at step `CRASHES_AT`,
    or that has `operation` there. If it `exports`, other cards can reach some
    of its memory."""
    program = sp.Program()
    if exports:
        program.export(FLOAT)
    x = program.input(FLOAT)
    for _ in range(CRASHES_AT):
        program.step(tensor_operations.RELU, [x], x)
    program.step(operation or FAILS[failure], [x], x)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    return program.image()


def activated(channel, image, *, id_=1):
    """Load `image` on `channel` and activate it, as request `id_` and the
    next. Returns the answer to the second."""
    program = yield from channel.load(image, id_=id_)
    answer = yield from channel.activate(program.handle, id_=id_ + 1)
    assert answer.status == OK
    return answer


def load_a_big_one(channel, image, *, id_):
    """Load `image`, which a channel's own buffer has no room for. Returns the
    handle."""
    yield sp.write(BIG_IMAGE_AT, image)
    response = yield from channel.ask(
        Request(
            opcode=accelerator_request.OPCODE_LOAD,
            id=id_,
            from_host=HostBuffer(BIG_IMAGE_AT, len(image)),
        )
    )
    assert response.status == OK
    return response.handle


def engine_of(answer):
    """The number of the engine that the `answer` to an ACTIVATE gives."""
    return answer.engines.bit_length() - 1


def until_it_crashes(channel, id_, failure):
    """Wait for the answer to run `id_` of a program of `crashing`, and
    return it. An engine that is deaf is found out by an ABORT."""
    if failure is sp.EngineFailure.DEAF:
        yield sp.wait(LONG_ENOUGH)
        yield from channel.abort(id_)
    response = yield from channel.next_response()
    assert response.id == id_
    return response


def crashed(channel, failure=sp.EngineFailure.TRAPPED, *, id_=1):
    """Have a workload on `channel` that has crashed, as `failure` says: its
    requests are `id_` and the two after that. Returns the answer to its
    ACTIVATE."""
    activation = yield from activated(channel, crashing(failure), id_=id_)
    yield from channel.start(activation.handle, a_float(1), id_=id_ + 2)
    response = yield from until_it_crashes(channel, id_ + 2, failure)
    assert response.status == CRASHED
    return activation


def adds_one(channel, handle, *, id_):
    """Whether a run of `handle`, a program of `adding(1)`, is done right."""
    yield from channel.start(handle, a_float(0.5), id_=id_)
    response = yield from channel.next_response()
    assert (response.id, response.status) == (id_, OK)
    return (yield from channel.output(FLOAT)) == a_float(1.5)


def crashing_the_first_time(failure=sp.EngineFailure.TRAPPED):
    """An operation that has its engine fail once, and then is a copy."""
    times = itertools.count()

    def operation(operands, parameters):
        if next(times) == 0:
            return failure
        return bytes(operands[0])

    return operation


def crash_again(rig, activation, *, id_):
    """Restart spam's `activation` of a program of `crashing`, and run it, as
    request `id_` and the next. Returns the ID of the request after those."""
    again = yield from rig.spam.activate(activation.handle, id_=id_)
    assert again.status == OK
    yield from rig.spam.start(activation.handle, a_float(1), id_=id_ + 1)
    assert (yield from rig.spam.next_response()).status == CRASHED
    return id_ + 2


class SpamThatCrashes:
    """A workload of spam's that crashes at every run, and is restarted and
    run again each time."""

    def __init__(self, rig, *, is_beside_a_run=lambda: False):
        self._rig = rig
        self._is_beside_a_run = is_beside_a_run
        self._ids = itertools.count(3)
        self.crashes = 0
        #: How many of them had a dump, and how many came while
        #: another user's run was under way, if the test says when one is.
        self.dumps = 0
        self.beside_a_run = 0

    def start(self):
        """Have the first run sent."""
        self._activation = yield from activated(self._rig.spam, crashing())
        yield from self._run()

    def go_on(self):
        """If the run has crashed, take its dump, restart it and run it."""
        for response in (yield from self._rig.spam.take_responses()):
            if response.status == OK:
                continue
            assert response.status == CRASHED
            self.crashes += 1
            self.beside_a_run += self._is_beside_a_run()
            [record] = yield from self._rig.events.take_records()
            self.dumps += record.dump != 0
            again = Request(
                opcode=accelerator_request.OPCODE_ACTIVATE,
                id=next(self._ids),
                handle=self._activation.handle,
            )
            yield from self._rig.spam.send(again)
            yield from self._run()

    def _run(self):
        yield from self._rig.events.give_room()
        yield from self._rig.spam.start(
            self._activation.handle, a_float(1), id_=next(self._ids)
        )


def nothing():
    """What there is to do meanwhile for a host with one user."""
    yield from ()
