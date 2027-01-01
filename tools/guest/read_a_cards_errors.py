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
import re
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from bring_up_the_blade import the_blade_opened
from drive_the_cards import X, Y, matrices
from drive_the_cards_by_their_driver import function_of
from share_a_card import (
    DRIVER,
    HOST,
    SOON,
    UNDER_WAY,
    User,
    failure,
    matrix_multiply,
    users,
    verdict,
)

from socpuppet.accelerator_errors import CardErrors
from socpuppet.accelerator_host import Job
from socpuppet.accelerator_program import Program
from socpuppet.errors import (
    AcceleratorError,
    CardKeepsDying,
    CardWasReset,
    NoErrorReports,
)
from socpuppet.fabric_manager import FabricManager, hold_port_down
from socpuppet.regs import accelerator_rings
from socpuppet.sysfs import DEVICES, SysfsFunction
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio import HugePage, VfioFunction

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
#: How many records the board has something of its own to say in.
RECORDS = 3


class Ask(enum.IntEnum):
    """What the board has go wrong in the card."""

    #: An error in memory that no program has, which the card corrects.
    A_CORRECTED_ERROR = 0x9EED_0001
    #: One that it cannot correct, in the program that ran last.
    A_BAD_PROGRAM = 0x9EED_0002
    #: `A_STORM` of the first kind.
    A_STORM = 0x9EED_0003
    #: One that it cannot correct, where the card's firmware keeps its own
    #: notes: the card dies of it.
    A_DEATH = 0x9EED_0004
    #: The firmware crashes, or hangs, once a user next closes their file.
    A_CRASH = 0x9EED_0005
    A_HANG = 0x9EED_0006
    #: `A_DEATH`, and again as soon as the card is up, three times in all.
    DEATHS_RUNNING = 0x9EED_0007
    #: The card dies the next time it boots, as its loader runs.
    A_DEATH_IN_A_BOOT = 0x9EED_0008
    #: The card says that its event ring's last record is where the ring has no
    #: slot, until it is asked to mend that.
    A_BAD_TAIL = 0x9EED_0009
    A_MENDED_TAIL = 0x9EED_000A
    #: One that it cannot correct, in memory that no program has.
    A_CONTAINED_ERROR = 0x9EED_000B
    #: Four that it writes no record of, and then `A_CORRECTED_ERROR`.
    SOME_WITH_NO_RECORD = 0x9EED_000C
    #: The card dies the next time it has been reset, and not been enabled.
    A_DEATH_WITH_NO_DRIVER = 0x9EED_000D


#: Tells two of the same from each other: the board does each once.
NUMBERS = itertools.count(1)


def ask_the_board(what: int) -> None:
    """Have the board make something go wrong in the card, soon."""
    with SysfsFunction(ADDRESS) as card:
        card.write32(accelerator_rings.ABORT, what + (next(NUMBERS) << 8))


def the_log() -> list[str]:
    """What the kernel's log has of the card, and of what it leaves out."""
    said = subprocess.run(["dmesg"], capture_output=True, text=True, check=True)
    return [
        line.partition(OF_THE_CARD)[2] or line
        for line in said.stdout.splitlines()
        if (OF_THE_CARD in line or LEFT_OUT in line)
        # What it says as it boots, and of its boot.
        and "the card says: " not in line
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


def some_with_no_record() -> None:
    """Have errors that the card has no record of, and then one that it has."""
    with users(1) as (spam,):
        before = the_log()
        ask_the_board(Ask.SOME_WITH_NO_RECORD)
        say("some with no record", *new_in_the_log(before, at_least=2))
        errors = HOST.carry_out(spam.card.errors())
        say("some with no record, counted", str(errors.events_lost))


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
    """Have one user's engine fail in the middle of a run, beside another's."""
    with users(2) as (spam, eggs):
        spam.activates(matrices().image())
        eggss = eggs.activates(with_a_step_there_is_not())
        before = the_log()
        try:
            HOST.carry_out(eggs.card.run(eggss, bytes(16), 16))
            how = "right"
        except AcceleratorError as error:
            how = type(error).__name__
        say("a bad step", *new_in_the_log(before))
        say("a bad step, its engine", str(*eggss.engines))
        HOST.carry_out(eggs.card.deactivate(eggss))
        say("a bad step, eggs's run", f"{how}, then {eggs.job()}")


def engines_in_records() -> None:
    """Have errors whose records the board says something of its own in."""
    with users(1):
        for _ in range(RECORDS):
            before = the_log()
            ask_the_board(Ask.A_CORRECTED_ERROR)
            say("engines in records", *new_in_the_log(before))


def a_storm() -> None:
    """Have the card correct a thousand errors in a moment."""
    with users(1) as (spam,):
        before = the_log()
        had = count("memory_corrected")
        ask_the_board(Ask.A_STORM)
        all_counted = wait_until(
            lambda: count("memory_corrected") >= had + A_STORM, 10 * SOON
        )
        # Once the storm's last records have been read.
        time.sleep(UNDER_WAY)
        ask_the_board(Ask.A_CONTAINED_ERROR)
        is_logged = wait_until(
            lambda: any(
                "MEMORY CONTAINED" in line for line in the_log()[len(before) :]
            )
        )
        say("after a storm, one worse", "logged" if is_logged else "left out")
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


def a_reset_beneath() -> None:
    """Reset the card beneath its driver, which nobody tells of it."""
    with users(1) as (spam,):
        had = the_log()
        ask_the_board(Ask.A_CORRECTED_ERROR)
        new_in_the_log(had)
        before = HOST.carry_out(spam.card.errors())
        with SysfsFunction(ADDRESS) as card:
            card.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)
        HOST.carry_out(spam.card.recover())
        had = the_log()
        ask_the_board(Ask.A_CORRECTED_ERROR)
        say("after a reset beneath", *new_in_the_log(had))
        after = HOST.carry_out(spam.card.errors())
        say(
            "after a reset beneath, counted",
            f"since the reset {after.counts.total}, "
            f"in all {after.totals.total - before.totals.total} more",
        )


def a_bad_tail() -> None:
    """Have the card name a slot that its event ring has not got."""
    with users(1) as (spam,):
        before = the_log()
        ask_the_board(Ask.A_BAD_TAIL)
        new_in_the_log(before)
        # The driver looks again as another user comes.
        with users(1):
            say("a bad tail", *the_log()[len(before) :])
        say("a bad tail, the driver", how_its_thread_is())
        ask_the_board(Ask.A_MENDED_TAIL)
        time.sleep(UNDER_WAY)
        before = the_log()
        ask_the_board(Ask.A_CORRECTED_ERROR)
        say("a bad tail, mended", *new_in_the_log(before))
        say("a bad tail, spam's job", spam.job())


def how_its_thread_is() -> str:
    """Whether the driver's thread for the card's errors waits for one.

    If not, it is at work all the time, with nothing to do. The kernel names
    an interrupt's thread for the interrupt and as much as it has room for of
    its name, which is the card's address and more.
    """
    [thread] = (
        each.parent
        for each in Path("/proc").glob("[0-9]*/comm")
        if re.match(rf"irq/\d+-{ADDRESS[:4]}", each.read_text())
    )

    def ran_for() -> int:
        # What follows the name, which may have spaces: the state, and after 10
        # more fields the time it ran for, the kernel's part being the second.
        fields = (thread / "stat").read_text().rpartition(")")[2].split()
        return int(fields[12])

    ran = ran_for()
    time.sleep(UNDER_WAY)
    hundredths = ran_for() - ran
    return "waits" if hundredths < 100 * UNDER_WAY / 10 else "goes round"


def what_it_died_of(user: User) -> str:
    """What the driver tells a user that the card died of, once it does."""
    wait_until(lambda: user.driver.death is not None)
    return str(user.driver.death)


def how_it_was_lost(user: User, job: Job) -> str:
    """How a run of the user's ended that the card cannot answer any more."""
    try:
        user.output(job)
    except CardWasReset as error:
        return f"{type(error).__name__}, {error.death}"
    return "right"


def all_goes_on(*those: User) -> str:
    """Whether each user can go on: enable their channel, and run a job."""
    went = []
    for user in those:
        HOST.carry_out(user.card.recover())
        went.append(user.job())
    return " and ".join(went)


def a_death() -> None:
    """Have the card die in the middle of one user's run, beside another."""
    with users(2) as (spam, eggs):
        eggs.job()
        job = spam.waits()
        before = the_log()
        ask_the_board(Ask.A_DEATH)
        say("a death, spam's run", how_it_was_lost(spam, job))
        say("a death, eggs is told", what_it_died_of(eggs))
        say("a death", *new_in_the_log(before, at_least=2))
        say("a death, and then", all_goes_on(spam, eggs))
        say(
            "a death, counted",
            nonzero(HOST.carry_out(spam.card.errors())),
        )


def a_death_alone() -> None:
    """Have a card that is one program's die in the middle of its run."""
    with users(1) as (spam,):
        # Asleep in the kernel, and not looking at the card now and then as the
        # runtime does. It has taken no response yet, so its ring looks the same
        # after the reset: empty.
        ask_the_board(Ask.A_DEATH)
        asleep = failure(lambda: HOST.carry_out(spam.driver.receive()))
        say("a death alone, asleep", asleep)
        HOST.carry_out(spam.card.recover())
        job = spam.waits()
        ask_the_board(Ask.A_DEATH)
        say("a death alone", how_it_was_lost(spam, job))
        say("a death alone, and then", all_goes_on(spam))


def dies_as_a_user_leaves(scene: str, what: Ask) -> None:
    """Have the card's firmware fail as it lets go of a user's channel."""
    with users(2) as (spam, eggs):
        before = the_log()
        ask_the_board(what)
        # The board looks ten thousand times a second, and says nothing.
        time.sleep(UNDER_WAY)
        eggs.close()
        say(f"{scene}, spam is told", what_it_died_of(spam))
        say(scene, *new_in_the_log(before))
        say(f"{scene}, and then", all_goes_on(spam))


def a_crash() -> None:
    """Have the firmware come to an instruction that there is not."""
    dies_as_a_user_leaves("a crash", Ask.A_CRASH)


def a_hang() -> None:
    """Have the firmware go round and round, until the watchdog bites."""
    dies_as_a_user_leaves("a hang", Ask.A_HANG)


def a_late_record() -> None:
    """Have the card die, and write the record of that a while after."""
    with users(1) as (spam,):
        before = the_log()
        ask_the_board(Ask.A_DEATH)
        what_it_died_of(spam)
        say("a late record", *the_log()[len(before) :])


def dead_when_found() -> None:
    """Have the card die while no driver has it, and give it one."""
    with users(1) as (spam,):
        spam.job()
    ask_the_board(Ask.A_DEATH_WITH_NO_DRIVER)
    time.sleep(UNDER_WAY)
    (DRIVER / "unbind").write_text(ADDRESS)
    with SysfsFunction(ADDRESS) as card:
        wait_until(lambda: card.read32(accelerator_rings.FATAL) != 0)
    before = the_log()
    (DRIVER / "bind").write_text(ADDRESS)
    # Nobody has opened the card.
    say("dead when found", *new_in_the_log(before))
    with users(1) as (newcomer,):
        say("dead when found, and then", newcomer.job())


def deaths_running() -> None:
    """Have the card die, and again each time that the driver mends it."""

    def the_next() -> str:
        try:
            return all_goes_on(spam)
        except CardKeepsDying as error:
            return f"CardKeepsDying, {error.death}"

    with users(1) as (spam,):
        before = the_log()
        have_it_given_up(spam)
        lines = the_log()[len(before) :]
        died = sum("the card died" in line for line in lines)
        say(
            "deaths running",
            f"{died} deaths",
            *(line for line in lines if "it stays down" in line),
        )
        say("deaths running, and then", the_next())
        say("deaths running, asked again", the_next())
        HOST.carry_out(spam.card.reset())
        say("deaths running, after a reset", the_next())


#: How long, in seconds, three deaths and the boots between them may take.
DEATHS_TAKE = 60.0


def have_it_given_up(user: User) -> None:
    """Have the card of `user` die until its driver tries no more."""
    before = the_log()
    ask_the_board(Ask.DEATHS_RUNNING)
    # No job in between: a card that answers one is well.
    until = time.monotonic() + DEATHS_TAKE
    while time.monotonic() < until and not has_given_up(before):
        with suppress(CardKeepsDying):
            HOST.carry_out(user.card.recover())
        # The next death is the board's to bring about.
        time.sleep(0.05)


def has_given_up(before: list[str]) -> bool:
    """Whether the driver has said, since `before`, that it tries no more."""
    return any("it stays down" in line for line in the_log()[len(before) :])


def a_death_in_a_boot() -> None:
    """Have the card die once in the middle of a boot by its driver."""
    with users(1) as (spam,):
        before = the_log()
        ask_the_board(Ask.A_DEATH_IN_A_BOOT)
        time.sleep(UNDER_WAY)
        began = time.monotonic()
        HOST.carry_out(spam.card.reset())
        soon = time.monotonic() - began < SOON
        died = sum("the card died" in line for line in the_log()[len(before) :])
        say(
            "a death in a boot",
            f"{died} death, booted again {'at once' if soon else 'late'}, "
            f"spam's job {spam.job()}",
        )


def a_link_down() -> None:
    """Have the switch hold the card's port down, which it had up."""
    with the_blade_opened(HOST) as (cards, switch, ids):
        manager = FabricManager(switch, cards, interrupt=HOST.interrupt)
        HOST.carry_out(manager.bring_up(ids))
        before = the_log()
        HOST.carry_out(hold_port_down(switch, 0))
        say("a link down", *new_in_the_log(before))
        say(
            "a link down, counted",
            nonzero(HOST.carry_out(cards[0].errors())),
        )


def through_vfio() -> None:
    """Take the card from its driver, and have the runtime read its errors."""
    with VfioFunction(ADDRESS) as function, HugePage() as memory:
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=len(memory.view))
        ask_the_board(Ask.A_CORRECTED_ERROR)
        wait_until(lambda: host.carry_out(card.errors()).counts.total == 1)
        for record in host.carry_out(card.errors()).records:
            say("through VFIO", str(record))
        ask_the_board(Ask.A_DEATH)
        wait_until(lambda: host.carry_out(card.errors()).totals.total == 2)
        host.carry_out(card.recover())
        say("through VFIO, counted", nonzero(host.carry_out(card.errors())))
        answer = host.carry_out(matrix_multiply(card))
        say("through VFIO, and then", verdict(answer, Y))
        host.carry_out(card.close())


def no_vector() -> None:
    """Use a card whose host has no interrupt for its errors."""
    say("no vector", *(line for line in the_log() if "no interrupt" in line))
    unreported()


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
    "some_with_no_record": some_with_no_record,
    "a_bad_program": a_bad_program,
    "a_bad_step": a_bad_step,
    "engines_in_records": engines_in_records,
    "a_storm": a_storm,
    "a_reset": a_reset,
    "a_reset_beneath": a_reset_beneath,
    "a_bad_tail": a_bad_tail,
    "a_death": a_death,
    "a_crash": a_crash,
    "a_hang": a_hang,
    "a_late_record": a_late_record,
    "dead_when_found": dead_when_found,
    "deaths_running": deaths_running,
    "a_death_alone": a_death_alone,
    "a_death_in_a_boot": a_death_in_a_boot,
    "a_link_down": a_link_down,
    "through_vfio": through_vfio,
    "no_vector": no_vector,
    "unreported": unreported,
}


def main() -> None:
    """Play the scenes that the guest was booted for."""
    for name in os.environ.get("SCENES", "").split():
        SCENES[name]()
    print("guest: errors: the end", flush=True)


if __name__ == "__main__":
    main()
