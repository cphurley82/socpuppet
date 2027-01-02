"""How much of its stack the card's real firmware uses.

The thread that answers requests has two kilobytes, and the one that asks the
sensors has one. Nothing on them may have a part for each of the card's engines,
channels or programs (firmware/accelerator/README.md).
💡 A test fills the stack with a byte before the card starts, as Zephyr does
when it is asked to, and sees how much of it is as it was in the end.
"""

import pytest

import socpuppet as sp
from card_kinds import ZEPHYR, programs_of
from card_programs import FLOAT, waiting_for_a_word
from card_with_a_cpu import FIRMWARE
from channel_host import ChannelHost, start_on_activations
from crashing_cards import crashed, engines_that_fail
from elf_files import place_in
from event_host import EventHost, leaving_the_errors_to_the_test
from socpuppet.boards.accelerator import (
    MEMORY_SIZE,
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.accelerator_card import MOST_ENGINES
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import accelerator_response
from tensor_engines import STAND_IN

pytestmark = pytest.mark.platform

#: Each thread's stack, by its name in the firmware.
THE_LOOPS, THE_SENSORS = "z_main_stack", "asking_stack"
#: What is in the stack before the firmware has used any of it.
UNUSED = 0xAA
#: The lowest word of a stack is Zephyr's, to notice one that overflows.
SENTINEL_SIZE = 4
#: How much of the stack the firmware may use. The rest is for a crash in the
#: middle of what it does, which it reports from the same stack.
MOST_USED = 1 / 2
#: A byte of the card's memory that is no program's.
NOBODYS = MEMORY_SIZE - 16


def runs_that_are_stopped_after_an_error(events, channel, placed):
    """Have a run on each engine at once, have the firmware report a memory
    error while they are under way, and have the host stop them all. Returns
    their statuses."""
    yield from events.enable()
    yield from channel.enable()
    runs = yield from start_on_activations(
        channel, MOST_ENGINES, waiting_for_a_word(1), bytes(FLOAT)
    )
    placed.memory_errors.inject(NOBODYS, corrected=False)
    while not (yield from events.take_records()):
        yield sp.wait(sp.us(1))
    yield from channel.abort(runs[-1])
    return (yield from statuses_of(runs, channel))


def statuses_of(runs, channel):
    """Wait for the answer to each of `runs`, of which a ring has not room for
    all. Returns their statuses."""
    statuses = []
    while len(statuses) < len(runs):
        statuses += [
            each.status for each in (yield from channel.take_responses())
        ]
        yield sp.wait(sp.us(1))
    return statuses


def used_of(stack):
    """How many bytes of `stack`, all that is in one, were used: it is used
    from its end down."""
    above_the_sentinel = stack[SENTINEL_SIZE:]
    return len(above_the_sentinel.lstrip(bytes([UNUSED])))


@pytest.fixture
def stack_after(firmware):
    """Runs `steps(events, channel, placed)` as the host of a card with every
    engine there can be, and with sensors if it has `telemetry`. Returns what
    they return, and how much of `stack` the firmware has used by then, from 0
    to 1."""

    def run(steps, *, telemetry=False, stack=THE_LOOPS):
        programs = programs_of(ZEPHYR, firmware)
        place = place_in(firmware(FIRMWARE), stack)
        returned = []

        def host():
            yield from bring_up_the_card(memory_size=RAM_SIZE // 2)
            events = EventHost(
                registers=card_registers(0), memory=RAM_BASE + RAM_SIZE // 2
            )
            channel = ChannelHost(
                1, registers=card_registers(0), memory=events.room.stop
            )
            returned.append((yield from steps(events, channel, board.card)))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            channels=1,
            engines=MOST_ENGINES,
            errors=True,
            telemetry=telemetry,
            **engines_that_fail(STAND_IN),
        )
        cpu = board.card.cpu.socket
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.poke(place.start, bytes([UNUSED]) * len(place), via=cpu)

        board.platform.run_until(lambda: bool(returned), timeout=sp.s(1))

        assert returned, "The host's script did not get to its end."
        used = used_of(board.platform.peek(place.start, len(place), via=cpu))
        return returned[0], used / len(place)

    return run


class TestTheStackWhenAnErrorIsReportedAndARunOnEveryEngineIsStopped:
    def test_is_never_more_than_half_full(self, stack_after):
        statuses, used = stack_after(runs_that_are_stopped_after_an_error)

        assert statuses == [accelerator_response.STATUS_ABORTED] * MOST_ENGINES
        assert 0 < used <= MOST_USED


def a_crash_with_a_dump(events, channel, placed):
    """Have a workload crash its engine, with room for its dump. Returns how
    long that is."""
    yield from events.enable()
    yield from events.give_room()
    yield from channel.enable()
    yield from crashed(channel)
    [record] = yield from events.take_records()
    return record.dump


class TestTheStackWhenAnEngineCrashesAndItsDumpIsWritten:
    def test_is_never_more_than_half_full(self, stack_after):
        dump, used = stack_after(a_crash_with_a_dump)

        assert dump > 0
        assert 0 < used <= MOST_USED


def a_run_on_every_engine_that_is_stopped_by_the_heat(events, channel, placed):
    """Have a run on each engine at once, and have the card get too hot.
    Returns their statuses. A sensor falls silent after that, and has a
    fault."""
    yield from events.enable()
    yield from channel.enable()
    runs = yield from start_on_activations(
        channel, MOST_ENGINES, waiting_for_a_word(1), bytes(FLOAT)
    )
    placed.sensors.engines.celsius = 110.0
    statuses = yield from statuses_of(runs, channel)
    placed.sensors.power.answers = False
    yield from events.wait_for_errors(3)
    return statuses


class TestTheStacksWhenTheCardGetsTooHotAndASensorFallsSilent:
    @pytest.mark.parametrize("stack", [THE_LOOPS, THE_SENSORS])
    def test_are_never_more_than_half_full(self, stack_after, stack):
        statuses, used = stack_after(
            a_run_on_every_engine_that_is_stopped_by_the_heat,
            telemetry=True,
            stack=stack,
        )

        assert statuses == [accelerator_response.STATUS_TOO_HOT] * MOST_ENGINES
        assert 0 < used <= MOST_USED
