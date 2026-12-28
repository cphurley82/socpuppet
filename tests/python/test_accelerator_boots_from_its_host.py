"""A card with no flash, booted by its host from its ROM to an answer.

Every program on the card is the real one, on the card's own CPU: the ROM
and the loader (firmware/accelerator_boot), and the firmware, which is
Zephyr's application (firmware/accelerator). The host is 🎭 a script.
"""

import pytest

import socpuppet as sp
from accelerator_mlp import a_small_mlp
from card_with_a_cpu import LOADER, leave_it, play, sleeps
from flashless_card import (
    FIRMWARE,
    RAM_BASE,
    REGISTERS,
    HostThatBootsTheCard,
    Offer,
)
from socpuppet import boot_image
from socpuppet.accelerator_host import Card, PcieCardDriver
from socpuppet.regs import accelerator_rings

pytestmark = pytest.mark.platform

IMAGE = "accelerator_socpuppet_accelerator.elf"
ROM_STAGE = accelerator_rings.BOOT_STAGE_ROM
LOADER_STAGE = accelerator_rings.BOOT_STAGE_LOADER
FIRMWARE_STAGE = accelerator_rings.BOOT_STAGE_FIRMWARE
#: A boot takes about 50 ms of the card's time, nearly all of it spent on
#: the firmware's CRC. This ends a run that is stuck.
LONG_ENOUGH = sp.ms(500)
#: Memory of the host's, past what it boots the card with, for the rings.
RINGS_AT = RAM_BASE + 0x3_0000
RINGS_SIZE = 0x1_0000


@pytest.fixture
def a_host(firmware):
    """A maker of hosts, each with the loader and the firmware to give."""
    loader = boot_image.wrap(firmware(LOADER))
    image = boot_image.wrap(firmware(IMAGE))

    def make():
        return HostThatBootsTheCard(
            offers=[Offer(loader)], images={FIRMWARE: image}
        )

    return make


def the_card():
    """The host's steps that enable the card, once its firmware runs."""

    def interrupt(*, timeout=None):
        yield sp.wait_irq(timeout=timeout)

    driver = PcieCardDriver(
        registers=REGISTERS,
        memory=RINGS_AT,
        memory_size=RINGS_SIZE,
        interrupt=interrupt,
    )
    yield from driver.enable()
    return Card(driver)


class TestACardWithNoFlash:
    def test_boots_from_its_host_and_answers_a_request(self, a_host, firmware):
        host = a_host()

        def steps():
            yield from host.boot()
            card = yield from the_card()
            return (yield from card.identify())

        played = play(steps(), firmware, timeout=LONG_ENOUGH)

        assert host.stages == [ROM_STAGE, LOADER_STAGE, FIRMWARE_STAGE]
        assert played.returned.firmware_name == "socpuppet zephyr"

    def test_reset_while_its_loader_waits_for_an_answer_boots_again(
        self, a_host, firmware
    ):
        first, second = a_host(), a_host()

        def steps():
            yield from first.make_ready()
            while not first.asks:
                yield from first.see_to(leave_it)
            yield from first.reset_the_card()
            yield from second.boot()

        play(steps(), firmware, timeout=LONG_ENOUGH)

        assert second.stages == [ROM_STAGE, LOADER_STAGE, FIRMWARE_STAGE]

    def test_reset_while_its_firmware_runs_boots_again_and_holds_no_program(
        self, a_host, firmware
    ):
        first, second = a_host(), a_host()

        def steps():
            yield from first.boot()
            card = yield from the_card()
            yield from card.load(a_small_mlp().program.image())
            before = yield from card.identify()
            yield from first.reset_the_card()
            yield from second.boot()
            card = yield from the_card()
            return before, (yield from card.identify())

        before, after = play(
            steps(), firmware, timeout=2 * LONG_ENOUGH
        ).returned

        assert (before.programs, after.programs) == (1, 0)


@pytest.fixture
def a_host_with_no_loader():
    return HostThatBootsTheCard(offers=[], images={})


class TestACardResetWhileItsFirmwareRuns:
    # Zephyr leaves its timer set and the timer's interrupt enabled, and a
    # reset of the CPU changes neither.
    def test_sleeps_in_its_rom_until_it_is_offered_a_loader(
        self, a_host, a_host_with_no_loader, firmware
    ):
        first, second = a_host(), a_host_with_no_loader

        def steps():
            yield from first.boot()
            yield from the_card()
            yield from first.reset_the_card()
            yield from second.make_ready()
            while ROM_STAGE not in second.stages:
                yield from second.see_to(leave_it)

        played = play(steps(), firmware, timeout=LONG_ENOUGH)

        assert sleeps(played.platform)

    def test_sleeps_in_its_loader_until_it_is_answered(self, a_host, firmware):
        first, second = a_host(), a_host()

        def steps():
            yield from first.boot()
            yield from the_card()
            yield from first.reset_the_card()
            yield from second.make_ready()
            while not second.asks:
                yield from second.see_to(leave_it)

        played = play(steps(), firmware, timeout=LONG_ENOUGH)

        assert sleeps(played.platform)
