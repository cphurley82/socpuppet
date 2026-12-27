"""Images a card refuses to boot with, and what it says of each.

The card's ROM refuses a loader, and its loader a firmware. 🎭 The stand-in
that plays the two and the real programs of firmware/accelerator_boot are
held to the same list, to the letter: a host that has only the boot log to
go by reads one thing from either.
"""

import zlib

import pytest

from socpuppet.boards.accelerator_card import scripted_images
from socpuppet.boot_image import BootImage
from socpuppet.regs import accelerator_rings as rings

PAYLOAD = b"eggs"


def an_image(*, at, xlen=32):
    """A boot image with nothing wrong with it, to be loaded `at`."""
    return BootImage(
        name="spam", xlen=xlen, load_address=at, entry=at, payload=PAYLOAD
    ).to_bytes()


def damaged(image):
    """`image`, with a bit of its last byte turned over."""
    return image[:-1] + bytes([image[-1] ^ 1])


def with_a_damaged_firmware():
    """🎭 What a host has for a stand-in once its file of the card's firmware
    is damaged: a card refuses it as it boots."""
    good = scripted_images()
    return good._replace(firmware=damaged(good.firmware))


def bad_images(*, at):
    """Parameters for a test, one for each way an image can be bad: which
    image it is, the image, why it is refused, and the card's sentence.

    `at` is an address the card has room for an image at.
    """
    good = an_image(at=at)
    crcs = (zlib.crc32(PAYLOAD), zlib.crc32(damaged(PAYLOAD)))
    bad = {
        "not an image": (
            b"spam" * 100,
            rings.IMAGE_RESULT_NOT_AN_IMAGE,
            "what the host has is not an image",
        ),
        "for a 64-bit CPU": (
            an_image(at=at, xlen=64),
            rings.IMAGE_RESULT_WRONG_WIDTH,
            "spam is a 64-bit image, and this is a 32-bit CPU",
        ),
        "for where the card has no memory": (
            an_image(at=0),
            rings.IMAGE_RESULT_TOO_BIG,
            f"spam: no room for {len(PAYLOAD)} bytes at 0x0",
        ),
        "damaged": (
            damaged(good),
            rings.IMAGE_RESULT_BAD_CRC,
            f"spam: bad CRC: its header says {crcs[0]:#010x}, and its bytes "
            f"come to {crcs[1]:#010x}",
        ),
        "cut short": (
            good[:-1],
            rings.IMAGE_RESULT_CUT_SHORT,
            "the host has less of the image than there is",
        ),
    }
    said_by = {"loader": "rom", "firmware": "loader"}
    return [
        pytest.param(
            which, image, reason, f"{program}: {said}\n", id=f"{which} {name}"
        )
        for which, program in said_by.items()
        for name, (image, reason, said) in bad.items()
    ] + [
        pytest.param(
            "firmware",
            None,
            rings.IMAGE_RESULT_MISSING,
            "loader: the host has no image 1\n",
            id="no firmware",
        )
    ]
