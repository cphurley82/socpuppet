"""🐧 A program in the QEMU guest whose card has errors, which its driver reads.

A card that reports its errors (docs/models/card-errors.md) counts each, and
writes its host a record of it. The card's driver (drivers/accel/socpuppet)
says each in the kernel's log, and has the counts in sysfs
(docs/models/card-linux-driver.md). The guest's init (tools/guest/init) runs
this once the driver has bound such a card, as accel0. It has things go wrong
in the card, a scene at a time, and says on the console what the kernel's log
and the counts have of each:

    guest: errors: one corrected: error 1: MEMORY CORRECTED, at 0x800000

⚠️ It is the board that has the card's memory go wrong, when a program writes
one of the numbers of `Ask` to the card's `ABORT`, where the board looks
(tests/python/test_qemu_guest_reads_a_cards_errors.py). They are half way round
behind the IDs of the card's runs, so the card has none to stop.
"""

import enum
import itertools
import os
import subprocess
import time
from collections.abc import Callable

from drive_the_cards import X, Y, matrices
from drive_the_cards_by_their_driver import function_of
from share_a_card import HOST, SOON, users, verdict

from socpuppet.accelerator_errors import CardErrors
from socpuppet.accelerator_program import Program
from socpuppet.errors import AcceleratorError, NoErrorReports
from socpuppet.regs import accelerator_rings
from socpuppet.sysfs import DEVICES, SysfsFunction

ADDRESS = function_of("accel0")
#: Where the driver has the counts, a file for each: since the card was last
#: reset, and in all.
COUNTS = DEVICES / ADDRESS / "errors"
TOTALS = DEVICES / ADDRESS / "errors_total"
#: What comes before each line of the driver's about the card in the kernel's
#: log, and what the kernel says when it leaves lines out.
OF_THE_CARD = f"socpuppet_accel {ADDRESS}: "
LEFT_OUT = "callbacks suppressed"
#: How long, in seconds, the kernel leaves lines out for, and a little more.
LEAVES_OUT_FOR = 6.0
#: How many errors a storm has.
A_STORM = 1000


class Ask(enum.IntEnum):
    """What the board has go wrong in the card."""

    #: An error in memory that no program has, which the card corrects.
    A_CORRECTED_ERROR = 0x9EED_0001
    #: One that it cannot correct, in the program that ran last.
    A_BAD_PROGRAM = 0x9EED_0002
    #: `A_STORM` of the first kind.
    A_STORM = 0x9EED_0003


#: Tells two of the same from each other: the board does each once.
NUMBERS = itertools.count(1)


def ask_the_board(what: Ask) -> None:
    """Have the board make something go wrong in the card, soon."""
    with SysfsFunction(ADDRESS) as card:
        card.write32(accelerator_rings.ABORT, what + (next(NUMBERS) << 8))


def the_log() -> list[str]:
    """What the kernel's log has of the card, and of what it leaves out."""
    said = subprocess.run(["dmesg"], capture_output=True, text=True, check=True)
    return [
        line.partition(OF_THE_CARD)[2] or line
        for line in said.stdout.splitlines()
        if OF_THE_CARD in line or LEFT_OUT in line
    ]


def count(name: str) -> int:
    """The count `name` since the card was last reset."""
    return int((COUNTS / name).read_text())


def nonzero(errors: CardErrors) -> str:
    """The counts of `errors` that are not zero, and the totals."""
    both = {"since the reset": errors.counts, "in all": errors.totals}
    return "; ".join(
        f"{since} "
        + (
            ", ".join(
                f"{source} {severity} {number}"
                for source, by_severity in counts._asdict().items()
                for severity, number in by_severity._asdict().items()
                if number
            )
            or "none"
        )
        for since, counts in both.items()
    )


def wait_until(so: Callable[[], bool], within: float = SOON) -> bool:
    """Wait for something to be so. Whether it was, in time."""
    deadline = time.monotonic() + within
    while not so():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def new_in_the_log(before: list[str], at_least: int = 1) -> list[str]:
    """What the log has that it had not `before`, once it has so many."""
    wait_until(lambda: len(the_log()) >= len(before) + at_least)
    return the_log()[len(before) :]


def say(scene: str, *what: str) -> None:
    """Say on the guest's console how a scene went, in a line for each."""
    for line in what or ("nothing",):
        print(f"guest: errors: {scene}: {line}", flush=True)


def one_corrected() -> None:
    """Have the card correct an error in its memory: nobody notices."""
    with users(1) as (spam,):
        before = the_log()
        ask_the_board(Ask.A_CORRECTED_ERROR)
        say("one corrected", *new_in_the_log(before))
        errors = HOST.carry_out(spam.card.errors())
        say("one corrected, counted", nonzero(errors))
        say("one corrected, spam's job", spam.job())


def a_bad_program() -> None:
    """Have the memory of one user's program go bad, beside another's."""
    with users(2) as (spam, eggs):
        eggs_program = HOST.carry_out(eggs.card.load(matrices().image()))
        spams = HOST.carry_out(spam.card.load(matrices().image()))
        HOST.carry_out(spam.card.run(spams, X, len(Y)))
        before = the_log()
        ask_the_board(Ask.A_BAD_PROGRAM)
        say("a bad program", *new_in_the_log(before))
        try:
            HOST.carry_out(spam.card.run(spams, X, len(Y)))
            how = "right"
        except AcceleratorError as error:
            how = type(error).__name__
        eggs_answer = HOST.carry_out(eggs.card.run(eggs_program, X, len(Y)))
        say(
            "a bad program, run again",
            f"spam's {how}, eggs's {verdict(eggs_answer, Y)}, "
            f"loaded again {spam.job()}",
        )


def with_a_step_there_is_not() -> bytes:
    """A program whose one step the engine cannot do."""
    program = Program()
    x = program.input(16)
    program.step(NO_SUCH_OPERATION, [x], x)
    program.output(x)
    return program.image()


#: An operation that the engine does not have.
NO_SUCH_OPERATION = 0xFF


def a_bad_step() -> None:
    """Have the engine fail in the middle of one user's run."""
    with users(2) as (_, eggs):
        before = the_log()
        handle = HOST.carry_out(eggs.card.load(with_a_step_there_is_not()))
        try:
            HOST.carry_out(eggs.card.run(handle, bytes(16), 16))
            how = "right"
        except AcceleratorError as error:
            how = type(error).__name__
        say("a bad step", *new_in_the_log(before))
        say("a bad step, eggs's run", f"{how}, then {eggs.job()}")


def a_storm() -> None:
    """Have the card correct a thousand errors in a moment."""
    with users(1) as (spam,):
        before = the_log()
        had = count("memory_corrected")
        ask_the_board(Ask.A_STORM)
        all_counted = wait_until(
            lambda: count("memory_corrected") >= had + A_STORM, 10 * SOON
        )
        # The kernel says how many lines it left out with the next that it
        # does not.
        time.sleep(LEAVES_OUT_FOR)
        ask_the_board(Ask.A_CORRECTED_ERROR)
        left_out = wait_until(
            lambda: any(LEFT_OUT in line for line in the_log()[len(before) :])
        )
        few = len(the_log()) - len(before) < A_STORM // 10
        say(
            "a storm",
            f"{'all' if all_counted else 'not all'} counted, "
            f"{'a few' if few else 'a flood of'} lines, "
            f"{'and how many more' if left_out else 'and none left out'}; "
            f"spam's job {spam.job()}",
        )


def a_reset() -> None:
    """Reset the card: its counts are zero, and the driver's are not."""
    with users(1) as (spam,):
        before = HOST.carry_out(spam.card.errors())
        HOST.carry_out(spam.card.reset())
        after = HOST.carry_out(spam.card.errors())
        say(
            "a reset",
            f"since the reset {after.counts.total}, "
            f"the totals {'kept' if after.totals == before.totals else 'lost'}",
        )
        had = the_log()
        ask_the_board(Ask.A_CORRECTED_ERROR)
        say("after a reset", *new_in_the_log(had))


def unreported() -> None:
    """Ask a card that does not report its errors for them."""
    with users(1) as (spam,):
        try:
            HOST.carry_out(spam.card.errors())
            asked = "some"
        except NoErrorReports:
            asked = "NoErrorReports"
        files = [each.name for each in (COUNTS, TOTALS) if each.exists()]
        say("unreported", f"{asked}, files {files}; spam's job {spam.job()}")


#: The scenes, by the names they can be asked for by, and those that are
#: played if none is.
SCENES: dict[str, Callable[[], None]] = {
    "one_corrected": one_corrected,
    "a_bad_program": a_bad_program,
    "a_bad_step": a_bad_step,
    "a_storm": a_storm,
    "a_reset": a_reset,
    "unreported": unreported,
}


def main() -> None:
    """Play the scenes that the guest was booted for."""
    for name in os.environ.get("SCENES", "").split():
        SCENES[name]()
    print("guest: errors: the end", flush=True)


if __name__ == "__main__":
    main()
