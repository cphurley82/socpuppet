"""🐧 A program in the QEMU guest that drives each card by its Linux driver.

The guest's init (tools/guest/init) runs it, as root, once it has loaded
the card's driver (drivers/accel/socpuppet), which has bound each card and
given it a compute accelerator's device, /dev/accel/accelN. For each, it
opens the card through its driver (socpuppet.accel) and, with the
runtime's Card, its steps carried out by socpuppet.user_space's
UserSpaceHost as they are through VFIO, says on the console how
the card boots, by itself, or from its host for a card with no flash. Then
it loads a program into the card, runs a job, and says whether the card's
answer is the right one, and how many times the card's interrupt came.
Given devices' names (`accel0`), it drives those alone:

    guest: accel0 boots itself
    guest: job on accel0 by its driver: right; interrupts 2

The job is drive_the_cards.py's, a matrix multiply with an answer worked
out by hand.
"""

import struct
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from drive_the_cards import X, Y, matrices

from socpuppet.accel import open_card
from socpuppet.accelerator_host import Card
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.sysfs import SysfsFunction
from socpuppet.user_space import UserSpaceHost

#: Where Linux puts a compute accelerator's device, and says which PCI
#: function each is.
DEVICES = Path("/dev/accel")
CLASS = Path("/sys/class/accel")


def devices() -> list[str]:
    """The devices named on the command line, or else every card's.

    Every card's are in the order of their numbers: accel0 first.
    """
    if sys.argv[1:]:
        return sys.argv[1:]
    return sorted(
        (device.name for device in DEVICES.glob("accel*")),
        key=lambda name: int(name.removeprefix("accel")),
    )


def function_of(device: str) -> str:
    """The PCI function the card whose device is `device` is: its address."""
    return (CLASS / device / "device").resolve().name


@contextmanager
def the_cards_opened(host: UserSpaceHost) -> Iterator[list[Card]]:
    """Every card, opened through its driver, in the order of `devices`.

    `host` closes them all after.
    """
    with ExitStack() as opened:
        cards = []
        for device in devices():
            card = open_card(DEVICES / device)
            cards.append(card)
            opened.callback(host.carry_out, card.close())
        yield cards


@contextmanager
def the_cards_registers(host: UserSpaceHost) -> Iterator[list[int]]:
    """Where `host` has every card's registers, in the order of `devices`.

    They are mapped through sysfs, beside the driver that has the card, and
    whichever program has it open. ⚠️ Linux lets root do so only if it was
    built without CONFIG_IO_STRICT_DEVMEM, as this one was.
    """
    with ExitStack() as opened:
        yield [
            host.place(opened.enter_context(SysfsFunction(function_of(device))))
            for device in devices()
        ]


@contextmanager
def the_links_interrupts_taken(host: UserSpaceHost) -> Iterator[None]:
    """Have `host` wait for the links of every card, which are a grid's.

    Each card's forwarder interrupts when a link to a neighbour changes, and
    the card's driver takes that and wakes whoever waits.
    """
    with ExitStack() as opened:
        for device in devices():
            host.take_interrupts_of(
                opened.enter_context(LinkInterrupts(function_of(device)))
            )
        yield


def interrupts(device: str) -> int:
    """How many times the card's interrupt has come, on every CPU.

    The driver names it for the card's PCI function, in /proc/interrupts.
    """
    function = function_of(device)
    for line in Path("/proc/interrupts").read_text().splitlines():
        words = line.split()
        if words and words[-1] == function:
            return sum(int(word) for word in words[1:] if word.isdigit())
    return 0


def drive(device: str) -> bytes:
    """Say how a card boots, and run the job on it: its answer.

    The card is the one whose device is `device`.
    """
    host = UserSpaceHost()
    card = open_card(DEVICES / device)
    try:
        boots = "from its host" if card.boots_from_host else "itself"
        print(f"guest: {device} boots {boots}", flush=True)
        handle = host.carry_out(card.load(matrices().image()))
        return host.carry_out(card.run(handle, X, len(Y)))
    finally:
        host.carry_out(card.close())


def main() -> None:
    """Run the job on every card, and say how each went."""
    for device in devices():
        answer = drive(device)
        verdict = (
            "right"
            if answer == Y
            else f"wrong, {struct.unpack(f'<{len(answer) // 4}f', answer)}"
        )
        print(
            f"guest: job on {device} by its driver: {verdict}; "
            f"interrupts {interrupts(device)}",
            flush=True,
        )


if __name__ == "__main__":
    main()
