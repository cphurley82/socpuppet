"""A host that changes its mind while the card's firmware is hearing it.

The host may enable the card, disable it and enable it again at any moment,
and the firmware reads what has happened and acknowledges it in two steps,
with time between them (docs/models/accelerator-frontend.md). Whichever
moment the host picks, the card has to end as the host left it.

🎭 The stand-in for the firmware takes no time over what it does, so here it
is made to take some over each thing: `taking_its_time`. The real one, the
Zephyr application, takes some as it is.
"""

import numpy as np
import pytest

import socpuppet as sp
from accelerator_mlp import BATCH, INPUT_LENGTH, OUTPUT_LENGTH, OUTPUTS, Mlp
from card_kinds import STAND_IN, ZEPHYR, programs_of, taking_its_time
from channel_host import ChannelHost
from socpuppet.accelerator_messages import Request
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import accelerator_request

pytestmark = pytest.mark.platform

CONTROL_CHANNEL = 0
#: Longer than either firmware takes to hear all that has happened.
LONG_ENOUGH = sp.us(500)
#: The moments the host picks, from when it first enabled the card: as close
#: together as two things that the firmware does, and until it has done all
#: that the enabling asks for, for which the real one takes up to 90 µs.
MOMENTS = range(0, sp.us(150), sp.ns(10))


@pytest.fixture(params=[STAND_IN, ZEPHYR])
def a_closed_card_has(request, firmware):
    """Runs `steps(channel)` as the host of a card that is up and disabled.

    `channel` is the card's control channel. Returns what the steps return.
    The card is one of each firmware, and boots itself: by the time the steps
    start, it makes no difference how it booted.
    """

    def run(steps):
        returned = []
        programs = programs_of(request.param, firmware)
        script = programs.script

        def host():
            card = yield from bring_up_the_card(memory_size=RAM_SIZE // 2)
            yield from card.close()
            yield sp.wait(LONG_ENOUGH)
            channel = ChannelHost(
                CONTROL_CHANNEL,
                registers=card_registers(0),
                memory=RAM_BASE + RAM_SIZE // 2,
            )
            returned.append((yield from steps(channel)))

        board = accelerator(
            host=host,
            firmware=script and taking_its_time(script),
            boot=programs.boot,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(100))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


class TestWhenTheHostDisablesTheCardAndEnablesItWhileTheLastEnablingIsHeard:
    def test_the_card_is_ready_whenever_that_was(self, a_closed_card_has):
        def steps(channel):
            never_ready = []
            for moment in MOMENTS:
                yield from channel.start_to_enable()
                yield sp.wait(moment)
                is_heard = yield from channel.is_ready()
                yield from channel.start_to_disable()
                yield from channel.start_to_enable()
                if not (yield from is_ready_in_the_end(channel)):
                    never_ready.append(moment)
            # The last moment was after the firmware had heard it all.
            return never_ready, is_heard

        assert a_closed_card_has(steps) == ([], True)


class TestWhenTheHostDisablesTheCardBeforeItsEnablingIsHeard:
    def test_nothing_it_had_sent_is_answered(self, a_closed_card_has):
        def steps(channel):
            yield from channel.scribble(b"\xa5")
            yield from channel.start_to_enable()
            yield from channel.send(
                Request(opcode=accelerator_request.OPCODE_UNLOAD, id=1)
            )
            yield from channel.start_to_disable()
            yield sp.wait(LONG_ENOUGH)
            return (
                yield sp.read(channel.responses.start, len(channel.responses))
            )

        assert set(a_closed_card_has(steps)) == {0xA5}


class TestWhenAHostFindsTheCardAsAHostThatDiedLeftIt:
    """Enabled, with a program in it, and a run of it under way."""

    @pytest.mark.parametrize("kind", [STAND_IN, ZEPHYR])
    def test_its_own_program_is_loaded_and_run(self, kind, firmware):
        mlp, half = Mlp(seed=1), RAM_SIZE // 2
        data = bytes(INPUT_LENGTH)
        outputs = []

        def host():
            died = yield from bring_up_the_card(memory_size=half)
            handle = yield from died.load(mlp.program.image())
            yield from died.execute(handle, data, OUTPUT_LENGTH)

            card = yield from bring_up_the_card(
                memory=RAM_BASE + half, memory_size=half
            )
            handle = yield from card.load(mlp.program.image())
            outputs.append((yield from card.run(handle, data, OUTPUT_LENGTH)))

        programs = programs_of(kind, firmware)
        board = accelerator(
            host=host, firmware=programs.script, boot=programs.boot
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(outputs), timeout=sp.s(5))

        assert outputs, "The second host was not answered."
        answer = np.frombuffer(outputs[0], dtype="<f4").reshape(BATCH, OUTPUTS)
        np.testing.assert_allclose(answer, mlp.numpy(data), rtol=1e-5)


def is_ready_in_the_end(channel):
    """Whether the card takes requests, once its firmware has heard all that
    has happened. Then it is disabled again, and has heard that too."""
    yield sp.wait(LONG_ENOUGH)
    is_ready = yield from channel.is_ready()
    yield from channel.start_to_disable()
    yield sp.wait(LONG_ENOUGH)
    return is_ready
