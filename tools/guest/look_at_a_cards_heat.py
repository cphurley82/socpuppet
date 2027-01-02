"""🐧 A program in the QEMU guest that shows how Linux says a card is hot.

The card has sensors, and its driver (drivers/accel/socpuppet) gives what they
say to hwmon, the kernel's one interface for temperatures and power, which
makes files of it. The guest's init (tools/guest/init) runs this as a session at
a root shell and at Python, each line shown and then run, as typed.

⚠️ The lines that start with `simulation>` are not the guest's to run. Nobody
in a machine can set how hot its card is: the simulation outside reads them off
this console, and does what they say.

`examples/card_too_hot_linux.py` boots the guest that runs it, and step 9 of
docs/labs/card-telemetry.md walks through what it says.
"""

import struct
from pathlib import Path

from console_session import Python, say, shell, wait_for_the_log
from outlive_a_crash import doubling
from read_a_cards_errors import wait_until
from stop_and_reset_a_card import DEVICE

from socpuppet.accel import open_card
from socpuppet.errors import CardTooHot
from socpuppet.tensor_operations import COPY
from socpuppet.user_space import UserSpaceHost

#: Where hwmon has the card: it is the only thing with a temperature in here.
HWMON = Path("/sys/class/hwmon/hwmon0")
SHOW_THE_LOG = 'dmesg | grep -o "error [0-9].*"'

#: Python's prompt, with what its lines start with.
python = Python(
    {
        "do": UserSpaceHost().carry_out,
        "doubles": doubling(COPY),
        "open_card": open_card,
        "struct": struct,
        "twenty_one": struct.pack("<f", 21),
    }
)


def simulation(line: str, *, until: str, says: int) -> None:
    """Have the simulation do `line`, and wait for hwmon's file to say so."""
    say(f"simulation> {line}")
    assert wait_until(lambda: (HWMON / until).read_text() == f"{says}\n"), (
        f"{until} never said {says}."
    )


def in_hwmons_folder(command: str) -> None:
    """Run `command` where hwmon has the card's files, showing it first."""
    shell(f"cd {HWMON} && {command}")


def spam_doubles_21(*, raises: type[Exception] | None = None) -> None:
    """Have the card double 21 for spam."""
    python(
        'struct.unpack("<f", do(spam.run(handle, twenty_one, 4)))',
        raises=raises,
    )


def main() -> None:
    """Warm the card up past both of its limits, and lose one sensor."""
    # Its errors stay in its log, and off the console.
    shell("dmesg -n 1")
    assert wait_until((HWMON / "power1_input").exists), (
        "hwmon has not heard of the card."
    )
    in_hwmons_folder("grep . name temp*_label temp*_input power1_input")
    in_hwmons_folder("echo 80000 > temp2_max && cat temp2_max")
    python(f'spam = open_card("{DEVICE}")')
    python("handle = do(spam.load(doubles))")

    simulation(
        "card.sensors.engines.celsius = 79", until="temp2_input", says=79000
    )
    in_hwmons_folder("grep . temp2_input temp2_max_alarm")
    spam_doubles_21()
    simulation(
        "card.sensors.engines.celsius = 80", until="temp2_max_alarm", says=1
    )
    in_hwmons_folder("grep . temp2_input temp2_max_alarm")
    spam_doubles_21()
    wait_for_the_log("its warning limit")
    shell(SHOW_THE_LOG)

    simulation(
        "card.sensors.engines.celsius = 100",
        until="temp2_crit_alarm",
        says=1,
    )
    spam_doubles_21(raises=CardTooHot)
    python("do(spam.telemetry()).engines.past_critical")
    in_hwmons_folder("grep . temp2_crit temp2_crit_hyst temp2_crit_alarm")
    simulation(
        "card.sensors.engines.celsius = 95",
        until="temp2_crit_alarm",
        says=0,
    )
    spam_doubles_21()

    in_hwmons_folder("echo 200000 > temp2_max && cat temp2_max")

    simulation(
        "card.sensors.memory.answers = False",
        until="temp3_fault",
        says=1,
    )
    python(f'open("{HWMON}/temp3_input").read()', raises=OSError)
    wait_for_the_log("does not answer")
    shell(SHOW_THE_LOG)


if __name__ == "__main__":
    main()
