"""🐧 A program in the QEMU guest that shows a workload's crash, and its dump.

The card has two engines and two users, called spam and eggs. spam's program
crashes its engine at the number thirteen. The card's driver
(drivers/accel/socpuppet) says so in the kernel's log, and hands what the card
saved of it to devcoredump, the kernel's collector of crash dumps, which makes a
file of it. The guest's init (tools/guest/init) runs this as a session at a root
shell and at Python, each line shown and then run, as typed.

`examples/card_crashes_linux.py` boots the guest that runs it, and step 8 of
docs/labs/card-crashes.md walks through what it says.
"""

import struct

from console_session import Python, shell, wait_for_the_log
from look_at_the_users import adds_one
from outlive_a_crash import COLLECTOR, TRAPS, doubling, the_dumps
from read_a_cards_errors import wait_until
from stop_and_reset_a_card import DEVICE

from socpuppet.accel import open_card
from socpuppet.accelerator_crash_dump import CrashDump
from socpuppet.errors import WorkloadCrashed
from socpuppet.user_space import UserSpaceHost

#: Python's prompt, with what its lines start with.
python = Python(
    {
        "CrashDump": CrashDump,
        "adds_one": adds_one().image(),
        "do": UserSpaceHost().carry_out,
        "doubles": doubling(TRAPS),
        "half": struct.pack("<f", 0.5),
        "open_card": open_card,
        "struct": struct,
        "thirteen": struct.pack("<f", 13),
        "twenty_one": struct.pack("<f", 21),
    }
)


def main() -> None:
    """Have a workload crash, look at what is left of it, and restart it."""
    # Its errors stay in its log, and off the console.
    shell("dmesg -n 1")
    python(f'card = open_card("{DEVICE}")')
    python("spam, eggs = [do(card.open_channel()) for user in range(2)]")
    python("spams = do(spam.activate(do(spam.load(doubles))))")
    python("eggss = do(eggs.activate(do(eggs.load(adds_one))))")
    python("job = do(spam.execute(spams, thirteen, 4))")
    python('struct.unpack("<f", do(eggs.run(eggss, half, 4)))')
    python("do(spam.wait(job))", raises=WorkloadCrashed)

    wait_for_the_log("ENGINE CONTAINED")
    shell('dmesg | grep -o "error [0-9].*"')
    # The guest has just booted, so the collector's first is devcd1.
    assert wait_until(lambda: bool(the_dumps())), "There is no dump."
    shell(f"ls -1 --color=never {COLLECTOR}")
    shell(f'stat -c "%A, user %u" {COLLECTOR}/devcd1/data')
    python(f'file = open("{COLLECTOR}/devcd1/data", "rb")')
    python("dump = CrashDump.from_bytes(file.read())")
    python("dump.engine, dump.step, dump.channel")
    python('struct.unpack("<f", dump.operands[0].data)')
    python("file.close()")
    shell(f"echo seen > {COLLECTOR}/devcd1/data")
    assert wait_until(lambda: not the_dumps()), "The dump is still there."
    shell(f"ls -1 --color=never {COLLECTOR}")

    python("do(spam.restart(spams)).engines")
    python('struct.unpack("<f", do(spam.run(spams, twenty_one, 4)))')
    python('struct.unpack("<f", do(eggs.run(eggss, half, 4)))')


if __name__ == "__main__":
    main()
