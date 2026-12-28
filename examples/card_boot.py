"""🧦 An accelerator card with no flash boots from its host, well and badly.

🎓 A card with no flash has nothing in it at power-on but the small program
in its ROM. Its host, the computer it is plugged into, hands it the rest: a
loader, and then the card's firmware, each as a boot image. This show plays
the host, brings such a card up, and prints what the card said as it booted
and what the host's software made of it.

Two things to turn:

- `--scenario`: what happens. `boot` goes well. In `damaged firmware` one
  bit of the firmware is wrong, in `not a loader` the loader is no boot
  image at all, and in `silent card` the card's ROM never says a word. In
  `reset` a card that works is reset, and has to boot again.
- `--real`: the card has a RISC-V CPU, which runs the real ROM, loader and
  Zephyr firmware. 🎭 Without it a Python script stands in for all three.

docs/labs/card-boot.md walks through this file, and
docs/models/accelerator-card.md#a-boot-from-the-host has the whole story.

Run it:                    python examples/card_boot.py

`--real` finds the programs as `socpuppet.images` finds any: in
SOCPUPPET_FIRMWARE_DIR, in build/firmware in a checkout, or else fetched
into your cache the first time. With none to be had the example says so and
counts as not run, unless SOCPUPPET_REQUIRE_FIRMWARE is set, as it is in CI,
where that is a failure.
"""

import argparse
import os
import struct
import sys
import textwrap

import numpy as np

import socpuppet as sp
from socpuppet import images
from socpuppet import tensor_operations as ops
from socpuppet.accelerator_boot import name_of
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    real_images,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import ROM_BASE, from_host

# A row of three ones times this matrix: each number of the answer is the
# sum of a column.
MATRIX = np.arange(12, dtype="<f4").reshape(3, 4)
ONES = np.ones((1, 3), dtype="<f4")
ANSWER_BYTES = 4 * 4  # four numbers of 32 bits

# What a silent card's CPU runs with --real: `wfi`, the instruction that has
# it sleep until an interrupt, and a jump back to it.
SLEEP_FOR_EVER = struct.pack("<II", 0x1050_0073, 0xFFDF_F06F)


def boot(good):
    """All is well: the card boots, and does a job."""
    card = yield from bring_up_the_card(images=good)
    show_the_boot_log(card)
    yield from ask_for_an_answer(card)


def damaged_firmware(good):
    """One bit of the firmware is wrong; then it is mended."""
    damaged = good.firmware[:-1] + bytes([good.firmware[-1] ^ 1])
    yield from fail_to_bring_up(good._replace(firmware=damaged))
    print("Mended: the same card, with the firmware as it should be.")
    yield from boot(good)


def not_a_loader(good):
    """What the host offers the ROM is 400 bytes of something else."""
    yield from fail_to_bring_up(good._replace(loader=b"spam" * 100))


def silent_card(good):
    """The images are good, and nobody asks for them.

    `show` gives this scenario a card whose ROM never says a word.
    """
    yield from fail_to_bring_up(good)


def reset(good):
    """A card that works is reset, and what it held is gone."""
    card = yield from bring_up_the_card(images=good)
    show_the_boot_log(card)
    handle = yield from ask_for_an_answer(card)

    yield from card.reset()
    print("Reset.")
    show_the_boot_log(card)
    try:
        yield from card.run(handle, ONES.tobytes(), ANSWER_BYTES)
    except sp.StaleHandle as stale:
        show_the_error("StaleHandle", stale)
    else:
        sys.exit("❌ The card took a handle from before its reset.")
    yield from ask_for_an_answer(card)


SCENARIOS = {
    "boot": boot,
    "damaged firmware": damaged_firmware,
    "not a loader": not_a_loader,
    "silent card": silent_card,
    "reset": reset,
}


def fail_to_bring_up(given):
    """Bring the card up with the images `given`, and show how it fails."""
    try:
        yield from bring_up_the_card(images=given)
    except sp.CardBootRefused as refused:
        reason = name_of(refused.reason, "IMAGE_RESULT_")
        show_the_error(
            f"CardBootRefused: image {refused.image}, reason {reason}", refused
        )
    except sp.CardBootStalled as stalled:
        stage = name_of(stalled.stage, "BOOT_STAGE_")
        show_the_error(f"CardBootStalled: stage {stage}", stalled)
    else:
        sys.exit("❌ The card booted, and should not have.")


def ask_for_an_answer(card):
    """Load a program into the card and run it. Returns its handle."""
    program = sp.Program()
    row = program.input(ONES.nbytes)
    matrix = program.constant(MATRIX)
    product = program.scratch(ANSWER_BYTES)
    program.step(ops.MATMUL, [row, matrix], product, parameters=(1, 3, 4))
    program.output(product)

    handle = yield from card.load(program.image())
    output = yield from card.run(handle, ONES.tobytes(), ANSWER_BYTES)
    answer = np.frombuffer(output, dtype="<f4")
    print(f"The card answers: {answer}")
    np.testing.assert_array_equal(answer, MATRIX.sum(axis=0))
    return handle


def show_the_boot_log(card):
    """What the card's ROM and its loader said as it last booted."""
    print("The card's boot log:")
    print(textwrap.indent(card.boot_log, "  "), end="")


def show_the_error(what, error):
    """What the host's software raised, `what` it is and what it says."""
    print(what)
    print(textwrap.indent(str(error).rstrip(), "  "))


def card_with_a_script(host, *, silent):
    """🎭 A board with a card whose CPU a Python script stands in for."""

    def says_nothing():
        yield from ()

    script = says_nothing if silent else scripted_firmware().script
    board = accelerator(host=host, firmware=script, boot=from_host)
    board.platform.build()
    return board


def card_with_a_cpu(host, *, rom, silent):
    """A board with a card that has a RISC-V CPU, and `rom` in its ROM.

    That is the one program in the card before its host has said a word:
    silicon has it from the factory.
    """
    board = accelerator(host=host, boot=from_host)
    board.platform.build()
    cpu = board.card.cpu.socket
    if silent:
        board.platform.poke(ROM_BASE, SLEEP_FOR_EVER, via=cpu)
    else:
        board.platform.load_elf(rom, via=cpu)
    return board


def show(scenario, *, good, rom=None):
    """Play the scenario on a card of its own, with `good` images to hand.

    `rom` is the real ROM's program, or None for a card with the stand-in.
    """
    done = []

    def host():
        yield from scenario(good)
        done.append(scenario)

    silent = scenario is silent_card
    if rom is None:
        board = card_with_a_script(host, silent=silent)
    else:
        board = card_with_a_cpu(host, rom=rom, silent=silent)

    # The card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(20))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")
    elapsed = board.platform.time / sp.ms(1)
    print(f"It took {elapsed:.1f} ms of simulated time.")


def the_real_programs():
    """What `show` needs for a card with a CPU: the ROM, and the images."""
    try:
        return {
            "rom": images.find("rom_accelerator.elf"),
            "good": real_images(),
        }
    except FileNotFoundError as missing:
        if os.environ.get("SOCPUPPET_REQUIRE_FIRMWARE"):
            sys.exit(str(missing))
        print(missing)
        # ctest's code for "could not be run here", which is not a failure.
        sys.exit(77)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=SCENARIOS, default="boot")
    parser.add_argument("--real", action="store_true")
    arguments = parser.parse_args()

    programs = (
        the_real_programs() if arguments.real else {"good": scripted_images()}
    )
    show(SCENARIOS[arguments.scenario], **programs)
