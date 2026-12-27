"""The loader of a card with no flash, on the card's own CPU.

The host is 🎭 a script (flashless_card.py). The ROM and the loader are the
real ones (firmware/accelerator_boot). The firmware here is a few
instructions that say a word on the card's console, padded out to more than
a page: the card's own is test_accelerator_boots_from_its_host.py's.
"""

import zlib

import pytest

import socpuppet as sp
from card_with_a_cpu import LOADER, play
from flashless_card import (
    FIRMWARE,
    NOWHERE,
    Ask,
    HostThatBootsTheCard,
    Offer,
)
from riscv_program import says
from socpuppet import boot_image
from socpuppet.boards.cpu_kit import SRAM_BASE, UART_BASE
from socpuppet.boot_image import BootImage
from socpuppet.regs import accelerator_rings, boot_image_header

pytestmark = pytest.mark.platform

READ = accelerator_rings.IMAGE_ASK_READ
A_PAGE = 4096
#: The two programs are checked a byte at a time, which at the CPU's 10 MHz
#: is a few milliseconds each. This ends a run that is stuck.
LONG_ENOUGH = sp.ms(200)


def an_image(payload, *, at=SRAM_BASE, xlen=32):
    """A boot image of `payload`, to be loaded and entered at `at`."""
    return BootImage(
        name="spam", xlen=xlen, load_address=at, entry=at, payload=payload
    ).to_bytes()


#: What the firmware here says, and the firmware: two pages and a bit.
WORD = "eggs"
A_PROGRAM = says(WORD, uart=UART_BASE).ljust(2 * A_PAGE, b"\0")
GOOD_FIRMWARE = an_image(A_PROGRAM)


@pytest.fixture
def loader(firmware):
    """The loader, as its host offers it."""
    return boot_image.wrap(firmware(LOADER))


def a_host(loader, image, **options):
    """A host with the loader, and `image` for the firmware, or none."""
    return HostThatBootsTheCard(
        offers=[Offer(loader)],
        images={} if image is None else {FIRMWARE: image},
        **options,
    )


class TestWhenTheHostHasTheFirmware:
    def test_the_loader_fetches_it_and_it_runs(self, loader, firmware):
        host = a_host(loader, GOOD_FIRMWARE)

        played = play(
            host.see_the_loader_through(), firmware, timeout=LONG_ENOUGH
        )
        played.platform.run(LONG_ENOUGH)

        assert host.stages == [
            accelerator_rings.BOOT_STAGE_ROM,
            accelerator_rings.BOOT_STAGE_LOADER,
        ]
        assert host.image_results == {
            FIRMWARE: accelerator_rings.IMAGE_RESULT_ACCEPTED
        }
        assert played.console.endswith(WORD)

    def test_the_loader_asks_for_the_header_and_then_the_rest_of_each_page(
        self, loader, firmware
    ):
        # A piece never crosses from one page of the image into the next, so
        # a host can keep the image in pages that are not side by side.
        host = a_host(loader, GOOD_FIRMWARE)

        play(host.see_the_loader_through(), firmware, timeout=LONG_ENOUGH)

        header = boot_image_header.SIZE
        assert host.asks == [
            Ask(READ, FIRMWARE, offset=0, length=header),
            Ask(READ, FIRMWARE, offset=header, length=A_PAGE - header),
            Ask(READ, FIRMWARE, offset=A_PAGE, length=A_PAGE),
            Ask(READ, FIRMWARE, offset=2 * A_PAGE, length=header),
            Ask(accelerator_rings.IMAGE_ASK_END, FIRMWARE),
            Ask(accelerator_rings.IMAGE_ASK_DONE),
        ]

    def test_the_host_reads_what_the_rom_said_and_then_what_the_loader_did(
        self, loader, firmware
    ):
        host = a_host(loader, GOOD_FIRMWARE)
        itself = boot_image.read(loader)

        play(host.see_the_loader_through(), firmware, timeout=LONG_ENOUGH)

        assert host.log == (
            f"rom: {itself.name}: {len(itself.payload)} bytes to "
            f"{itself.load_address:#x}, jumping to {itself.entry:#x}\n"
            f"loader: spam: {len(A_PROGRAM)} bytes to {SRAM_BASE:#x}, "
            f"jumping to {SRAM_BASE:#x}\n"
        )


def damaged(image):
    """`image`, with a bit of its last byte turned over."""
    return image[:-1] + bytes([image[-1] ^ 1])


class TestWhenTheLoaderCannotStartTheFirmware:
    @pytest.mark.parametrize(
        ("image", "reason", "sentence"),
        [
            pytest.param(
                None,
                accelerator_rings.IMAGE_RESULT_MISSING,
                "the host has no image 1",
                id="the host has none",
            ),
            pytest.param(
                b"spam" * 100,
                accelerator_rings.IMAGE_RESULT_NOT_AN_IMAGE,
                "what the host has is not an image",
                id="not an image",
            ),
            pytest.param(
                an_image(A_PROGRAM, xlen=64),
                accelerator_rings.IMAGE_RESULT_WRONG_WIDTH,
                "spam is a 64-bit image, and this is a 32-bit CPU",
                id="for a 64-bit CPU",
            ),
            pytest.param(
                damaged(GOOD_FIRMWARE),
                accelerator_rings.IMAGE_RESULT_BAD_CRC,
                "spam: bad CRC: its header says "
                f"{zlib.crc32(A_PROGRAM):#010x}, and its bytes come to "
                f"{zlib.crc32(damaged(A_PROGRAM)):#010x}",
                id="damaged",
            ),
            pytest.param(
                GOOD_FIRMWARE[:-1],
                accelerator_rings.IMAGE_RESULT_CUT_SHORT,
                "the host has less of the image than there is",
                id="cut short",
            ),
        ],
    )
    def test_the_host_reads_why_and_the_card_stays_in_its_loader(
        self, image, reason, sentence, loader, firmware
    ):
        host = a_host(loader, image)

        played = play(
            host.see_the_loader_through(), firmware, timeout=LONG_ENOUGH
        )
        played.platform.run(LONG_ENOUGH)

        assert host.image_results == {FIRMWARE: reason}
        assert host.log.endswith(f"\nloader: {sentence}\n")
        assert played.console == host.log

    def test_a_firmware_that_would_overwrite_the_loader_is_too_big(
        self, loader, firmware
    ):
        # It ends one byte into the loader, which is still running.
        itself = boot_image.read(loader).load_address
        at = itself + 1 - len(A_PROGRAM)
        host = a_host(loader, an_image(A_PROGRAM, at=at))

        play(host.see_the_loader_through(), firmware, timeout=LONG_ENOUGH)

        assert host.image_results == {
            FIRMWARE: accelerator_rings.IMAGE_RESULT_TOO_BIG
        }
        assert host.log.endswith(
            f"\nloader: spam: no room for {len(A_PROGRAM)} bytes at {at:#x}\n"
        )

    def test_bytes_the_host_says_are_where_it_has_no_memory_are_not_read(
        self, loader, firmware
    ):
        host = a_host(loader, GOOD_FIRMWARE, images_said_to_be_at=NOWHERE)

        play(host.see_the_loader_through(), firmware, timeout=LONG_ENOUGH)

        assert host.image_results == {
            FIRMWARE: accelerator_rings.IMAGE_RESULT_HOST_MEMORY
        }
        assert host.log.endswith(
            "\nloader: the host's memory could not be read at 0x1_80040000\n"
        )
