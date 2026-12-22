"""🐧 vLLM, on Linux in the QEMU guest, serves a prompt from four cards.

    the vLLM guest: the operator ══ the driver ══╗  the simulation:
                    vLLM's workers ══ the driver ══╬══ four cards, 🎭 the switch
                                    vfio-user ═════╝

The board is socpuppet.boards.guest_accelerator's: four cards and the
scale-up switch's management function, each served to the guest by an
sp.VfioUserHost. QEMU boots the vLLM guest: the kernel tools/build_guest.py
builds, on the root disk tools/build_vllm_guest.py makes (Ubuntu's base,
Python, PyTorch and vLLM, at the versions uv.lock pins). The checkout's
socpuppet package, its vLLM plugin and the card's driver are given to it
on a share, and stories42M on another. Its init loads the driver, which
binds each card as /dev/accel/accelN, and runs
tools/vllm_guest/serve_a_prompt.py: the operator brings the fabric up
through the switch, then vLLM serves M54's prompt through the plugin,
split four ways, each of its workers a rank whose card it drives through
the driver, the all-reduces carried by the cards across the scale-up
link. It must answer with plain vLLM's tokens on the CPU
(`vllm_serving.REFERENCE`), on 🎭 the stand-in for the cards' firmware and
on their Zephyr firmware. With KVM where /dev/kvm opens, and QEMU's own
translation where it does not, where it takes minutes.

They run only where this machine has all of it: what test_qemu_guest.py
asks for, the vLLM guest's disk, and PyTorch here, to fetch the model.
Each that is missing skips them, saying how to get it.
"""

from __future__ import annotations

import json
import re
import tempfile
import tomllib
from pathlib import Path
from typing import NamedTuple

import pytest

from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import (
    GuestAcceleratorBoard,
    guest_accelerator,
    listen,
)
from test_qemu_guest import DRIVER_BUILT, run_the_guest
from test_qemu_guest import what_is_missing as what_the_guest_is_missing
from vllm_serving import PROMPT, REFERENCE, STORIES42M, TOKENS

REPO = Path(__file__).resolve().parents[2]
#: The vLLM guest's root disk, and what it is made from.
DISK = REPO / "build" / "vllm-guest" / "root.ext4"
MADE_FROM = (
    REPO / "uv.lock",
    REPO / "tools" / "build_vllm_guest.py",
    REPO / "tools" / "vllm_guest" / "init",
)
#: The shares the guest's init mounts, each at /<tag> (MOUNT_POINTS in
#: tools/build_vllm_guest.py): the program, and the model.
PROGRAM_TAG = "program"
MODEL_TAG = "model"
#: What the guest is given to run, and what it runs with.
PROGRAM = REPO / "tools" / "vllm_guest" / "serve_a_prompt.py"
PACKAGE = REPO / "python" / "socpuppet"
PLUGIN = REPO / "plugins" / "vllm"
CARDS = 4
#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
MiB = 1024 * 1024
#: Each card's memory: room for its quarter of stories42M, 40 MB, whole.
CARD_MEMORY = 256 * MiB
#: The guest's memory and its CPUs: vLLM's engine and its four workers each
#: import PyTorch and vLLM, and each worker compiles its rank's model.
MEMORY_MIB = 8192
CPUS = 8
#: How long, on the wall, the guest is given to boot, serve and power off:
#: about five minutes under QEMU's translation on a 24-core machine with
#: other work running, so this is room for a slower one.
PATIENCE = 1800.0
#: What the guest's program says each card sent across the scale-up link.
SENT = re.compile(r"card\d+ (?P<writes>\d+) writes of \d+ bytes")
#: What Linux is told as it boots: its console, to stop at a panic, its
#: root, read-only, and room set aside for the driver's buffers in one
#: piece (CMA), which each card's program is loaded from whole. After `--`,
#: the arguments of the program its init runs.
KERNEL_ARGUMENTS = (
    "console=ttyS0 panic=-1 quiet root=/dev/vda ro cma=512M -- "
    f'/{MODEL_TAG} --prompt "{PROMPT}" --tokens {TOKENS} '
    f"--tensor-parallel {CARDS}"
)


def what_is_missing() -> str | None:
    """What this machine lacks to boot the vLLM guest, and how to get it."""
    if missing := what_the_guest_is_missing():
        return missing
    if not DISK.exists():
        return "there is no vLLM guest: uv run tools/build_vllm_guest.py"
    if any(made.stat().st_mtime > DISK.stat().st_mtime for made in MADE_FROM):
        return (
            "the vLLM guest is older than what it is made from: "
            "uv run tools/build_vllm_guest.py"
        )
    return None


pytestmark = [
    pytest.mark.skipif(
        (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
    ),
    pytest.mark.long,
]


@pytest.fixture(scope="module")
def model() -> Path:
    """stories42M, as transformers has it: fetched the first time."""
    pytest.importorskip(
        "torch",
        reason="🧵 PyTorch is not installed, to fetch the model: "
        "`uv sync --group vllm` brings it",
        exc_type=ImportError,
    )
    from socpuppet import stories

    return stories.fetch_stories42m(STORIES42M)


@pytest.fixture(scope="class")
def served_on_the_stand_in(model) -> Served:
    """What the guest said, with 🎭 the stand-in for each card's firmware."""
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
        scale_up=True,
        memory_size=CARD_MEMORY,
    )
    board.platform.build()
    return served(board, model)


@pytest.fixture(scope="class")
def served_on_zephyr(firmware, model) -> Served:
    """What the guest said, with four cards each running Zephyr."""
    image = firmware(IMAGE)
    board = guest_accelerator(
        cards=CARDS, scale_up=True, memory_size=CARD_MEMORY
    )
    board.platform.build()
    for card in board.cards:
        board.platform.load_elf(image, via=card.cpu.socket)
    return served(board, model)


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromFourCardsOnTheStandIn:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_on_the_stand_in, record_property
    ):
        run = served_on_the_stand_in

        assert answer(run)["tokens"] == REFERENCE, run.tail()
        record_property("report", report("the stand-in", run))

    def test_every_card_sends_its_part_across_the_scale_up_link(
        self, served_on_the_stand_in
    ):
        run = served_on_the_stand_in

        sent = writes_across_the_link(run)
        assert [writes > 0 for writes in sent] == [True] * CARDS, run.tail()


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromFourCardsRunningZephyr:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_on_zephyr, record_property
    ):
        run = served_on_zephyr

        assert answer(run)["tokens"] == REFERENCE, run.tail()
        record_property("report", report("Zephyr", run))

    def test_every_card_sends_its_part_across_the_scale_up_link(
        self, served_on_zephyr
    ):
        run = served_on_zephyr

        sent = writes_across_the_link(run)
        assert [writes > 0 for writes in sent] == [True] * CARDS, run.tail()


class Served(NamedTuple):
    """A run of the vLLM guest: what it said, and how long it took."""

    #: What the guest said on its console, a line each.
    said: list[str]
    #: Seconds on the wall, from QEMU's start to its end.
    wall: float

    def tail(self) -> str:
        """The end of what the guest said, to show with a failure."""
        return "\n".join(self.said[-200:])


def served(board: GuestAcceleratorBoard, model: Path) -> Served:
    """The vLLM guest's run, booted with `board`'s cards."""
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        sockets = listen(board, directory)
        program = Path(directory) / PROGRAM_TAG
        lay_out_the_program(program)
        said, wall = run_the_guest(
            board,
            sockets,
            [
                *("-smp", str(CPUS)),
                *("-drive", f"file={DISK},format=raw,if=virtio,readonly=on"),
                *shared(program, PROGRAM_TAG),
                *shared(model, MODEL_TAG),
                *("-append", KERNEL_ARGUMENTS),
            ],
            memory_mib=MEMORY_MIB,
            patience=PATIENCE,
        )
    return Served(said, wall)


def shared(folder: Path, tag: str) -> list[str]:
    """QEMU's arguments to share `folder` with the guest, read-only."""
    return [
        "-virtfs",
        f"local,path={folder},mount_tag={tag},security_model=none,readonly=on",
    ]


def lay_out_the_program(program: Path) -> None:
    """The program for the guest, with what it imports, in `program`.

    `__main__.py` is the program; beside it are the package's pure Python
    and the plugin's, as they are in the checkout, with what vLLM finds
    the plugin by, its entry point, written as an installed package has
    it; and the card's driver, built for the guest's kernel. The
    simulator's extension stays here.
    """
    program.mkdir()
    (program / "__main__.py").write_bytes(PROGRAM.read_bytes())
    for source in (PACKAGE, PLUGIN / "socpuppet_vllm"):
        for path in source.rglob("*.py"):
            copy = program / source.name / path.relative_to(source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(path.read_bytes())
    project = tomllib.loads((PLUGIN / "pyproject.toml").read_text())["project"]
    name = project["name"].replace("-", "_")
    metadata = program / f"{name}-{project['version']}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        f"Name: {project['name']}\nVersion: {project['version']}\n"
    )
    (metadata / "entry_points.txt").write_text(
        "".join(
            f"[{group}]\n"
            + "".join(
                f"{point} = {target}\n" for point, target in points.items()
            )
            for group, points in project["entry-points"].items()
        )
    )
    (program / DRIVER_BUILT.name).write_bytes(DRIVER_BUILT.read_bytes())


def answer(run: Served) -> dict:
    """vLLM's answer, the line of JSON it printed: fails unless it is one."""
    answers = [line for line in run.said if line.startswith("{")]
    if len(answers) != 1:
        pytest.fail(
            f"vLLM gave {len(answers)} answers. The guest said:\n" + run.tail()
        )
    (answered,) = answers
    return json.loads(answered)


def writes_across_the_link(run: Served) -> list[int]:
    """How many writes each card sent across the link, as the guest said.

    💡 The tokens alone would be the same had vLLM worked them out on the
    guest's CPU: the switch's counters say the cards did.
    """
    return [
        int(sent["writes"])
        for line in run.said
        if "across the link" in line
        for sent in SENT.finditer(line)
    ]


def report(cards_run: str, run: Served) -> str:
    """The run in words: its tokens, its times and what crossed the link."""
    answered = answer(run)
    crossed = next(
        (line for line in run.said if "across the link" in line),
        "the guest did not say what crossed the link",
    )
    return (
        f"🐧 vLLM in the guest on four cards, {cards_run}: {PROMPT!r} → "
        f"{answered['tokens']} {answered['text']!r}, the engine started in "
        f"{answered['started']:.1f} s and answered in "
        f"{answered['answered']:.1f} s; the guest took {run.wall:.0f} s on "
        f"the wall; {crossed}"
    )
