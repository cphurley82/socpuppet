"""🐧 A program in the QEMU guest that hears of a neighbour's link.

A chip of a grid interrupts its host when a link to a neighbour changes, and
the card's driver (drivers/accel/socpuppet) wakes whoever waits for that
(socpuppet.link_interrupts). On a card with data channels that interrupt
comes after all of theirs. This holds down the first card's link to its
neighbour, and says whether a listener was woken:

    guest: neighbour: woken True
"""

from drive_the_cards_by_their_driver import function_of

from socpuppet.grid_fabric_manager import forwarder_of, hold_link_down
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.regs import scale_up_forwarder
from socpuppet.sysfs import SysfsFunction
from socpuppet.time import s
from socpuppet.user_space import UserSpaceHost

#: How long the listener is given: far longer than an interrupt takes.
PLENTY = s(10)


def main() -> None:
    """Change every link of the first card, and wait to be told."""
    address = function_of("accel0")
    host = UserSpaceHost()
    with SysfsFunction(address) as card, LinkInterrupts(address) as links:
        host.take_interrupts_of(links)
        forwarder = host.carry_out(forwarder_of(host.place(card)))
        ports = host.carry_out(forwarder.read(scale_up_forwarder.PORTS))
        host.carry_out(
            forwarder.write(
                scale_up_forwarder.INTERRUPT_ENABLE, (1 << ports) - 1
            )
        )
        for port in range(ports):
            host.carry_out(hold_link_down(forwarder, port))
        woken = bool(host.carry_out(host.interrupt(timeout=PLENTY)))
    print(f"guest: neighbour: woken {woken}", flush=True)


if __name__ == "__main__":
    main()
