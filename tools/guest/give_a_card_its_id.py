"""🐧 A program in the QEMU guest that gives a card its ID beside its users.

A card is known on its scale-up link by an accelerator ID, which its host's
fabric manager gives it. That is one setting of the whole card, so on a card
with data channels no user's file can send it: the card's driver
(drivers/accel/socpuppet) has a file for it in sysfs, `accelerator_id`, among
the card's PCI function's own (docs/models/card-linux-driver.md). The guest's
init (tools/guest/init) runs this once the driver has bound a card with three
data channels, as accel0. It gives the card IDs beside its users,
and says on the console how each scene went:

    guest: id: with every channel in use: nothing fails, the ID 7
"""

import os
import signal
import threading
import time
from collections.abc import Callable
from functools import partial

from drive_the_cards import X, Y, matrices
from share_a_card import (
    ADDRESS,
    AN_ACCELERATOR_ID,
    CHANNELS,
    DRIVER,
    HOST,
    NOBODY,
    SOON,
    UNDER_WAY,
    User,
    failed_boot,
    failure,
    in_a_process,
    no_loader,
    play,
    users,
    verdict,
)

from socpuppet.accelerator_host import Job
from socpuppet.regs import accelerator_identity, accelerator_rings
from socpuppet.sysfs import DEVICES, SysfsFunction

#: Where the card's driver is given the card's ID.
ID_FILE = DEVICES / ADDRESS / "accelerator_id"
#: An ID that does not fit in the bits there are for one.
TOO_BIG = accelerator_identity.ACCELERATOR_ID_ID_MASK + 1
#: How many times a user resets the card in the middle of a call. A driver that
#: misses the reset fails nearly every one, so a few leave it no way through.
TIMES = 4
#: Long enough, in seconds, for a program's request to be in the ring, if there
#: is room: the scene looks at the ring to see that they were.
SENT = 0.1


def say(scene: str, what: str) -> None:
    """Say on the guest's console how a scene went."""
    print(f"guest: id: {scene}: {what}", flush=True)


def give(id_: object) -> None:
    """Have the driver give the card the ID `id_`."""
    # Opened as it is: sysfs would refuse to make it, with EACCES.
    file = os.open(ID_FILE, os.O_WRONLY)
    try:
        os.write(file, f"{id_}\n".encode())
    finally:
        os.close(file)


def giving(id_: object) -> str:
    """The name of the errno that giving the card `id_` fails with."""
    return failure(partial(give, id_))


def the_id(user: User) -> int | None:
    """The card's ID, as it tells `user`."""
    return HOST.carry_out(user.card.identify()).accelerator_id


def is_busy_with(user: User) -> Job:
    """Have the card in the middle of a run of `user`'s, until it is stopped.

    One that is slow to hear its users hears nobody else until then.
    """
    run = user.waits()
    time.sleep(UNDER_WAY)
    return run


def given_meanwhile(id_: object) -> tuple[threading.Thread, list[str]]:
    """Give the card `id_` in a thread: that, and what it fails with."""
    call = started_giving(id_)
    time.sleep(UNDER_WAY)
    return call


def started_giving(id_: object) -> tuple[threading.Thread, list[str]]:
    """What `given_meanwhile` does, not waiting until it is under way."""
    ended: list[str] = []
    thread = threading.Thread(target=lambda: ended.append(giving(id_)))
    thread.start()
    return thread, ended


def ended_soon(thread: threading.Thread, ended: list[str]) -> str:
    """What `thread`'s giving fails with, if it ends soon."""
    thread.join(SOON)
    return ended[0] if ended else "still waiting"


def beside_its_users() -> None:
    """Give the card its ID while it has as many users as it can have."""
    with users(CHANNELS) as (spam, *_, ham):
        handle = HOST.carry_out(spam.card.load(matrices().image()))
        fails = giving(hex(AN_ACCELERATOR_ID))
        answer = HOST.carry_out(spam.card.run(handle, X, len(Y)))
        say(
            "with every channel in use",
            f"{fails} fails, the ID {the_id(ham)}; "
            f"a program loaded before it {verdict(answer, Y)}",
        )
        refused = [giving(TOO_BIG), giving("spam")]
        say(
            "one that is no ID",
            f"{refused[0]}, {refused[1]}, the ID {the_id(ham)}",
        )


def by_nobody() -> None:
    """Give it as a user with no privileges."""
    os.seteuid(NOBODY)
    refused = giving(AN_ACCELERATOR_ID)
    os.seteuid(0)
    say("by nobody", refused)


def in_a_long_run() -> None:
    """Give it while a user's long run goes on, and again after a reset."""
    with users(2) as (spam, eggs):
        run = is_busy_with(eggs)
        fails = giving(8)
        given = the_id(spam)
        goes_on = not HOST.carry_out(eggs.card.finished(run))
        HOST.carry_out(spam.card.reset())
        after = the_id(spam)
        say(
            "in a long run",
            f"{fails} fails, the ID {given}, the run "
            f"{'goes on' if goes_on else 'has ended'}; after a reset the ID "
            f"{after}, given again {giving(12)} fails, the ID {the_id(spam)}",
        )


# The scenes from here to `unbound` are of a card that is slow to hear its
# users: it hears nobody while a run goes on.


def held_up() -> None:
    """Give it while a long run is in the way, and wait in vain.

    The answer that comes late says OK, and the next ID is not one.
    """
    with users(1) as (eggs,):
        run = is_busy_with(eggs)
        late = giving(8)
        HOST.carry_out(eggs.card.abort(run))
        eggs.how_it_ended(run)
        after = the_id(eggs)
        next_, then = giving(TOO_BIG), giving(9)
        say(
            "a long run in the way",
            f"{late}, and with the run over the ID {after}; "
            f"one that is no ID then {next_}, another {then}, "
            f"the ID {the_id(eggs)}",
        )


def many_at_once() -> None:
    """Have six programs give it one at once, every other of them no ID."""
    ids = range(20, 20 + 6)
    with users(1) as (eggs,):
        run = is_busy_with(eggs)
        calls = [
            started_giving(id_ if id_ % 2 == 0 else TOO_BIG) for id_ in ids
        ]
        time.sleep(UNDER_WAY)
        HOST.carry_out(eggs.card.abort(run))
        told = [ended_soon(*call) for call in calls]
        last = the_id(eggs)
        say(
            "many at once",
            f"{', '.join(told)}; the ID "
            f"{'one of theirs' if last in ids[::2] else last}",
        )


def given_up() -> None:
    """Have more programs give it than there is room for, all killed.

    One more waits for room as a user resets the card, and is told.
    """
    with users(2) as (spam, eggs):
        # The ring is then full at its last slot, where a reset card's own
        # end of it, back at the first, looks as if it still were.
        HOST.carry_out(spam.card.reset())
        eggs.enable()
        is_busy_with(eggs)
        with SysfsFunction(ADDRESS) as card:
            slots = card.read32(accelerator_rings.REQUEST_SLOTS)
        # The ring holds one fewer than it has slots, and the last few wait.
        in_time = all(killed_soon() for _ in range(slots + 2))
        full = the_ring_is_full()
        waits = given_meanwhile(11)
        started = time.monotonic()
        HOST.carry_out(spam.card.reset())
        reset_soon = time.monotonic() - started < SOON
        say(
            "given up on",
            f"each killed {'at once' if in_time else 'late'}, "
            f"the ring {'full' if full else 'not full'}; "
            f"a reset {'done at once' if reset_soon else 'held up'}",
        )
        say("one more, which waits for room", ended_soon(*waits))
        say(
            "after that reset",
            f"the ID {the_id(spam)}, given again {giving(12)} fails, "
            f"the ID {the_id(spam)}",
        )


def the_ring_is_full() -> bool:
    """Whether the control channel's ring has no room for a request."""
    with SysfsFunction(ADDRESS) as card:
        after_the_tail = card.read32(accelerator_rings.REQUEST_TAIL) + 1
        return after_the_tail % card.read32(
            accelerator_rings.REQUEST_SLOTS
        ) == card.read32(accelerator_rings.REQUEST_HEAD)


def killed_soon() -> bool:
    """Kill a program that gives an ID: whether it went at once."""
    pid = in_a_process(lambda: None, then=partial(give, 13))
    time.sleep(SENT)
    started = time.monotonic()
    os.kill(pid, signal.SIGKILL)
    _, ended_by = os.waitpid(pid, 0)
    return os.WIFSIGNALED(ended_by) and time.monotonic() - started < SOON


def reset_by_a_user() -> None:
    """Have a user reset the card while a call waits, time and again.

    The driver enables the card again at once, so that a call that looks a
    moment later finds the card up, and only its request gone.
    """
    told = []
    for _ in range(TIMES):
        with users(2) as (spam, eggs):
            is_busy_with(eggs)
            waits = given_meanwhile(14)
            HOST.carry_out(spam.card.reset())
            told.append(ended_soon(*waits))
    say("a reset by a user", " or ".join(sorted(set(told))))


def reset_beneath() -> None:
    """Reset the card behind the driver's back while a call waits."""
    with users(1) as (eggs,):
        # The rings are at their first slots, as the reset will leave them.
        HOST.carry_out(eggs.card.reset())
        is_busy_with(eggs)
        waits = given_meanwhile(14)
        with SysfsFunction(ADDRESS) as card:
            card.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)
        say("a reset beneath", ended_soon(*waits))
    # Nobody has the card open now, and the call brings it up itself.
    fails = giving(15)
    with users(1) as (eggs,):
        say(
            "a card that is not up",
            f"{fails} fails, the ID {the_id(eggs)}, eggs's job {eggs.job()}",
        )


def unbound() -> None:
    """Take the driver away while a call waits, and give it back."""
    with users(1) as (eggs,):
        is_busy_with(eggs)
        waits = given_meanwhile(16)
        behind_it = given_meanwhile(16)
        started = time.monotonic()
        (DRIVER / "unbind").write_text(ADDRESS)
        gone_soon = time.monotonic() - started < SOON
        say(
            "the driver goes",
            f"{'at once' if gone_soon else 'late'}, the calls "
            f"{ended_soon(*waits)}, {ended_soon(*behind_it)}",
        )
        say("its file then", "there" if ID_FILE.exists() else "gone")
        HOST.carry_out(eggs.driver.close())
    (DRIVER / "bind").write_text(ADDRESS)
    with users(1) as (eggs,):
        before = the_id(eggs)
        say(
            "the driver is back",
            f"the ID {before}, given again {giving(17)} fails, "
            f"the ID {the_id(eggs)}",
        )


def with_no_data_channels() -> None:
    """Give a card with none its ID, from its one file as ever."""
    with users(1) as (spam,):
        HOST.carry_out(spam.card.assign_id(AN_ACCELERATOR_ID))
        say(
            "no data channels",
            f"its file {'there' if ID_FILE.exists() else 'not there'}, "
            f"the ID {the_id(spam)}",
        )


def with_no_loader() -> None:
    """Give a card its ID that its host has lost the loader's file for."""
    with users(1) as (spam,), no_loader():
        failed_boot(spam)
        say("a card that cannot boot", giving(18))


def refused() -> None:
    """Give a card its ID that says it knows no such request."""
    say("a card that knows no IDs", giving(19))


#: The scenes, by the names they can be asked for by.
SCENES: dict[str, Callable[[], None]] = {
    "beside_its_users": beside_its_users,
    "by_nobody": by_nobody,
    "in_a_long_run": in_a_long_run,
}
#: And those that are asked for by name alone, as they are of other cards.
OTHERS: dict[str, Callable[[], None]] = {
    "held_up": held_up,
    "many_at_once": many_at_once,
    "given_up": given_up,
    "reset_by_a_user": reset_by_a_user,
    "reset_beneath": reset_beneath,
    "unbound": unbound,
    "with_no_data_channels": with_no_data_channels,
    "with_no_loader": with_no_loader,
    "refused": refused,
}


if __name__ == "__main__":
    play(SCENES, OTHERS)
    print("guest: id: the end", flush=True)
