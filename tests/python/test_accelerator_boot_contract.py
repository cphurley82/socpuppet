"""How a card with no flash boots from its host: the contract, from both sides.

What a host and a card's ROM and loader can count on of the frontend's boot
registers (docs/models/accelerator-frontend.md). 🎭 A script plays the host
(flashless_card.py), and the stand-in for the card's firmware the card: its
ROM, its loader and then its firmware.
"""

import itertools
from typing import Any, NamedTuple

import pytest

import socpuppet as sp
from flashless_card import (
    DMA,
    FIRMWARE,
    FIRMWARE_RUNS_AT,
    FRONTEND,
    LOADER_RUNS_AT,
    LOG_AT,
    MEMORY_BASE,
    MEMORY_SIZE,
    NOWHERE,
    PORT,
    Ask,
    HostThatBootsTheCard,
    Offer,
    a_card_and_its_host,
)
from socpuppet.accelerator_firmware import AcceleratorFirmware
from socpuppet.boot_image import BootImage
from socpuppet.regs import accelerator_rings, boot_image_header

pytestmark = pytest.mark.platform

ROM = accelerator_rings.BOOT_STAGE_ROM
LOADER = accelerator_rings.BOOT_STAGE_LOADER
RUNNING = accelerator_rings.BOOT_STAGE_FIRMWARE
LOADER_ACCEPTED = accelerator_rings.LOADER_RESULT_ACCEPTED


def an_image(payload, *, at, xlen=32):
    """A boot image of `payload`, to be loaded at `at`."""
    return BootImage(
        name="spam", xlen=xlen, load_address=at, entry=at, payload=payload
    ).to_bytes()


def damaged(image):
    """`image`, with a bit of its last byte turned over."""
    return image[:-1] + bytes([image[-1] ^ 1])


#: Where the card has no tensor engine, no log of its memory's errors, and
#: nothing else.
NO_ENGINE = 0x1003_0000
NO_MEMORY_ERRORS = 0x1006_0000
A_LOADER = b"a loader's instructions"
#: The most a loader asks for at once. The firmware is two of it and a bit.
A_PAGE = 4096
THE_FIRMWARE = b"the firmware's instructions, " * 300
GOOD_LOADER = an_image(A_LOADER, at=LOADER_RUNS_AT)
GOOD_FIRMWARE = an_image(THE_FIRMWARE, at=FIRMWARE_RUNS_AT)


def the_stand_in():
    """🎭 The stand-in for the card's firmware, on the card of
    flashless_card.py, which has no tensor engine: it runs no program, and
    reports no errors."""
    return AcceleratorFirmware(
        frontend=FRONTEND,
        dma=DMA,
        engines=[NO_ENGINE],
        port=PORT,
        memory=MEMORY_BASE,
        memory_errors=NO_MEMORY_ERRORS,
    )


class Played(NamedTuple):
    """What came of a host's steps, and the platform they were played on."""

    returned: Any
    platform: sp.Platform
    #: The card's CPU, to look at the card's memory through.
    cpu: Any


def play(steps, **options):
    """Plays `steps`, the host's, to their end, opposite the stand-in."""
    returned = []

    def script():
        returned.append((yield from steps))

    platform, cpu = a_card_and_its_host(
        script, the_stand_in().script, **options
    )
    # The scripts take next to no simulated time. A millisecond is far more,
    # and still ends a boot that is stuck.
    platform.run_until(lambda: bool(returned), timeout=sp.ms(1))
    assert returned, "The host's script did not get to its end."
    return Played(returned[0], platform, cpu)


def a_host(*, offers=None, firmware=GOOD_FIRMWARE, **options):
    """A host with a good loader to offer, unless told, and the firmware."""
    return HostThatBootsTheCard(
        offers=[Offer(GOOD_LOADER)] if offers is None else offers,
        images={} if firmware is None else {FIRMWARE: firmware},
        **options,
    )


class TestWhenTheHostHasWhatTheCardNeeds:
    def test_the_card_goes_through_its_rom_and_its_loader_to_its_firmware(
        self,
    ):
        host = a_host()

        play(host.boot())

        assert host.stages == [ROM, LOADER, RUNNING]

    def test_the_loader_and_the_firmware_are_in_the_cards_memory(self):
        _, platform, cpu = play(a_host().boot())

        for at, program in (
            (LOADER_RUNS_AT, A_LOADER),
            (FIRMWARE_RUNS_AT, THE_FIRMWARE),
        ):
            assert platform.peek(at, len(program), via=cpu.socket) == program

    def test_the_loader_asks_for_the_header_and_then_a_page_at_a_time(self):
        host = a_host()

        play(host.boot())

        # A piece ends where a page of the image does, as the real loader's
        # do: a driver can say where one page of a file is in its memory.
        size = len(GOOD_FIRMWARE)
        ends = [0, boot_image_header.SIZE, A_PAGE, 2 * A_PAGE, size]
        assert host.asks == [
            *(
                Ask(
                    accelerator_rings.IMAGE_ASK_READ,
                    FIRMWARE,
                    offset=start,
                    length=end - start,
                )
                for start, end in itertools.pairwise(ends)
            ),
            Ask(accelerator_rings.IMAGE_ASK_END, FIRMWARE),
            Ask(accelerator_rings.IMAGE_ASK_DONE),
        ]

    def test_the_host_reads_that_both_images_were_accepted(self):
        host = a_host()

        play(host.boot())

        assert host.loader_results == [LOADER_ACCEPTED]
        assert host.image_results == {
            FIRMWARE: accelerator_rings.IMAGE_RESULT_ACCEPTED
        }

    def test_the_host_has_a_line_from_the_rom_and_then_one_from_the_loader(
        self,
    ):
        host = a_host()

        play(host.boot())

        assert [line.split(":")[0] for line in host.log.splitlines()] == [
            "rom",
            "loader",
        ]

    def test_the_firmware_takes_the_host_enabling_the_card(self):
        host = a_host()

        def steps():
            yield from host.boot()
            yield from host.enable()
            return (yield from host.get("STATUS"))

        status = play(steps()).returned

        assert status == accelerator_rings.STATUS_READY


class TestWhenTheHostHasLessRoomForTheLogThanTheCardHasToSay:
    @pytest.mark.parametrize("room", [0, 10])
    def test_the_card_writes_what_there_is_room_for_and_boots(self, room):
        host = a_host(log_size=room)

        def steps():
            yield from host.boot()
            return (yield sp.read(LOG_AT + room, 4))

        after_the_log = play(steps()).returned

        assert len(host.log) == room
        assert after_the_log == bytes(4)
        assert host.stages == [ROM, LOADER, RUNNING]


class TestWhenTheRomRefusesALoader:
    @pytest.mark.parametrize(
        ("bad", "reason"),
        [
            pytest.param(
                Offer(b"spam" * 100),
                accelerator_rings.LOADER_RESULT_NOT_AN_IMAGE,
                id="not an image",
            ),
            pytest.param(
                Offer(an_image(A_LOADER, at=LOADER_RUNS_AT, xlen=64)),
                accelerator_rings.LOADER_RESULT_WRONG_WIDTH,
                id="for a 64-bit CPU",
            ),
            pytest.param(
                Offer(damaged(GOOD_LOADER)),
                accelerator_rings.LOADER_RESULT_BAD_CRC,
                id="damaged",
            ),
            pytest.param(
                Offer(an_image(A_LOADER, at=MEMORY_BASE + MEMORY_SIZE - 1)),
                accelerator_rings.LOADER_RESULT_TOO_BIG,
                id="too big for where it goes",
            ),
            pytest.param(
                Offer(GOOD_LOADER[:-1]),
                accelerator_rings.LOADER_RESULT_CUT_SHORT,
                id="cut short",
            ),
            pytest.param(
                Offer(GOOD_LOADER, said_to_be_at=NOWHERE),
                accelerator_rings.LOADER_RESULT_HOST_MEMORY,
                id="where the host has no memory",
            ),
        ],
    )
    def test_the_host_reads_why_and_the_next_one_it_offers_boots_the_card(
        self, bad, reason
    ):
        host = a_host(offers=[bad, Offer(GOOD_LOADER)])

        play(host.boot())

        assert host.loader_results == [reason, LOADER_ACCEPTED]
        assert host.stages == [ROM, LOADER, RUNNING]

    def test_its_line_has_where_the_hosts_memory_could_not_be_read(self):
        nowhere = Offer(GOOD_LOADER, said_to_be_at=NOWHERE)
        host = a_host(offers=[nowhere, Offer(GOOD_LOADER)])

        play(host.boot())

        assert host.log.startswith(
            "rom: the host's memory could not be read at "
            f"{NOWHERE >> 32:#x}_{NOWHERE & 0xFFFF_FFFF:08x}\n"
        )


class TestWhenTheLoaderCannotHaveTheFirmware:
    @pytest.mark.parametrize(
        ("firmware", "reason"),
        [
            pytest.param(
                None,
                accelerator_rings.IMAGE_RESULT_MISSING,
                id="the host has none",
            ),
            pytest.param(
                damaged(GOOD_FIRMWARE),
                accelerator_rings.IMAGE_RESULT_BAD_CRC,
                id="it is damaged",
            ),
            pytest.param(
                GOOD_FIRMWARE[:-1],
                accelerator_rings.IMAGE_RESULT_CUT_SHORT,
                id="it is cut short",
            ),
        ],
    )
    def test_the_host_reads_which_image_and_why_and_no_firmware_runs(
        self, firmware, reason
    ):
        host = a_host(firmware=firmware)

        play(host.boot())

        assert host.image_results == {FIRMWARE: reason}
        assert host.stages == [ROM, LOADER]


class TestWhenTheHostResetsTheCardInTheMiddleOfItsBoot:
    def test_the_card_starts_again_with_its_ask_and_its_log_forgotten(self):
        host = a_host()

        def steps():
            yield from until_the_loader_asks(host)
            yield from host.reset_the_card()
            after = {}
            for register in ("BOOT_STAGE", "IMAGE_ASK", "BOOT_LOG_LENGTH"):
                after[register] = yield from host.get(register)
            return after

        assert play(steps()).returned == {
            "BOOT_STAGE": accelerator_rings.BOOT_STAGE_STARTING,
            "IMAGE_ASK": accelerator_rings.IMAGE_ASK_NOTHING,
            "BOOT_LOG_LENGTH": 0,
        }

    def test_the_host_boots_it_again_from_its_rom(self):
        first, second = a_host(), a_host()

        def steps():
            yield from until_the_loader_asks(first)
            yield from first.reset_the_card()
            yield from second.boot()

        play(steps())

        assert second.stages == [ROM, LOADER, RUNNING]


class TestWhenTheCardIsNotSaidToBootFromItsHost:
    def test_the_host_reads_that_it_boots_itself(self):
        stage = play(a_host().get("BOOT_STAGE"), boots_from_host=False).returned

        assert stage == accelerator_rings.BOOT_STAGE_BOOTS_ITSELF


def until_the_loader_asks(host):
    """The host's steps up to the first thing the loader asks, which it
    leaves unanswered."""

    def leave_it(_):
        yield from ()

    yield from host.make_ready()
    while not host.asks:
        yield from host.see_to(leave_it)
