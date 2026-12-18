"""🐧 Linux in a QEMU guest finds the accelerator cards, through vfio-user.

The board is socpuppet.boards.guest_accelerator's: four cards, each served
to the guest by an sp.VfioUserHost. QEMU boots the guest that
tools/build_guest.py builds, whose init (tools/guest/init) says what it
finds on its PCI bus, writes a register of each card and reads it back,
and powers the guest off. With KVM where /dev/kvm opens, and QEMU's own
translation where it does not.

They run only where this machine has all of it: what 🩺 the doctor's
`vfio-user` area asks for, QEMU 10.1 or later among it, a build of
socpuppet with libvfio-user, and the guest. Each that is missing skips
them, saying how to get it.
"""

from __future__ import annotations

import importlib.util
import os
import platform
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from socpuppet import _core
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
    scripted_firmware,
)
from socpuppet.boards.guest_accelerator import (
    guest_accelerator,
    listen,
    qemu_arguments,
)
from socpuppet.pump import pump

REPO = Path(__file__).resolve().parents[2]
DOCTOR = REPO / "tools" / "doctor.py"
GUEST = REPO / "build" / "guest"
QEMU = "qemu-system-x86_64"
CARDS = 4
#: How long, on the wall, the guest is given to boot, look and power off:
#: it takes about 3 s under QEMU's translation on a busy 24-core machine,
#: so this is room for a slow one, and fails one that never finishes.
PATIENCE = 300.0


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
    return None


pytestmark = pytest.mark.skipif(
    (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
)


def accelerator() -> list[str]:
    """KVM's, if /dev/kvm opens, or QEMU's own translation."""
    try:
        os.close(os.open("/dev/kvm", os.O_RDWR))
    except OSError:
        return ["-accel", "tcg"]
    return ["-accel", "kvm", "-cpu", "host"]


@pytest.fixture(scope="class")
def guest_said() -> list[str]:
    """What the guest's init said, a line each, with its four cards."""
    board = guest_accelerator(
        cards=CARDS,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
    )
    board.platform.build()
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        sockets = listen(board, directory)
        qemu = subprocess.Popen(
            [
                QEMU,
                *("-machine", "q35"),
                *accelerator(),
                *qemu_arguments(sockets, memory_mib=512),
                *("-nodefaults", "-display", "none", "-no-reboot"),
                *("-serial", "stdio", "-monitor", "none"),
                *("-kernel", str(GUEST / "bzImage")),
                *("-initrd", str(GUEST / "initramfs.cpio")),
                *("-append", "console=ttyS0 panic=-1 quiet"),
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
            pump(
                board.platform,
                far_ends=board.hosts,
                until=lambda: (
                    qemu.poll() is not None
                    or time.monotonic() - started > PATIENCE
                ),
            )
        finally:
            if qemu.poll() is None:
                qemu.kill()
            qemu.wait()
            reader.join()  # QEMU has gone, so its output has ended
    if "guest: done" not in said:
        pytest.fail(
            f"The guest did not finish in {PATIENCE} s. It said:\n"
            + "\n".join(said)
        )
    return said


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
