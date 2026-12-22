"""🐧 A program in the QEMU guest that has a link of a grid fail, and mends it.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. The cards are joined in rows
and columns, as many to a row as `GRID_COLUMNS` says, as for
bring_up_the_grid.py. It says each line of what the head node saw and did:

    guest: grid: brought up: reached 30 of 30 pairs, and card sent card1 ...
    guest: grid: fault: card's forwarder holds its link to card1 down
    guest: grid: saw ...
    guest: grid: did write card 0's table: to card 1 through card 2, ...
    ...
    guest: grid: done

What the head node does is `socpuppet.grid_scenarios.link_down`, the same
steps as in the simulation. 🎓 The fault goes around the driver, as a real
one does: a write to a register of one card's forwarder, through sysfs, of
which neither the kernel nor the fabric manager is told.
"""

import os
from functools import partial

from bring_up_the_grid import say
from drive_the_cards_by_their_driver import (
    the_cards_opened,
    the_cards_registers,
)

from socpuppet.boards.grid import run_script
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.grid_scenarios import GridFaults, link_down
from socpuppet.user_space import UserSpaceHost


def main() -> None:
    """Play the scenario of a link that goes down."""
    host = UserSpaceHost()
    with (
        the_cards_opened(host) as cards,
        the_cards_registers(host) as registers,
    ):
        forwarders = [host.carry_out(forwarder_of(each)) for each in registers]
        faults = GridFaults(registers, forwarders)
        host.carry_out(
            run_script(
                partial(link_down, faults=faults, say=say),
                forwarders,
                cards,
                columns=int(os.environ["GRID_COLUMNS"]),
                say=say,
            )
        )


if __name__ == "__main__":
    main()
