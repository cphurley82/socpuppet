"""🐧 Linux logs the crash of a workload on a card, and keeps its crash dump.

    🐧 Linux, in a QEMU guest              the simulation, in this process
    ┌───────────────────────────┐          ┌─────────────────────────────┐
    │ spam ─┬ /dev/accel/accel0 │ vfio-user│ the card: 🎭 engine 0,      │
    │ eggs ─┘ socpuppet_accel,  ├══════════┤ which crashes at 13, and    │
    │ dmesg, and /sys/class/... │          │           🎭 engine 1       │
    └───────────────────────────┘          └─────────────────────────────┘

🎓 It is what examples/card_crashes.py shows, with a kernel in between. The user
whose workload crashed is told as ever. The card's driver says it in the
kernel's log, and hands the crash dump, what the card saved of its engine, to
devcoredump. That is the kernel's collector of such dumps, whatever the device:
it makes a file of one, which root alone may read.
tools/guest/look_at_a_crash.py, a program in the guest, shows it.

🎭 The card's firmware is a Python script, and its engines are simplified
models. The guest is booted as examples/card_boot_linux.py has it.

docs/labs/card-crashes.md, step 8, walks through what this prints.

Run it:                    python examples/card_crashes_linux.py

It needs what step 8 of docs/setup.md builds. With any of it missing the
example says so and counts as not run.
"""

from card_boot_linux import REPOSITORY, run_in_a_guest, the_guest_asked_for
from card_crashes import unlucky

from socpuppet import initramfs
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator
from socpuppet.tensor_operations import OPERATIONS

# What the guest runs, and the operation that its program has for a second step:
# TRAPS, in tools/guest/outlive_a_crash.py.
PROGRAM = REPOSITORY / "tools" / "guest" / "look_at_a_crash.py"
THE_GUESTS_UNLUCKY = 0x100
# One for each user, and one for the card that they are opened from.
DATA_CHANNELS = 3


def a_card_with_an_unlucky_number():
    """A board with one card, of two engines, which reports its errors."""
    board = guest_accelerator(
        firmware=[scripted_firmware().script],
        channels=DATA_CHANNELS,
        engines=2,
        errors=True,
        operations={**OPERATIONS, THE_GUESTS_UNLUCKY: unlucky},
    )
    board.platform.build()
    return board


if __name__ == "__main__":
    kernel, root = the_guest_asked_for(__doc__.partition("\n")[0])
    run_in_a_guest(
        kernel,
        root,
        a_card_with_an_unlucky_number(),
        initramfs.what_the_init_runs(PROGRAM),
    )
