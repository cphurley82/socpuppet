"""🐧 Linux logs a card's errors, counts them, and mends a card that dies.

    🐧 Linux, in a QEMU guest              the simulation, in this process
    ┌───────────────────────────┐          ┌─────────────────────────────┐
    │ spam ── /dev/accel/accel0 │ vfio-user│ the card, and 🧵 Python,    │
    │ socpuppet_accel, a driver ├══════════┤ which has its memory go     │
    │ dmesg, and /sys/class/... │          │ wrong                       │
    └───────────────────────────┘          └─────────────────────────────┘

🎓 On a real machine it is the card's driver, in the kernel, that a card
tells of its errors, whether a program uses the card or not. Whoever looks
after the machine reads them there: a line for each in the kernel's log, and
the counts in files. tools/guest/look_at_the_errors.py, a program in the
guest, shows both, and what a program sees when its card dies.

🎭 The card's firmware is a Python script. The guest is booted as
examples/card_boot_linux.py has it.

docs/labs/card-errors.md, step 10, walks through what this prints.

Run it:                    python examples/card_errors_linux.py

It needs what step 8 of docs/setup.md builds. With any of it missing the
example says so and counts as not run.
"""

from card_boot_linux import REPOSITORY, run_in_a_guest, the_guest_asked_for

from socpuppet import initramfs
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator

# What the guest runs.
PROGRAM = REPOSITORY / "tools" / "guest" / "look_at_the_errors.py"
# What starts a line on the guest's console that is for this side to do.
FOR_US = "simulation> "


def a_card_that_reports_its_errors():
    """A board with one card, which a program may have a channel of."""
    board = guest_accelerator(
        firmware=[scripted_firmware().script], channels=1, errors=True
    )
    board.platform.build()
    return board


def what_the_guest_asks_of(card):
    """What to do at each line of the guest's that is for the simulation."""
    return {
        f"{FOR_US}card.memory_errors.inject(0x80_0000, corrected=True)": (
            lambda: card.memory_errors.inject(0x80_0000, corrected=True)
        ),
        f"{FOR_US}card.memory_errors.inject(0x10, corrected=False)": (
            lambda: card.memory_errors.inject(0x10, corrected=False)
        ),
    }


if __name__ == "__main__":
    kernel, root = the_guest_asked_for(__doc__.partition("\n")[0])
    board = a_card_that_reports_its_errors()
    run_in_a_guest(
        kernel,
        root,
        board,
        initramfs.what_the_init_runs(PROGRAM),
        cues=what_the_guest_asks_of(board.card),
    )
