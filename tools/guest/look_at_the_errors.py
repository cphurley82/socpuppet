"""🐧 A program in the QEMU guest that shows Linux seeing to a card's errors.

The card reports its errors, and its driver (drivers/accel/socpuppet) says
each in the kernel's log and has the counts in sysfs. The guest's init
(tools/guest/init) runs this as a session at a root shell and at Python, each
line shown and then run, as typed.

⚠️ The lines that start with `simulation>` are not the guest's to run. Nobody
in a machine can have its card's memory go wrong: the simulation outside reads
them off this console, and does what they say.

`examples/card_errors_linux.py` boots the guest that runs it, and step 10 of
docs/labs/card-errors.md walks through what it says.
"""

import struct
import subprocess
import time

from console_session import Python, say, shell
from look_at_the_users import adds_one
from stop_and_reset_a_card import DEVICE, waiting_for_nobody

from socpuppet.accel import open_card
from socpuppet.errors import CardWasReset
from socpuppet.user_space import UserSpaceHost

#: How long the driver may take to say something of an error, in seconds.
PATIENCE = 60
#: The lines of the kernel's log that this is about, with what comes before
#: them, the time and the card's address, left out.
SHOW_THE_LOG = 'dmesg | grep -o "error [0-9].*\\|the card died.*"'
SHOW_THE_COUNTS = "grep . errors/memory_* errors_total/memory_*"

#: Python's prompt, with what its lines start with.
python = Python(
    {
        "UserSpaceHost": UserSpaceHost,
        "half": struct.pack("<f", 0.5),
        "open_card": open_card,
        "program": adds_one(),
        "struct": struct,
        "waits_for_ever": waiting_for_nobody(),
    }
)


def simulation(line: str, *, until_the_log_has: str) -> None:
    """Have the simulation do `line`, and wait for the driver to say so."""
    say(f"simulation> {line}")
    deadline = time.monotonic() + PATIENCE
    while until_the_log_has not in subprocess.check_output(
        ["dmesg"], text=True
    ):
        if time.monotonic() > deadline:
            raise TimeoutError(
                f"The kernel's log never had {until_the_log_has!r}."
            )
        time.sleep(0.05)


def main() -> None:
    """Look at an error that nobody minds, and at one that kills the card."""
    # Its errors stay in its log, and off the console.
    shell("dmesg -n 1")
    python("host = UserSpaceHost()")
    python(f'spam = open_card("{DEVICE}")')
    python("handle = host.carry_out(spam.load(program.image()))")

    simulation(
        "card.memory_errors.inject(0x80_0000, corrected=True)",
        until_the_log_has="MEMORY CORRECTED",
    )
    shell(SHOW_THE_LOG)
    shell(f"cd /sys/class/accel/accel0/device && {SHOW_THE_COUNTS}")
    python('struct.unpack("<f", host.carry_out(spam.run(handle, half, 4)))')

    python("waits = host.carry_out(spam.load(waits_for_ever))")
    python("job = host.carry_out(spam.execute(waits, bytes(16), 16))")
    simulation(
        "card.memory_errors.inject(0x10, corrected=False)",
        until_the_log_has="the card died",
    )
    python("host.carry_out(spam.wait(job))", raises=CardWasReset)
    shell(SHOW_THE_LOG)
    shell(f"cd /sys/class/accel/accel0/device && {SHOW_THE_COUNTS}")

    python("host.carry_out(spam.recover())")
    python("handle = host.carry_out(spam.load(program.image()))")
    python('struct.unpack("<f", host.carry_out(spam.run(handle, half, 4)))')


if __name__ == "__main__":
    main()
