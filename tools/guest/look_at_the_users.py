"""🐧 A program in the QEMU guest that shows two programs sharing one card.

The card has two data channels, and its driver (drivers/accel/socpuppet) gives
one to each file that is opened on it. The guest's init (tools/guest/init)
runs this as a session at a root shell and at Python, each line shown and then
run, as typed. The one at Python is spam. The other program is eggs
(hold_a_card.py), which is killed in the middle of a run.

`examples/card_users_linux.py` boots the guest that runs it, and step 8 of
docs/labs/channels.md walks through what it says.
"""

import struct
import time
from collections.abc import Callable
from pathlib import Path

from console_session import Python, shell
from hold_a_card import HOLDS
from stop_and_reset_a_card import DEVICE

from socpuppet.accel import open_card
from socpuppet.accelerator_program import Program
from socpuppet.errors import NoChannel
from socpuppet.tensor_operations import ADD
from socpuppet.user_space import UserSpaceHost

#: How long eggs may take to have its run under way, or to be gone, in
#: seconds.
PATIENCE = 60
#: Where eggs's process ID is kept, for the line that kills it.
EGGS_PID = Path("/eggs.pid")


def adds_one() -> Program:
    """A program that adds 1 to the float it is given."""
    program = Program()
    x = program.input(4)
    y = program.scratch(4)
    one = program.constant(struct.pack("<f", 1))
    program.step(ADD, [x, one], y, parameters=(1, 1))
    program.output(y)
    return program


#: Python's prompt, with what its lines start with.
python = Python(
    {
        "UserSpaceHost": UserSpaceHost,
        "half": struct.pack("<f", 0.5),
        "open_card": open_card,
        "program": adds_one(),
        "struct": struct,
    }
)


def show_the_interrupts() -> None:
    """Show how many times each of the card's interrupts has come."""
    shell("awk '/0000:00:01.0/ {print $NF, $2}' /proc/interrupts")


def eggs_is_gone() -> bool:
    """Whether eggs has ended, and the kernel has closed its files.

    💡 A process that has ended is a zombie, state Z, until its parent asks how
    it went, and its files are closed before it is one.
    """
    status = Path("/proc", EGGS_PID.read_text().strip(), "stat")
    try:
        return status.read_text().rpartition(")")[2].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):
        return True


def wait_until(it_is_so: Callable[[], bool], otherwise: str) -> None:
    """Wait for eggs. `otherwise` is what to say if that takes too long."""
    deadline = time.monotonic() + PATIENCE
    while not it_is_so():
        if time.monotonic() > deadline:
            raise TimeoutError(otherwise)
        time.sleep(0.05)


def main() -> None:
    """Look at spam alone, at the two of them, and at spam alone again."""
    python("host = UserSpaceHost()")
    python(f'spam = open_card("{DEVICE}")')
    python("handle = host.carry_out(spam.load(program.image()))")
    python('struct.unpack("<f", host.carry_out(spam.run(handle, half, 4)))')
    show_the_interrupts()

    shell(f"python3 /program/hold_a_card.py & echo $! > {EGGS_PID}")
    wait_until(HOLDS.exists, "eggs did not get its run under way.")
    show_the_interrupts()
    python(f'ham = open_card("{DEVICE}")', raises=NoChannel)
    python("job = host.carry_out(spam.execute(handle, half, 4))")

    shell(f"kill -9 $(cat {EGGS_PID})")
    python('struct.unpack("<f", host.carry_out(spam.wait(job)))')
    python("host.carry_out(spam.identify()).programs")
    wait_until(eggs_is_gone, "eggs did not go when it was killed.")
    python(f'ham = open_card("{DEVICE}")')
    show_the_interrupts()


if __name__ == "__main__":
    main()
