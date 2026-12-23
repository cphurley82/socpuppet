"""🐧 A program in the QEMU guest that has a grid go wrong, and mends it.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. The cards are joined in rows
and columns, as many to a row as `GRID_COLUMNS` says, as for
bring_up_the_grid.py. It plays one of the grid's scenarios
(docs/grid.md#when-things-go-wrong), the one Linux was booted with, as
`SCENARIO="link down"` on the kernel's command line, and says each line of
what the head node saw and did:

    guest: grid: brought up: reached 30 of 30 pairs, and card sent card1 ...
    guest: grid: fault: card's forwarder holds its link to card1 down
    guest: grid: saw ...
    guest: grid: did write card 0's table: to card 1 through card 2, ...
    ...
    guest: grid: done

What the head node does is `socpuppet.grid_scenarios.play`, the same steps
as in the simulation. 🎓 The faults go around the driver, as real ones do: a
write to a register of a card, its RESET or one of its forwarder's, through
sysfs, of which neither the kernel nor the fabric manager is told.
"""

import os
from functools import partial

from bring_up_the_grid import say
from drive_the_cards_by_their_driver import (
    the_cards_opened,
    the_cards_registers,
    the_links_interrupts_taken,
)

from socpuppet.boards.grid import run_script
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.grid_scenarios import SCENARIOS, GridFaults, play
from socpuppet.user_space import UserSpaceHost


def main() -> None:
    """Play the scenario the guest was booted with."""
    (scenario,) = (each for each in SCENARIOS if each == os.environ["SCENARIO"])
    host = UserSpaceHost()
    with (
        the_cards_opened(host) as cards,
        the_cards_registers(host) as registers,
        the_links_interrupts_taken(host),
    ):
        forwarders = [host.carry_out(forwarder_of(each)) for each in registers]
        faults = GridFaults(registers, forwarders)
        host.carry_out(
            run_script(
                partial(play, scenario, faults=faults, say=say),
                forwarders,
                cards,
                columns=int(os.environ["GRID_COLUMNS"]),
                say=say,
                interrupt=host.interrupt,
            )
        )


if __name__ == "__main__":
    main()
