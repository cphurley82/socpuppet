"""🐧 Linux in a QEMU guest boots accelerator cards that have no flash.

The guest and its board are test_qemu_guest.py's. Each card here has a CPU
of its own and boots from its host: all it is given is its ROM's program
(firmware/accelerator_boot), and the loader and Zephyr's firmware are files
in the guest's /lib/firmware, which the card's driver
(drivers/accel/socpuppet) hands it.

They run where test_qemu_guest.py's do, and need the firmware too.
"""

from __future__ import annotations

import pytest

from card_with_a_cpu import LOADER, ROM
from socpuppet import boot_image
from socpuppet.boards.boot import from_host
from socpuppet.boards.guest_accelerator import guest_accelerator
from test_qemu_guest import (
    BY_THEIR_DRIVER,
    CARDS,
    IMAGE,
    booted,
    drivers_jobs,
    pytestmark,
)

__all__ = ["pytestmark"]

#: The files the card's driver asks Linux for: the loader, and the card's
#: firmware, each a boot image.
LOADER_FILE = "lib/firmware/socpuppet/accelerator_loader.img"
FIRMWARE_FILE = "lib/firmware/socpuppet/accelerator_firmware.img"


@pytest.fixture(scope="module")
def the_files(firmware) -> dict[str, bytes]:
    """The files a guest boots its cards from."""
    return {
        LOADER_FILE: boot_image.wrap(firmware(LOADER)),
        FIRMWARE_FILE: boot_image.wrap(firmware(IMAGE)),
    }


@pytest.fixture(scope="module")
def flashless_cards(firmware):
    """A maker of boards of so many cards, each with its ROM's program."""

    def make(cards):
        board = guest_accelerator(cards=cards, boot=from_host)
        board.platform.build()
        for card in board.cards:
            board.platform.load_elf(firmware(ROM), via=card.cpu.socket)
        return board

    return make


@pytest.mark.long
@pytest.mark.platform
class TestWhenTheGuestHasFourCardsThatBootFromTheirHost:
    def test_a_program_runs_a_job_on_each_by_their_driver(
        self, flashless_cards, the_files
    ):
        said = booted(
            flashless_cards(CARDS), program=BY_THEIR_DRIVER, files=the_files
        )

        assert [
            (job["device"], job["verdict"]) for job in drivers_jobs(said)
        ] == [(f"accel{card}", "right") for card in range(CARDS)], "\n".join(
            said
        )
