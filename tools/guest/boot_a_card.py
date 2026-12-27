"""🐧 A program in the QEMU guest that says how a card with no flash booted.

Such a card has only the program in its ROM at power-on, and the card's
driver (drivers/accel/socpuppet) hands it the rest, from two files in
/lib/firmware/socpuppet (docs/models/card-linux-driver.md). The guest's
init (tools/guest/init) runs this once the driver has bound the card, as
accel0. It runs a job on the card, and says on the console what the card
said as it booted, which the driver keeps and gives the kernel's log too:

    guest: boot: at first: the next job right
    guest: boot: at first: its boot log: loader: ...
    guest: boot: at first: the kernel's log: the card says: loader: ...

Then it has the driver reset the card, which boots it again:

    guest: boot: reset: the next job right
"""

import errno
import fcntl
import os
import subprocess
from pathlib import Path

from drive_the_cards_by_their_driver import function_of
from stop_and_reset_a_card import DEVICE, HOST, the_next_job

from socpuppet.accel import DRM_IOCTL_SOCPUPPET_RESET, open_card

#: Where the driver keeps what the card said as it last booted: in debugfs,
#: Linux's file system for looking into its drivers, by the card's address.
BOOT_LOG = Path("/sys/kernel/debug/accel") / function_of("accel0") / "boot_log"


def say(when: str, what: str) -> None:
    """Say on the guest's console what was seen, and when."""
    print(f"guest: boot: {when}: {what}", flush=True)


def the_kernels_log() -> list[str]:
    """What the kernel's log has of the card, less the driver's name."""
    said = subprocess.run(
        ["dmesg"], capture_output=True, text=True, check=True
    ).stdout
    of_the_card = f"socpuppet_accel {function_of('accel0')}: "
    return [
        line.partition(of_the_card)[2]
        for line in said.splitlines()
        if of_the_card in line
    ]


def a_job() -> str:
    """Open the card, and run a job on it: whether its answer is right."""
    card = open_card(DEVICE)
    try:
        return f"the next job {the_next_job(card)}"
    finally:
        HOST.carry_out(card.close())


def reset() -> str:
    """Have the driver reset the card, and run a job on it."""
    device = os.open(DEVICE, os.O_RDWR)
    try:
        fcntl.ioctl(device, DRM_IOCTL_SOCPUPPET_RESET)
    except OSError as error:
        return f"{errno.errorcode[error.errno or 0]}"
    finally:
        os.close(device)
    return a_job()


def say_what_was_logged(when: str) -> None:
    """Say what the card's boot log has, and what the kernel's has."""
    for line in BOOT_LOG.read_text().splitlines():
        say(when, f"its boot log: {line}")
    for line in the_kernels_log():
        say(when, f"the kernel's log: {line}")


def main() -> None:
    """Say how the card booted, and how it does each time after."""
    say("at first", a_job())
    say_what_was_logged("at first")
    say("reset", reset())


if __name__ == "__main__":
    main()
