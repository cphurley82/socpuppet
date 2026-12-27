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
from accelerator_mlp import (
    OUTPUT_LENGTH,
    Mlp,
    a_small_mlp,
    an_input,
    from_floats,
)
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    FRONTEND_BASE,
    MEMORY_BASE,
    MEMORY_SIZE,
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    card_registers,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.boot_image import BootImage
from socpuppet.regs import accelerator_frontend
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


def play(steps, *, card=None, cards=1, boot=from_host):
    """Plays `steps`, the host's, to their end, on a board with `cards` cards.

    A card's CPU plays `card`, or the stand-in for its firmware. Returns
    what the steps return.
    """
    returned = []

    def host():
        returned.append((yield from steps))

    board = accelerator(
        host=host,
        cards=cards,
        firmware=[card or scripted_firmware().script for _ in range(cards)],
        boot=boot,
    )
    board.platform.build()
    # The scripts take next to no simulated time, but for the few seconds
    # the runtime gives a silent card: a minute ends a boot that is stuck.
    board.platform.run_until(lambda: bool(returned), timeout=sp.s(60))
    assert returned, "The host's script did not get to its end."
    return returned[0]


class ACpuWithAWatchdog:
    """🎭 A card's CPU, played by the stand-in for its firmware, which starts
    again from its ROM when it is bitten. Nothing else of the card is
    reset, as nothing is when a real watchdog bites."""

    def __init__(self):
        self._bitten = False

    def is_bitten_as_it_next_wakes(self):
        self._bitten = True

    def bitten(self):
        """The host's steps that wake it to be bitten, with a doorbell that
        says nothing new, and wait until it is back in its ROM."""
        self.is_bitten_as_it_next_wakes()
        tail = yield from register("REQUEST_TAIL")
        yield sp.write32(card_registers(0) + rings.REQUEST_TAIL, tail)
        while (yield from register("BOOT_STAGE")) != rings.BOOT_STAGE_ROM:
            # Any time at all lets the card's script have its turn.
            yield sp.wait(sp.ns(1))

    def script(self):
        steps = scripted_firmware().script()
        operation = next(steps)
        while not self._bitten:
            operation = steps.send((yield operation))
        self._bitten = False
        yield from scripted_firmware().script()


def silent_after(stage):
    """A script for a card's CPU: the stand-in's, until it has said it is at
    `stage`, and no more. With None, it says nothing at all."""

    def script():
        if stage is not None:
            yield from until_it_says(stage)
        yield from ()

    return script


def starting_again_after(stage):
    """A script for a card's CPU that starts again by itself, once, as one
    its watchdog has bitten does: when it has said it is at `stage`."""

    def script():
        yield from until_it_says(stage)
        yield from scripted_firmware().script()

    return script


def until_it_says(stage):
    """The stand-in's steps, up to the one that says it is at `stage`."""
    saying_it = sp.write32(
        FRONTEND_BASE + accelerator_frontend.BOOT_STAGE, stage
    )
    steps = scripted_firmware().script()
    operation = next(steps)
    while operation != saying_it:
        operation = steps.send((yield operation))
    yield saying_it


def reset_after_the_offer(steps):
    """`steps`, a host's, with a reset of the card by someone else as soon
    as they have offered it a loader."""
    offering = card_registers(0) + rings.LOADER_LENGTH
    operation = next(steps)
    while operation.operands[:1] != (offering,):
        operation = steps.send((yield operation))
    yield operation
    yield from reset_through_its_register(card_registers(0))
    return (yield from steps)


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


class TestWhenTheHostHasNoRoomForAnImage:
    def test_the_error_says_how_much_was_wanted(self):
        memory_size = 2048
        loader = bytes(memory_size)

        def steps():
            with pytest.raises(MemoryError, match=f"{len(loader)} bytes"):
                yield from bring_up_the_card(
                    images=scripted_images()._replace(loader=loader),
                    memory_size=memory_size,
                )

        play(steps())


class TestWhenTheHostBringsUpACardThatBootsItself:
    def test_it_needs_no_images_and_the_card_has_no_boot_log(self):
        def steps():
            card = yield from bring_up_the_card()
            return card.boot_log

        assert play(steps(), boot=None) == ""


class TestWhenTheHostBringsUpFourCardsThatBootFromIt:
    def test_each_boots_and_runs_a_program_of_its_own_as_numpy_does(self):
        mlps = [Mlp(seed=number) for number in range(4)]
        x = an_input(seed=99)

        def steps():
            cards = yield from bring_up_the_cards(images=scripted_images())
            outputs = []
            for card, mlp in zip(cards, mlps, strict=True):
                outputs.append((yield from the_answer_of(card, mlp, x)))
            return outputs

        outputs = play(steps(), cards=4)

        for output, mlp in zip(outputs, mlps, strict=True):
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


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


class TestWhenTheCardSaysNothingMoreInTheMiddleOfItsBoot:
    @pytest.mark.parametrize(
        ("last_word", "stage"),
        [
            (None, rings.BOOT_STAGE_STARTING),
            (rings.BOOT_STAGE_ROM, rings.BOOT_STAGE_ROM),
            (rings.BOOT_STAGE_LOADER, rings.BOOT_STAGE_LOADER),
        ],
        ids=["its ROM never speaks", "its ROM stops", "its loader stops"],
    )
    def test_the_error_names_the_stage_it_stopped_at(self, last_word, stage):
        def steps():
            with pytest.raises(sp.CardBootStalled) as stalled:
                yield from bring_up_the_card(images=scripted_images())
            return stalled.value

        error = play(steps(), card=silent_after(last_word))

        assert error.stage == stage


class TestWhenTheCardStartsAgainInTheMiddleOfItsBoot:
    def test_by_itself_the_error_says_so(self):
        def steps():
            with pytest.raises(sp.CardBootError, match="started again"):
                yield from bring_up_the_card(images=scripted_images())

        play(steps(), card=starting_again_after(rings.BOOT_STAGE_LOADER))

    def test_reset_by_someone_else_the_error_says_so_and_it_boots_next_time(
        self,
    ):
        def steps():
            with pytest.raises(sp.CardBootError, match="started again"):
                yield from reset_after_the_offer(
                    bring_up_the_card(images=scripted_images())
                )
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from card.identify())

        assert play(steps()).firmware_name == "socpuppet script"


class TestWhenTheHostResetsACardItHasBooted:
    def test_the_card_boots_again_and_runs_a_program_as_numpy_does(self):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            yield from card.reset()
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))


class TestWhenTheCardsCpuHasStartedAgainByItself:
    def test_a_check_refuses_a_handle_from_before(self):
        cpu = ACpuWithAWatchdog()

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            handle = yield from card.load(a_small_mlp().program.image())
            yield from cpu.bitten()
            with pytest.raises(sp.StaleHandle):
                yield from card.check(handle)

        play(steps(), card=cpu.script)

    def test_recovered_it_boots_again_and_runs_a_program_as_numpy_does(self):
        cpu = ACpuWithAWatchdog()
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            yield from cpu.bitten()
            yield from card.recover()
            return (yield from the_answer_of(card, mlp, x))

        output = play(steps(), card=cpu.script)

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_a_run_it_was_given_is_lost_and_the_wait_for_it_says_so(self):
        cpu = ACpuWithAWatchdog()

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            handle = yield from card.load(a_small_mlp().program.image())
            cpu.is_bitten_as_it_next_wakes()
            job = yield from card.execute(
                handle, an_input(seed=1), OUTPUT_LENGTH
            )
            with pytest.raises(sp.CardWasReset):
                yield from card.wait(job)

        play(steps(), card=cpu.script)
