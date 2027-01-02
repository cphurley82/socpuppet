"""🐧 A program in the QEMU guest one of whose workloads crashes on the card.

A workload that crashes takes its own engine down and nobody else's, and its
user restarts it (docs/models/card-crashes.md). The card saves what explains
the crash, a dump, and the card's driver (drivers/accel/socpuppet) hands that
to devcoredump, the kernel's collector, which makes a file of it. The guest's
init (tools/guest/init) runs this once the driver has bound such a card, as
accel0. Its users are called spam, whose workload crashes, and eggs, and it
says on the console what came of each scene:

    guest: crash: the run: CRASHED

💡 What spam's program is given decides: thirteen is unlucky, and its engine
crashes. It doubles any other number.
"""

import os
from collections.abc import Callable
from functools import partial
from pathlib import Path

from drive_the_cards import floats
from read_a_cards_errors import (
    ADDRESS,
    Ask,
    ask_the_board,
    count,
    new_in_the_log,
    the_log,
    wait_until,
)
from share_a_card import (
    FOUR,
    FOURTEEN,
    HOST,
    User,
    adding_ten,
    ask,
    failure,
    users,
    verdict,
    waiting,
)
from stop_and_reset_a_card import waiting_for_nobody

from socpuppet.accelerator_host import Activation
from socpuppet.accelerator_program import Program
from socpuppet.regs import accelerator_request, accelerator_rings
from socpuppet.sysfs import SysfsFunction
from socpuppet.tensor_operations import ADD, RELU

#: The kernel's collector, which has a folder for each dump.
COLLECTOR = Path("/sys/class/devcoredump")
#: Two operations that only this card's engines have: each is a copy, but for
#: thirteen, which the first traps at and the second hangs at. The third traps,
#: and its engine is past mending from then on. The last has its engine say what
#: cannot be.
TRAPS, HANGS, BREAKS, TALKS_NONSENSE = 0x100, 0x101, 0x102, 0x103
THIRTEEN, TWO, FOUR_IN_ALL = floats(13), floats(2), floats(4)
EGGS = b"eggs" * 1024
#: How often spam's workload crashes beside eggs's, each time: any number will
#: do but one, which could be by chance.
TIMES = 3


def doubling(operation: int) -> bytes:
    """A program that doubles a number. Its step 1 is `operation`."""
    program = Program()
    x = program.input(len(TWO))
    copied = program.scratch(len(TWO))
    doubled = program.scratch(len(TWO))
    program.step(RELU, [x], x)
    program.step(operation, [x], copied)
    program.step(ADD, [x, copied], doubled, parameters=(1, 1))
    program.output(doubled)
    return program.image()


def all_eggs() -> bytes:
    """A program of eggs's, with a pattern in it to look for elsewhere."""
    program = Program()
    x = program.input(len(EGGS))
    eggs = program.constant(EGGS)
    answer = program.scratch(len(EGGS))
    program.step(ADD, [x, eggs], answer, parameters=(1, len(EGGS) // 4))
    program.output(answer)
    return program.image()


def say(scene: str, *what: str) -> None:
    """Say on the guest's console how a scene went, in a line for each."""
    for line in what or ("nothing",):
        print(f"guest: crash: {scene}: {line}", flush=True)


def run(user: User, workload: Activation, number: bytes) -> str:
    """How a run of `workload` on `number` ended."""
    return user.how_it_ended(
        HOST.carry_out(user.card.execute(workload, number, len(number)))
    )


def restart(user: User, workload: Activation) -> None:
    """Have `workload` take runs again."""
    HOST.carry_out(user.card.restart(workload))


def is_right(user: User, workload: Activation) -> str:
    """Whether `workload` doubles two, in a word."""
    return verdict(
        HOST.carry_out(user.card.run(workload, TWO, len(TWO))), FOUR_IN_ALL
    )


def crash(user: User, workload: Activation) -> list[str]:
    """Have `workload` crash: what the log has of it."""
    before = the_log()
    run(user, workload, THIRTEEN)
    return new_in_the_log(before)


def the_dumps() -> list[Path]:
    """The files that the collector has."""
    return sorted(COLLECTOR.glob("devcd*/data"))


def the_dump() -> Path:
    """The one file that the collector has, once it has it."""
    wait_until(lambda: bool(the_dumps()))
    [dump] = the_dumps()
    return dump


def throw_it_away() -> None:
    """Have the collector forget the dump, so that it takes the next."""
    the_dump().write_text("seen")
    assert wait_until(lambda: not the_dumps()), "the collector keeps it"


def crash_with_a_dump(user: User) -> str:
    """Have a new workload crash.

    "a dump" if the log and the collector have the same one, or else what the
    log has.
    """
    [line] = crash(user, user.activates(doubling(TRAPS)))
    size = len(the_dump().read_bytes())
    throw_it_away()
    return "a dump" if f"its dump has {size} bytes" in line else line


def gives_room() -> str:
    """Whether the card has been given room for a dump, as its registers say."""
    with SysfsFunction(ADDRESS) as card:
        control = card.read32(accelerator_rings.EVENT_CONTROL)
    assert control & accelerator_rings.EVENT_CONTROL_ENABLE
    return (
        "room"
        if control & accelerator_rings.EVENT_CONTROL_DUMP_ROOM
        else "none"
    )


def a_crash() -> None:
    """Have spam's workload crash once, and be restarted."""
    with users(1) as (spam,):
        workload = spam.activates(doubling(TRAPS))
        before, counted = the_log(), count("engine_contained")
        say("the run", run(spam, workload, THIRTEEN))
        say("the log", *new_in_the_log(before))
        say("counted", str(count("engine_contained") - counted))
        dump = the_dump()
        say("the dump's mode", f"{dump.stat().st_mode & 0o777:o}")
        say("the dump", dump.read_bytes().hex())
        say("the next run", run(spam, workload, TWO))
        restart(spam, workload)
        say("once restarted", is_right(spam, workload))
    throw_it_away()


def a_hang() -> None:
    """Have spam's engine hang."""
    with users(1) as (spam,):
        say("a hang", *crash(spam, spam.activates(doubling(HANGS))))
    throw_it_away()


def one_after_another() -> None:
    """Have a second crash with the first one's dump there, and a third."""
    with users(2) as (spam, eggs):
        HOST.carry_out(eggs.card.load(all_eggs()))
        workload = spam.activates(doubling(TRAPS))
        for name in ("first", "second", "third"):
            logged = crash(spam, workload)
            if name == "second":
                say("the second crash", *logged)
            restart(spam, workload)
            say(f"the {name} crash's file", the_dump().read_bytes().hex())
            if name == "second":
                throw_it_away()
    throw_it_away()


def given_back() -> None:
    """Name a workload that was restarted and is given back.

    In the card's own words: the runtime would refuse it by itself.
    """
    with users(1) as (spam,):
        workload = spam.activates(doubling(TRAPS))
        run(spam, workload, THIRTEEN)
        restart(spam, workload)
        HOST.carry_out(spam.card.deactivate(workload))
        named = partial(ask, spam, accelerator_request.OPCODE_EXECUTE, workload)
        say("given back", failure(named))
    throw_it_away()


def after_resets() -> None:
    """Reset the card in each way there is, and have a workload crash."""
    with users(1) as (spam,):

        def by_its_user() -> None:
            HOST.carry_out(spam.card.reset())

        def by_its_death() -> None:
            before = the_log()
            ask_the_board(Ask.A_DEATH)
            new_in_the_log(before, at_least=2)
            HOST.carry_out(spam.card.recover())

        def beneath_its_driver() -> None:
            with SysfsFunction(ADDRESS) as card:
                card.write32(
                    accelerator_rings.RESET, accelerator_rings.RESET_CARD
                )
            HOST.carry_out(spam.card.recover())

        for how, reset in {
            "by its user": by_its_user,
            "by its death": by_its_death,
            "beneath its driver": beneath_its_driver,
        }.items():
            reset()
            say(f"after a reset {how}", crash_with_a_dump(spam))


def beside_a_neighbour() -> None:
    """Have spam's workload crash again and again beside eggs's."""
    with users(2) as (spam, eggs):
        workload = spam.activates(doubling(HANGS))
        adds = eggs.activates(adding_ten())
        answers = []
        for _ in range(TIMES):
            hangs = HOST.carry_out(
                spam.card.execute(workload, THIRTEEN, len(THIRTEEN))
            )
            answers.append(HOST.carry_out(eggs.card.run(adds, FOUR, len(FOUR))))
            spam.how_it_ended(hangs)
            restart(spam, workload)
        HOST.carry_out(eggs.card.deactivate(adds))
        say("eggs runs", *(verdict(each, FOURTEEN) for each in answers))

        waits = eggs.activates(waiting_for_nobody())
        job = HOST.carry_out(eggs.card.execute(waits, bytes(16), 16))
        thread, ended = waiting(eggs)
        for _ in range(TIMES):
            run(spam, workload, THIRTEEN)
            restart(spam, workload)
        say("eggs sleeps", "awake" if ended else "asleep")
        HOST.carry_out(eggs.driver.abort(job.id))
        thread.join()
        say("eggs's call", *ended)
        say("spam, after all that", is_right(spam, workload))
    throw_it_away()


def too_long() -> None:
    """Have a crash whose dump is longer than there is room for, by its word."""
    with users(1) as (spam,):
        say("too long", *crash(spam, spam.activates(doubling(TRAPS))))
        say("too long, its file", str(len(the_dump().read_bytes())))
    throw_it_away()


def past_mending() -> None:
    """Have a crash of an engine that no reset mends."""
    with users(1) as (spam,):
        workload = spam.activates(doubling(BREAKS))
        before, counted = the_log(), count("engine_contained")
        run(spam, workload, THIRTEEN)
        say("past mending", *new_in_the_log(before, at_least=2))
        say("past mending, counted", str(count("engine_contained") - counted))
        restart(spam, workload)
        say("past mending, once restarted", is_right(spam, workload))
    throw_it_away()


def who_knows_where() -> None:
    """Have a crash at a step that the engine cannot say."""
    with users(1) as (spam,):
        workload = spam.activates(doubling(TALKS_NONSENSE))
        say("who knows where", *crash(spam, workload))
    throw_it_away()


def a_dump_from_nowhere() -> None:
    """Have a crash whose record has a dump, on a card given no room for one."""
    with users(1) as (spam,):
        say("from nowhere, its room", gives_room())
        say("from nowhere", *crash(spam, spam.activates(doubling(TRAPS))))
        # The driver hands a dump over after it has logged the crash.
        has_one = wait_until(lambda: bool(the_dumps()))
        say("from nowhere, the collector has", "one" if has_one else "none")


def by_what_it_speaks() -> None:
    """Have a crash on a card from before there were dumps, and bring newer.

    Each reset brings the card other firmware.
    """
    with users(1) as (spam,):
        say("from before, its room", gives_room())
        say(
            "from before, the log",
            *crash(spam, spam.activates(doubling(TRAPS))),
        )
        HOST.carry_out(spam.card.reset())
        say("once it is newer", crash_with_a_dump(spam))


#: The scenes, by the names they can be asked for by.
SCENES: dict[str, Callable[[], None]] = {
    "a_crash": a_crash,
    "a_hang": a_hang,
    "one_after_another": one_after_another,
    "given_back": given_back,
    "after_resets": after_resets,
    "beside_a_neighbour": beside_a_neighbour,
    "too_long": too_long,
    "past_mending": past_mending,
    "who_knows_where": who_knows_where,
    "a_dump_from_nowhere": a_dump_from_nowhere,
    "by_what_it_speaks": by_what_it_speaks,
}


def main() -> None:
    """Play the scenes that the guest was booted for."""
    for name in os.environ.get("SCENES", "").split():
        SCENES[name]()
    print("guest: crash: the end", flush=True)


if __name__ == "__main__":
    main()
