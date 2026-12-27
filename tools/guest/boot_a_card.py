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
    guest: boot: an older program: flags 1, in 8 bytes

Then it takes the driver away from the card and gives it back, which finds
the firmware running, says nothing of a boot, and boots nothing; and once
more with the card reset, and the driver taken away before it has booted it:

    guest: boot: bound again: the next job right
    guest: boot: taken away in the middle of a boot: the next job right

And each time with something wrong with a file, which the driver finds and
reports, in the kernel's log and to a program that asks for the card; and
last with the files mended:

    guest: boot: no loader: reset ENOENT: the loader
    guest: boot: no loader: enable ENOENT: the loader
    guest: boot: no loader: the kernel's log: cannot boot the card: ...
    guest: boot: a damaged firmware: reset ENOEXEC: the firmware: BAD_CRC
    guest: boot: mended: the next job right

A card that cannot be booted at all it says that of, and no more:

    guest: boot: at first: enable ETIME: at its stage STARTING
"""

import errno
import fcntl
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from drive_the_cards_by_their_driver import function_of
from stop_and_reset_a_card import DEVICE, HOST, the_next_job

from socpuppet.accel import (
    DRM_IOCTL_SOCPUPPET_ENABLE,
    DRM_IOCTL_SOCPUPPET_STATE,
    AccelCardDriver,
    open_card,
)
from socpuppet.ops import Steps
from socpuppet.regs import accelerator_rings
from socpuppet.sysfs import SysfsFunction

#: Where the driver keeps what the card said as it last booted: in debugfs,
#: Linux's file system for looking into its drivers, by the card's address.
ADDRESS = function_of("accel0")
BOOT_LOG = Path("/sys/kernel/debug/accel") / ADDRESS / "boot_log"
#: And where it is told which cards to let go of, and to take.
DRIVER = Path("/sys/bus/pci/drivers/socpuppet_accel")
#: The files the driver boots the card from.
FILES = Path("/lib/firmware/socpuppet")
LOADER = FILES / "accelerator_loader.img"
FIRMWARE = FILES / "accelerator_firmware.img"


def say(when: str, what: str) -> None:
    """Say on the guest's console what was seen, and when."""
    print(f"guest: boot: {when}: {what}", flush=True)


def the_kernels_log() -> list[str]:
    """What the kernel's log has of the card, less the driver's name.

    Since it was last asked: `dmesg -c` clears the log.
    """
    said = subprocess.run(
        ["dmesg", "-c"], capture_output=True, text=True, check=True
    ).stdout
    of_the_card = f"socpuppet_accel {ADDRESS}: "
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
    failed = why_it_fails(AccelCardDriver.reset)
    return f"reset {failed}" if failed else a_job()


def bind_again(*, between: Callable[[], None] = lambda: None) -> None:
    """Take the driver away from the card, and give it back.

    `between` is called while the card has no driver.
    """
    (DRIVER / "unbind").write_text(ADDRESS)
    between()
    (DRIVER / "bind").write_text(ADDRESS)


def reset_by_its_register() -> None:
    """Reset the card, which its driver has let go of."""
    with SysfsFunction(ADDRESS) as function:
        function.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)


def why_it_fails(ask: Callable[[AccelCardDriver], Steps[None]]) -> str | None:
    """Ask the driver to `ask` something of the card: why it cannot.

    None if it can.
    """
    driver = AccelCardDriver(DEVICE)
    try:
        HOST.carry_out(ask(driver))
    except OSError as error:
        end = driver.last_boot()
        matters = {
            errno.ENOENT: f"the {end.image}",
            errno.ENOEXEC: f"the {end.image}: "
            + name_of(end.result, "IMAGE_RESULT_"),
            errno.ECONNRESET: "at its stage "
            + name_of(end.stage, "BOOT_STAGE_"),
            errno.ETIME: "at its stage " + name_of(end.stage, "BOOT_STAGE_"),
        }
        name = errno.errorcode[error.errno or 0]
        return f"{name}: {matters.get(end.error)}"
    finally:
        HOST.carry_out(driver.close())
    return None


def an_older_programs_state() -> str:
    """What the driver says of an enabled card to a program of before.

    It was built when no card booted from its host, and its struct ends
    after two words.
    """
    size_at = 16  # where the size of what is passed is in an ioctl's number
    asked = DRM_IOCTL_SOCPUPPET_STATE & ~(0x3FFF << size_at) | 8 << size_at
    device = os.open(DEVICE, os.O_RDWR)
    try:
        fcntl.ioctl(device, DRM_IOCTL_SOCPUPPET_ENABLE)
        state = bytearray(8)
        fcntl.ioctl(device, asked, state)
    finally:
        os.close(device)
    return f"flags {state[0]}, in {len(state)} bytes"


def name_of(value: int, prefix: str) -> str:
    """What the card's register map calls `value`, less the `prefix`."""
    (name,) = (
        name.removeprefix(prefix)
        for name, number in vars(accelerator_rings).items()
        if name.startswith(prefix) and number == value
    )
    return name


def with_no(file: Path, when: str) -> None:
    """Take `file` away, and say how the card's boot fails; put it back."""
    kept = file.read_bytes()
    file.unlink()
    say_how_it_fails(when)
    file.write_bytes(kept)


def with_a_damaged(file: Path, when: str) -> None:
    """Turn over a bit of `file`, say how the boot fails, and mend it."""
    kept = file.read_bytes()
    file.write_bytes(kept[:-1] + bytes([kept[-1] ^ 1]))
    say_how_it_fails(when)
    file.write_bytes(kept)


def say_how_it_fails(when: str) -> None:
    """Reset the card, and say how its boot fails, and what was logged.

    And that a program that comes later is told the same.
    """
    the_kernels_log()
    say(when, f"reset {why_it_fails(AccelCardDriver.reset)}")
    say(when, f"enable {why_it_fails(AccelCardDriver.enable)}")
    say_what_was_logged(when)


def say_what_was_logged(when: str) -> None:
    """Say what the card's boot log has, and what the kernel's has."""
    for line in BOOT_LOG.read_text().splitlines():
        say(when, f"its boot log: {line}")
    for line in the_kernels_log():
        say(when, f"the kernel's log: {line}")


def main() -> None:
    """Say how the card booted, and how it does each time after."""
    failed = why_it_fails(AccelCardDriver.enable)
    say("at first", f"enable {failed}" if failed else a_job())
    say_what_was_logged("at first")
    if failed:
        return
    say("reset", reset())
    the_kernels_log()
    bind_again()
    say("bound again", a_job())
    say_what_was_logged("bound again")
    bind_again(between=reset_by_its_register)
    bind_again()
    say("taken away in the middle of a boot", a_job())
    say("an older program", an_older_programs_state())
    with_no(LOADER, "no loader")
    with_a_damaged(LOADER, "a damaged loader")
    with_a_damaged(FIRMWARE, "a damaged firmware")
    say("mended", reset())


if __name__ == "__main__":
    main()
