"""🧵 The runtime boots a card with no flash whose CPU runs the real programs.

They are the ROM and the loader of firmware/accelerator_boot, and Zephyr's
application of firmware/accelerator, on the card's own CPU. What the runtime
does is test_accelerator_host_boot.py's, where 🎭 the stand-in plays all
three: here the two halves of a boot meet
(docs/models/accelerator-card.md, "A boot from the host").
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
from bad_images import bad_images
from card_with_a_cpu import ROM, an_image
from riscv_program import machine_code
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    real_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.boards.cpu_kit import SRAM_BASE
from socpuppet.regs import accelerator_rings as rings

pytestmark = pytest.mark.platform

#: A boot takes about 50 ms of the card's time, and the runtime gives a card
#: that says nothing 5 s: this ends a run that is stuck.
LONG_ENOUGH = sp.s(10)


@pytest.fixture
def images(firmware):
    """The real loader and the real firmware, for a host to give."""
    return real_images(find=firmware)


@pytest.fixture
def play(firmware):
    """Plays a host's steps to their end, on a board with `cards` cards.

    Each card has the real ROM's program in its ROM and nothing else.
    Returns what the steps return.
    """

    def run(steps, *, cards=1):
        returned = []

        def host():
            returned.append((yield from steps))

        board = accelerator(host=host, cards=cards, boot=from_host)
        board.platform.build()
        for card in board.cards:
            board.platform.load_elf(firmware(ROM), via=card.cpu.socket)
        board.platform.run_until(lambda: bool(returned), timeout=LONG_ENOUGH)
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


def the_answer_of(card, mlp, x):
    """Steps that load the network's program into the card and run it."""
    handle = yield from card.load(mlp.program.image())
    return (yield from card.run(handle, x, OUTPUT_LENGTH))


class TestWhenTheHostBringsUpACardWithTheRealImages:
    def test_the_card_runs_a_program_as_numpy_does(self, play, images):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=images)
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))

    def test_its_boot_log_has_the_roms_line_and_then_the_loaders(
        self, play, images
    ):
        def steps():
            card = yield from bring_up_the_card(images=images)
            return card.boot_log

        rom, loader = play(steps()).splitlines()

        assert rom.startswith("rom: loader_accelerator: ")
        assert loader.startswith("loader: accelerator_socpuppet_")

    def test_reset_it_boots_again_and_runs_a_program_as_numpy_does(
        self, play, images
    ):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=images)
            handle = yield from card.load(mlp.program.image())
            yield from card.reset()
            with pytest.raises(sp.StaleHandle):
                yield from card.check(handle)
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))


class TestWhenTheHostBringsUpFourCardsWithTheRealImages:
    def test_each_boots_and_runs_a_program_of_its_own_as_numpy_does(
        self, play, images
    ):
        mlps = [Mlp(seed=number) for number in range(4)]
        x = an_input(seed=99)

        def steps():
            cards = yield from bring_up_the_cards(images=images)
            outputs = []
            for card, mlp in zip(cards, mlps, strict=True):
                outputs.append((yield from the_answer_of(card, mlp, x)))
            return outputs

        outputs = play(steps(), cards=4)

        for output, mlp in zip(outputs, mlps, strict=True):
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


class TestWhenTheRealProgramsRefuseAnImage:
    @pytest.mark.parametrize(
        ("which", "image", "reason", "said"), bad_images(at=SRAM_BASE)
    )
    def test_the_error_says_which_and_why_and_ends_with_their_words(
        self, which, image, reason, said, play, images
    ):
        def steps():
            with pytest.raises(sp.CardBootRefused) as refusal:
                yield from bring_up_the_card(
                    images=images._replace(**{which: image})
                )
            return refusal.value

        refusal = play(steps())

        assert (refusal.image, refusal.reason) == (which, reason)
        assert refusal.boot_log.endswith(said)
        assert str(refusal).endswith(refusal.boot_log)

    def test_brought_up_again_with_a_good_image_the_card_boots(
        self, play, images
    ):
        def steps():
            with pytest.raises(sp.CardBootRefused):
                yield from bring_up_the_card(
                    images=images._replace(firmware=None)
                )
            card = yield from bring_up_the_card(images=images)
            return (yield from card.identify())

        assert play(steps()).firmware_name == "socpuppet zephyr"


class TestWhenTheLoaderTrapsAsItStarts:
    def test_the_error_names_the_roms_stage_and_ends_with_the_trap(
        self, play, images
    ):
        # Four bytes of zeros, which no CPU has an instruction for.
        loader = an_image(machine_code([0]))

        def steps():
            with pytest.raises(sp.CardBootStalled) as stalled:
                yield from bring_up_the_card(
                    images=images._replace(loader=loader)
                )
            return stalled.value

        stalled = play(steps())

        assert stalled.stage == rings.BOOT_STAGE_ROM
        assert stalled.boot_log.endswith(
            "\nrom: stopped by a trap: mcause 0x2, "
            f"mepc {SRAM_BASE:#x}, mtval 0x0\n"
        )
