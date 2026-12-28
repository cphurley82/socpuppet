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

And what the card is left with, whose memory the driver has taken back:

    guest: boot: after a boot: it interrupts for 0x1
    guest: boot: after a boot: it has room for a log of 0 bytes

Then it has the driver reset the card, which boots it again:

    guest: boot: reset: the next job right
    guest: boot: an older program: enabled, in 8 bytes

Then it takes the driver away from the card and gives it back, which finds
the firmware running, says nothing of a boot, and boots nothing; and once
more with the card reset, and the driver taken away before it has booted it:

    guest: boot: bound again: the next job right
    guest: boot: taken away in the middle of a boot: the next job right

And each time with something wrong with a file, which the driver finds and
reports, in the kernel's log and to a program that asks for the card; and
last with the files mended:

    guest: boot: no loader: reset CardBootError: ENOENT: The accelerator ...
    guest: boot: no loader: ENABLE fails with ENOENT
    guest: boot: no loader: the kernel's log: cannot boot the card: ...
    guest: boot: a damaged firmware: reset CardBootRefused: firmware BAD_CRC
    guest: boot: mended: the next job right

And with each bad image the guest was given, in /bad, what the card says:

    guest: boot: loader 0: CardBootRefused: loader NOT_AN_IMAGE
    guest: boot: loader 0: its last words: rom: what the host has is not ...

A card that cannot be booted at all it says that of, and no more:

    guest: boot: at first: enable CardBootStalled: at STARTING
"""

import errno
import fcntl
import os
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from drive_the_cards_by_their_driver import function_of
from stop_and_reset_a_card import DEVICE, HOST, the_next_job

from socpuppet.accel import (
    DRM_IOCTL_SOCPUPPET_ENABLE,
    DRM_IOCTL_SOCPUPPET_STATE,
    DRM_SOCPUPPET_STATE_ENABLED,
    AccelCardDriver,
    open_card,
)
from socpuppet.accelerator_boot import name_of
from socpuppet.errors import CardBootError, CardBootRefused, CardBootStalled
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
#: Images to boot the card with that it refuses, if the guest was given any:
#: a folder of them for each image they are in place of.
BAD_IMAGES = Path("/bad")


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
    except CardBootError as error:
        return what_failed(error)
    finally:
        HOST.carry_out(driver.close())
    return None


def what_failed(error: CardBootError) -> str:
    """The kind of error a boot failed with, and what it carries."""
    kind = type(error).__name__
    if isinstance(error, CardBootRefused):
        reason = name_of(error.reason, "IMAGE_RESULT_")
        return f"{kind}: {error.image} {reason}"
    if isinstance(error, CardBootStalled):
        return f"{kind}: at {name_of(error.stage, 'BOOT_STAGE_')}"
    cause = error.__cause__
    number = cause.errno if isinstance(cause, OSError) else None
    what, _, _ = str(error).partition(":")
    return f"{kind}: {errno.errorcode[number or 0]}: {what}"


def the_kernels_errno() -> str:
    """What the driver's own ENABLE fails with, from no runtime."""
    device = os.open(DEVICE, os.O_RDWR)
    try:
        fcntl.ioctl(device, DRM_IOCTL_SOCPUPPET_ENABLE)
    except OSError as error:
        return errno.errorcode[error.errno or 0]
    finally:
        os.close(device)
    return "nothing"


def an_older_programs_state() -> str:
    """What the driver says of an enabled card to a program of before.

    It was built when no card booted from its host: its struct ends after
    two words, and it looks for the one flag it knows.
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
    enabled = state[0] & DRM_SOCPUPPET_STATE_ENABLED
    return f"{'enabled' if enabled else 'not enabled'}, in {len(state)} bytes"


def with_no(file: Path, when: str) -> None:
    """Take `file` away, and say how the card's boot fails; put it back."""
    kept = file.read_bytes()
    file.unlink()
    say_how_it_fails(when)
    file.write_bytes(kept)


@contextmanager
def damaged(file: Path) -> Iterator[None]:
    """Turn over the last bit of `file`, and mend it after."""
    kept = file.read_bytes()
    file.write_bytes(kept[:-1] + bytes([kept[-1] ^ 1]))
    try:
        yield
    finally:
        file.write_bytes(kept)


def with_a_damaged(file: Path, when: str) -> None:
    """Damage `file`, say how the card's boot fails, and mend it."""
    with damaged(file):
        say_how_it_fails(when)


def say_how_it_fails(when: str) -> None:
    """Reset the card, and say how its boot fails, and what was logged.

    And that a program that comes later is told the same.
    """
    the_kernels_log()
    say(when, f"reset {why_it_fails(AccelCardDriver.reset)}")
    say(when, f"ENABLE fails with {the_kernels_errno()}")
    say_what_was_logged(when)


def say_what_is_wrong_with(image: Path) -> None:
    """Give the card a bad `image` to boot with, and say what it says of it.

    Its folder is named for which image it is in place of.
    """
    file = {"loader": LOADER, "firmware": FIRMWARE}[image.parent.name]
    kept = file.read_bytes()
    file.write_bytes(image.read_bytes())
    driver = AccelCardDriver(DEVICE)
    when = f"{image.parent.name} {image.stem}"
    try:
        HOST.carry_out(driver.reset())
        say(when, "it boots")
    except CardBootError as error:
        say(when, what_failed(error))
        say(when, f"its last words: {error.boot_log.splitlines()[-1]}")
    finally:
        HOST.carry_out(driver.close())
        file.write_bytes(kept)


def say_what_it_was_left_with(when: str) -> None:
    """Say what the card still has of its boot, as its registers have it.

    That is what it interrupts for, and where it may reach in memory that
    the driver has taken back: room for its log, and a piece of an image.
    """
    with SysfsFunction(ADDRESS) as function:
        interrupts = function.read32(accelerator_rings.BOOT_INTERRUPT_ENABLE)
        room = function.read32(accelerator_rings.BOOT_LOG_SIZE)
        piece = function.read32(accelerator_rings.IMAGE_ADDRESS_LOW)
    say(when, f"it interrupts for {interrupts:#x}")
    say(when, f"it has room for a log of {room} bytes")
    say(when, f"it has {'a' if piece else 'no'} piece of an image")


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
    say_what_it_was_left_with("after a boot")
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
    with_no(FIRMWARE, "no firmware")
    with_a_damaged(LOADER, "a damaged loader")
    with_a_damaged(FIRMWARE, "a damaged firmware")
    say_what_it_was_left_with("after a refusal")
    say("mended", a_job())
    for image in sorted(BAD_IMAGES.glob("*/*.img")):
        say_what_is_wrong_with(image)


if __name__ == "__main__":
    main()
