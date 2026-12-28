"""🐧 Linux in a QEMU guest boots accelerator cards that have no flash.

The guest and its board are test_qemu_guest.py's. Each card here has a CPU
of its own and boots from its host: all it is given is its ROM's program
(firmware/accelerator_boot), and the loader and Zephyr's firmware are files
in the guest's /lib/firmware, which the card's driver
(drivers/accel/socpuppet) hands it.

They run where test_qemu_guest.py's do, and need the firmware too.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

import pytest

import socpuppet as sp
from bad_images import bad_images
from card_with_a_cpu import LOADER, ROM
from riscv_program import (
    BACK_ONE,
    T0,
    T1,
    WFI,
    ZERO,
    li,
    lui,
    lw,
    machine_code,
    store,
)
from socpuppet import blade_scenarios, boot_image, grid_scenarios
from socpuppet.accelerator_boot import name_of
from socpuppet.boards.accelerator_card import FRONTEND_BASE
from socpuppet.boards.boot import ROM_BASE, from_host
from socpuppet.boards.cpu_kit import SRAM_BASE, SYSCON_BASE
from socpuppet.boards.guest_accelerator import (
    GuestAcceleratorBoard,
    guest_accelerator,
    guest_grid,
)
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_rings,
    boot_image_header,
    system_controller,
)
from test_qemu_guest import (
    BY_THEIR_DRIVER,
    CARDS,
    IMAGE,
    KERNEL_ARGUMENTS,
    REPO,
    STOPS_AND_RESETS,
    booted,
    drivers_jobs,
    has_numpy,
    how_they_boot,
    pytestmark,
    python_host_s_answer,
)

__all__ = ["pytestmark"]

#: The files the card's driver asks Linux for: the loader, and the card's
#: firmware, each a boot image.
LOADER_FILE = "lib/firmware/socpuppet/accelerator_loader.img"
FIRMWARE_FILE = "lib/firmware/socpuppet/accelerator_firmware.img"

#: A program for a card's ROM that never says a word: `wfi`, which has the
#: CPU sleep until an interrupt, and a jump back to it.
SLEEPS_FOR_EVER = struct.pack("<II", 0x1050_0073, 0xFFDF_F06F)

#: Where a loader goes in the card's SRAM, and a program in place of one that
#: asks the system controller for a reset of its own CPU, and then sleeps.
LOADER_BASE = 0x2003_D000
STARTS_ITS_CPU_AGAIN = (
    struct.pack(
        "<III",
        SYSCON_BASE | 0x2B7,  # lui t0, the system controller
        0x0010_0313,  # li t1, 1
        0x0062_A623,  # sw t1, RESET_REQUEST(t0)
    )
    + SLEEPS_FOR_EVER
)

#: A loader that asks for none of the firmware's bytes, and then says that
#: the firmware is refused, for the reason numbered one past the host's
#: answer: a host that says OK, which is 1, is told NOT_AN_IMAGE, which is 2.
#: So the error it raises says what it answered.
ASKS_FOR_NO_BYTES = machine_code(
    (
        lui(T0, FRONTEND_BASE >> 12),
        li(T1, accelerator_frontend.IMAGE_NUMBER_FIRMWARE),
        store(T1, T0, accelerator_frontend.IMAGE_NUMBER, xlen=32),
        store(ZERO, T0, accelerator_frontend.IMAGE_OFFSET, xlen=32),
        store(ZERO, T0, accelerator_frontend.IMAGE_LENGTH, xlen=32),
        li(T1, accelerator_frontend.IMAGE_ASK_READ),
        store(T1, T0, accelerator_frontend.IMAGE_ASK, xlen=32),
        lw(T1, T0, accelerator_frontend.IMAGE_ANSWER),
        0xFE03_0EE3,  # beqz t1, back to the load, until there is an answer
        0x0013_0313,  # addi t1, t1, 1
        store(T1, T0, accelerator_frontend.IMAGE_RESULT, xlen=32),
        li(T1, accelerator_frontend.IMAGE_ASK_END),
        store(T1, T0, accelerator_frontend.IMAGE_ASK, xlen=32),
        WFI,
        BACK_ONE,
    )
)

#: The program that says how a card booted, and what it says before each line.
BOOTS_A_CARD = REPO / "tools" / "guest" / "boot_a_card.py"
OF_A_BOOT = "guest: boot: "

#: The images every card's ROM and loader are held to refusing, by what the
#: program calls each: which it is in place of, and a number. An image that
#: the host has not got is a file that is missing, a test of its own.
IMAGES_IT_REFUSES = {
    f"{bad.values[0]} {number}": bad.values
    for number, bad in enumerate(bad_images(at=SRAM_BASE))
    if bad.values[1] is not None
}

#: The program whose card's CPU starts again unasked, what it says before
#: each line, and the ID of the run it aborts to have the board do that.
OUTLIVES_A_RESTART = REPO / "tools" / "guest" / "outlive_a_restart.py"
OF_A_RESTART = "guest: restart: "
RESTARTS = 0x9EED_0001

#: The program that has a fabric lose a card and get it back, and then lose
#: one whose firmware's file is damaged; what it says before each line of
#: that, and the card it is, on either fabric.
LOSES_A_CARDS_FIRMWARE = REPO / "tools" / "guest" / "lose_a_cards_firmware.py"
OF_A_LOSS = "guest: no flash: "
LOST = 2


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
        return built_with_no_flash(
            guest_accelerator(cards=cards, boot=from_host), firmware
        )

    return make


def built_with_no_flash(board, firmware):
    """`board`, built, with its program in the ROM of each of its cards."""
    board.platform.build()
    for card in board.cards:
        board.platform.load_elf(firmware(ROM), via=card.cpu.socket)
    return board


class AFabric(NamedTuple):
    """A fabric of four cards with no flash, and what the guest is told."""

    board: Callable[[], GuestAcceleratorBoard]
    #: What Linux is booted with, which says what the fabric is and which
    #: scenario is played on it: a card is reset between two jobs.
    kernel_arguments: str
    #: The card the scenario resets.
    unlucky: int


FABRICS = {
    "the blade": AFabric(
        partial(guest_accelerator, cards=CARDS, scale_up=True, boot=from_host),
        'SCENARIO="card reset"',
        blade_scenarios.UNLUCKY,
    ),
    "a grid of 2 by 2": AFabric(
        partial(guest_grid, rows=2, columns=2, boot=from_host),
        'GRID_COLUMNS=2 SCENARIO="chip reset between jobs"',
        grid_scenarios.UNLUCKY,
    ),
}


@pytest.fixture(scope="class", params=FABRICS)
def fabric(request) -> AFabric:
    """The blade, with its switch, and then a grid."""
    return FABRICS[request.param]


@pytest.fixture(scope="class")
def a_fabric_said(fabric, firmware, the_files) -> list[str]:
    """What the guest's program said of a fabric that lost a card twice."""
    return booted(
        built_with_no_flash(fabric.board(), firmware),
        program=LOSES_A_CARDS_FIRMWARE,
        kernel_arguments=f"{KERNEL_ARGUMENTS} {fabric.kernel_arguments}",
        files=the_files,
    )


def restart_the_cpu_when_asked():
    """Have a card's CPU start again, once its host aborts run RESTARTS.

    A script for a master on the card's own bus. 🎭 It stands in for a
    watchdog: the CPU is reset, and nothing else on the card is.
    """
    abort = FRONTEND_BASE + accelerator_frontend.ABORT
    while (yield sp.read32(abort)) != RESTARTS:
        yield sp.wait(sp.us(100))
    yield sp.write32(
        SYSCON_BASE + system_controller.RESET_REQUEST,
        system_controller.RESET_REQUEST_RESET,
    )


@pytest.fixture(scope="class")
def a_card_restarted_said(firmware, the_files) -> list[str]:
    """What the guest's program said of a card whose CPU started again."""
    board = guest_accelerator(boot=from_host)
    restarter = board.platform.add(
        "restarter", sp.ScriptedBusMaster(restart_the_cpu_when_asked)
    )
    board.platform.connect(restarter.socket, board.card.bus.add_input())
    board.platform.build()
    board.platform.load_elf(firmware(ROM), via=board.card.cpu.socket)
    return booted(board, program=OUTLIVES_A_RESTART, files=the_files)


@pytest.fixture(scope="class")
def a_card_booted_said(flashless_cards, the_files) -> list[str]:
    """What the guest's program said of a card its driver booted."""
    bad = {
        f"bad/{name.replace(' ', '/')}.img": image
        for name, (_, image, _, _) in IMAGES_IT_REFUSES.items()
    }
    bad["bad/loader/asks for no bytes.img"] = a_loader(ASKS_FOR_NO_BYTES)
    return booted(
        flashless_cards(1), program=BOOTS_A_CARD, files=the_files | bad
    )


@pytest.fixture(scope="class")
def four_cards_said(flashless_cards, the_files) -> list[str]:
    """What the guest's program said of four cards its driver booted."""
    return booted(
        flashless_cards(CARDS), program=BY_THEIR_DRIVER, files=the_files
    )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenTheGuestHasFourCardsThatBootFromTheirHost:
    def test_the_driver_says_that_each_does(self, four_cards_said):
        said = four_cards_said

        assert how_they_boot(said) == ["from its host"] * CARDS, "\n".join(said)

    def test_a_program_runs_a_job_on_each_by_their_driver(
        self, four_cards_said
    ):
        said = four_cards_said

        assert [
            (job["device"], job["verdict"]) for job in drivers_jobs(said)
        ] == [(f"accel{card}", "right") for card in range(CARDS)], "\n".join(
            said
        )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenTheCardsDriverHasBootedACardFromItsFiles:
    def test_what_its_rom_and_its_loader_said_can_be_read(
        self, a_card_booted_said
    ):
        its_log = what_was_said(
            a_card_booted_said, "at first", of="its boot log: "
        )

        assert programs_started(its_log) == [
            ("rom", "loader_accelerator"),
            ("loader", IMAGE[: boot_image_header.NAME_SIZE]),
        ], "\n".join(a_card_booted_said)

    def test_the_kernels_log_has_each_line_as_the_cards(
        self, a_card_booted_said
    ):
        its_log, the_kernels = (
            what_was_said(a_card_booted_said, "at first", of=log)
            for log in ("its boot log: ", "the kernel's log: the card says: ")
        )

        assert its_log, "\n".join(a_card_booted_said)
        assert the_kernels == its_log

    def test_a_reset_boots_it_again(self, a_card_booted_said):
        assert what_was_said(a_card_booted_said, "reset") == [
            "the next job right"
        ], "\n".join(a_card_booted_said)

    def test_a_driver_that_takes_it_over_leaves_its_firmware_running(
        self, a_card_booted_said
    ):
        assert what_was_said(a_card_booted_said, "bound again") == [
            "the next job right"
        ], "\n".join(a_card_booted_said)

    def test_a_driver_taken_away_as_it_boots_boots_it_when_it_is_back(
        self, a_card_booted_said
    ):
        said = what_was_said(
            a_card_booted_said, "taken away in the middle of a boot"
        )

        assert said == ["the next job right"], "\n".join(a_card_booted_said)

    def test_a_program_built_before_the_driver_booted_cards_reads_its_state(
        self, a_card_booted_said
    ):
        assert what_was_said(a_card_booted_said, "an older program") == [
            "enabled, in 8 bytes"
        ], "\n".join(a_card_booted_said)

    def test_it_interrupts_for_its_stage_alone_from_then_on(
        self, a_card_booted_said
    ):
        stage = accelerator_rings.BOOT_INTERRUPT_ENABLE_STAGE

        assert f"it interrupts for {stage:#x}" in what_was_said(
            a_card_booted_said, "after a boot"
        ), "\n".join(a_card_booted_said)

    def test_it_has_no_room_for_a_log_from_then_on(self, a_card_booted_said):
        assert "it has room for a log of 0 bytes" in what_was_said(
            a_card_booted_said, "after a boot"
        ), "\n".join(a_card_booted_said)

    def test_after_a_refusal_it_knows_of_none_of_the_hosts_memory(
        self, a_card_booted_said
    ):
        said = what_was_said(a_card_booted_said, "after a refusal")

        assert {
            "it has room for a log of 0 bytes",
            "it has no piece of an image",
        } <= set(said), "\n".join(a_card_booted_said)

    def test_a_loader_that_is_missing_is_named_to_the_program_and_in_the_log(
        self, a_card_booted_said
    ):
        said = what_was_said(a_card_booted_said, "no loader")

        assert said == says_there_is_no("loader"), "\n".join(a_card_booted_said)

    def test_firmware_that_is_missing_is_named_to_the_program_and_in_the_log(
        self, a_card_booted_said
    ):
        said = what_was_said(a_card_booted_said, "no firmware")

        assert said == says_there_is_no("firmware"), "\n".join(
            a_card_booted_said
        )

    def test_a_loader_the_card_refuses_is_named_with_the_cards_own_reason(
        self, a_card_booted_said
    ):
        said = what_was_said(a_card_booted_said, "a damaged loader")

        assert says_the_card_refused(said, "loader", by="rom"), "\n".join(said)

    def test_firmware_the_card_refuses_is_named_with_the_cards_own_reason(
        self, a_card_booted_said
    ):
        said = what_was_said(a_card_booted_said, "a damaged firmware")

        assert says_the_card_refused(said, "firmware", by="loader"), "\n".join(
            said
        )

    def test_each_image_it_refuses_raises_which_and_why_and_its_words(
        self, a_card_booted_said
    ):
        assert {
            name: what_was_said(a_card_booted_said, name)
            for name in IMAGES_IT_REFUSES
        } == {
            name: [
                f"CardBootRefused: {which} {name_of(reason, 'IMAGE_RESULT_')}",
                f"its last words: {words.rstrip()}",
            ]
            for name, (which, _, reason, words) in IMAGES_IT_REFUSES.items()
        }, "\n".join(a_card_booted_said)

    def test_a_loader_that_asks_for_no_bytes_is_told_the_image_has_them(
        self, a_card_booted_said
    ):
        said = what_was_said(a_card_booted_said, "loader asks for no bytes")

        assert "CardBootRefused: firmware NOT_AN_IMAGE" in said, "\n".join(
            a_card_booted_said
        )

    def test_a_program_that_opens_it_once_its_files_are_mended_has_it_booted(
        self, a_card_booted_said
    ):
        assert what_was_said(a_card_booted_said, "mended") == [
            "the next job right"
        ], "\n".join(a_card_booted_said)


@pytest.mark.long
@pytest.mark.platform
class TestWhenACardThatBootsFromItsHostIsResetBehindItsDriversBack:
    def test_the_next_program_to_enable_it_has_it_booted_again(
        self, flashless_cards, the_files
    ):
        said = booted(
            flashless_cards(1), program=STOPS_AND_RESETS, files=the_files
        )

        assert (
            "guest: reset behind the driver on accel0: not enabled; "
            "poll None; receive EIO; the run lost; the next job right" in said
        ), "\n".join(said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
@pytest.mark.skipif(
    not has_numpy(),
    reason="🐧 the guest has no numpy: uv run tools/build_guest.py",
)
class TestWhenAFabricOfCardsThatBootFromTheirHostLosesACard:
    def test_the_manager_has_one_that_was_reset_booted_again(
        self, a_fabric_said, fabric
    ):
        said = a_fabric_said

        assert any(
            line.endswith(
                f": did boot card {fabric.unlucky} again, from its host"
            )
            for line in said
        ), "\n".join(said)

    def test_the_cards_answer_the_prompt_before_the_reset_and_after(
        self, a_fabric_said
    ):
        said = a_fabric_said

        assert [
            line.partition(": tokens ")[2] for line in said if "tokens" in line
        ] == [python_host_s_answer()] * 2, "\n".join(said)

    def test_one_reset_with_its_firmwares_file_damaged_is_named_with_why(
        self, a_fabric_said
    ):
        assert what_was_lost(a_fabric_said, f"card {LOST} left out") == [
            "CardBootRefused: firmware BAD_CRC"
        ], "\n".join(a_fabric_said)

    def test_what_the_one_with_a_damaged_file_said_last_is_told(
        self, a_fabric_said
    ):
        said = what_was_lost(a_fabric_said, f"card {LOST}'s last words")

        assert [
            "bad CRC: its header says" in last_words for last_words in said
        ] == [True], "\n".join(a_fabric_said)

    def test_the_others_reach_each_other_without_the_one_left_out(
        self, a_fabric_said
    ):
        assert what_was_lost(a_fabric_said, "without it") == [
            "0 of 6 pairs do not reach"
        ], "\n".join(a_fabric_said)

    def test_once_the_file_is_mended_every_card_reaches_every_other(
        self, a_fabric_said
    ):
        assert what_was_lost(a_fabric_said, "with its file mended") == [
            "0 of 12 pairs do not reach"
        ], "\n".join(a_fabric_said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenTheCpuOfACardThatBootsFromItsHostStartsAgainUnasked:
    def test_the_driver_boots_it_again_and_its_run_is_lost(
        self, a_card_restarted_said
    ):
        assert (
            f"{OF_A_RESTART}the run lost; the next job right"
            in a_card_restarted_said
        ), "\n".join(a_card_restarted_said)

    def test_the_kernels_log_says_that_the_card_did_it(
        self, a_card_restarted_said
    ):
        assert (
            f"{OF_A_RESTART}the kernel's log: the card started again by "
            "itself: booting it" in a_card_restarted_said
        ), "\n".join(a_card_restarted_said)


@pytest.mark.long
@pytest.mark.platform
class TestWhenTheCardsDriverCannotBootACard:
    def test_a_card_that_says_nothing_is_given_up_naming_its_stage(
        self, the_files
    ):
        board = guest_accelerator(boot=from_host)
        board.platform.build()
        board.platform.poke(
            ROM_BASE, SLEEPS_FOR_EVER, via=board.card.cpu.socket
        )

        said = booted(board, program=BOOTS_A_CARD, files=the_files)

        assert what_was_said(said, "at first") == [
            "enable CardBootStalled: at STARTING",
            "the kernel's log: cannot boot the card: it has said nothing for "
            "10 s, at its stage STARTING",
        ], "\n".join(said)

    def test_a_card_that_starts_again_in_the_middle_of_its_boot_is_given_up(
        self, flashless_cards, the_files
    ):
        said = booted(
            flashless_cards(1),
            program=BOOTS_A_CARD,
            files={**the_files, LOADER_FILE: a_loader(STARTS_ITS_CPU_AGAIN)},
        )

        assert any(
            line.startswith("enable CardBootError: ECONNRESET: ")
            for line in what_was_said(said, "at first")
        ), "\n".join(said)


def a_loader(program):
    """`program`, in machine code, as a loader's boot image."""
    return boot_image.BootImage(
        name="spam",
        xlen=32,
        load_address=LOADER_BASE,
        entry=LOADER_BASE,
        payload=program,
    ).to_bytes()


def what_was_said(said, when, *, of=""):
    """What the guest's program said `when`, of what starts with `of`."""
    start = f"{OF_A_BOOT}{when}: {of}"
    return [line.removeprefix(start) for line in said if line.startswith(start)]


def what_was_lost(said, what):
    """What the guest's program said of `what`, of a card it had lost."""
    start = f"{OF_A_LOSS}{what}: "
    return [line.removeprefix(start) for line in said if line.startswith(start)]


def says_there_is_no(image):
    """What the program and the kernel's log say with no file for `image`."""
    return [
        "reset CardBootError: ENOENT: The accelerator card has no "
        f"{image} to boot with",
        "ENABLE fails with ENOENT",
        f"the kernel's log: cannot boot the card: its {image}, "
        f"socpuppet/accelerator_{image}.img, could not be read from "
        "/lib/firmware: -ENOENT",
    ]


def says_the_card_refused(said, image, *, by):
    """Whether the program and the kernel's log say that the card refused a
    damaged `image`, in the words of the card's `by` too."""
    *_, refusal, last_words = said
    return (
        f"reset CardBootRefused: {image} BAD_CRC" in said
        and "ENABLE fails with ENOEXEC" in said
        and refusal
        == f"the kernel's log: cannot boot the card: it refused its {image}, "
        f"socpuppet/accelerator_{image}.img: BAD_CRC"
        and last_words.startswith(
            f"the kernel's log: its last words were: {by}: "
        )
        and "bad CRC: its header says" in last_words
    )


def programs_started(log):
    """Who in a boot log says it is jumping to a program, and to which."""
    return [
        (who, what.partition(":")[0])
        for who, _, what in (line.partition(": ") for line in log)
        if "jumping to" in what
    ]
