"""🐧 A guest is killed with its card in use, and the next guest finds the card.

A QEMU that is killed says nothing to the card, which goes on as the guest had
it: enabled, its rings in memory that has gone, and a run under way if there
was one. The next QEMU at the same socket has the same card, and a Linux that
knows nothing of any of it. The guest's init (tools/guest/init) runs this in
both guests, once the card's driver (drivers/accel/socpuppet) has bound the
card, as accel0. In the first it puts the card to use, says so, and waits to be
killed. In the second it says what it finds, a scene at a time:

    guest: left: in use: the ID 9, a job right
    guest: left: as found: 0 programs, 1 idle of 1 engines, the ID None

Which of the two it does is named on the kernel's command line, as
share_a_card.py's scenes are.
"""

import signal
import subprocess
from collections.abc import Callable
from functools import partial

from drive_the_cards import X, Y, matrices
from share_a_card import ADDRESS, DRIVER, HOST, User, play, users

from socpuppet.accelerator_host import status_name
from socpuppet.errors import AcceleratorError

#: The card's ID on its scale-up link, as each guest gives it.
THE_FIRSTS_ID = 9
THE_SECONDS_ID = 11
#: The first handle that a card gives: what the first guest's program had.
THE_FIRST_HANDLE = 1


def say(scene: str, what: str) -> None:
    """Say on the guest's console how a scene went."""
    print(f"guest: left: {scene}: {what}", flush=True)


def what_came_of(do: Callable[[], object]) -> str:
    """What `do` returns, or what the card said, or the error's name."""
    try:
        return str(do())
    except AcceleratorError as error:
        return status_name(error.status)
    except OSError as error:
        return type(error).__name__


def the_id(user: User) -> int | None:
    """The card's accelerator ID, as it tells `user`."""
    return HOST.carry_out(user.card.identify()).accelerator_id


def given_an_id(user: User, id_: int) -> int | None:
    """Give the card the ID `id_`, and ask it for the one it has."""
    HOST.carry_out(user.card.assign_id(id_))
    return the_id(user)


def run_old(user: User) -> bytes:
    """Run what the first guest's handle names, with none of our own."""
    return HOST.carry_out(user.card.run(THE_FIRST_HANDLE, X, len(Y)))


def activated_job(user: User) -> str:
    """Have an engine set aside for a program, and run nothing on it."""
    activation = user.activates(matrices().image())
    HOST.carry_out(user.card.deactivate(activation))
    return "right"


def is_killed() -> None:
    """Do nothing, until whoever started this guest kills it."""
    signal.pause()


def leave_a_program() -> None:
    """Have a program in the card, which has answered all it was asked."""
    user = User()
    given = given_an_id(user, THE_FIRSTS_ID)
    say("in use", f"the ID {given}, a job {user.job()}")
    is_killed()


def leave_a_run() -> None:
    """Have a run under way that never ends, and another user's program."""
    spam, eggs = User(), User()
    given = given_an_id(spam, THE_FIRSTS_ID)
    right = spam.job()
    # On the second channel: the next guest's first user has the first. What
    # eggs asks waits behind its run, so spam asks whether it has begun.
    eggs.waits()
    while spam.idle_engines():
        pass
    say("in use", f"the ID {given}, a job {right}, and a run under way")
    is_killed()


def find() -> None:
    """Use the card as the first to have it would."""
    with users(1) as (user,):
        identity = HOST.carry_out(user.card.identify())
        say(
            "as found",
            f"{identity.programs} programs, {identity.idle_engines} idle of "
            f"{identity.engines} engines, the ID {identity.accelerator_id}",
        )
        say("the first guest's handle", what_came_of(partial(run_old, user)))
        say("a job", user.job())
        say("an activation", what_came_of(partial(activated_job, user)))
        say(
            "an ID",
            what_came_of(partial(given_an_id, user, THE_SECONDS_ID)),
        )
        say("a job after that", user.job())
        channels = user.driver.data_channels
    with users(max(1, channels)) as everyone:
        say("every user's job", ", ".join(each.job() for each in everyone))


def taken_again() -> None:
    """Have the driver let go of a card that nobody uses, and take it again."""
    with users(1) as (user,):
        given_an_id(user, THE_FIRSTS_ID)
    (DRIVER / "unbind").write_text(ADDRESS)
    (DRIVER / "bind").write_text(ADDRESS)
    with users(1) as (user,):
        say("taken again", f"the ID {the_id(user)}, a job {user.job()}")


def say_the_log() -> None:
    """Say what the kernel's log has of the card's death, and run a job."""
    said = subprocess.run(["dmesg"], capture_output=True, text=True, check=True)
    for line in said.stdout.splitlines():
        _, died, what = line.partition("the card died: ")
        if died:
            say("it died", what)
    with users(1) as (user,):
        say("a job", user.job())


if __name__ == "__main__":
    play(
        {"find": find},
        {
            "leave_a_program": leave_a_program,
            "leave_a_run": leave_a_run,
            "taken_again": taken_again,
            "say_the_log": say_the_log,
        },
    )
    print("guest: left: the end", flush=True)
