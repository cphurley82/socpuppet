"""🐧 A program in the QEMU guest whose card has sensors, which hwmon reads.

A card with telemetry says how hot it is and how much power it draws
(docs/models/card-telemetry.md). The card's driver (drivers/accel/socpuppet)
gives that to hwmon, the kernel's one interface for temperatures and power,
which makes files of it. The guest's init (tools/guest/init) runs this once
the driver has bound such a card, as accel0. It reads the files and writes
them, a scene at a time, and says on the console what came of each:

    guest: heat: a limit: temp2_max 200000 is 95000

⚠️ It is the board that heats the card, when a program writes one of the
numbers of `Ask` to the card's `ABORT`, where the board looks
(tests/python/test_qemu_guest_watches_a_cards_heat.py).
"""

import enum
import errno
import os
import select
import threading
import time
from collections.abc import Callable
from pathlib import Path

from read_a_cards_errors import (
    ADDRESS,
    COUNTS,
    TOTALS,
    ask_the_board,
    have_it_given_up,
    new_in_the_log,
    the_log,
    wait_until,
)
from read_a_cards_errors import Ask as AskForErrors
from share_a_card import (
    DRIVER,
    HOST,
    NOBODY,
    SOON,
    UNDER_WAY,
    User,
    users,
)

from socpuppet.accelerator_telemetry import CardTelemetry, Sensor
from socpuppet.errors import CardTooHot, NoTelemetry
from socpuppet.regs import accelerator_rings, accelerator_telemetry
from socpuppet.sysfs import DEVICES, SysfsFunction

#: How long, in seconds, the driver looks for sensors, and a little more.
LOOKS_FOR = 6.0
#: The engines' sensor in the card's page, and how far apart two sensors are.
ENGINES = 1
STRIDE = accelerator_telemetry.SENSOR_STRIDE


class Ask(enum.IntEnum):
    """What the board has the card's sensors say."""

    #: Each what it said as the card was powered on.
    ALL_COOL = 0x9EED_0021
    #: The engines are at 82, 91.5 and 100 degrees.
    ENGINES_AT_82 = 0x9EED_0022
    ENGINES_WARM = 0x9EED_0023
    ENGINES_TOO_HOT = 0x9EED_0024
    #: The card draws 80 watts.
    THIRSTY = 0x9EED_0025
    #: The memory's sensor does not answer, and answers again.
    MEMORY_SILENT = 0x9EED_0026
    MEMORY_ANSWERS = 0x9EED_0027
    #: The power meter does not answer.
    POWER_SILENT = 0x9EED_0028


def the_folder() -> Path | None:
    """Where hwmon has the card's files, if it has any."""
    return next((DEVICES / ADDRESS / "hwmon").glob("hwmon*"), None)


def folder() -> Path:
    """Where hwmon has the card's files, once it has."""
    wait_until(lambda: the_folder() is not None)
    found = the_folder()
    assert found is not None, "hwmon has not heard of the card."
    return found


def wait_for(what: str, so: Callable[[], bool]) -> None:
    """Wait for something to be so, which the rest cannot do without."""
    assert wait_until(so), f"The card never {what}."


def what(do: Callable[[], object]) -> str:
    """What `do` returns, or the name of the error that the kernel gives."""
    try:
        return str(do())
    except OSError as error:
        return errno.errorcode[error.errno or 0]


def read(name: str) -> str:
    """What the file says."""
    return what(lambda: (folder() / name).read_text().strip())


def write(name: str, value: int) -> str:
    """What came of writing `value` to the file: nothing, if all is well."""

    def do() -> str:
        (folder() / name).write_text(str(value))
        return ""

    return what(do)


def say(scene: str, *what: str) -> None:
    """Say on the guest's console how a scene went, in a line for each."""
    for line in what or ("nothing",):
        print(f"guest: heat: {scene}: {line}", flush=True)


def say_of(scene: str, *names: str) -> None:
    """Say what each of the files says."""
    say(scene, *(f"{name} {read(name)}" for name in names))


class Waiter:
    """A program that waits for an alarm's file to have changed."""

    def __init__(self, name: str) -> None:
        self._heard = "nothing"
        self._file = (folder() / name).open()
        # What it says by now is no news.
        self._file.read()
        self._thread = threading.Thread(target=self._wait)
        self._thread.start()

    def _wait(self) -> None:
        poll = select.poll()
        poll.register(self._file, select.POLLPRI | select.POLLERR)
        if poll.poll(1000 * SOON):
            self._file.seek(0)
            self._heard = self._file.read().strip()

    def heard(self) -> str:
        """What the file says once it has woken the program, or nothing."""
        self._thread.join()
        self._file.close()
        return self._heard


def the_counts(*folders: Path) -> dict[str, int]:
    """Every count in the `folders` of the card's errors, by its file."""
    return {
        f"{folder.name}/{file.name}": int(file.read_text())
        for folder in folders
        for file in sorted(folder.iterdir())
    }


def wait_until_watched() -> None:
    """Wait until the card says how hot it is, and has a ring for its errors."""
    with SysfsFunction(ADDRESS) as card:
        wait_for(
            "took its event ring",
            lambda: bool(
                card.read32(accelerator_rings.EVENT_STATUS)
                & accelerator_rings.EVENT_STATUS_READY
            ),
        )
    wait_for("had a reading", lambda: read("power1_input") != "ENODATA")


def the_engines_limit() -> int:
    """The engines' warning limit, as the card itself says, with no driver.

    It is the last that was asked for, once the card has had time to hear of
    another.
    """
    with SysfsFunction(ADDRESS) as card:
        page = card.read32(accelerator_rings.TELEMETRY)
        engines = page + accelerator_telemetry.SENSOR + ENGINES * STRIDE
        limit = engines + accelerator_telemetry.SENSOR_WARNING
        asked = engines + accelerator_telemetry.SENSOR_WARNING_ASKED
        wait_until(lambda: not card.read32(asked))
        before = card.read32(accelerator_telemetry.LOOKS + page)
        wait_until(
            lambda: card.read32(accelerator_telemetry.LOOKS + page) > before
        )
        return card.read32(limit)


def cool_down() -> None:
    """Have the card cool again, and wait until no alarm is on."""
    ask_the_board(Ask.ALL_COOL)
    alarms = ("temp2_max_alarm", "temp2_crit_alarm", "power1_max_alarm")
    wait_for("cooled", lambda: all(read(alarm) == "0" for alarm in alarms))


def the_files() -> None:
    """Read every file that there is, with nobody using the card."""
    wait_until_watched()
    for file in sorted(folder().iterdir()):
        if file.is_file() and file.name != "uevent":
            mode = f"{file.stat().st_mode & 0o777:o}"
            say("the files", f"{file.name} {mode} {read(file.name)}")


def a_limit() -> None:
    """Set limits that make sense, and some that do not."""
    for name, value in (
        ("temp2_max", 80_000),
        ("temp2_max", 200_000),
        ("temp2_max", 0),
        ("temp2_max", -40_000),
        ("power1_max", 60_500_000),
        ("power1_max", 2**62),
        ("power1_max", 1),
        # Or the card would be past it from the start, at each reset.
        ("power1_max", 75_000_000),
        ("temp2_max", 80_000),
    ):
        say("a limit", f"{name} {value} is {write(name, value)}{read(name)}")
    say_of("a limit, and the rest", "temp2_max_hyst", "temp1_max", "temp3_max")
    with users(1) as (spam,):
        HOST.carry_out(spam.card.reset())
    gets_to_82("a limit, after a reset")


def gets_to_82(scene: str) -> None:
    """Say what the card's driver says as its engines get to 82 degrees.

    It is nothing with the card's own limit, and with one of 80 a line.
    """
    wait_until_watched()
    before = the_log()
    ask_the_board(Ask.ENGINES_AT_82)
    say(scene, *new_in_the_log(before))
    cool_down()


def warm() -> None:
    """Have the engines cross their warning limit, and a program wait."""
    waiter = Waiter("temp2_max_alarm")
    before, counted = the_log(), the_counts(COUNTS, TOTALS)
    ask_the_board(Ask.ENGINES_WARM)
    say("warm, a program that waits hears", waiter.heard())
    say("warm", *new_in_the_log(before))
    say_of("warm, the files", "temp2_input", "temp2_max_alarm")
    say_of("warm, the files", "temp2_crit_alarm", "temp1_max_alarm")
    say_of("warm, the files", "temp3_max_alarm", "power1_max_alarm")
    now = the_counts(COUNTS, TOTALS)
    say(
        "warm, counted",
        *(
            f"{name} +{count - counted[name]}"
            for name, count in now.items()
            if count != counted[name]
        ),
    )
    cool_down()


def thirsty() -> None:
    """Have the card draw more than it is to."""
    waiter = Waiter("power1_max_alarm")
    before = the_log()
    ask_the_board(Ask.THIRSTY)
    say("thirsty, a program that waits hears", waiter.heard())
    say("thirsty", *new_in_the_log(before))
    cool_down()


def too_hot() -> None:
    """Have the engines be too hot in the middle of a user's run."""
    with users(1) as (spam,):
        job = spam.waits()
        time.sleep(UNDER_WAY)
        waiter = Waiter("temp2_crit_alarm")
        before = the_log()
        ask_the_board(Ask.ENGINES_TOO_HOT)
        say("too hot, a program that waits hears", waiter.heard())
        say("too hot, the run", spam.how_it_ended(job))
        say("too hot", *new_in_the_log(before, at_least=2))
        cool_down()
        say("too hot, and then", spam.job())


def silent() -> None:
    """Have the memory's sensor fall silent for a while."""
    waiter = Waiter("temp3_fault")
    before = the_log()
    ask_the_board(Ask.MEMORY_SILENT)
    say("silent, a program that waits hears", waiter.heard())
    say("silent", *new_in_the_log(before))
    say_of("silent, the files", "temp3_input", "temp3_fault")
    say_of("silent, the files", "temp3_max_alarm", "temp3_crit_alarm")
    ask_the_board(Ask.MEMORY_ANSWERS)
    wait_until(lambda: read("temp3_fault") == "0")
    say_of("silent, and then", "temp3_input")


def no_power_meter() -> None:
    """Have the power meter fall silent, and stay so."""
    before = the_log()
    ask_the_board(Ask.POWER_SILENT)
    say("no power meter", *new_in_the_log(before))


def telemetry_of(user: User) -> CardTelemetry:
    """What the card's sensors say, for a program of Python's."""
    return HOST.carry_out(user.card.telemetry())


def why_no_telemetry(user: User) -> str:
    """What the program is told of a card that says nothing of its heat."""
    try:
        return str(telemetry_of(user))
    except NoTelemetry as error:
        return str(error)


def set_warning(user: User, sensor: Sensor, limit: float) -> str:
    """What came of the program's asking for a limit."""
    return what(lambda: HOST.carry_out(user.card.set_warning(sensor, limit)))


def from_python() -> None:
    """Have a program of Python's watch the card, and set its limits."""
    wait_until_watched()
    with users(1) as (spam,):
        os.seteuid(NOBODY)
        now = telemetry_of(spam)
        refused = set_warning(spam, "engines", 80.0)
        os.seteuid(0)
        say("from Python", *(str(each) for each in now))
        say("from Python, a limit by nobody", refused)
        say(
            "from Python, a limit",
            set_warning(spam, "engines", 200.0),
            set_warning(spam, "power", 74.5),
            set_warning(spam, "engines", 80.0),
        )
        gets_to_82("from Python, past it")
        ask_the_board(Ask.ENGINES_TOO_HOT)
        wait_for(
            "was too hot", lambda: telemetry_of(spam).engines.past_critical
        )
        try:
            say("from Python, too hot", spam.job())
        except CardTooHot as error:
            say("from Python, too hot", f"was_refused {error.was_refused}")
        cool_down()
        ask_the_board(Ask.MEMORY_SILENT)
        wait_for("was silent", lambda: telemetry_of(spam).memory.silent)
        say("from Python, silent", str(telemetry_of(spam).memory.celsius))
        ask_the_board(Ask.MEMORY_ANSWERS)
        wait_for("answered", lambda: not telemetry_of(spam).memory.silent)


def after_a_death() -> None:
    """Have the card die with nobody using it, once a limit is set.

    Its driver mends it, and no program's request has a hand in that.
    """
    write("temp2_max", 80_000)
    before = the_log()
    ask_the_board(AskForErrors.A_DEATH)
    new_in_the_log(before, at_least=2)
    # The card's own counts start from nothing at its reset.
    wait_for("was reset", lambda: not any(the_counts(COUNTS).values()))
    gets_to_82("after a death")


def reset_beneath() -> None:
    """Reset the card beneath its driver, which nobody tells of it."""
    write("temp2_max", 80_000)
    with users(1) as (spam,):
        with SysfsFunction(ADDRESS) as card:
            card.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)
        HOST.carry_out(spam.card.recover())
        gets_to_82("reset beneath")


def down() -> None:
    """Have the card die until its driver leaves it down."""
    write("temp1_max", 50_000)
    with users(1) as (spam,):
        have_it_given_up(spam)
        say_of("down, the readings", "temp1_input", "power1_input")
        say("down, from Python", why_no_telemetry(spam))
        say_of("down, the alarms", "temp1_fault", "temp1_max_alarm")
        say_of("down, the alarms", "temp1_crit_alarm", "power1_max_alarm")
        say_of("down, the limits", "temp1_max", "temp1_max_hyst", "temp1_crit")
        say_of("down, the limits", "temp1_crit_hyst", "temp2_max", "power1_max")
        say("down, a limit", f"{write('temp2_max', 80_000)}{read('temp2_max')}")
        HOST.carry_out(spam.card.reset())
        gets_to_82("down, and up again")


def another_driver() -> None:
    """Let the driver go of the card, and take it again."""
    limit = f"{write('temp2_max', 80_000)}{read('temp2_max')}"
    say("another driver, a limit", limit)
    (DRIVER / "unbind").write_text(ADDRESS)
    say("another driver, before it", str(the_folder()))
    say("another driver, the card before it", str(the_engines_limit()))
    (DRIVER / "bind").write_text(ADDRESS)
    say_of("another driver", "temp2_max")


def at_once() -> None:
    """Set a limit as soon as hwmon has the card."""
    say("at once", f"{write('temp2_max', 80_000)}{read('temp2_max')}")


def will_not_take_it() -> None:
    """Set a limit that the card's firmware does not hear of."""
    began = time.monotonic()
    how = write("temp2_max", 80_000)
    took = time.monotonic() - began
    say("will not take it", how, read("temp2_max"))
    is_a_second = 1 <= took < SOON
    say("will not take it, after", "a second" if is_a_second else f"{took} s")


def no_sensors() -> None:
    """Look for the files of a card that has nobody looking at sensors."""
    with users(1) as (spam,):
        time.sleep(LOOKS_FOR)
        job = spam.job()
        say("no sensors, from Python", why_no_telemetry(spam))
    counts = [each.name for each in COUNTS.glob("sensor_*")]
    say("no sensors", f"{the_folder()}, counts {sorted(counts)}; job {job}")


#: The scenes, by the names they can be asked for by.
SCENES: dict[str, Callable[[], None]] = {
    "the_files": the_files,
    "a_limit": a_limit,
    "warm": warm,
    "thirsty": thirsty,
    "too_hot": too_hot,
    "silent": silent,
    "no_power_meter": no_power_meter,
    "from_python": from_python,
    "after_a_death": after_a_death,
    "reset_beneath": reset_beneath,
    "down": down,
    "another_driver": another_driver,
    "at_once": at_once,
    "will_not_take_it": will_not_take_it,
    "no_sensors": no_sensors,
}


def main() -> None:
    """Play the scenes that the guest was booted for."""
    for name in os.environ.get("SCENES", "").split():
        SCENES[name]()
    print("guest: heat: the end", flush=True)


if __name__ == "__main__":
    main()
