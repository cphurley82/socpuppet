"""🐧 Two programs run on one card at once under Linux, an engine to each.

    🐧 Linux, in a QEMU guest              the simulation, in this process
    ┌───────────────────────────┐          ┌─────────────────────────────┐
    │ spam ─┐ /dev/accel/accel0 │ vfio-user│ the card: 🎭 engine 0       │
    │ eggs ─┼ socpuppet_accel,  ├══════════┤           🎭 engine 1       │
    │ ham  ─┘ the card's driver │          │                             │
    └───────────────────────────┘          └─────────────────────────────┘

🎓 It is what examples/card_engines.py shows, with a kernel in between. A user
activates a program, and the card sets an idle engine aside for it. The card's
driver keeps each user's activations apart, as it does their programs, and
closing a user's file gives its engines back. And when an engine fails, the
kernel's log says which.
tools/guest/look_at_the_engines.py, a program in the guest, shows it.

🎭 The card's firmware is a Python script, and its engines are simplified
models. The guest is booted as examples/card_boot_linux.py has it.

docs/labs/card-engines.md, step 5, walks through what this prints.

Run it:                    python examples/card_engines_linux.py

It needs what step 8 of docs/setup.md builds. With any of it missing the
example says so and counts as not run.
"""

from card_boot_linux import REPOSITORY, run_in_a_guest, the_guest_asked_for

from socpuppet import initramfs
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator

# What the guest runs.
PROGRAM = REPOSITORY / "tools" / "guest" / "look_at_the_engines.py"
# One for each user, and one for the card that they are opened from.
DATA_CHANNELS = 4
ENGINES = 2


def a_card_with_two_engines():
    """A board with one card, for more users than it has engines.

    It reports its errors, which the driver says in the kernel's log.
    """
    board = guest_accelerator(
        firmware=[scripted_firmware().script],
        channels=DATA_CHANNELS,
        engines=ENGINES,
        errors=True,
    )
    board.platform.build()
    return board


if __name__ == "__main__":
    kernel, root = the_guest_asked_for(__doc__.partition("\n")[0])
    run_in_a_guest(
        kernel,
        root,
        a_card_with_two_engines(),
        initramfs.what_the_init_runs(PROGRAM),
    )
