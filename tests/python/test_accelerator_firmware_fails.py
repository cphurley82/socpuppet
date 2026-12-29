"""What a host sees of a card whose real firmware has failed.

The card's contract cannot ask this of a firmware it knows nothing of
(docs/models/card-errors.md): it would have to have a bug. This one is the
Zephyr application in firmware/accelerator, whose functions have names, so 🧵
Python gives it one: once the card is up, the instructions of the function
that a test names, which has not been called yet, are changed in the card's
memory.
"""

from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import ZEPHYR, ZEPHYR_FROM_HOST, programs_of
from card_watchdog import longer_than_the_watchdog_waits
from card_with_a_cpu import FIRMWARE, FIRST_WORDS
from channel_host import ChannelHost
from elf_files import symbol_in
from event_host import EventHost, leaving_the_errors_to_the_test
from riscv_program import SPIN, machine_code
from socpuppet.accelerator_messages import Event
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.accelerator_card import MEMORY_SIZE
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import accelerator_event, accelerator_rings

pytestmark = pytest.mark.platform

MEMORY = accelerator_event.SOURCE_MEMORY
FIRMWARES = accelerator_event.SOURCE_FIRMWARE
CORRECTED = accelerator_event.SEVERITY_CORRECTED
FATAL = accelerator_event.SEVERITY_FATAL
#: What the firmware does when its host disables a data channel, and no
#: sooner.
LETS_GO_OF_A_CHANNEL = "programs_forget"
#: The first thing it does to report an error, and the last thing it does of
#: the error's record.
COUNTS_AN_ERROR = "accelerator_frontend_report"
HANDS_A_RECORD_OVER = "accelerator_frontend_set_event_tail"
#: RISC-V keeps this one for an instruction there is not.
CRASH = bytes(4)
HANG = machine_code([SPIN])
#: How the firmware numbers a crash of that kind (docs/models/card-errors.md).
CPU_EXCEPTION = 1
STACK_OVERFLOW = 3
#: What Zephyr says of a crash, of any kind, before the registers.
A_CRASH = "ZEPHYR FATAL ERROR"
#: Far more than the firmware has to say of any of these, in letters.
A_LOT_TO_SAY = 20_000
#: The stack of the thread that answers the host's requests.
ITS_STACK = "z_main_stack"
#: Addresses in the firmware's own memory, and in memory no program has.
THE_FIRMWARES = 0
NOBODYS = MEMORY_SIZE - 16


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    #: Its errors' host, whose ring is enabled, and its data channel's, which
    #: is too.
    events: EventHost
    channel: ChannelHost
    #: 🧵 The card, as it is placed on its board.
    placed: object

    def what_it_died_of(self):
        return (
            (yield from self.events.get("FATAL")),
            (yield from self.events.get("FATAL_WHERE")),
        )


@pytest.fixture(params=[ZEPHYR, ZEPHYR_FROM_HOST])
def on_a_card_with_a_bug(request, firmware):
    """Runs `steps(rig)` as the host of a card whose firmware has `bug`, some
    instructions, where its function `function` starts, or some bytes where
    any other thing of its does. The card reports its `errors`, and its event
    ring is enabled, unless told. Returns what the steps return, and all that
    the firmware has said on its console."""

    def run(steps, *, function, bug, errors=True):
        returned = []
        # From its ROM, so that a bite starts it as power-on does.
        programs = programs_of(request.param, firmware, from_rom=True)
        at = symbol_in(firmware(FIRMWARE), function)

        def host():
            yield from bring_up_the_card(
                images=programs.images(), memory_size=RAM_SIZE // 2
            )
            free = RAM_BASE + RAM_SIZE // 2
            events = EventHost(registers=card_registers(0), memory=free)
            channel = ChannelHost(
                1, registers=card_registers(0), memory=events.ring.stop
            )
            if errors:
                yield from events.enable()
            yield from channel.enable()
            board.platform.poke(at, bug, via=board.card.cpu.socket)
            returned.append(
                (yield from steps(Rig(events, channel, board.card)))
            )

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            boot=programs.boot,
            channels=1,
            errors=errors,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        console = board.card.cpu_kit.uart

        def is_over():
            return bool(returned) or len(console.output) > A_LOT_TO_SAY

        # Far more than any of these takes, and it still ends a run that
        # would never finish. ⚠️ Firmware that crashes over and over says so
        # each time: left alone it fills the machine's memory.
        board.platform.run_until(is_over, timeout=sp.s(10))
        said = console.output
        if len(said) > A_LOT_TO_SAY:
            pytest.fail(f"The firmware does not stop talking: {said[-400:]!r}")
        assert returned, "The host's script did not get to its end."
        return returned[0], said

    return run


class TestFirmwareThatCrashes:
    def test_says_which_kind_of_crash_the_card_died_of(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            yield from rig.channel.start_to_disable()
            records = yield from rig.events.next_records()
            return records, (yield from rig.what_it_died_of())

        (records, died_of), _ = on_a_card_with_a_bug(
            steps, function=LETS_GO_OF_A_CHANNEL, bug=CRASH
        )

        assert records == [Event(1, FIRMWARES, FATAL, where=CPU_EXCEPTION)]
        assert died_of == (accelerator_rings.FATAL_FIRMWARE, CPU_EXCEPTION)

    def test_says_so_once_on_its_console_on_a_card_that_reports_no_errors(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            yield from rig.channel.start_to_disable()
            # Time for a second crash, if the first led to one.
            yield sp.wait(sp.ms(20))

        _, console = on_a_card_with_a_bug(
            steps, function=LETS_GO_OF_A_CHANNEL, bug=CRASH, errors=False
        )

        assert console.count(A_CRASH) == 1


class TestFirmwareThatOverflowsItsStack:
    def test_says_that_the_card_died_of_that(self, on_a_card_with_a_bug):
        def steps(rig):
            yield sp.wait(longer_than_the_watchdog_waits())
            return (yield from rig.what_it_died_of())

        # Zephyr keeps a word at the far end of each stack, and looks whether
        # it is still there.
        died_of, _ = on_a_card_with_a_bug(
            steps, function=ITS_STACK, bug=bytes(4)
        )

        assert died_of == (accelerator_rings.FATAL_FIRMWARE, STACK_OVERFLOW)


class TestFirmwareThatCrashesAsItReportsAnError:
    def test_says_that_a_fatal_errors_record_is_lost(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            rig.placed.memory_errors.inject(THE_FIRMWARES, corrected=False)
            yield sp.wait(longer_than_the_watchdog_waits())
            return (
                (yield from rig.what_it_died_of()),
                (yield from rig.events.get("EVENTS_LOST")),
            )

        (died_of, lost), _ = on_a_card_with_a_bug(
            steps, function=HANDS_A_RECORD_OVER, bug=CRASH
        )

        assert died_of == (accelerator_rings.FATAL_MEMORY, THE_FIRMWARES)
        assert lost == 1

    def test_says_that_a_lesser_errors_record_is_lost_and_the_crashs_too(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            rig.placed.memory_errors.inject(NOBODYS, corrected=True)
            yield sp.wait(longer_than_the_watchdog_waits())
            return (
                (yield from rig.events.count(MEMORY, CORRECTED)),
                (yield from rig.events.count(FIRMWARES, FATAL)),
                (yield from rig.events.get("EVENTS_LOST")),
            )

        (corrected, crashes, lost), _ = on_a_card_with_a_bug(
            steps, function=HANDS_A_RECORD_OVER, bug=CRASH
        )

        assert (corrected, crashes) == (1, 1)
        assert lost == 2

    def test_is_left_to_its_watchdog_if_it_cannot_even_count_it(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            rig.placed.memory_errors.inject(NOBODYS, corrected=True)
            yield sp.wait(longer_than_the_watchdog_waits())
            return (yield from rig.what_it_died_of())

        died_of, _ = on_a_card_with_a_bug(
            steps, function=COUNTS_AN_ERROR, bug=CRASH
        )

        assert died_of == (accelerator_rings.FATAL_FIRMWARE, 0)


class TestFirmwareWhoseLoopIsStuck:
    # It hangs with its interrupts on: a timer would tick on as if all were
    # well.
    def test_is_bitten_by_its_watchdog_which_leaves_no_record(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            yield from rig.channel.start_to_disable()
            yield sp.wait(longer_than_the_watchdog_waits())
            return (
                (yield from rig.what_it_died_of()),
                (yield from rig.events.take_records()),
                (yield from rig.events.get("EVENTS_LOST")),
            )

        (died_of, records, lost), _ = on_a_card_with_a_bug(
            steps, function=LETS_GO_OF_A_CHANNEL, bug=HANG
        )

        assert died_of == (accelerator_rings.FATAL_FIRMWARE, 0)
        assert records == []
        assert lost == 1

    def test_does_not_go_on_when_the_bite_starts_its_cpu_again(
        self, on_a_card_with_a_bug
    ):
        def steps(rig):
            yield from rig.channel.start_to_disable()
            yield sp.wait(longer_than_the_watchdog_waits())

        _, console = on_a_card_with_a_bug(
            steps, function=LETS_GO_OF_A_CHANNEL, bug=HANG
        )

        assert len(FIRST_WORDS.findall(console)) == 1
