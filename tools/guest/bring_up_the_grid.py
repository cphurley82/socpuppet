"""🐧 A program in the QEMU guest that brings a grid up, as its head node.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. The cards are joined in rows
and columns, with no switch (docs/grid.md), and come row by row, as many to
a row as Linux was booted with, as `GRID_COLUMNS=4` on the kernel's command
line: 🐧 Linux hands a name it does not know there to its first program's
environment. 🎓 On a real machine the fabric manager's configuration says
which slot is where.

It opens each card through its driver (socpuppet.accel), and each card's
forwarder through sysfs (socpuppet.sysfs): the forwarder's registers are in
the card's own BAR0, which the driver has and has no use for. What the head
node does is a script of `socpuppet.boards.grid`'s, `try_every_pair`, the
same steps as in the simulation: the fabric manager gives each card its ID
and its table, and every card reads a word of every other's memory and
writes one there. Then a program of its own (ask_if_the_grid_is_ready.py)
asks the forwarders whether the fabric is ready, while this one has the
cards:

    guest: grid: before, another program finds ready: 0 of 4 cards
    guest: grid: reached 12 of 12 pairs
    guest: grid: sent card to card1: 4 accesses, 16 bytes, of which ...
    ...
    guest: grid: done
    guest: grid: after, another program finds ready: 4 of 4 cards
"""

import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from drive_the_cards_by_their_driver import (
    the_cards_opened,
    the_cards_registers,
    the_links_interrupts_taken,
)

from socpuppet.boards.grid import run_script, try_every_pair
from socpuppet.fabric_manager import FabricRegisters
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.ops import Steps
from socpuppet.user_space import UserSpaceHost


def say(line: str) -> Steps[None]:
    """Say a line of the head node's on the guest's console."""
    yield from ()
    print(f"guest: grid: {line}", flush=True)


@contextmanager
def the_forwarders_opened(
    host: UserSpaceHost,
) -> Iterator[list[FabricRegisters]]:
    """Each card's forwarder, in the cards' order, whoever has the cards."""
    with the_cards_registers(host) as registers:
        yield [host.carry_out(forwarder_of(each)) for each in registers]


def what_another_program_finds() -> str:
    """What ask_if_the_grid_is_ready.py says, run as a program of its own."""
    asking = Path(__file__).with_name("ask_if_the_grid_is_ready.py")
    return subprocess.run(
        ["python3", str(asking)],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()


def main() -> None:
    """Bring the grid's fabric up, try every pair, and say how it went."""
    host = UserSpaceHost()
    with (
        the_cards_opened(host) as cards,
        the_forwarders_opened(host) as forwarders,
        the_links_interrupts_taken(host),
    ):
        host.carry_out(say(f"before, {what_another_program_finds()}"))
        host.carry_out(
            run_script(
                partial(try_every_pair, say=say),
                forwarders,
                cards,
                columns=int(os.environ["GRID_COLUMNS"]),
                say=say,
                interrupt=host.interrupt,
            )
        )
        host.carry_out(say(f"after, {what_another_program_finds()}"))


if __name__ == "__main__":
    main()
