"""🐧 A program in the QEMU guest that brings the blade up, as its host does.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. It opens each card through
its driver (socpuppet.accel), and the scale-up switch's management
function through sysfs (socpuppet.sysfs): a switch's registers are its
fabric manager's, which is a program, as NVIDIA's Fabric Manager is. The
switch's interrupt is the kernel's to take, and the driver wakes the program
when it comes (socpuppet.link_interrupts). Then, with
the runtime's FabricManager, it makes the fabric, and with its
Communicator the cards add up a tensor together across it, and it says
how each went:

    guest: fabric of 4 cards through the switch: ready; left out none
    guest: all-reduce on 4 cards by their driver: right
"""

import struct
from collections.abc import Iterator
from contextlib import contextmanager

from drive_the_cards_by_their_driver import the_cards_opened

from socpuppet.accelerator_host import Card
from socpuppet.accelerator_program import Program
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.collectives import Communicator, run_together
from socpuppet.fabric_manager import FabricManager, FabricRegisters
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.user_space import UserSpaceHost

#: The first accelerator ID the fabric manager gives: the cards' are this
#: and the next, in their order.
FIRST_ID = 0x10
#: Each card's part of the tensor: four 32-bit floats.
FLOATS = 4


def all_reducing(rank: int, ids: list[int]) -> Program:
    """A program whose output is the sum of its input over the group."""
    program = Program()
    part = program.input(FLOATS * 4)
    communicator = Communicator(program, rank=rank, ids=ids)
    program.output(communicator.all_reduce(part))
    return program


@contextmanager
def the_blade_opened(
    host: UserSpaceHost,
) -> Iterator[tuple[list[Card], FabricRegisters, list[int]]]:
    """The blade's cards and its switch, opened, and an ID for each card.

    Opens each card through its driver and the switch through sysfs, and
    closes them all after. `host` takes the switch's interrupt, for a fabric
    manager given `host.interrupt`. The fabric is not made.
    """
    (address,) = functions(device=SWITCH_DEVICE_ID)
    with (
        the_cards_opened(host) as cards,
        SysfsFunction(address) as switch,
        LinkInterrupts(address) as links,
    ):
        host.take_interrupts_of(links)
        ids = [FIRST_ID + rank for rank in range(len(cards))]
        yield cards, host.open_switch(switch), ids


@contextmanager
def the_blade_brought_up(
    host: UserSpaceHost,
) -> Iterator[tuple[list[Card], list[int]]]:
    """The blade's cards, opened and in a fabric, and their IDs.

    Has the fabric manager make the fabric of the blade opened, and says
    how that went.
    """
    with the_blade_opened(host) as (cards, switch, ids):
        manager = FabricManager(switch, cards, interrupt=host.interrupt)
        left_out = host.carry_out(manager.bring_up(ids))
        ready = "ready" if host.carry_out(manager.ready()) else "not ready"
        print(
            f"guest: fabric of {len(cards)} cards through the switch: "
            f"{ready}; left out {left_out or 'none'}",
            flush=True,
        )
        yield cards, ids


def all_reduced(host: UserSpaceHost, cards: list[Card], ids: list[int]) -> bool:
    """Have the cards add up a tensor together: whether each has the sum."""
    programs = [all_reducing(rank, ids) for rank in range(len(cards))]
    handles = [
        host.carry_out(card.load(program.image()))
        for card, program in zip(cards, programs, strict=True)
    ]
    parts = [[rank + 1.0] * FLOATS for rank in range(len(cards))]
    outputs = host.carry_out(
        run_together(
            cards,
            handles,
            [struct.pack(f"<{FLOATS}f", *part) for part in parts],
            [program.output_length for program in programs],
        )
    )
    total = struct.pack(f"<{FLOATS}f", *map(sum, zip(*parts, strict=True)))
    return all(out == total for out in outputs)


def main() -> None:
    """Bring up the fabric, add up across it, and say how each went."""
    host = UserSpaceHost()
    with the_blade_brought_up(host) as (cards, ids):
        verdict = "right" if all_reduced(host, cards, ids) else "wrong"
        print(
            f"guest: all-reduce on {len(cards)} cards by their driver: "
            f"{verdict}",
            flush=True,
        )


if __name__ == "__main__":
    main()
