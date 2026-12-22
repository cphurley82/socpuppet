"""🐧 A program in the QEMU guest that has the blade go wrong, and mends it.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. It plays one of the blade's
scenarios (docs/blade.md#when-things-go-wrong), the one Linux was booted
with, as `SCENARIO="link down"` on the kernel's command line: 🐧 Linux
hands a name it does not know there to its first program's environment. It
says each line of what the host saw and did:

    guest: blade: fault: the switch holds port 2 down, mid-job
    guest: blade: saw card 2's run ended LINK_DOWN at step 18
    ...
    guest: blade: tokens <letters>
    guest: blade: done

What the host does is `socpuppet.blade_scenarios.play`, the same steps as
in the simulation, carried out over the cards' driver and sysfs.

🎓 The faults go around the driver, as a real one does. A card is reset by
a write to its RESET register through sysfs, while the driver has the
card: neither the kernel nor the program that has the card open is told.
A link is held down by a write to the switch's register, which no driver
owns. ⚠️ Linux lets root map the registers of a card that a driver has
only if it was built without CONFIG_IO_STRICT_DEVMEM, as this one was.
"""

import os
from contextlib import ExitStack

from bring_up_the_blade import the_blade_opened
from drive_the_cards_by_their_driver import devices, function_of

from socpuppet.blade_scenarios import SCENARIOS, Faults, play
from socpuppet.fabric_manager import FabricManager
from socpuppet.ops import Steps
from socpuppet.sysfs import SysfsFunction
from socpuppet.user_space import UserSpaceHost


def say(line: str) -> Steps[None]:
    """Say a line of the host's on the guest's console."""
    yield from ()
    print(f"guest: blade: {line}", flush=True)


def main() -> None:
    """Play the scenario the guest was booted with."""
    (scenario,) = (each for each in SCENARIOS if each == os.environ["SCENARIO"])
    host = UserSpaceHost()
    with (
        the_blade_opened(host) as (cards, switch, ids),
        ExitStack() as opened,
    ):
        # The registers of each card, in the cards' order: `devices` is
        # the order they were opened in.
        registers = [
            host.place(opened.enter_context(SysfsFunction(function_of(device))))
            for device in devices()
        ]
        host.carry_out(
            play(
                scenario,
                cards,
                FabricManager(switch, cards),
                Faults(registers, switch),
                ids=ids,
                split="tensor parallel",
                say=say,
            )
        )


if __name__ == "__main__":
    main()
