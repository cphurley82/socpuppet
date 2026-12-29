"""🐧 Two programs under Linux share a card, and one of them is killed.

    🐧 Linux, in a QEMU guest              the simulation, in this process
    ┌───────────────────────────┐          ┌─────────────────────────────┐
    │ spam ─┐ /dev/accel/accel0 │ vfio-user│ the card: channel 1, spam's │
    │ eggs ─┴ socpuppet_accel,  ├══════════┤           channel 2, eggs's │
    │         the card's driver │          │                             │
    └───────────────────────────┘          └─────────────────────────────┘

🎓 On a real machine the programs that share a card know nothing of its
channels. Each opens the card's device, a file, and the card's driver, in
the kernel, gives it a channel of its own. The kernel closes a program's
files however the program ends, so one that crashes gives its channel back
too. tools/guest/look_at_the_users.py, a program in the guest, shows it.

🎭 The card's firmware is a Python script. The guest is booted as
examples/card_boot_linux.py has it.

docs/labs/channels.md, step 8, walks through what this prints.

Run it:                    python examples/card_users_linux.py

It needs what step 8 of docs/setup.md builds. With any of it missing the
example says so and counts as not run.
"""

from card_boot_linux import REPOSITORY, run_in_a_guest, the_guest_asked_for

from socpuppet import initramfs
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator

# What the guest runs.
PROGRAM = REPOSITORY / "tools" / "guest" / "look_at_the_users.py"
# A user to a data channel.
DATA_CHANNELS = 2


def a_card_for_two():
    """A board with one card, which two programs may have open."""
    board = guest_accelerator(
        firmware=[scripted_firmware().script], channels=DATA_CHANNELS
    )
    board.platform.build()
    return board


if __name__ == "__main__":
    kernel, root = the_guest_asked_for(__doc__.partition("\n")[0])
    run_in_a_guest(
        kernel,
        root,
        a_card_for_two(),
        initramfs.what_the_init_runs(PROGRAM),
    )
