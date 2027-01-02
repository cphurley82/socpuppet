"""🐧 Linux says how hot a card is, in files, and logs it when it is too hot.

    🐧 Linux, in a QEMU guest              the simulation, in this process
    ┌───────────────────────────┐          ┌─────────────────────────────┐
    │ spam ── /dev/accel/accel0 │ vfio-user│ the card, and 🧵 Python,    │
    │ socpuppet_accel, a driver ├══════════┤ which says how hot it is    │
    │ dmesg, and /sys/class/... │          │                             │
    └───────────────────────────┘          └─────────────────────────────┘

🎓 It is what examples/card_too_hot.py shows, with a kernel in between. The
card's driver passes its temperatures on to hwmon (hardware monitoring), the
kernel's one interface for such numbers, whatever the device. hwmon makes files
of them, which every tool that watches a machine can read.
tools/guest/look_at_a_cards_heat.py, a program in the guest, shows them.

🎭 The card's firmware is a Python script, and so are its sensors, which say
what they are told to. The guest is booted as examples/card_boot_linux.py has
it.

docs/labs/card-telemetry.md, step 9, walks through what this prints.

Run it:                    python examples/card_too_hot_linux.py

It needs what step 8 of docs/setup.md builds. With any of it missing the
example says so and counts as not run.
"""

import functools

from card_boot_linux import REPOSITORY, run_in_a_guest, the_guest_asked_for

from socpuppet import initramfs
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator

# What the guest runs.
PROGRAM = REPOSITORY / "tools" / "guest" / "look_at_a_cards_heat.py"
# What starts a line on the guest's console that is for this side to do.
FOR_US = "simulation> "


def a_card_with_sensors():
    """A board with one card, which says how hot it is."""
    board = guest_accelerator(
        firmware=[scripted_firmware().script],
        channels=1,
        errors=True,
        telemetry=True,
    )
    board.platform.build()
    return board


def what_the_guest_asks_of(sensors):
    """What to do at each line of the guest's that is for the simulation."""
    does = {
        f"{FOR_US}card.sensors.engines.celsius = {degrees}": functools.partial(
            setattr, sensors.engines, "celsius", degrees
        )
        for degrees in (79, 80, 95, 100)
    }
    does[f"{FOR_US}card.sensors.memory.answers = False"] = functools.partial(
        setattr, sensors.memory, "answers", False
    )
    return does


if __name__ == "__main__":
    kernel, root = the_guest_asked_for(__doc__.partition("\n")[0])
    board = a_card_with_sensors()
    run_in_a_guest(
        kernel,
        root,
        board,
        initramfs.what_the_init_runs(PROGRAM),
        cues=what_the_guest_asks_of(board.card.sensors),
    )
