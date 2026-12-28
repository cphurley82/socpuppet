"""🐧 A program in the QEMU guest that shows how Linux boots a card.

The card has no flash, and its driver (drivers/accel/socpuppet) boots it
from two files in /lib/firmware/socpuppet. The guest's init
(tools/guest/init) runs this as the driver does so. It is a session at a
root shell and at Python, each line shown and then run, as typed: the
kernel's log of the boot, the boot log the driver keeps, and then the same
with the card reset while the firmware's file is missing.

`examples/card_boot_linux.py` boots the guest that runs it, and step 8 of
docs/labs/card-boot.md walks through what it says.
"""

import struct
import subprocess
from typing import Any

from boot_a_card import BOOT_LOG, FIRMWARE
from drive_the_cards import X, matrices

from socpuppet.accel import open_card
from socpuppet.errors import CardBootError
from socpuppet.user_space import UserSpaceHost

#: Where the firmware's file is put away.
AWAY = "/accelerator_firmware.img"
#: What the lines typed at Python start with: a program for the card that
#: multiplies the matrix `x` by one of its own, and what they call.
NAMES: dict[str, Any] = {
    "UserSpaceHost": UserSpaceHost,
    "open_card": open_card,
    "program": matrices(),
    "struct": struct,
    "x": X,
}


def say(line: str) -> None:
    """Say `line` on the console, before whatever comes after it."""
    print(line, flush=True)


def shell(command: str) -> None:
    """Run `command` in the guest's shell, showing it first."""
    say(f"# {command}")
    subprocess.run(command, shell=True, check=True)


def python(line: str) -> None:
    """Run `line` as Python's prompt does, showing it first.

    What it comes to is printed. Of a boot that failed, the last line of
    what Python would print.
    """
    say(f">>> {line}")
    try:
        exec(compile(line, "<console>", "single"), NAMES)
    except CardBootError as error:
        say(f"{type(error).__name__}: {error}")


def run_the_program() -> None:
    """Load the program into the card, and run it."""
    python("handle = host.carry_out(card.load(program.image()))")
    python('struct.unpack("<4f", host.carry_out(card.run(handle, x, 16)))')


def main() -> None:
    """Look at the boot, and then at one with a file missing."""
    python("host = UserSpaceHost()")
    python('card = open_card("/dev/accel/accel0")')
    run_the_program()
    shell("dmesg | grep socpuppet_accel")
    shell(f"cat {BOOT_LOG}")

    shell("dmesg -c > /dev/null")
    shell(f"mv {FIRMWARE} {AWAY}")
    python("host.carry_out(card.reset())")
    shell("dmesg | grep socpuppet_accel")

    shell(f"mv {AWAY} {FIRMWARE}")
    python("host.carry_out(card.reset())")
    run_the_program()


if __name__ == "__main__":
    main()
