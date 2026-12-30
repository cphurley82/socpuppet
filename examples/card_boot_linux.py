"""🐧 Linux boots an accelerator card that has no flash, from two files.

    🐧 Linux, in a QEMU guest              the simulation, in this process
    ┌───────────────────────────┐          ┌─────────────────────────────┐
    │ /lib/firmware/socpuppet/  │          │ the card: a RISC-V CPU, and │
    │   accelerator_loader.img  │ vfio-user│ in its ROM the one program  │
    │   accelerator_firmware.img├══════════┤ it has at power-on          │
    │ socpuppet_accel, a driver │          │                             │
    └───────────────────────────┘          └─────────────────────────────┘

🎓 On a real machine the host's part in a card's boot is played by the
card's driver, in the kernel. Here QEMU, an open emulator, runs a virtual
machine with a Linux of its own, the guest, and the simulated card is on
its PCI bus. The driver finds the card there and boots it, and then
tools/guest/look_at_a_boot.py, a program in the guest, shows the kernel's
log of it, and what it looks like when the firmware's file is missing.

docs/labs/card-boot.md, step 8, walks through what this prints. What boots
the guest here boots it for examples/card_users_linux.py and
examples/card_errors_linux.py too.

Run it:                    python examples/card_boot_linux.py

It needs what step 8 of docs/setup.md builds, and the card's three programs,
which are found as `socpuppet.images` finds any: in SOCPUPPET_FIRMWARE_DIR,
in build/firmware in a checkout, or else fetched into your cache the first
time. With any of it missing the example says so and counts as not run,
unless it is a program and SOCPUPPET_REQUIRE_FIRMWARE is set, as it is in
CI, where that is a failure.
"""

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from socpuppet import _core, images, initramfs
from socpuppet.accelerator_boot import FIRMWARE_FILE, LOADER_FILE
from socpuppet.boards.accelerator_card import real_images
from socpuppet.boards.boot import from_host
from socpuppet.boards.guest_accelerator import (
    guest_accelerator,
    listen,
    qemu_arguments,
)
from socpuppet.pump import pump

REPOSITORY = pathlib.Path(__file__).resolve().parents[1]
QEMU = "qemu-system-x86_64"
# What the guest runs.
PROGRAM = REPOSITORY / "tools" / "guest" / "look_at_a_boot.py"
# Where its Linux looks for the files of the card's driver.
FIRMWARE = "lib/firmware/socpuppet"
# The guest's memory, and how long it may take, in seconds: a slow machine's
# minutes, where a quick one's is some seconds.
MEMORY_MIB = 512
PATIENCE = 300

# ctest's code for "could not be run here", which is not a failure.
COULD_NOT_RUN = 77


def the_guest_in(directory):
    """The guest's kernel and its root, as tools/build_guest.py made them.

    Stops, saying what to do, if this machine cannot boot it.
    """
    kernel, root = directory / "bzImage", directory / "initramfs.cpio"
    for there, what in (
        (_core.has_vfio_user, "a build of socpuppet with libvfio-user"),
        (shutil.which(QEMU), QEMU),
        (kernel.exists() and root.exists(), f"the QEMU guest in {directory}"),
    ):
        if not there:
            print(
                f"🐧 This needs {what}, and there is none here. Step 8 of "
                "docs/setup.md has the commands."
            )
            sys.exit(COULD_NOT_RUN)
    return kernel, root


def the_cards_programs():
    """The program in the card's ROM, and the two its host has for it."""
    try:
        return images.find("rom_accelerator.elf"), real_images()
    except FileNotFoundError as missing:
        if os.environ.get("SOCPUPPET_REQUIRE_FIRMWARE"):
            sys.exit(str(missing))
        print(missing)
        sys.exit(COULD_NOT_RUN)


def the_guests_files(good):
    """What the guest has in its root besides: by path, each file's bytes."""
    return {
        f"{FIRMWARE}/{LOADER_FILE}": good.loader,
        f"{FIRMWARE}/{FIRMWARE_FILE}": good.firmware,
        **initramfs.what_the_init_runs(PROGRAM),
    }


def a_card_with(rom):
    """A board with one card that has no flash, and `rom` in its ROM."""
    board = guest_accelerator(boot=from_host)
    board.platform.build()
    board.platform.load_elf(rom, via=board.card.cpu.socket)
    return board


def boot_linux(kernel, root, board, directory):
    """Start QEMU, with the card in a slot of its machine."""
    # With KVM the guest's instructions run on this machine's own CPU. Where
    # /dev/kvm is not to be opened, QEMU translates them, a little slower.
    has_kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
    accelerator = ("kvm", "host") if has_kvm else ("tcg", "max")
    sockets = listen(board, directory)
    return subprocess.Popen(
        [
            *(QEMU, "-machine", "q35", "-nodefaults", "-no-reboot"),
            *("-accel", accelerator[0], "-cpu", accelerator[1]),
            *qemu_arguments(sockets, memory_mib=MEMORY_MIB),
            *("-display", "none", "-serial", "stdio", "-monitor", "none"),
            *("-kernel", str(kernel), "-initrd", str(root)),
            *("-append", "console=ttyS0 panic=-1 quiet"),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def show(qemu, said):
    """Print what the guest says as it says it, and keep it in `said`."""
    for line in qemu.stdout:
        said.append(line.rstrip())
        print(said[-1], flush=True)


def run_in_a_guest(kernel, root, board, files, *, cues=None):
    """Boot Linux with the board's card in a slot, and print what it says.

    `files` are the guest's besides its root's, by path, the program its
    init runs among them. `cues` has what to do, between two moments of the
    simulation, once the guest has said a line: by that line. Stops if the
    program does not get to its end.
    """
    said = []
    cues = cues or {}
    answered = 0

    def answer():
        """Do what the guest has said a cue for since the last time."""
        nonlocal answered
        for line in said[answered:]:
            answered += 1
            if line in cues:
                cues[line]()

    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        # Linux unpacks archives that come one after the other as one.
        whole = pathlib.Path(directory, "root.cpio")
        whole.write_bytes(root.read_bytes() + initramfs.archive(files))
        print("🧦 Booting 🐧 Linux in QEMU, with the card in a slot.\n")
        started = time.monotonic()
        qemu = boot_linux(kernel, whole, board, directory)
        reader = threading.Thread(target=show, args=(qemu, said))
        reader.start()
        try:
            # The card is simulated in this process while the guest runs.
            pump(
                board.platform,
                far_ends=board.far_ends,
                until=lambda: (
                    answer()
                    or qemu.poll() is not None
                    or time.monotonic() - started > PATIENCE
                ),
            )
        finally:
            qemu.kill()
            qemu.wait()
            reader.join()

    if "guest: done" not in said or "guest: the program failed" in said:
        sys.exit(
            "\n❌ The guest did not get to the end of its program. If QEMU or "
            "the guest is out of date, this says so:\n"
            "    uv run python tools/doctor.py vfio-user\n"
            "    uv run tools/build_guest.py"
        )
    print(f"\n✅ It took {time.monotonic() - started:.0f} s on the wall.")


def the_guest_asked_for(description):
    """The guest that the command line names, by `--guest`, or the usual."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--guest",
        type=pathlib.Path,
        default=REPOSITORY / "build" / "guest",
        help="where tools/build_guest.py put the guest (build/guest)",
    )
    return the_guest_in(parser.parse_args().guest)


if __name__ == "__main__":
    kernel, root = the_guest_asked_for(__doc__.partition("\n")[0])
    rom, good = the_cards_programs()
    run_in_a_guest(kernel, root, a_card_with(rom), the_guests_files(good))
