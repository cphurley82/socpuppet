"""🐧 A card in a QEMU guest has errors, and its Linux driver sees to them.

The guest and its board are test_qemu_guest.py's. The card reports its errors
(docs/models/card-errors.md), and its driver (drivers/accel/socpuppet) says
each in the kernel's log and has the counts in sysfs
(docs/models/card-linux-driver.md). The guest runs
tools/guest/read_a_cards_errors.py, which asks the board here for something to
go wrong in the card, a scene at a time, and says what the driver made of it.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

import re
from collections import defaultdict
from functools import partial

import pytest

import socpuppet as sp
from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet.boards.accelerator_card import (
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    scripted_firmware,
)
from socpuppet.boards.boot import from_host, from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator
from socpuppet.regs import accelerator_frontend, tensor_engine
from test_qemu_guest import IMAGE, KERNEL_ARGUMENTS, REPO, booted, pytestmark
from test_qemu_guest_boots_cards import built_with_no_flash, the_files

__all__ = ["pytestmark", "the_files"]

pytestmark = [pytestmark, pytest.mark.long]

READS_A_CARDS_ERRORS = REPO / "tools" / "guest" / "read_a_cards_errors.py"
#: What the program says before the name of each scene.
OF_THE_ERRORS = "guest: errors: "
#: How many data channels the card has.
CHANNELS = 3
#: The numbers the program asks for each thing to go wrong by, which are its
#: `Ask`: these bits are what, and the byte above them tells two of the same
#: from each other.
ASKS = 0x9EED_0000
WHAT = 0xFFFF_00FF
A_CORRECTED_ERROR = ASKS + 1
A_BAD_PROGRAM = ASKS + 2
A_STORM = ASKS + 3
HOW_MANY_IN_A_STORM = 1000
#: An address in the card's memory that no program has.
NOBODYS = 0x80_0000
#: What a card runs, and who starts it.
THE_STAND_IN = "the stand-in"
ZEPHYR = "Zephyr"
ZEPHYR_FROM_HOST = "Zephyr, which the driver boots"


def a_corrected_error(card):
    card.memory_errors.inject(NOBODYS, corrected=True)
    yield from ()


def a_storm(card):
    for _ in range(HOW_MANY_IN_A_STORM):
        card.memory_errors.inject(NOBODYS, corrected=True)
        yield sp.wait(sp.us(1))


def a_bad_program(card):
    """In the program that the card ran last: in its steps."""
    steps = yield sp.read32(ENGINE_BASE + tensor_engine.LIST_ADDRESS)
    card.memory_errors.inject(steps - MEMORY_BASE, corrected=False)


DOES = {
    A_CORRECTED_ERROR: a_corrected_error,
    A_STORM: a_storm,
    A_BAD_PROGRAM: a_bad_program,
}


def as_it_is_asked(card):
    """Have things go wrong in `card` as its host asks, by its `ABORT`.

    A script for a master on the card's own bus.
    """
    last = 0
    while True:
        asked = yield sp.read32(FRONTEND_BASE + accelerator_frontend.ABORT)
        if asked != last and asked & WHAT in DOES:
            last = asked
            yield from DOES[asked & WHAT](card)
        yield sp.wait(sp.us(100))


def a_card_that_fails(cards_run, firmware, *, errors=True):
    """A guest's board, built, with a card that fails as its host asks.

    It runs `cards_run`, and has data channels. ⚠️ Zephyr's starts from its
    ROM, as a card that is reset needs.
    """
    board = guest_accelerator(
        firmware=(
            [scripted_firmware().script] if cards_run == THE_STAND_IN else None
        ),
        boot={ZEPHYR: from_rom, ZEPHYR_FROM_HOST: from_host}.get(cards_run),
        channels=CHANNELS,
        errors=errors,
    )
    saboteur = board.platform.add(
        "saboteur",
        sp.ScriptedBusMaster(partial(as_it_is_asked, board.card)),
    )
    board.platform.connect(saboteur.socket, board.card.bus.add_input())
    if cards_run == ZEPHYR_FROM_HOST:
        return built_with_no_flash(board, firmware)
    board.platform.build()
    if cards_run == ZEPHYR:
        load_firmware(
            board.platform,
            firmware(IMAGE),
            via=board.card.cpu.socket,
            rom=firmware(ROM_FOR_A_32_BIT_CPU),
        )
    return board


def the_scenes(board, *asked, files):
    """What the program said of each scene that was asked for, by its name: a
    list of lines."""
    said = booted(
        board,
        program=READS_A_CARDS_ERRORS,
        kernel_arguments=f'{KERNEL_ARGUMENTS} SCENES="{" ".join(asked)}"',
        files=files,
    )
    if f"{OF_THE_ERRORS}the end" not in said:
        pytest.fail(
            "The program did not get to its end. The guest said:\n"
            + "\n".join(said[-300:])
        )
    scenes = defaultdict(list)
    for line in said:
        if (
            line.startswith(OF_THE_ERRORS)
            and ": " in line[len(OF_THE_ERRORS) :]
        ):
            name, how = line.removeprefix(OF_THE_ERRORS).split(": ", 1)
            scenes[name].append(how)
    return scenes


@pytest.fixture(scope="class", params=[THE_STAND_IN, ZEPHYR, ZEPHYR_FROM_HOST])
def scenes(request, firmware, the_files):
    """The scenes of a card that has errors it can go on from."""
    return the_scenes(
        a_card_that_fails(request.param, firmware),
        "one_corrected",
        "a_bad_program",
        "a_bad_step",
        "a_reset",
        "a_storm",
        files=the_files,
    )


@pytest.mark.platform(scope="class")
class TestWhenACardOfTheGuestsHasAnErrorItCanGoOnFrom:
    def test_one_that_was_corrected_is_a_line_in_the_kernels_log(self, scenes):
        assert scenes["one corrected"] == [
            "error 1: MEMORY CORRECTED, at 0x800000"
        ]

    def test_it_is_counted_in_sysfs_and_told_to_a_program_that_asks(
        self, scenes
    ):
        assert scenes["one corrected, counted"] == [
            "since the reset memory corrected 1; in all memory corrected 1"
        ]

    def test_nobody_is_the_worse_for_it(self, scenes):
        assert scenes["one corrected, spam's job"] == ["right"]

    def test_one_in_a_program_is_said_to_have_hit_its_users_channel(
        self, scenes
    ):
        (line,) = scenes["a bad program"]

        assert re.fullmatch(
            r"error \d+: MEMORY CONTAINED, at 0x[0-9a-f]+, hit channel 1", line
        )

    def test_the_programs_user_is_told_and_nobody_else_is_the_worse(
        self, scenes
    ):
        assert scenes["a bad program, run again"] == [
            "spam's CardMemoryError, eggs's right, loaded again right"
        ]

    def test_an_engines_fault_names_the_step_and_the_request_it_failed(
        self, scenes
    ):
        (line,) = scenes["a bad step"]

        assert re.fullmatch(
            r"error \d+: ENGINE CONTAINED, step 0, hit channel 2, "
            r"failed request \d+",
            line,
        )

    def test_its_user_is_told_and_their_next_job_is_right(self, scenes):
        assert scenes["a bad step, eggs's run"] == [
            "AcceleratorError, then right"
        ]

    def test_a_reset_starts_the_cards_counts_again_and_not_the_drivers(
        self, scenes
    ):
        assert scenes["a reset"] == ["since the reset 0, the totals kept"]

    def test_after_a_reset_the_errors_are_logged_as_before_it(self, scenes):
        assert scenes["after a reset"] == [
            "error 1: MEMORY CORRECTED, at 0x800000"
        ]

    def test_a_storm_of_them_is_all_counted_and_does_not_flood_the_log(
        self, scenes
    ):
        assert scenes["a storm"] == [
            "all counted, a few lines, and how many more; spam's job right"
        ]


@pytest.mark.platform
class TestWhenACardOfTheGuestsDoesNotReportItsErrors:
    def test_it_has_no_counts_and_works_as_it_did(self, firmware, the_files):
        scenes = the_scenes(
            a_card_that_fails(THE_STAND_IN, firmware, errors=False),
            "unreported",
            files=the_files,
        )

        assert scenes["unreported"] == [
            "NoErrorReports, files []; spam's job right"
        ]
