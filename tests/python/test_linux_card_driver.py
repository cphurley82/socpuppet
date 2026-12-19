"""Linux on the simulated RISC-V host drives a card through its driver.

    host ══ root port 0 ══ card 0      🎭 each card's firmware is the
         ══ root port 1 ══ card 1         stand-in
         ══ root port 2 ══ card 2
         ══ root port 3 ══ card 3

The host's Linux is the firmware's, booted the quick way. Over a 9p share
it is given the card's driver (drivers/accel/socpuppet), DRM's module
with the compute accelerator subsystem in, and Python, which
tools/build_host_driver.py builds against the firmware's own build of the
kernel; and a program, tools/guest/drive_the_cards_by_their_driver.py,
with socpuppet's Python package as it is in the checkout. Linux loads the
modules, the driver binds each card beneath its root port, and the program
runs a job on one through the runtime, as it does in the QEMU guest.

⚠️ Each instruction is interpreted, so this is the long tier's: a boot of
about a minute and a job of about three, on this machine's wall clock.
"""

import shutil
from pathlib import Path

import pytest

import socpuppet as sp
from console import plain
from devicetree_compiler import needs_dtc
from linux_shell import (
    a_host_with_the_initramfs,
    run_to_the_prompt,
    type_and_wait_for_the_prompt,
)
from socpuppet import linux

pytestmark = [needs_dtc, pytest.mark.long]

REPO = Path(__file__).resolve().parents[2]
#: What tools/build_host_driver.py lays out for the host to mount.
SHARE = REPO / "build" / "host-driver" / "share"
DRIVER_SOURCE = REPO / "drivers" / "accel" / "socpuppet"
PROGRAM = REPO / "tools" / "guest" / "drive_the_cards_by_their_driver.py"
PACKAGE = REPO / "python" / "socpuppet"
CARDS = 4
#: Where the root ports are: on the root complex's bus, 0.
ROOT_BUS = "0000:00:"
#: Room for Python beside Linux: the host's 64 MiB is not.
RAM = 192 * 1024 * 1024
#: Where Linux mounts the share, by the tag the host gives it.
MOUNT = "mount -t 9p -o trans=virtio,version=9p2000.L socpuppet /mnt"
#: How long, in simulated time, Python has to start and run the job: a job
#: on each of four cards took 7 min 20 s, so a job on one has room.
A_JOB_TAKES = sp.ms(1_200_000)


def what_is_missing() -> str | None:
    """Why the share cannot be used, if it cannot."""
    load = SHARE / "modules" / "load"
    if not load.is_file():
        return "🐧 no driver for the host: uv run tools/build_host_driver.py"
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
    """A host with four cards beneath root ports, booted to Linux's prompt,
    with the share mounted and the modules loaded."""
    if (missing := what_is_missing()) is not None:
        pytest.skip(missing)
    share = tmp_path_factory.mktemp("share")
    shutil.copytree(SHARE, share, dirs_exist_ok=True)
    program = share / "program"
    shutil.copytree(PROGRAM.parent, program, ignore=_not_python)
    shutil.copy(PROGRAM, program / "__main__.py")
    shutil.copytree(PACKAGE, program / "socpuppet", ignore=_not_python)
    board = a_host_with_the_initramfs(
        firmware, cards=CARDS, root_ports=True, ram=RAM, share=share
    )
    assert run_to_the_prompt(board), (
        "Linux never prompted. The virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    for command in (
        MOUNT,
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
        said = the_program_on(linux_with_the_driver, "accel0")

        assert "job on accel0 by its driver: right" in said, said


def the_program_on(board, device):
    """What the program says, run with the share's Python on `device`."""
    return linux.ask(
        board,
        "LD_LIBRARY_PATH=/mnt/usr/lib PYTHONHOME=/mnt/usr NO_COLOR=1 "
        f"/mnt/usr/bin/python3 /mnt/program {device}",
        within=A_JOB_TAKES,
    )
