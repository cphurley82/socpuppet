"""🧵 The runtime boots a card that has no flash, from its host.

The runtime hands the card's ROM a loader, serves the loader the card's
firmware, keeps what both of them say, and then enables the card as it
does any other (docs/models/accelerator-card.md, "A boot from the host").
Here the host is scripted, and 🎭 the stand-in for the card's firmware
plays its ROM and its loader first. What passes between the two sides is
the frontend's contract (test_accelerator_boot_contract.py).
"""

import numpy as np
import pytest

import socpuppet as sp
from accelerator_mlp import OUTPUT_LENGTH, a_small_mlp, an_input, from_floats
from socpuppet.boards.accelerator import (
    MEMORY_BASE,
    MEMORY_SIZE,
    accelerator,
    bring_up_the_card,
    card_registers,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.boot_image import BootImage
from socpuppet.regs import accelerator_rings as rings

pytestmark = pytest.mark.platform

#: Memory for the driver's rings, the images and an identity, and not for
#: the 4 KiB the runtime would give a boot log.
LESS_THAN_A_LOG = 2048


def an_image(*, xlen=32, at=MEMORY_BASE + 0x1000):
    """A boot image with nothing wrong with it, to go `at` an address the
    stand-in has room at, unless told."""
    return BootImage(
        name="spam", xlen=xlen, load_address=at, entry=at, payload=b"eggs"
    ).to_bytes()


def damaged(image):
    """`image`, with a bit of its last byte turned over."""
    return image[:-1] + bytes([image[-1] ^ 1])


def play(steps, *, boot=from_host):
    """Plays `steps`, the host's, to their end, on a board with one card.

    Returns what they return.
    """
    returned = []

    def host():
        returned.append((yield from steps))

    board = accelerator(
        host=host, firmware=scripted_firmware().script, boot=boot
    )
    board.platform.build()
    # The scripts take next to no simulated time: a second ends a boot that
    # is stuck.
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
    assert returned, "The host's script did not get to its end."
    return returned[0]


def register(name):
    """Steps that read one of the card's registers for its host, by name."""
    return (yield sp.read32(card_registers(0) + getattr(rings, name)))


def refused(images):
    """Steps that bring the card up with `images`, and return the error that
    the card refused one of them."""
    with pytest.raises(sp.CardBootRefused) as refusal:
        yield from bring_up_the_card(images=images)
    return refusal.value


def the_answer_of(card, mlp, x):
    """Steps that load the network's program into the card and run it."""
    handle = yield from card.load(mlp.program.image())
    return (yield from card.run(handle, x, OUTPUT_LENGTH))


class TestWhenTheHostBringsUpACardThatBootsFromIt:
    def test_the_card_runs_a_program_as_numpy_does(self):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))

    def test_what_its_rom_and_its_loader_said_is_the_cards_boot_log(self):
        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            return card.boot_log

        log = play(steps())

        assert [line.split(":")[0] for line in log.splitlines()] == [
            "rom",
            "loader",
        ]

    def test_the_card_has_no_room_for_a_log_once_the_host_has_it_back(self):
        # A ROM that started again by itself would write in memory the
        # runtime has since given to something else.
        def steps():
            yield from bring_up_the_card(images=scripted_images())
            return (yield from register("BOOT_LOG_SIZE"))

        assert play(steps()) == 0


class TestWhenTheHostHasNoRoomForABootLog:
    def test_the_card_boots_without_one(self):
        def steps():
            card = yield from bring_up_the_card(
                images=scripted_images(), memory_size=LESS_THAN_A_LOG
            )
            yield from card.identify()
            return card.boot_log

        assert play(steps()) == ""


class TestWhenTheHostBringsUpACardThatBootsItself:
    def test_it_needs_no_images_and_the_card_has_no_boot_log(self):
        def steps():
            card = yield from bring_up_the_card()
            return card.boot_log

        assert play(steps(), boot=None) == ""


class TestWhenTheCardRefusesAnImage:
    @pytest.mark.parametrize(
        ("change", "image", "reason"),
        [
            pytest.param(
                {"loader": b"spam" * 100},
                "loader",
                rings.LOADER_RESULT_NOT_AN_IMAGE,
                id="a loader that is no image",
            ),
            pytest.param(
                {"loader": an_image(xlen=64)},
                "loader",
                rings.LOADER_RESULT_WRONG_WIDTH,
                id="a loader for a 64-bit CPU",
            ),
            pytest.param(
                {"loader": damaged(an_image())},
                "loader",
                rings.LOADER_RESULT_BAD_CRC,
                id="a damaged loader",
            ),
            pytest.param(
                {"loader": an_image(at=MEMORY_BASE + MEMORY_SIZE - 1)},
                "loader",
                rings.LOADER_RESULT_TOO_BIG,
                id="a loader too big for where it goes",
            ),
            pytest.param(
                {"firmware": damaged(an_image())},
                "firmware",
                rings.IMAGE_RESULT_BAD_CRC,
                id="a damaged firmware",
            ),
            pytest.param(
                {"firmware": an_image()[:-1]},
                "firmware",
                rings.IMAGE_RESULT_CUT_SHORT,
                id="a firmware cut short",
            ),
            pytest.param(
                {"firmware": None},
                "firmware",
                rings.IMAGE_RESULT_MISSING,
                id="no firmware",
            ),
        ],
    )
    def test_the_error_says_which_and_why_and_has_the_cards_own_words(
        self, change, image, reason
    ):
        refusal = play(refused(scripted_images()._replace(**change)))

        assert (refusal.image, refusal.reason) == (image, reason)
        assert f"{image}: " in refusal.boot_log
        assert refusal.boot_log in str(refusal)

    def test_brought_up_again_with_good_images_the_card_boots(self):
        def steps():
            yield from refused(scripted_images()._replace(firmware=None))
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from card.identify())

        assert play(steps()).firmware_name == "socpuppet script"

    def test_the_card_is_left_with_nowhere_to_write_in_the_hosts_memory(self):
        def steps():
            yield from refused(scripted_images()._replace(firmware=None))
            return (yield from register("BOOT_LOG_SIZE"))

        assert play(steps()) == 0


class TestWhenTheHostHasNoImagesForACardThatBootsFromIt:
    def test_it_is_told_what_to_give_and_the_card_is_left_as_it_was(self):
        def steps():
            with pytest.raises(ValueError, match=r"images="):
                yield from bring_up_the_card()
            return (yield from register("BOOT_STAGE"))

        assert play(steps()) == rings.BOOT_STAGE_ROM
