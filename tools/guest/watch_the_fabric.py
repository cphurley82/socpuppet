"""🐧 A program in the QEMU guest that watches a fabric's links, by interrupt.

The guest's init (tools/guest/init) runs it once the driver
(drivers/accel/socpuppet) has bound each card. The cards are the blade's,
with their switch, or, if Linux was booted with `GRID_COLUMNS`, a grid's, as
bring_up_the_grid.py has them. It brings the fabric up and then has the
fabric manager watch it three times: while no link changes, while one is
taken down, and after one was taken down with nobody watching. It says of
each whether the manager saw a change, and how many registers it read to
find out:

    guest: watch: no link changes: saw a change False, reading 0 registers
    guest: watch: a link goes down: saw a change True, reading 3 registers
    guest: watch: a link went down before: saw a change True, reading ...

💡 A manager that looks every so often reads registers all the while. One
that waits for the interrupt reads none until the driver wakes it.
"""

import os
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager

from bring_up_the_blade import FIRST_ID, the_blade_opened
from bring_up_the_grid import the_forwarders_opened
from drive_the_cards_by_their_driver import (
    devices,
    function_of,
    the_cards_opened,
    the_links_interrupts_taken,
)

from socpuppet.accelerator_host import Card
from socpuppet.fabric_manager import (
    FabricManager,
    FabricRegisters,
    hold_port_down,
)
from socpuppet.grid_fabric_manager import (
    GridFabricManager,
    forwarder_of,
    hold_link_down,
)
from socpuppet.ops import Steps
from socpuppet.time import ms, s
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio import HugePage, VfioFunction

#: How long the manager watches links that do not change.
A_WHILE = ms(500)
#: Far longer than a link that goes down takes to be heard of: only a run
#: that is to fail waits as long.
PLENTY = ms(20_000)
#: How long, in seconds, the manager has been watching when a link goes down.
A_MOMENT = 0.2


class Counted:
    """A fabric's registers, with a count of the `reads` of them."""

    def __init__(self, registers: FabricRegisters) -> None:
        self._registers = registers
        self.reads = 0

    def read(self, register: int) -> Steps[int]:
        """Read `register`, and count it."""
        self.reads += 1
        return self._registers.read(register)

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to `register`."""
        return self._registers.write(register, value)


#: A grid as a program has it: the host that reaches its cards, the cards,
#: and their forwarders in the same order.
type Reached = tuple[UserSpaceHost, Sequence[Card], Sequence[FabricRegisters]]
type Watched = tuple[
    UserSpaceHost,
    FabricManager | GridFabricManager,
    list[Counted],
    Callable[[], None],
]


@contextmanager
def the_fabric_watched() -> Iterator[Watched]:
    """The fabric this Linux has, up, as the kernel's arguments say."""
    columns = int(os.environ.get("GRID_COLUMNS", "0"))
    with ExitStack() as kept:
        if not columns:
            yield kept.enter_context(the_blade_watched())
            return
        reached = kept.enter_context(
            the_cards_by_vfio()
            if "BY_VFIO" in os.environ
            else the_cards_by_their_driver()
        )
        yield kept.enter_context(the_grid_watched(reached, columns))


@contextmanager
def the_blade_watched() -> Iterator[Watched]:
    """The blade's fabric, up: its manager, its registers, and a fault.

    The fault takes card 1's link down, by a write to the switch's register
    that the manager is not told of.
    """
    host = UserSpaceHost()
    with the_blade_opened(host) as (cards, switch, ids):
        counted = Counted(switch)
        fabric = FabricManager(counted, cards, interrupt=host.interrupt)
        host.carry_out(fabric.bring_up(ids))
        yield (
            host,
            fabric,
            [counted],
            lambda: host.carry_out(hold_port_down(switch, port=1)),
        )


@contextmanager
def the_cards_by_their_driver() -> Iterator[Reached]:
    """The cards of a grid by socpuppet's driver, and their forwarders."""
    host = UserSpaceHost()
    with (
        the_cards_opened(host) as cards,
        the_forwarders_opened(host) as forwarders,
        the_links_interrupts_taken(host),
    ):
        yield host, cards, forwarders


@contextmanager
def the_cards_by_vfio() -> Iterator[Reached]:
    """A grid's cards and forwarders by VFIO, taken from the cards' driver.

    A card's interrupts and its forwarder's come by the one function.
    """
    # 💡 Found first: a card whose driver has let go is no device of its.
    addresses = [function_of(device) for device in devices()]
    with HugePage() as memory, ExitStack() as opened:
        host = UserSpaceHost(memory)
        cards, forwarders = [], []
        for address in addresses:
            function = opened.enter_context(VfioFunction(address))
            card = host.open_card(
                function, memory_size=len(memory.view) // len(addresses)
            )
            opened.callback(host.carry_out, card.close())
            cards.append(card)
            forwarders.append(
                host.carry_out(forwarder_of(host.place(function)))
            )
        yield host, cards, forwarders


@contextmanager
def the_grid_watched(reached: Reached, columns: int) -> Iterator[Watched]:
    """A grid's fabric, up: its manager, its registers, and a fault.

    The fault takes the first card's link to a neighbour down, by a write to
    its forwarder's register that the manager is not told of.
    """
    host, cards, forwarders = reached
    counted = [Counted(forwarder) for forwarder in forwarders]
    fabric = GridFabricManager(
        counted, cards, columns=columns, interrupt=host.interrupt
    )
    host.carry_out(
        fabric.bring_up([FIRST_ID + rank for rank in range(len(cards))])
    )
    yield (
        host,
        fabric,
        counted,
        lambda: host.carry_out(hold_link_down(forwarders[0], port=1)),
    )


def main() -> None:
    """Watch the fabric three times, and say how each went."""
    with the_fabric_watched() as (host, fabric, counted, take_a_link_down):
        # By VFIO a card's answers interrupt this host too, and a late one
        # would have the manager look.
        while host.carry_out(host.interrupt(timeout=ms(200))):
            pass

        def watch(when: str, timeout: int) -> None:
            before = sum(each.reads for each in counted)
            saw = host.carry_out(fabric.watch(timeout=timeout))
            reads = sum(each.reads for each in counted) - before
            print(
                f"guest: watch: {when}: saw a change {saw}, "
                f"reading {reads} registers",
                flush=True,
            )

        watch("no link changes", A_WHILE)

        fault = threading.Timer(A_MOMENT, take_a_link_down)
        fault.start()
        watch("a link goes down", PLENTY)
        fault.join()
        host.carry_out(fabric.mend_until_whole(timeout=s(1)))

        take_a_link_down()
        watch("a link went down before", PLENTY)
        host.carry_out(fabric.mend_until_whole(timeout=s(1)))


if __name__ == "__main__":
    main()
