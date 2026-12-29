"""Linux on the simulated RISC-V host drives the blade's cards by their driver.

    host ══ root port 0 ══ card 0  ═══╗
         ══ root port 1 ══ card 1  ═══╬══ 🎭 switch ◀─┐
         ══ root port 2 ══ card 2  ═══╣               │
         ══ root port 3 ══ card 3  ═══╝               │
         ══ root port 4 ══ its management function ───┘

The host's Linux is the firmware's, booted the quick way. Over a 9p share
it is given the card's driver (drivers/accel/socpuppet), DRM's module
with the compute accelerator subsystem in, and Python with numpy, which
tools/build_host_driver.py builds against the firmware's own build of the
kernel; and the QEMU guest's own programs (tools/guest), with socpuppet's
Python package as it is in the checkout. Linux loads the modules, the
driver binds each card beneath its root port, and the programs run as they
do in the QEMU guest: one runs a job on a card, and one has the fabric
manager bring the fabric up and the cards answer M45's prompt.

The cards' firmware is 🎭 the stand-in, and then Zephyr, on a CPU of each
card's own: five CPUs in one SystemC kernel. And last a card has no flash,
and the driver boots it from two files on the share.

⚠️ This is the long tier's: each class boots once, for all its tests, in
about two minutes on QBox's hart (SOCPUPPET_CPU=qbox_cpu, in a build with
it) and three to four on the interpreter. docs/models/card-linux-driver.md
says how long each part takes.
"""

import shutil
from functools import partial
from pathlib import Path

import pytest

import socpuppet as sp
from card_with_a_cpu import LOADER, ROM
from console import plain
from devicetree_compiler import needs_dtc
from linux_shell import (
    a_host_with_the_initramfs,
    run_to_the_prompt,
    type_and_wait_for_the_prompt,
)
from socpuppet import boot_image, linux
from socpuppet.boards.accelerator_card import (
    add_accelerator,
    scripted_firmware,
)
from socpuppet.boards.boot import from_host
from socpuppet.transformer import SPLITS
from test_qemu_guest import IMAGE, answers, python_host_s_answer

pytestmark = [needs_dtc, pytest.mark.long]

REPO = Path(__file__).resolve().parents[2]
#: What tools/build_host_driver.py lays out for the host to mount.
SHARE = REPO / "build" / "host-driver" / "share"
DRIVER_SOURCE = REPO / "drivers" / "accel" / "socpuppet"
PROGRAMS = REPO / "tools" / "guest"
RUNS_A_JOB = "drive_the_cards_by_their_driver.py"
ANSWERS_THE_PROMPT = "answer_the_prompt.py"
PACKAGE = REPO / "python" / "socpuppet"
#: The share's folder that stands for /lib/firmware.
FIRMWARE = "firmware"
CARDS = 4
#: Where the root ports are: on the root complex's bus, 0.
ROOT_BUS = "0000:00:"
#: Room for Python beside Linux: the host's 64 MiB is not.
RAM = 192 * 1024 * 1024
#: Where Linux mounts the share, by the tag the host gives it.
MOUNT = "mount -t 9p -o trans=virtio,version=9p2000.L socpuppet /mnt"
#: How long, in simulated time, Python has to run a program: the longest
#: here takes four and a half minutes on the interpreter, and six on
#: QBox's hart, which counts more time for each instruction.
A_PROGRAM_TAKES = sp.ms(1_200_000)
#: The three ways the model is run: split each way across the cards, and
#: whole.
WAYS = (*SPLITS, "one card")


def what_is_missing() -> str | None:
    """Why the share cannot be used, if it cannot."""
    load = SHARE / "modules" / "load"
    if not load.is_file():
        return "🐧 no driver for the host: uv run tools/build_host_driver.py"
    if not list(SHARE.glob("usr/lib/python3.*/site-packages/numpy")):
        return "🐧 the host has no numpy: uv run tools/build_host_driver.py"
    built = (SHARE / "modules" / "socpuppet_accel.ko").stat().st_mtime
    if any(
        path.stat().st_mtime > built
        for path in DRIVER_SOURCE.rglob("*")
        if path.is_file()
    ):
        return (
            "🐧 the host's card driver is older than drivers/accel/socpuppet:"
            " uv run tools/build_host_driver.py"
        )
    return None


@pytest.fixture(scope="class")
def linux_with_the_driver(firmware, tmp_path_factory):
    """A host with four cards, 🎭 the stand-in for the firmware of each, at
    a switch, booted to Linux's prompt with the modules loaded."""
    board = a_host_with_the_share(firmware, tmp_path_factory)
    return booted_with_the_driver(board)


@pytest.fixture(scope="class")
def what_cards_of_zephyr_answered(firmware, tmp_path_factory):
    """What the program said that has four cards, each running Zephyr on a
    CPU of its own, answer M45's prompt."""
    image = firmware(IMAGE)
    board = a_host_with_the_share(
        firmware, tmp_path_factory, card=add_accelerator
    )
    for card in board.cards:
        board.platform.load_elf(image, via=card.cpu.socket)
    return what_it_says(booted_with_the_driver(board), ANSWERS_THE_PROMPT)


@pytest.fixture(scope="class")
def linux_with_a_card_to_share(firmware, tmp_path_factory):
    """A host with one card, 🎭 the stand-in for its firmware, with as many
    data channels as the program that shares it wants, booted to Linux's
    prompt with the modules loaded."""
    return booted_with_the_driver(
        a_host_with_the_share(
            firmware,
            tmp_path_factory,
            cards=1,
            card=partial(
                add_accelerator,
                firmware=scripted_firmware().script,
                channels=3,
            ),
        )
    )


@pytest.fixture(scope="class")
def linux_that_boots_its_card(firmware, tmp_path_factory):
    """A host with one card that has no flash, booted to Linux's prompt with
    the modules loaded, and the card's loader and firmware on the share,
    where Linux is told to look for its devices' firmware."""
    board = a_host_with_the_share(
        firmware,
        tmp_path_factory,
        cards=1,
        card=partial(add_accelerator, boot=from_host),
        files={
            "accelerator_loader.img": boot_image.wrap(firmware(LOADER)),
            "accelerator_firmware.img": boot_image.wrap(firmware(IMAGE)),
        },
    )
    (card,) = board.cards
    board.platform.load_elf(firmware(ROM), via=card.cpu.socket)
    return booted_with_the_driver(
        board,
        f"echo -n /mnt/{FIRMWARE} > /sys/module/firmware_class/parameters/path",
        "mount -t debugfs none /sys/kernel/debug",
    )


def a_host_with_the_share(
    firmware, tmp_path_factory, *, cards=CARDS, card=None, files=None
):
    """A host built with Linux in place, `cards` cards and the switch, and
    the share with the programs in it, and `files`, by their names, as
    firmware of the cards'. `card` is as `host()` takes it."""
    if (missing := what_is_missing()) is not None:
        pytest.skip(missing)
    share = tmp_path_factory.mktemp("share")
    shutil.copytree(SHARE, share, dirs_exist_ok=True)
    programs = share / "programs"
    shutil.copytree(PROGRAMS, programs, ignore=_not_python)
    shutil.copytree(PACKAGE, programs / "socpuppet", ignore=_not_python)
    images = share / FIRMWARE / "socpuppet"
    images.mkdir(parents=True)
    for name, image in (files or {}).items():
        (images / name).write_bytes(image)
    return a_host_with_the_initramfs(
        firmware,
        cards=cards,
        card=card,
        root_ports=True,
        scale_up=True,
        ram=RAM,
        share=share,
    )


def booted_with_the_driver(board, *before):
    """`board`, run to Linux's prompt, the share mounted and the modules
    on it loaded, with the commands `before` typed ahead of that."""
    assert run_to_the_prompt(board), (
        "Linux never prompted. The virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    for command in (
        MOUNT,
        *before,
        "cd /mnt/modules",
        "for m in $(cat load); do insmod $m; done",
        "cd /",
    ):
        type_and_wait_for_the_prompt(board, command)
    return board


def _not_python(folder, names):
    """What copytree leaves out: anything but Python and its folders."""
    return [
        name
        for name in names
        if (not name.endswith(".py") and not (Path(folder) / name).is_dir())
        or name == "__pycache__"
    ]


@pytest.mark.platform(scope="class")
class TestWhenLinuxOnTheHostLoadsTheCardsDriver:
    def test_it_binds_each_card_beneath_its_root_port(
        self, linux_with_the_driver
    ):
        said = type_and_wait_for_the_prompt(
            linux_with_the_driver,
            "for d in /sys/class/accel/*; do readlink -f $d/device; done",
        )

        # In sysfs a device's folder is inside its bridge's.
        ports = [path.split("/")[-2] for path in said.split()]
        assert len(set(ports)) == CARDS, said
        assert all(port.startswith(ROOT_BUS) for port in ports), said

    def test_a_program_runs_a_job_on_a_card_through_the_runtime(
        self, linux_with_the_driver
    ):
        said = what_it_says(linux_with_the_driver, f"{RUNS_A_JOB} accel0")

        assert "job on accel0 by its driver: right" in said, said

    @pytest.fixture(scope="class")
    def what_the_cards_answered(self, linux_with_the_driver):
        """What the program said that has the four cards answer the prompt."""
        return what_it_says(linux_with_the_driver, ANSWERS_THE_PROMPT)

    def test_a_program_brings_the_fabric_up_through_the_switch(
        self, what_the_cards_answered
    ):
        assert (
            f"fabric of {CARDS} cards through the switch: ready; "
            "left out none" in what_the_cards_answered
        ), what_the_cards_answered

    # 💡 The ways are one test, not a parameter: tests with different
    # parameters share no process, and each would boot.
    def test_the_cards_answer_each_way_with_the_tokens_of_the_python_host(
        self, what_the_cards_answered
    ):
        said = what_the_cards_answered

        assert answers(said.splitlines()) == dict.fromkeys(
            WAYS, python_host_s_answer()
        ), said


@pytest.mark.platform(scope="class")
class TestWhenLinuxOnTheHostHasCardsRunningZephyrAnswerThePrompt:
    def test_they_answer_each_way_with_the_tokens_of_the_python_host(
        self, what_cards_of_zephyr_answered
    ):
        said = what_cards_of_zephyr_answered

        assert answers(said.splitlines()) == dict.fromkeys(
            WAYS, python_host_s_answer()
        ), said


@pytest.mark.platform(scope="class")
class TestWhenLinuxOnTheHostHasACardThatBootsFromItsHost:
    def test_a_program_runs_a_job_on_it_by_its_driver(
        self, linux_that_boots_its_card
    ):
        said = what_it_says(linux_that_boots_its_card, f"{RUNS_A_JOB} accel0")

        assert "job on accel0 by its driver: right" in said, said

    def test_what_the_card_said_as_it_booted_can_be_read(
        self, linux_that_boots_its_card
    ):
        said = type_and_wait_for_the_prompt(
            linux_that_boots_its_card, "cat /sys/kernel/debug/accel/*/boot_log"
        )

        # A line for each program started, by the one that started it.
        assert [
            line.partition(":")[0]
            for line in said.splitlines()
            if "jumping to" in line
        ] == ["rom", "loader"], said


@pytest.mark.platform(scope="class")
class TestWhenProgramsOnTheHostShareACardByItsDriver:
    # 🐧 The QEMU guest plays every scene (test_qemu_guest_shares_a_card.py).
    # These are the ones about whose channel is whose.
    @pytest.fixture(scope="class")
    def what_the_users_said(self, linux_with_a_card_to_share):
        return what_it_says(
            linux_with_a_card_to_share,
            "share_a_card.py at_once its_own_interrupt one_too_many abort",
        )

    def test_two_users_runs_at_once_each_have_their_own_answer(
        self, what_the_users_said
    ):
        assert (
            "at once: spam's job right, eggs's job right" in what_the_users_said
        ), what_the_users_said

    def test_a_users_answers_interrupt_on_its_own_vector_alone(
        self, what_the_users_said
    ):
        assert "eggs runs a job: interrupts -channel2" in what_the_users_said, (
            what_the_users_said
        )

    def test_one_more_than_there_are_channels_is_refused_until_one_closes(
        self, what_the_users_said
    ):
        assert (
            "one too many: EBUSY; with spam's closed [2, 3]; "
            "then [1, 2, 3], the newcomer's job right" in what_the_users_said
        ), what_the_users_said

    def test_an_abort_stops_its_own_users_run_and_no_other(
        self, what_the_users_said
    ):
        assert (
            "spam aborts: IDs the same; spam's ABORTED, eggs's right"
            in what_the_users_said
        ), what_the_users_said


def what_it_says(board, program):
    """What `program`, and its arguments, says, run by the share's Python."""
    return linux.ask(
        board,
        "LD_LIBRARY_PATH=/mnt/usr/lib PYTHONHOME=/mnt/usr NO_COLOR=1 "
        f"/mnt/usr/bin/python3 /mnt/programs/{program}",
        within=A_PROGRAM_TAKES,
    )
