"""A card's real firmware feeds its watchdog for as long as it is well.

The firmware switches the watchdog on, and feeds it from the loop that answers
requests (docs/models/card-errors.md). A bite is the end of the card, so
nothing that takes long and is no fault may look like a hang: a card that
nobody asks anything, a run that waits for another card, or one on each of the
card's engines, a program that takes long to load, and a card that its host
resets and leaves alone. ⚠️ The host's reset of a card does not reach its
watchdog, which goes on counting. What a hang comes to is in
test_accelerator_firmware_fails.py.
"""

from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import ZEPHYR, ZEPHYR_FROM_HOST, programs_of
from card_programs import (
    FLOAT,
    exporting,
    of_steps,
    waiting_for_a_word,
    waiting_for_nobody,
)
from card_watchdog import longer_than_the_watchdog_waits, watchdog_waits
from channel_host import ChannelHost, start_on_activations
from event_host import EventHost, leaving_the_errors_to_the_test
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.accelerator_card import MOST_ENGINES
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.regs import accelerator_response, accelerator_rings

pytestmark = pytest.mark.platform

MIB = 1 << 20
#: The scripted host has 1 MiB of memory, which a program of many steps does
#: not fit, so it is given more, right after, for the runtime.
MORE_RAM_BASE = RAM_BASE + RAM_SIZE
MORE_RAM_SIZE = 16 * MIB
#: An address in the firmware's own memory.
THE_FIRMWARES = 0


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    #: The runtime's card, and 🧵 the card as it is placed on its board.
    card: sp.Card
    placed: object
    #: Its errors' host, whose ring is not enabled.
    events: EventHost
    #: Its data channel's, which is not enabled either.
    channel: ChannelHost
    platform: sp.Platform


@pytest.fixture(params=[ZEPHYR, ZEPHYR_FROM_HOST])
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card that reports its errors, with
    one engine unless told. Returns which part of it the card has died of by
    then, and what the steps return."""

    def run(steps, *, engines=1):
        returned = []
        programs = programs_of(request.param, firmware, from_rom=True)

        def host():
            card = yield from bring_up_the_card(
                images=programs.images(),
                memory=MORE_RAM_BASE,
                memory_size=MORE_RAM_SIZE,
            )
            events = EventHost(registers=card_registers(0), memory=RAM_BASE)
            channel = ChannelHost(
                1, registers=card_registers(0), memory=events.ring.stop
            )
            result = yield from steps(
                Rig(card, board.card, events, channel, board.platform)
            )
            returned.append(((yield from events.get("FATAL")), result))

        board = accelerator(
            host=leaving_the_errors_to_the_test(host),
            boot=programs.boot,
            channels=1,
            engines=engines,
            errors=True,
            memory_size=64 * MIB,
        )
        more_ram = board.platform.add("more_ram", sp.Memory(size=MORE_RAM_SIZE))
        board.host.bus.map(more_ram.socket, base=MORE_RAM_BASE)
        board.platform.build()
        programs.load(board.platform, board.card)
        # Far more than any of these takes, and it still ends a run that
        # would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(20))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


class TestACardThatIsAskedNothingForLongerThanItsWatchdogWaits:
    def test_is_well(self, on_a_card):
        def steps(rig):
            yield sp.wait(longer_than_the_watchdog_waits())

        died_of, _ = on_a_card(steps)

        assert died_of == accelerator_rings.FATAL_NONE


class TestARunThatWaitsLongerThanTheWatchdogDoes:
    def test_goes_on_until_its_host_stops_it(self, on_a_card):
        def steps(rig):
            handle = yield from rig.card.load(waiting_for_nobody())
            job = yield from rig.card.execute(handle, bytes(16), 16)
            yield sp.wait(longer_than_the_watchdog_waits())
            yield from rig.card.abort(job)
            with pytest.raises(sp.AcceleratorError) as stopped:
                yield from rig.card.wait(job)
            return stopped.value.status

        died_of, status = on_a_card(steps)

        assert died_of == accelerator_rings.FATAL_NONE
        assert status == accelerator_response.STATUS_ABORTED


class TestARunOnEachEngineThatWaitsLongerThanTheWatchdogDoes:
    def test_goes_on_until_its_host_stops_it(self, on_a_card):
        def steps(rig):
            yield from rig.channel.enable()
            runs = yield from start_on_activations(
                rig.channel, MOST_ENGINES, waiting_for_a_word(1), bytes(FLOAT)
            )
            yield sp.wait(longer_than_the_watchdog_waits())
            too_early = yield from rig.channel.take_responses()
            yield from rig.channel.abort(runs[-1])
            stopped = []
            while len(stopped) < len(runs):
                stopped += yield from rig.channel.take_responses()
                yield sp.wait(sp.us(1))
            return runs, too_early, stopped

        died_of, (runs, too_early, stopped) = on_a_card(
            steps, engines=MOST_ENGINES
        )

        assert died_of == accelerator_rings.FATAL_NONE
        assert too_early == []
        assert sorted((each.id, each.status) for each in stopped) == [
            (id_, accelerator_response.STATUS_ABORTED) for id_ in runs
        ]


class TestAProgramThatTakesLongerToLoadThanTheWatchdogWaits:
    @pytest.mark.parametrize("why", ["what it exports", "its steps"])
    def test_is_loaded(self, on_a_card, why):
        # The card clears what a program exports, and goes through its steps.
        image = (
            exporting(48 * MIB).image()
            if why == "what it exports"
            else of_steps(100_000)
        )

        def steps(rig):
            started = rig.platform.time
            yield from rig.card.load(image)
            return rig.platform.time - started

        died_of, took = on_a_card(steps)

        assert died_of == accelerator_rings.FATAL_NONE
        assert took > watchdog_waits(), "This program is too small to ask."


class TestACardThatItsHostResetsAndLeavesAlone:
    # The host of one that it boots takes its time to offer it a loader.
    def test_is_well(self, on_a_card):
        def steps(rig):
            yield from reset_through_its_register(card_registers(0))
            yield sp.wait(longer_than_the_watchdog_waits())

        died_of, _ = on_a_card(steps)

        assert died_of == accelerator_rings.FATAL_NONE

    # A card that boots from its host takes some 50 ms to, which is more than
    # the 0.03 of a second that is left in the second of these.
    @pytest.mark.parametrize(
        "periods",
        [
            pytest.param(3, id="for longer than the watchdog waits"),
            pytest.param(0.97, id="until just before the watchdog bites"),
        ],
    )
    def test_is_well_though_it_was_dead_for_long(self, on_a_card, periods):
        def steps(rig):
            rig.placed.memory_errors.inject(THE_FIRMWARES, corrected=False)
            yield from rig.events.wait_until_it_dies()
            yield sp.wait(int(periods * watchdog_waits()))
            yield from rig.card.reset()
            yield sp.wait(longer_than_the_watchdog_waits())

        died_of, _ = on_a_card(steps)

        assert died_of == accelerator_rings.FATAL_NONE
