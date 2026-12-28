"""🐧 Linux in a QEMU guest finds the accelerator cards, through vfio-user.

The board is socpuppet.boards.guest_accelerator's: four cards, each served
to the guest by an sp.VfioUserHost. QEMU boots the guest that
tools/build_guest.py builds, whose init (tools/guest/init) says what it
finds on its PCI bus and writes a register of each card and reads it back,
and loads the card's driver (drivers/accel/socpuppet), which binds each
card as a compute accelerator. Then it runs the program the test gives it,
tools/guest/drive_the_cards.py with socpuppet's Python package as it is in
the checkout: the program takes each card from the driver and drives it
from user space through VFIO (socpuppet.vfio), loads a program into it,
runs a job, and says whether the card's answer is the right one. Then the
init powers the guest off. Most tests simulate the cards in their own
process; those that place them onto several cores have a process of its own
do it, which starts the others (`serve_in_a_process`). With KVM where
/dev/kvm opens, and QEMU's own translation where it does not.

They run only where this machine has all of it: what 🩺 the doctor's
`vfio-user` area asks for, QEMU 10.1 or later among it, a build of
socpuppet with libvfio-user, and the guest. Each that is missing skips
them, saying how to get it.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import platform
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

import grid_talk
from cast import ROM_FOR_A_32_BIT_CPU
from grid_talk import (
    THE_DETOUR_OF_2_BY_3,
    by_the_rule,
    every_pair,
    how_the_pairs_did,
    how_they_do_with_a_link_down,
    how_they_do_without_a_chip,
    what_was_reached,
    what_was_sent,
)
from initramfs import archive
from socpuppet import _core, transformer
from socpuppet.blade_scenarios import LATE, UNLUCKY
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
    scripted_firmware,
)
from socpuppet.boards.boot import from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.guest_accelerator import (
    GuestAcceleratorBoard,
    guest_accelerator,
    guest_grid,
    listen,
    qemu_arguments,
    serve_in_a_process,
)
from socpuppet.components import ScaleUpSwitch
from socpuppet.pump import pump
from socpuppet.transformer import PROMPT, SPLITS, TOKENS

REPO = Path(__file__).resolve().parents[2]
DOCTOR = REPO / "tools" / "doctor.py"
GUEST = REPO / "build" / "guest"
#: What the program says of each card's job: the card, whether its answer
#: was right, and how many times its interrupt came.
JOB = re.compile(
    r"guest: job on (?P<card>\S+): (?P<verdict>.+); "
    r"interrupts (?P<interrupts>\d+)"
)
#: The program the guest runs, and the package it drives the cards with.
PROGRAM = REPO / "tools" / "guest" / "drive_the_cards.py"
#: The program that drives the cards through their driver, and what it says
#: of each card: the card's device, whether its job's answer was right, and
#: how many times its interrupt came (`DRIVERS_JOB`); and how it boots, by
#: itself or from its host (`BOOTS`).
BY_THEIR_DRIVER = (
    REPO / "tools" / "guest" / "drive_the_cards_by_their_driver.py"
)
#: What the init says of each function the card's driver binds.
BOUND = re.compile(
    r"guest: bound (?P<function>\S+) to (?P<driver>\S+) as (?P<device>\S+)"
)
#: The program that brings the blade up: its cards through their driver
#: and its switch through sysfs.
BRINGS_UP_THE_BLADE = REPO / "tools" / "guest" / "bring_up_the_blade.py"
#: The program that brings the blade up and has the cards answer M45's
#: prompt, split both ways, and what it says of each answer.
ANSWERS_THE_PROMPT = REPO / "tools" / "guest" / "answer_the_prompt.py"
TOKENS_SAID = re.compile(r"guest: tokens (?P<how>.+): (?P<tokens>.*)")
#: The program that loads a program bigger than the kernel's pages come.
LOADS_A_BIG_PROGRAM = REPO / "tools" / "guest" / "load_a_big_program.py"
#: How much card memory that card has: room for the big program.
BIG_CARD_MEMORY = 64 * 1024 * 1024
#: The program that stops and resets a card through its driver.
STOPS_AND_RESETS = REPO / "tools" / "guest" / "stop_and_reset_a_card.py"
#: The program that plays one of the blade's scenarios, in which something
#: goes wrong and is mended, and what it says before each line of it.
MENDS_THE_BLADE = REPO / "tools" / "guest" / "mend_the_blade.py"
PLAYED = "guest: blade: "
#: The program that brings a grid up, its cards in rows and columns with no
#: switch, and has every card reach every other; and what it says before each
#: line of it.
BRINGS_UP_THE_GRID = REPO / "tools" / "guest" / "bring_up_the_grid.py"
OF_THE_GRID = "guest: grid: "
#: What a card sends each neighbour as a grid answers the prompt: a part, and
#: an atomic that says it is there, for each block of each layer and token.
ACCESSES_A_JOB = TOKENS * transformer.LAYERS * 2 * 2
#: And the program that plays one of the grid's scenarios, in which
#: something goes wrong and is mended.
MENDS_THE_GRID = REPO / "tools" / "guest" / "mend_the_grid.py"
#: The program that watches a fabric's links by interrupt, and what it says
#: of each watch: when, whether it saw a change, and the registers it read.
WATCHES_THE_FABRIC = REPO / "tools" / "guest" / "watch_the_fabric.py"
WATCH = re.compile(
    r"guest: watch: (?P<when>.+): saw a change (?P<saw>True|False), "
    r"reading (?P<reads>\d+) registers"
)
#: The program that has two listeners wait for the switch's links, and the
#: driver let go of the switch and take it again; and what it says first.
LISTENS_TO_THE_LINKS = REPO / "tools" / "guest" / "listen_to_the_links.py"
OF_THE_LINKS = "guest: links: "
DRIVERS_JOB = re.compile(
    r"guest: job on (?P<device>accel\d+) by its driver: "
    r"(?P<verdict>.+); interrupts (?P<interrupts>\d+)"
)
BOOTS = re.compile(r"guest: accel\d+ boots (?P<how>.+)")
PACKAGE = REPO / "python" / "socpuppet"
QEMU = "qemu-system-x86_64"
#: The card's driver, a kernel module the guest's init loads: its name, its
#: source, and the module tools/build_guest.py built from it.
DRIVER = "socpuppet_accel"
DRIVER_SOURCE = REPO / "drivers" / "accel" / "socpuppet"
DRIVER_BUILT = GUEST / "build_linux" / DRIVER / f"{DRIVER}.ko"
CARDS = 4
#: More registers than a manager reads in a few looks at the links of four
#: cards, and far fewer than one that looks every so often reads by the time
#: `watch_the_fabric.py` takes a link down.
A_FEW_LOOKS = 100
#: As many cards as the scale-up switch has ports for.
MOST_ON_A_SWITCH = ScaleUpSwitch.MOST_PORTS
#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: How long, on the wall, the guest is given to boot, look, drive the
#: cards and power off, which takes well under a minute under QEMU's
#: translation: this is room for a slow machine, and fails a guest that
#: never finishes.
PATIENCE = 300.0
#: What Linux is told as it boots: its console, to stop at a panic, VFIO's
#: mode for a machine with no IOMMU, and a huge page to set aside for the
#: program's memory, which the cards' DMA reaches by physical address: one,
#: as the program drives one card at a time.
KERNEL_ARGUMENTS = (
    "console=ttyS0 panic=-1 quiet vfio.enable_unsafe_noiommu_mode=1 hugepages=1"
)


def what_is_missing() -> str | None:
    """What this machine lacks to run the guest, and how to get it.

    🩺 What it lacks of the doctor's `vfio-user` area (QEMU 10.1 or later
    among it), then the build and the guest.
    """
    if not DOCTOR.exists():
        return "the doctor is a checkout's, and this is no checkout"
    spec = importlib.util.spec_from_file_location("doctor", DOCTOR)
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    (area,) = [area for area in doctor.AREAS if area.name == "vfio-user"]
    (report,) = doctor.examine([area], platform.system())
    if report.problems:
        return f"tools/doctor.py vfio-user: {'; '.join(report.problems)}"
    if not _core.has_vfio_user:
        return (
            "this build has no libvfio-user: uv run python "
            "tools/build_vfio_user.py, then uv run cmake --preset vfio-user"
        )
    if not (GUEST / "bzImage").exists():
        return "there is no guest: uv run tools/build_guest.py"
    if not built_from_the_drivers_source():
        return (
            "the guest's card driver is older than drivers/accel/socpuppet: "
            "uv run tools/build_guest.py"
        )
    return None


def built_from_the_drivers_source() -> bool:
    """Whether the guest's card driver was built since its source changed."""
    if not DRIVER_BUILT.exists():
        return False
    built = DRIVER_BUILT.stat().st_mtime
    return all(
        source.stat().st_mtime <= built
        for source in DRIVER_SOURCE.rglob("*")
        if source.is_file()
    )


def has_numpy() -> bool:
    """Whether the guest has numpy: tools/build_guest.py unpacks it here."""
    return any(GUEST.glob("pypi-numpy-*"))


pytestmark = pytest.mark.skipif(
    (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
)


def accelerator() -> list[str]:
    """KVM's, if /dev/kvm opens, or QEMU's own translation.

    🎓 Translation's default CPU, qemu64, has none of the instructions
    numpy's build asks of an x86-64 CPU (SSE4.2 and after), and a program
    that uses them stops with "Illegal instruction": `max` is the CPU
    with all that translation can do.
    """
    try:
        os.close(os.open("/dev/kvm", os.O_RDWR))
    except OSError:
        return ["-accel", "tcg", "-cpu", "max"]
    return ["-accel", "kvm", "-cpu", "host"]


@pytest.fixture(scope="class")
def guest_said() -> list[str]:
    """What the guest said, a line each, with its four cards.

    🎭 Each card's firmware is the stand-in.
    """
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
    )
    board.platform.build()
    return booted(board)


@pytest.fixture(scope="class")
def guest_of_zephyr_said(firmware) -> list[str]:
    """What the guest said, with four cards each running Zephyr."""
    image = firmware(IMAGE)
    board = guest_accelerator(cards=CARDS)
    board.platform.build()
    for card in board.cards:
        board.platform.load_elf(image, via=card.cpu.socket)
    return booted(board)


@pytest.fixture(scope="class")
def guest_driving_by_the_driver_said() -> list[str]:
    """What the guest said, its program driving four cards by their driver.

    🎭 Each card's firmware is the stand-in.
    """
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
    )
    board.platform.build()
    return booted(board, program=BY_THEIR_DRIVER)


@pytest.fixture(scope="class")
def guest_driving_zephyr_by_the_driver_said(firmware) -> list[str]:
    """What the guest said, its program driving four cards running Zephyr
    by their driver."""
    image = firmware(IMAGE)
    board = guest_accelerator(cards=CARDS)
    board.platform.build()
    for card in board.cards:
        board.platform.load_elf(image, via=card.cpu.socket)
    return booted(board, program=BY_THEIR_DRIVER)


@pytest.fixture(scope="class")
def guest_stopping_and_resetting_said() -> list[str]:
    """What the guest said, its program stopping and resetting a card by
    its driver.

    🎭 The card's firmware is the stand-in, which a reset starts again as
    a card booted from its ROM does.
    """
    board = guest_accelerator(firmware=[scripted_firmware().script])
    board.platform.build()
    return booted(board, program=STOPS_AND_RESETS)


@pytest.fixture(scope="class")
def guest_bringing_up_the_blade_said() -> list[str]:
    """What the guest said, its program bringing up four cards and their
    switch, the cards through their driver and the switch through sysfs.

    🎭 Each card's firmware is the stand-in.
    """
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
        scale_up=True,
    )
    board.platform.build()
    return booted(board, program=BRINGS_UP_THE_BLADE)


@pytest.fixture(scope="class")
def guest_answering_the_prompt_said() -> list[str]:
    """What the guest said, its program bringing up the blade and having
    the cards answer M45's prompt, split both ways and on one card.

    🎭 Each card's firmware is the stand-in.
    """
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
        scale_up=True,
    )
    board.platform.build()
    return booted(board, program=ANSWERS_THE_PROMPT)


@pytest.fixture(scope="class")
def guest_of_zephyr_answering_the_prompt_said(firmware) -> list[str]:
    """What the guest said, its program bringing up the blade and having
    four cards running Zephyr answer M45's prompt."""
    image = firmware(IMAGE)
    board = guest_accelerator(cards=CARDS, scale_up=True)
    board.platform.build()
    for card in board.cards:
        board.platform.load_elf(image, via=card.cpu.socket)
    return booted(board, program=ANSWERS_THE_PROMPT)


@pytest.fixture(
    scope="class",
    params=[
        pytest.param((cards_run, cores), id=f"{cards_run}, cores={cores}")
        for cards_run in ("the stand-in", "Zephyr")
        # All in one process, some sharing one, and a process each.
        for cores in (1, 3, 1 + CARDS)
    ],
)
def guest_answering_the_prompt_from_cores_said(request, firmware) -> list[str]:
    """What the guest said, its program having four cards answer M45's
    prompt, with the cards and their switch placed onto cores."""
    cards_run, cores = request.param
    return booted_from_cores(
        cores,
        cards=CARDS,
        card_image=firmware(IMAGE) if cards_run == "Zephyr" else None,
        program=ANSWERS_THE_PROMPT,
    )


@pytest.fixture(scope="class")
def guest_bringing_up_a_full_switch_said() -> list[str]:
    """What the guest said, its program bringing up as many cards as the
    switch has ports for, each with a core of its own.

    🎭 Each card's firmware is the stand-in.
    """
    return booted_from_cores(
        1 + MOST_ON_A_SWITCH,
        cards=MOST_ON_A_SWITCH,
        program=BRINGS_UP_THE_BLADE,
    )


@pytest.fixture
def played(firmware, record_property):
    """Plays a scenario of the blade's in a guest of its own, the cards on
    the firmware named: returns what the host said, a line each, and puts
    it in the test's report. Fails if the scenario did not end.

    ⚠️ Zephyr's cards boot from their ROMs, as a card that is reset needs.
    """

    def run(scenario: str, cards_run: str) -> list[str]:
        zephyr = cards_run == "Zephyr"
        board = guest_accelerator(
            cards=CARDS,
            firmware=None
            if zephyr
            else [scripted_firmware().script for _ in range(CARDS)],
            boot=from_rom if zephyr else None,
            scale_up=True,
        )
        board.platform.build()
        if zephyr:
            image, rom = firmware(IMAGE), firmware(ROM_FOR_A_32_BIT_CPU)
            for card in board.cards:
                load_firmware(
                    board.platform, image, via=card.cpu.socket, rom=rom
                )
        said = booted(
            board,
            program=MENDS_THE_BLADE,
            kernel_arguments=f'{KERNEL_ARGUMENTS} SCENARIO="{scenario}"',
        )
        lines = [
            line.removeprefix(PLAYED)
            for line in said
            if line.startswith(PLAYED)
        ]
        record_property(
            "report",
            "\n".join(
                [
                    f"🐧 the blade from Linux in the guest, {scenario}, "
                    f"cards on {cards_run}:",
                    *(f"   {line}" for line in lines),
                ]
            ),
        )
        if "done" not in lines:
            pytest.fail(
                "The scenario did not end. The guest said:\n" + "\n".join(said)
            )
        return lines

    return run


@pytest.fixture(
    scope="class",
    params=[
        pytest.param("", id="the blade"),
        pytest.param(" GRID_COLUMNS=2", id="a grid of 2 by 2"),
        pytest.param(
            " GRID_COLUMNS=2 BY_VFIO=1", id="a grid of 2 by 2 by VFIO"
        ),
    ],
)
def guest_watching_a_fabric_said(request) -> list[str]:
    """What the guest said, its program watching a fabric's links by
    interrupt: the switch's, or each forwarder's of a grid, which it has
    by the cards' driver or by VFIO, as the kernel's arguments tell it.

    🎭 Each card's firmware is the stand-in.
    """
    firmware = [scripted_firmware().script for _ in range(CARDS)]
    board = (
        guest_accelerator(cards=CARDS, firmware=firmware, scale_up=True)
        if not request.param
        else guest_grid(rows=2, columns=2, firmware=firmware)
    )
    board.platform.build()
    return booted(
        board,
        program=WATCHES_THE_FABRIC,
        kernel_arguments=KERNEL_ARGUMENTS + request.param,
    )


@pytest.fixture(scope="class")
def guest_listening_to_the_links_said() -> list[str]:
    """What the guest said, its program listening to the switch's links.

    🎭 Each card's firmware is the stand-in.
    """
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
        scale_up=True,
    )
    board.platform.build()
    return booted(board, program=LISTENS_TO_THE_LINKS)


@pytest.fixture
def the_grid(firmware, record_property):
    """Boots a guest with a grid of cards on the firmware named, whose
    program brings the grid up and tries every pair, or plays the
    `scenario` it is given. Returns what it said of the grid, a line each,
    and puts it in the test's report. Fails if the program did not get to
    its end.
    """

    def run(
        rows: int,
        columns: int,
        cards_run: str,
        scenario: str | None = None,
    ) -> list[str]:
        cards = rows * columns
        zephyr = cards_run == "Zephyr"
        board = guest_grid(
            rows=rows,
            columns=columns,
            firmware=None
            if zephyr
            else [scripted_firmware().script for _ in range(cards)],
        )
        board.platform.build()
        if zephyr:
            image = firmware(IMAGE)
            for card in board.cards:
                board.platform.load_elf(image, via=card.cpu.socket)
        said = booted(
            board,
            program=MENDS_THE_GRID if scenario else BRINGS_UP_THE_GRID,
            kernel_arguments=f"{KERNEL_ARGUMENTS} GRID_COLUMNS={columns}"
            + (f' SCENARIO="{scenario}"' if scenario else ""),
        )
        lines = [
            line.removeprefix(OF_THE_GRID)
            for line in said
            if line.startswith(OF_THE_GRID)
        ]
        record_property(
            "report",
            "\n".join(
                [
                    f"🐧 a grid of {rows} by {columns} from Linux in the "
                    f"guest, {scenario or 'brought up'}, cards on "
                    f"{cards_run}:",
                    *(f"   {line}" for line in lines),
                ]
            ),
        )
        if "done" not in lines:
            pytest.fail(
                "The grid's program did not end. The guest said:\n"
                + "\n".join(said)
            )
        return lines

    return run


@pytest.fixture(scope="class")
def guest_loading_a_big_program_said() -> list[str]:
    """What the guest said, its program loading a big program into a card
    through its driver.

    🎭 The card's firmware is the stand-in, with room for the program.
    """
    board = guest_accelerator(
        firmware=[scripted_firmware().script], memory_size=BIG_CARD_MEMORY
    )
    board.platform.build()
    return booted(board, program=LOADS_A_BIG_PROGRAM)


def booted(
    board: GuestAcceleratorBoard,
    *,
    program: Path = PROGRAM,
    kernel_arguments: str = KERNEL_ARGUMENTS,
    files: Mapping[str, bytes] | None = None,
) -> list[str]:
    """What the guest says, booted with `board`'s cards, a line each.

    The board is built, and its cards' firmware loaded. The guest runs
    `program`, and Linux is booted with `kernel_arguments`, and with
    `files` in its root besides.
    """
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        return run_the_small_guest(
            board,
            listen(board, directory),
            directory,
            program=program,
            kernel_arguments=kernel_arguments,
            files=files,
        )


def booted_from_cores(
    cores: int, *, cards: int, program: Path, card_image: Path | None = None
) -> list[str]:
    """What the guest says, booted with `cards` cards and their switch
    placed onto `cores` cores, a line each.

    The guest runs `program`, and each card `card_image`, or 🎭 with None
    the stand-in for its firmware.
    """
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=cards,
            card_image=card_image,
            scale_up=True,
            cores=cores,
        ) as served,
    ):
        return run_the_small_guest(
            None, served.sockets, directory, program=program
        )


def run_the_small_guest(
    board: GuestAcceleratorBoard | None,
    sockets: list[Path],
    directory: str,
    *,
    program: Path,
    kernel_arguments: str = KERNEL_ARGUMENTS,
    files: Mapping[str, bytes] | None = None,
) -> list[str]:
    """What the small guest says, a line each, running `program`.

    It boots from an archive made in `directory`, with `files` in its root
    besides, by their paths from there; `board` and `sockets` are
    `run_the_guest`'s.
    """
    initramfs = Path(directory) / "initramfs.cpio"
    initramfs.write_bytes(
        (GUEST / "initramfs.cpio").read_bytes()
        + the_program(program)
        + archive(files or {})
    )
    said, _ = run_the_guest(
        board,
        sockets,
        ["-initrd", str(initramfs), "-append", kernel_arguments],
        memory_mib=512,
        patience=PATIENCE,
    )
    return said


def run_the_guest(
    board: GuestAcceleratorBoard | None,
    sockets: list[Path],
    arguments: list[str],
    *,
    memory_mib: int,
    patience: float,
) -> tuple[list[str], float]:
    """What the guest says, a line each, and how long it took on the wall.

    QEMU boots the guest's kernel with `memory_mib` MiB, the cards served
    at `sockets`, and `arguments` besides. It is waited for until it ends,
    or for `patience` seconds at most, and `board` pumped meanwhile, unless
    it is None: then another process serves the cards. Fails unless the
    guest said it was done.
    """
    qemu = subprocess.Popen(
        [
            QEMU,
            *("-machine", "q35"),
            *accelerator(),
            *qemu_arguments(sockets, memory_mib=memory_mib),
            *("-nodefaults", "-display", "none", "-no-reboot"),
            *("-serial", "stdio", "-monitor", "none"),
            *("-kernel", str(GUEST / "bzImage")),
            *arguments,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    said: list[str] = []
    reader = threading.Thread(
        target=lambda: said.extend(line.rstrip() for line in qemu.stdout),
        daemon=True,
    )
    reader.start()
    started = time.monotonic()
    try:
        if board is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                qemu.wait(patience)
        else:
            pump(
                board.platform,
                far_ends=board.far_ends,
                until=lambda: (
                    qemu.poll() is not None
                    or time.monotonic() - started > patience
                ),
            )
    finally:
        if qemu.poll() is None:
            qemu.kill()
        qemu.wait()
        reader.join()  # QEMU has gone, so its output has ended
    if "guest: done" not in said:
        pytest.fail(
            f"The guest did not finish in {patience} s. It said:\n"
            + "\n".join(said[-300:])
        )
    return said, time.monotonic() - started


def the_program(program: Path) -> bytes:
    """The program for the guest, and the package it uses, as an archive.

    The init runs `/program`, whose `__main__.py` is the program, with the
    package's pure Python beside it, and the other programs for the guest,
    which it may import from: the simulator's extension stays here.
    """
    return archive(
        {
            "program/__main__.py": program.read_bytes(),
            **{
                f"program/{path.name}": path.read_bytes()
                for path in sorted(PROGRAM.parent.glob("*.py"))
            },
            **{
                f"program/socpuppet/{path.relative_to(PACKAGE)}": (
                    path.read_bytes()
                )
                for path in sorted(PACKAGE.rglob("*.py"))
            },
        }
    )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenTheGuestBootsWithFourCards:
    def test_its_linux_finds_four_of_the_puppets_accelerators(self, guest_said):
        # As Linux writes them in sysfs.
        card = [
            f"{VENDOR_ID:#06x}",
            f"{DEVICE_ID:#06x}",
            f"{ACCELERATOR_CLASS:#08x}",
        ]
        cards = [
            line
            for line in guest_said
            if line.startswith("guest: pci ") and line.split()[3:] == card
        ]

        assert len(cards) == CARDS, "\n".join(guest_said)

    def test_each_card_keeps_what_the_guest_wrote_to_its_register(
        self, guest_said
    ):
        # guest: card FUNCTION wrote VALUE kept VALUE
        cards = [
            line.split()
            for line in guest_said
            if line.startswith("guest: card ")
        ]

        assert len(cards) == CARDS, "\n".join(guest_said)
        for words in cards:
            assert words[4] == words[6], " ".join(words)

    def test_the_cards_driver_binds_each_card_as_an_accel_device(
        self, guest_said
    ):
        bound = sorted(
            (found["driver"], found["device"])
            for line in guest_said
            if (found := BOUND.fullmatch(line)) is not None
        )

        assert bound == [
            (DRIVER, f"accel{number}") for number in range(CARDS)
        ], "\n".join(guest_said)

    def test_a_program_in_it_runs_a_job_on_each_card_and_gets_the_answer(
        self, guest_said
    ):
        verdicts = [job["verdict"] for job in jobs(guest_said)]

        assert verdicts == ["right"] * CARDS, "\n".join(guest_said)

    def test_each_cards_interrupt_reaches_the_program(self, guest_said):
        interrupts = [int(job["interrupts"]) for job in jobs(guest_said)]

        assert len(interrupts) == CARDS, "\n".join(guest_said)
        assert all(interrupts), "\n".join(guest_said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenTheGuestBootsWithFourCardsRunningZephyr:
    def test_a_program_in_it_runs_a_job_on_each_card_and_gets_the_answer(
        self, guest_of_zephyr_said
    ):
        verdicts = [job["verdict"] for job in jobs(guest_of_zephyr_said)]

        assert verdicts == ["right"] * CARDS, "\n".join(guest_of_zephyr_said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAProgramInTheGuestDrivesFourCardsByTheirDriver:
    def test_it_runs_a_job_on_each_and_gets_the_answer(
        self, guest_driving_by_the_driver_said
    ):
        said = guest_driving_by_the_driver_said

        verdicts = {job["device"]: job["verdict"] for job in drivers_jobs(said)}

        assert verdicts == {
            f"accel{number}": "right" for number in range(CARDS)
        }, "\n".join(said)

    def test_each_cards_interrupt_comes_during_its_job(
        self, guest_driving_by_the_driver_said
    ):
        said = guest_driving_by_the_driver_said

        interrupts = [int(job["interrupts"]) for job in drivers_jobs(said)]

        assert len(interrupts) == CARDS, "\n".join(said)
        assert all(interrupts), "\n".join(said)

    def test_the_driver_says_that_each_boots_itself(
        self, guest_driving_by_the_driver_said
    ):
        said = guest_driving_by_the_driver_said

        assert how_they_boot(said) == ["itself"] * CARDS, "\n".join(said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAProgramInTheGuestDrivesFourCardsRunningZephyrByTheirDriver:
    def test_it_runs_a_job_on_each_and_gets_the_answer(
        self, guest_driving_zephyr_by_the_driver_said
    ):
        said = guest_driving_zephyr_by_the_driver_said

        verdicts = {job["device"]: job["verdict"] for job in drivers_jobs(said)}

        assert verdicts == {
            f"accel{number}": "right" for number in range(CARDS)
        }, "\n".join(said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAProgramInTheGuestStopsAndResetsACardByItsDriver:
    def test_an_aborted_run_ends_aborted_at_its_step_and_the_next_job_runs(
        self, guest_stopping_and_resetting_said
    ):
        said = guest_stopping_and_resetting_said

        assert (
            "guest: abort on accel0: ABORTED at step 0; the next job right"
            in said
        ), "\n".join(said)

    def test_a_run_its_program_left_waiting_does_not_keep_the_next_out(
        self, guest_stopping_and_resetting_said
    ):
        said = guest_stopping_and_resetting_said

        assert (
            "guest: closed with a run waiting on accel0; the next job right"
            in said
        ), "\n".join(said)

    def test_a_reset_card_forgets_its_programs_and_refuses_an_old_handle(
        self, guest_stopping_and_resetting_said
    ):
        said = guest_stopping_and_resetting_said

        assert (
            "guest: reset accel0: programs 0; old handle stale; "
            "the next job right" in said
        ), "\n".join(said)

    def test_a_card_reset_behind_the_drivers_back_fails_a_receive_with_eio(
        self, guest_stopping_and_resetting_said
    ):
        said = guest_stopping_and_resetting_said

        assert (
            "guest: reset behind the driver on accel0: not enabled; "
            "poll None; receive EIO; the run lost; the next job right" in said
        ), "\n".join(said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAProgramInTheGuestBringsUpTheBladeByItsDriverAndSysfs:
    def test_the_fabric_manager_makes_the_fabric_through_the_switch(
        self, guest_bringing_up_the_blade_said
    ):
        said = guest_bringing_up_the_blade_said

        assert (
            f"guest: fabric of {CARDS} cards through the switch: ready; "
            "left out none" in said
        ), "\n".join(said)

    def test_the_cards_all_reduce_together_across_the_fabric(
        self, guest_bringing_up_the_blade_said
    ):
        said = guest_bringing_up_the_blade_said

        assert (
            f"guest: all-reduce on {CARDS} cards by their driver: right" in said
        ), "\n".join(said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
@pytest.mark.skipif(
    not has_numpy(),
    reason="🐧 the guest has no numpy: uv run tools/build_guest.py",
)
class TestWhenAProgramInTheGuestAnswersThePromptByItsDriver:
    @pytest.mark.parametrize("split", SPLITS)
    def test_the_cards_answer_with_the_tokens_of_the_python_host(
        self, guest_answering_the_prompt_said, split
    ):
        said = guest_answering_the_prompt_said

        assert answers(said)[split] == python_host_s_answer(), "\n".join(said)

    def test_one_card_alone_answers_with_the_same_tokens(
        self, guest_answering_the_prompt_said
    ):
        said = guest_answering_the_prompt_said

        assert answers(said)["one card"] == python_host_s_answer(), "\n".join(
            said
        )


@pytest.mark.long
@pytest.mark.platform(scope="class")
@pytest.mark.skipif(
    not has_numpy(),
    reason="🐧 the guest has no numpy: uv run tools/build_guest.py",
)
class TestWhenAProgramInTheGuestHasCardsRunningZephyrAnswerThePrompt:
    @pytest.mark.parametrize("how", [*SPLITS, "one card"])
    def test_they_answer_with_the_tokens_of_the_python_host(
        self, guest_of_zephyr_answering_the_prompt_said, how
    ):
        said = guest_of_zephyr_answering_the_prompt_said

        assert answers(said)[how] == python_host_s_answer(), "\n".join(said)


@pytest.mark.long
@pytest.mark.skipif(
    not has_numpy(),
    reason="🐧 the guest has no numpy: uv run tools/build_guest.py",
)
class TestWhenAProgramInTheGuestAnswersThePromptFromCardsPlacedOntoCores:
    @pytest.mark.parametrize("how", [*SPLITS, "one card"])
    def test_they_answer_with_the_tokens_of_the_python_host(
        self, guest_answering_the_prompt_from_cores_said, how
    ):
        said = guest_answering_the_prompt_from_cores_said

        assert answers(said)[how] == python_host_s_answer(), "\n".join(said)


@pytest.mark.long
class TestWhenAProgramInTheGuestBringsUpAsManyCardsAsTheSwitchTakesOnACoreEach:
    def test_the_cards_all_reduce_together_across_the_fabric(
        self, guest_bringing_up_a_full_switch_said
    ):
        said = guest_bringing_up_a_full_switch_said

        assert (
            f"guest: all-reduce on {MOST_ON_A_SWITCH} cards by their driver: "
            "right" in said
        ), "\n".join(said)


@pytest.mark.long
@pytest.mark.platform
@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
@pytest.mark.skipif(
    not has_numpy(),
    reason="🐧 the guest has no numpy: uv run tools/build_guest.py",
)
class TestWhenTheBladeGoesWrongUnderAProgramInTheGuest:
    """Each of the blade's scenarios, Linux the host: what the host's
    software saw and did about it, and the cards' answer after. 💡 The
    cards' clocks run free of the guest's, so where each run is when a
    fault comes depends on the moment, and these hold whatever it is."""

    def test_a_link_down_mid_job_ends_every_cards_run_and_they_answer_after(
        self, played, cards_run
    ):
        lines = played("link down", cards_run)

        ended = [line for line in lines if "'s run ended" in line]
        assert len(ended) == CARDS
        assert any("LINK_DOWN" in line for line in ended)
        assert any(
            line.startswith(f"did reset port {UNLUCKY}") for line in lines
        )
        assert tokens_in(lines) == [python_host_s_answer()]

    def test_a_card_reset_between_jobs_is_given_its_id_and_its_program_again(
        self, played, cards_run
    ):
        lines = played("card reset", cards_run)

        assert given_its_id(UNLUCKY, lines)
        assert [line for line in lines if line.startswith("did load")] == [
            f"did load card {UNLUCKY}'s program again"
        ]
        # They answer once before the reset, and once after.
        assert tokens_in(lines) == [python_host_s_answer()] * 2

    def test_a_card_reset_mid_job_ends_every_cards_run_and_they_answer_after(
        self, played, cards_run
    ):
        lines = played("card reset mid-job", cards_run)

        assert (
            f"saw card {UNLUCKY}'s run was lost to a reset of its card" in lines
        )
        assert sum("'s run ended" in line for line in lines) == CARDS - 1
        assert tokens_in(lines) == [python_host_s_answer()]

    def test_a_route_to_nobody_ends_the_job_and_the_cards_answer_after(
        self, played, cards_run
    ):
        lines = played("route to nobody", cards_run)

        assert [
            line.split(" at step ")[0]
            for line in lines
            if "'s run ended" in line
        ] == [
            f"saw card {number}'s run ended "
            f"{'NO_ROUTE' if number == UNLUCKY else 'ABORTED'}"
            for number in range(CARDS)
        ]
        assert tokens_in(lines) == [python_host_s_answer()]

    def test_a_late_card_is_brought_in_without_disturbing_the_others(
        self, played, cards_run
    ):
        lines = played("late card", cards_run)

        assert f"saw card {LATE} left out of the fabric" in lines
        assert given_its_id(LATE, lines)
        # The three all-reduce before it comes and after, with the
        # programs they kept.
        assert (
            lines.count("did all-reduce on cards 0, 1 and 2, as numpy adds")
            == 2
        )
        assert tokens_in(lines) == [python_host_s_answer()]


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAFabricManagerInTheGuestWatchesTheLinksByInterrupt:
    def test_while_no_link_changes_it_reads_nothing(
        self, guest_watching_a_fabric_said
    ):
        said = guest_watching_a_fabric_said

        assert the_watch("no link changes", said) == (False, 0)

    def test_a_link_that_goes_down_wakes_it_without_its_looking_meanwhile(
        self, guest_watching_a_fabric_said
    ):
        said = guest_watching_a_fabric_said

        saw, reads = the_watch("a link goes down", said)

        assert saw, "\n".join(said)
        assert reads < A_FEW_LOOKS, "\n".join(said)

    def test_a_link_that_went_down_while_it_was_not_watching_is_not_missed(
        self, guest_watching_a_fabric_said
    ):
        said = guest_watching_a_fabric_said

        saw, _ = the_watch("a link went down before", said)

        assert saw, "\n".join(said)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenTwoListenersInTheGuestWaitForTheSwitchsLinks:
    def test_a_link_that_changes_wakes_both(
        self, guest_listening_to_the_links_said
    ):
        said = guest_listening_to_the_links_said

        assert f"{OF_THE_LINKS}a link changed: woke 2 of 2 listeners" in said, (
            "\n".join(said)
        )

    def test_one_is_told_when_the_driver_lets_go_of_the_switch(
        self, guest_listening_to_the_links_said
    ):
        said = guest_listening_to_the_links_said

        assert any(
            line.startswith(
                f"{OF_THE_LINKS}the driver let go: a listener is told"
            )
            for line in said
        ), "\n".join(said)

    def test_a_new_one_is_woken_once_the_driver_has_the_switch_again(
        self, guest_listening_to_the_links_said
    ):
        said = guest_listening_to_the_links_said

        assert (
            f"{OF_THE_LINKS}the driver is back: woke 1 of 1 listeners" in said
        ), "\n".join(said)


@pytest.mark.long
@pytest.mark.platform
class TestWhenAProgramInTheGuestBringsAGridUp:
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize(
        ("rows", "columns"),
        [
            pytest.param(2, 2, id="2 by 2"),
            pytest.param(4, 4, id="4 by 4"),
        ],
    )
    def test_every_card_reaches_every_other_along_its_row_and_then_a_column(
        self, the_grid, rows, columns, cards_run
    ):
        said = the_grid(rows, columns, cards_run)

        assert what_was_reached(said) == every_pair(rows, columns)
        assert what_was_sent(said) == by_the_rule(rows, columns)

    def test_another_program_finds_each_card_ready_only_once_it_is_up(
        self, the_grid
    ):
        said = the_grid(2, 2, "the stand-in")

        assert [line for line in said if "another program" in line] == [
            "before, another program finds ready: 0 of 4 cards",
            "after, another program finds ready: 4 of 4 cards",
        ]


@pytest.mark.long
@pytest.mark.platform
class TestWhenAGridGoesWrongUnderAProgramInTheGuest:
    def test_every_card_reaches_every_other_by_the_detour_and_after_it(
        self, the_grid
    ):
        said = the_grid(2, 3, "the stand-in", scenario="link down")

        assert how_the_pairs_did(said) == how_they_do_with_a_link_down(2, 3)
        assert THE_DETOUR_OF_2_BY_3 in said

    @pytest.mark.parametrize(
        ("scenario", "whens"),
        [
            ("chip reset", grid_talk.RESET),
            ("late chip", grid_talk.LATE),
        ],
    )
    def test_every_card_goes_round_one_that_is_away_until_it_is_let_in(
        self, the_grid, scenario, whens
    ):
        said = the_grid(2, 3, "the stand-in", scenario=scenario)

        assert how_the_pairs_did(said) == how_they_do_without_a_chip(
            2, 3, whens
        )
        assert grid_talk.GIVEN_ITS_ID in said


@pytest.mark.long
@pytest.mark.platform
@pytest.mark.skipif(
    not has_numpy(),
    reason="🐧 the guest has no numpy: uv run tools/build_guest.py",
)
class TestWhenAGridGoesWrongUnderAJobOfTheGuests:
    """Linux has a 4 by 4 grid answer the prompt. 💡 The cards' clocks run
    free of the guest's, so where each run is when a fault comes depends on
    the moment, and these hold whatever it is."""

    def test_the_cards_answer_by_the_detour_and_then_by_the_link(
        self, the_grid
    ):
        said = the_grid(4, 4, "the stand-in", scenario="link down mid-job")

        assert tokens_in(said) == [python_host_s_answer()] * 2
        assert [line for line in said if line.startswith("for them")] == [
            "for them card sent card1 0 accesses",
            f"for them card sent card1 {ACCESSES_A_JOB} accesses",
        ]

    def test_the_cards_answer_once_one_reset_in_the_middle_is_back(
        self, the_grid
    ):
        said = the_grid(4, 4, "the stand-in", scenario="chip reset mid-job")

        assert "saw card 1's run was lost to a reset of its card" in said
        assert grid_talk.GIVEN_ITS_ID in said
        assert tokens_in(said) == [python_host_s_answer()]

    def test_the_cards_answer_once_a_late_one_has_been_brought_in(
        self, the_grid
    ):
        said = the_grid(4, 4, "the stand-in", scenario="chip late for a job")

        assert said.index("saw card 1 left out of the fabric") < said.index(
            grid_talk.GIVEN_ITS_ID
        )
        assert tokens_in(said) == [python_host_s_answer()]


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAProgramInTheGuestLoadsABigProgramByItsDriver:
    def test_a_program_bigger_than_the_kernels_largest_page_runs(
        self, guest_loading_a_big_program_said
    ):
        said = guest_loading_a_big_program_said

        assert (
            "guest: a program of 32 MiB on accel0 by its driver: right" in said
        ), "\n".join(said)


def the_watch(when: str, said: list[str]) -> tuple[bool, int]:
    """The watch of `watch_the_fabric.py`'s at `when`: whether it saw a
    change, and how many registers it read. Fails if the guest said none."""
    for line in said:
        found = WATCH.fullmatch(line)
        if found is not None and found["when"] == when:
            return found["saw"] == "True", int(found["reads"])
    pytest.fail(f"No watch when {when}. The guest said:\n" + "\n".join(said))


def python_host_s_answer() -> str:
    """The tokens M45's Python host answers the prompt with, as letters."""
    return transformer.decode(
        transformer.Transformer().generate(transformer.encode(PROMPT), TOKENS)
    )


def tokens_in(lines: list[str]) -> list[str]:
    """The tokens the cards answered with in a scenario, each time."""
    return [
        line.removeprefix("tokens ")
        for line in lines
        if line.startswith("tokens ")
    ]


def given_its_id(card: int, lines: list[str]) -> bool:
    """Whether the fabric manager gave `card` its ID as it mended."""
    return any(
        line.startswith(f"did give card {card} its ID") for line in lines
    )


def answers(said: list[str]) -> dict[str, str]:
    """What the guest's program said each way of answering gave, by way."""
    return {
        found["how"]: found["tokens"]
        for line in said
        if (found := TOKENS_SAID.fullmatch(line)) is not None
    }


def drivers_jobs(said: list[str]) -> list[re.Match[str]]:
    """What the guest's program said of each card's job by its driver."""
    return [
        job for line in said if (job := DRIVERS_JOB.fullmatch(line)) is not None
    ]


def how_they_boot(said: list[str]) -> list[str]:
    """How the guest's program said each card boots, by its driver."""
    return [
        found["how"]
        for line in said
        if (found := BOOTS.fullmatch(line)) is not None
    ]


def jobs(said: list[str]) -> list[re.Match[str]]:
    """What the guest's program said of each card's job (`JOB`)."""
    return [job for line in said if (job := JOB.fullmatch(line)) is not None]
