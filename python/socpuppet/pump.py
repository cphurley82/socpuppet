"""🧵 A run of the platform that keeps up with what is outside it.

`pump` runs a platform with far ends outside the simulation, such as this
machine's /dev/pciem, a socket or a terminal, each of which says it has
something by its file descriptor becoming readable:

    board = ssd(host=this_machine)
    board.platform.build()
    board.host.start()
    pump(board.platform, far_ends=[board.host], until=lambda: False)

💡 While the CPU works, the simulation runs as fast as it can. While it
sleeps, the simulated clock keeps to the wall's: a sleep of two seconds
takes two, and a far end that has something ends the wait, or is due
to: a far end may have a timer of its own, such as a network's
retransmission. 🎓 QEMU does the same with `-icount sleep=on`.
"""

import select
import time
from collections.abc import Callable, Sequence
from typing import Protocol

from socpuppet.platform import Platform
from socpuppet.time import s

#: Seconds on the wall between two looks at the far ends while the CPU
#: works: often enough that a key seems to land at once.
LOOK_EVERY = 0.01
#: And between two looks while a far end is talking: one that had something
#: within the last `LOOK_EVERY`. 🎓 A far end that asks and waits for the
#: answer, as a QEMU guest does with each register it reads, asks again as
#: soon as it is answered: at a look every `LOOK_EVERY` it would be answered
#: a hundred times a second, however fast the platform is.
LOOK_EVERY_WHILE_TALKING = 0.0001
#: The longest a sleeping CPU is waited for in one go, in seconds on the
#: wall. Firmware with nothing to do may set its timer days ahead.
LONGEST_WAIT = 1.0
#: How many quanta ahead of the clock a CPU that works may be. 🎓 A CPU
#: runs ahead of the clock by up to a quantum before it lets the clock
#: catch up (`Platform.quantum`), and QBox's hart ends a quantum at the
#: end of a translation block, a few instructions past it: so one that is
#: a little past a quantum ahead is working, not asleep. Two is a wide
#: margin, and all it costs is that a sleep shorter than two quanta is run
#: through rather than waited for on the wall.
WORKING_WITHIN_QUANTA = 2


class PumpedFarEnd(Protocol):
    """A far end of the platform's that a run keeps up with.

    It is outside the simulation: 🐧 this machine's /dev/pciem, a socket,
    or a terminal.
    """

    def fileno(self) -> int | None:
        """The descriptor to wait on, or None once there is none to.

        None once the descriptor would stay readable with nothing to read,
        such as input that has ended: the pump would never wait again.
        """
        ...

    def due_in(self) -> float | None:
        """Seconds from now, on the wall, until it has something to do.

        Something of its own that no descriptor will say, such as a timer
        of its own running out, or 0 once that is overdue. It is refreshed
        by then. None when it has nothing due. It is asked just before each
        wait for a sleeping CPU, so "now" is when the wait begins.
        """
        ...

    def service(self) -> None:
        """Take what has arrived into the platform.

        The descriptor is readable. Before this returns, what arrived is
        scheduled in the platform (an event notified), so that the pump
        sees the platform has something to do, and the descriptor is no
        longer readable unless more has arrived.
        """
        ...

    def refresh(self) -> None:
        """Bring the outside up to date with the platform, at a look.

        Put out what the outside reads of the platform as it is now, hand
        the platform anything that was held back until now, and do what
        has come due (`due_in`). Before this returns, what it hands over is
        scheduled in the platform, as what `service` takes in is. After
        this, `due_in` says when the next thing is, or None.

        ⚠️ It must not hand the platform something at every call: a free
        run (`Platform.run_free`) that has just let that happen looks again
        and does not wait, so an idle one would never sleep.
        """
        ...


class FarEnds:
    """🧵 Several far ends, as a free run looks at them.

    `Platform.run_free` wraps its far ends in one for the simulator's run:
    the run says when to look and when to wait, and this looks, and says
    what to wait on.
    """

    #: Seconds on the wall between two looks while the platform works, and
    #: while a far end is talking: one that had something within the first.
    look_every = LOOK_EVERY
    look_every_while_talking = LOOK_EVERY_WHILE_TALKING

    def __init__(self, far_ends: Sequence[PumpedFarEnd]) -> None:
        self._far_ends = far_ends

    def look(self) -> bool:
        """Service each that is readable, and then refresh every one.

        Returns whether any was readable.
        """
        ready = _readable(self._far_ends, 0)
        for far_end in ready:
            far_end.service()
        for far_end in self._far_ends:
            far_end.refresh()
        return bool(ready)

    def descriptors(self) -> list[int]:
        """Each one's descriptor, of those that have one now."""
        return list(_waiting_on(self._far_ends))

    def longest_wait(self) -> float:
        """Seconds a wait may last: until one is due, or `LONGEST_WAIT`."""
        return min([LONGEST_WAIT, *_due(self._far_ends)])


def pump(
    platform: Platform,
    *,
    far_ends: Sequence[PumpedFarEnd] = (),
    until: Callable[[], bool],
) -> None:
    """Run `platform`, keeping up with `far_ends`, until `until()`.

    Each far end whose descriptor is readable is serviced, and each is
    refreshed at each look, before `until` is asked. The far ends are
    looked at each time the CPU sleeps, and every `LOOK_EVERY` while it
    works, or every `LOOK_EVERY_WHILE_TALKING` while one of them is
    talking. So the run may go a little past the moment `until` came true.

    🎓 A CPU that works is never more than `WORKING_WITHIN_QUANTA` ahead
    of the rest of the platform (`Platform.quantum`), so a next moment
    further off than that is a CPU asleep. That stretch is waited out on
    the wall, and a far end that has something, or is due to, ends the
    wait. What a refresh hands the platform happens before the wait, and
    may wake the CPU.

    🎓 A debugger is heard only as the platform runs. So while a CPU has a
    `gdb_port`, a wait is a hundredth of a second at most
    (`Platform.longest_wait_on_the_wall`): Ctrl-C in GDB is answered while
    the firmware sleeps, and `until` is asked a hundred times a second.
    """
    look_again = 0.0
    #: Until when the far ends are taken to be talking: one had something.
    talking_until = 0.0
    while True:
        _, asleep = _next_moment(platform)
        if not asleep and time.monotonic() < look_again:
            platform.step()
            continue
        for far_end in far_ends:
            far_end.refresh()
        if asleep:
            # ⚠️ A refresh may hand the platform something, a key that was
            # held or a frame from the network, and the answer from before
            # it would have the run wait with that still to do. Asking
            # again lets it happen. A CPU that works needs no second
            # answer: its next step does it.
            ahead, asleep = _next_moment(platform)
        if until():
            return
        if asleep:
            ready = _wait_out(platform, ahead, far_ends)
        else:
            ready = _readable(far_ends, 0)
        now = time.monotonic()
        if ready:
            talking_until = now + LOOK_EVERY
        if not asleep:
            look_again = now + (
                LOOK_EVERY_WHILE_TALKING if now < talking_until else LOOK_EVERY
            )
            platform.step()
        for far_end in ready:
            far_end.service()


def _next_moment(platform: Platform) -> tuple[int | None, bool]:
    """How far ahead the platform's next moment is, and whether its CPU sleeps.

    Asking lets everything that happens at this moment happen first
    (`Platform.time_to_next_activity`).
    """
    ahead = platform.time_to_next_activity
    asleep = ahead is None or ahead > WORKING_WITHIN_QUANTA * platform.quantum
    return ahead, asleep


def _wait_out(
    platform: Platform, ahead: int | None, far_ends: Sequence[PumpedFarEnd]
) -> list[PumpedFarEnd]:
    """Wait on the wall for a sleeping CPU's next moment, `ahead` of now.

    Or for `LONGEST_WAIT`, or until a far end is due, or for as long as
    the platform lets a run wait (`Platform.longest_wait_on_the_wall`: a
    debugger is heard only as the platform runs), if any is sooner or
    nothing is ahead. A far end whose descriptor becomes readable ends the
    wait. The platform's clock moves on as far as the wall's did. Returns
    the far ends that are readable.
    """
    waits = [LONGEST_WAIT]
    if (heard_within := platform.longest_wait_on_the_wall) is not None:
        waits.append(heard_within)
    if ahead is not None:
        waits.append(ahead / s(1))
    waits += _due(far_ends)
    wait = min(waits)
    waited_from = time.monotonic()
    ready = _readable(far_ends, wait)
    waited = s(time.monotonic() - waited_from)
    if ahead is not None and waited >= ahead:
        platform.step()
    elif waited:
        platform.run(waited)
    return ready


def _due(far_ends: Sequence[PumpedFarEnd]) -> list[float]:
    """Seconds until each far end that has something due has it due."""
    return [due for each in far_ends if (due := each.due_in()) is not None]


def _waiting_on(far_ends: Sequence[PumpedFarEnd]) -> dict[int, PumpedFarEnd]:
    """The far ends that have a descriptor to wait on, by it."""
    return {fd: each for each in far_ends if (fd := each.fileno()) is not None}


def _readable(
    far_ends: Sequence[PumpedFarEnd], seconds: float
) -> list[PumpedFarEnd]:
    """The far ends readable within `seconds`, or none if none are.

    With no descriptor to wait on, it is a plain wait.
    """
    waiting = _waiting_on(far_ends)
    if not waiting:
        time.sleep(seconds)
        return []
    ready, _, _ = select.select(list(waiting), [], [], seconds)
    return [waiting[fd] for fd in ready]
