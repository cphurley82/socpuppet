"""🐧 A program in the QEMU guest one of whose workloads crashes on the card.

A workload that crashes takes its own engine down and nobody else's, and its
user restarts it (docs/models/card-crashes.md). The guest's init
(tools/guest/init) runs this once the driver has bound such a card, as accel0.
Its users are called spam, whose workload crashes, and eggs, and it
says on the console what came of each scene:

    guest: crash: the run: CRASHED

💡 What spam's program is given decides: thirteen is unlucky, and its engine
crashes. It doubles any other number.
"""

import os
from collections.abc import Callable
from functools import partial

from drive_the_cards import floats
from read_a_cards_errors import (
    count,
    new_in_the_log,
    the_log,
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
from socpuppet.regs import accelerator_request
from socpuppet.tensor_operations import ADD, RELU

#: Two operations that only this card's engines have: each is a copy, but for
#: thirteen, which the first traps at and the second hangs at.
TRAPS, HANGS = 0x100, 0x101
THIRTEEN, TWO, FOUR_IN_ALL = floats(13), floats(2), floats(4)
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


def a_crash() -> None:
    """Have spam's workload crash once, and be restarted."""
    with users(1) as (spam,):
        workload = spam.activates(doubling(TRAPS))
        before, counted = the_log(), count("engine_contained")
        say("the run", run(spam, workload, THIRTEEN))
        say("the log", *new_in_the_log(before))
        say("counted", str(count("engine_contained") - counted))
        say("the next run", run(spam, workload, TWO))
        restart(spam, workload)
        say("once restarted", is_right(spam, workload))


def a_hang() -> None:
    """Have spam's engine hang."""
    with users(1) as (spam,):
        say("a hang", *crash(spam, spam.activates(doubling(HANGS))))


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


#: The scenes, by the names they can be asked for by.
SCENES: dict[str, Callable[[], None]] = {
    "a_crash": a_crash,
    "a_hang": a_hang,
    "given_back": given_back,
    "beside_a_neighbour": beside_a_neighbour,
}


def main() -> None:
    """Play the scenes that the guest was booted for."""
    for name in os.environ.get("SCENES", "").split():
        SCENES[name]()
    print("guest: crash: the end", flush=True)


if __name__ == "__main__":
    main()
