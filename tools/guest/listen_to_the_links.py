"""🐧 A program in the QEMU guest that holds the driver to its word.

The guest's init (tools/guest/init) runs it once the driver
(drivers/accel/socpuppet) has bound the blade's cards and their switch. The
driver has Linux's UIO wake whoever waits for the switch's links
(socpuppet.link_interrupts), and this is what is relied on beyond waking one
fabric manager. Two listeners open the switch's device, as two programs
would, and a link changes; then the driver lets go of the switch, and takes
it again:

    guest: links: a link changed: woke 2 of 2 listeners
    guest: links: the driver let go: a listener is told: The driver has ...
    guest: links: the driver is back: woke 1 of 1 listeners
"""

from pathlib import Path

from bring_up_the_blade import the_blade_brought_up

from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import hold_port_down
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.regs import scale_up_switch
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.time import ms
from socpuppet.user_space import UserSpaceHost

#: The switch's driver, where Linux has a program let go of a function.
DRIVER = Path("/sys/bus/pci/drivers/socpuppet_switch")
#: How long a listener is given to be woken: far longer than it takes.
PLENTY = ms(20_000)


def say(line: str) -> None:
    """Say a line of the listeners' on the guest's console."""
    print(f"guest: links: {line}", flush=True)


def change_a_link(address: str, port: int) -> None:
    """Have the switch at `address` interrupt, as the link of `port` changes."""
    host = UserSpaceHost()
    with SysfsFunction(address) as function:
        switch = host.open_switch(function)
        host.carry_out(
            switch.write(scale_up_switch.INTERRUPT_ENABLE, 1 << port)
        )
        host.carry_out(hold_port_down(switch, port))


def woken(listeners: list[LinkInterrupts]) -> str:
    """How many of `listeners` a link's change has woken."""
    count = 0
    for listener in listeners:
        host = UserSpaceHost()
        host.take_interrupts_of(listener)
        count += host.carry_out(host.interrupt(timeout=PLENTY))
    return f"woke {count} of {len(listeners)} listeners"


def main() -> None:
    """Listen to the switch's links, and say what each listener is told."""
    (address,) = functions(device=SWITCH_DEVICE_ID)
    with the_blade_brought_up(UserSpaceHost()):
        with LinkInterrupts(address) as one, LinkInterrupts(address) as other:
            change_a_link(address, port=1)
            say(f"a link changed: {woken([one, other])}")

            (DRIVER / "unbind").write_text(address)
            try:
                told = woken([one])
            except OSError as error:
                told = f"a listener is told: {error.strerror}"
            say(f"the driver let go: {told}")

        (DRIVER / "bind").write_text(address)
        with LinkInterrupts(address) as again:
            change_a_link(address, port=2)
            say(f"the driver is back: {woken([again])}")


if __name__ == "__main__":
    main()
