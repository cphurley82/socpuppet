"""🧵 A run that keeps up with what is outside the simulation.

There are two: `pump`, for a platform on its own, and `Platform.run_free`
given far ends, for one of several processes joined by process bridges. What
a far end is owed is the same in both, so the tests that say it run on each.

A far end outside, such as this machine's /dev/pciem or a socket, says
when it has something by its file descriptor becoming readable. The pump
waits on the far ends' descriptors while the platform sleeps, looks at
them while it works, services each one that is readable, and refreshes
each, at each look, with what the platform has done. Here the far end is
a pipe, which a timer writes to while the platform runs. A far end may
also be due: it has something to do at a moment on the wall, such as a
timer of its own, and the pump looks at it by then.
"""

import itertools
import os
import threading
import time
from collections.abc import Callable, Sequence

import pytest

import socpuppet as sp
from socpuppet.ops import wait, wait_irq, write
from socpuppet.placed import PlacedFarEnd
from socpuppet.pump import LONGEST_WAIT, LOOK_EVERY, PumpedFarEnd, pump
from socpuppet.time import ms, ns, s, us

pytestmark = pytest.mark.platform

#: How long after the pump's first look the pipe is written to, in seconds on
#: the wall, so that the pump is already waiting or working when the byte
#: arrives, however long a busy machine took to get that far.
WRITTEN_AFTER = 0.2
#: How far the clock may fall short of the wall during a wait: room for a busy
#: machine to go from being about to wait to waiting. Anything short of
#: WRITTEN_AFTER still catches a clock that did not move.
SLACK = WRITTEN_AFTER / 2
#: How long, on the wall, a test waits for what it waits for, so that
#: something that never comes fails the test and does not hang it.
PATIENCE = 5.0
#: How many times a far end that talks asks again, and how long after it was
#: answered, on the wall: a QEMU guest's next register access comes about as
#: soon, and it is a small part of LOOK_EVERY.
ASKS_AGAIN = 20
ASKS_AGAIN_AFTER = LOOK_EVERY / 10
#: Where the UART is, for a test that types at one, and 🎓 a 16550's
#: interrupt enable register, whose bit 0 asks for an interrupt when a byte
#: has been received.
UART_BASE = 0x1000_0000
UART_INTERRUPT_ENABLE = 1
ON_RECEIVED_DATA = b"\x01"
#: How long after a key a CPU answers it, of its own clock: long enough to
#: be a sleep and not work, and a small part of the longest wait.
ANSWERS_AFTER = ms(50)
#: How soon, on the wall, the pump must act on a far end for the test to
#: know it was heeded: a pump that took no notice would look again only
#: once the longest wait was up, a second, so anything short of that is
#: proof; a tenth is kept back so that the bound is not the longest wait
#: itself. The rest is room for a stalled machine: CI's Intel Macs, with a
#: test on every core, have taken half a second to come back from a wait
#: of 0.05.
HEEDED_WITHIN = LONGEST_WAIT * 0.9


class Pipe:
    """A far end that is a pipe: what is written to it is serviced.

    `events` is what the pump did with it, in order: "service" when its
    descriptor was readable, and "refresh" at each look. `looked_at` is
    when each look came, on the wall, and `about_to_wait_at` when the pump
    asked what was due, which it does just before each wait.
    """

    def __init__(self) -> None:
        self._read, self._write = os.pipe()
        self.events: list[str] = []
        self.looked_at: list[float] = []
        self.about_to_wait_at: list[float] = []
        self._write_after: float | None = None
        self._writer: threading.Timer | None = None
        self._write_times: tuple[float, float] | None = None
        self.serviced_at: float | None = None
        #: When each service came, on the wall.
        self.serviced_times: list[float] = []
        self._asks_left = 0
        self._asks_after = 0.0

    def fileno(self) -> int | None:
        return self._read

    def due_in(self) -> float | None:
        self.about_to_wait_at.append(time.monotonic())
        return None

    def service(self) -> None:
        os.read(self._read, 4096)
        self.events.append("service")
        self.serviced_at = time.monotonic()
        self.serviced_times.append(self.serviced_at)
        if self._asks_left:
            self._asks_left -= 1
            threading.Timer(self._asks_after, self._write_a_byte).start()

    def refresh(self) -> None:
        self.events.append("refresh")
        self.looked_at.append(time.monotonic())
        if self._write_after is not None and self._writer is None:
            self._writer = threading.Timer(
                self._write_after, self._write_a_byte
            )
            self._writer.start()

    def write_after(self, seconds: float) -> None:
        """Write a byte to the pipe `seconds` after the pump's first look."""
        self._write_after = seconds

    def write_times(self) -> tuple[float, float]:
        """On the wall, just before the byte was written and just after.

        ⚠️ The pump can service the byte before the timer's thread gets
        round to its second stamp, so this waits for the thread.
        """
        assert self._writer is not None
        self._writer.join(PATIENCE)
        assert self._write_times is not None
        return self._write_times

    def was_refreshed_after_its_service(self) -> bool:
        return self.events[-2:] == ["service", "refresh"]

    def looks_between_the_write_and_its_service(self) -> int:
        """How many looks came between the byte's write and its service.

        None, or the one that found it.
        """
        _, written_at = self.write_times()
        assert self.serviced_at is not None
        return sum(written_at < at < self.serviced_at for at in self.looked_at)

    def ask_again(self, *, times: int, after: float) -> None:
        """Write a byte `after` seconds after each service, `times` times.

        As a far end does that asks, waits for its answer, and asks again.
        """
        self._asks_left = times
        self._asks_after = after

    def close(self) -> None:
        os.close(self._read)
        os.close(self._write)

    def _write_a_byte(self) -> None:
        # No look can find the byte before the first stamp, and a look
        # after the second could have.
        before = time.monotonic()
        os.write(self._write, b"x")
        self._write_times = (before, time.monotonic())


#: How far ahead of now, in seconds on the wall, an alarm is due, or a held
#: key is typed: much sooner than the longest the pump waits for a sleeping
#: CPU.
DUE_IN = LONGEST_WAIT / 20


class Alarm:
    """A far end with no descriptor, due `seconds` after it is made.

    `rang_at` is when it was first refreshed once due, on the wall, and it
    does `as_it_rings` then: a terminal that types a key it had held hands
    the platform something from its refresh so.
    """

    def __init__(
        self, seconds: float, as_it_rings: Callable[[], None] = lambda: None
    ) -> None:
        self.set_at = time.monotonic()
        self._rings_at = self.set_at + seconds
        self._as_it_rings = as_it_rings
        self.rang_at: float | None = None

    def fileno(self) -> int | None:
        return None

    def due_in(self) -> float | None:
        if self.rang_at is not None:
            return None
        return max(0.0, self._rings_at - time.monotonic())

    def service(self) -> None:
        raise AssertionError("an alarm has no descriptor to be readable")

    def refresh(self) -> None:
        now = time.monotonic()
        if self.rang_at is None and now >= self._rings_at:
            self._as_it_rings()
            self.rang_at = now


def run_free(
    platform: sp.Platform, *, far_ends: Sequence[PumpedFarEnd], until: Callable
) -> None:
    """`Platform.run_free` with far ends, called as `pump` is."""
    platform.run_free(until, far_ends=far_ends)


#: For a test of what a far end is owed by either run.
in_either_run = pytest.mark.parametrize(
    "run",
    [pytest.param(pump, id="pump"), pytest.param(run_free, id="run_free")],
)


@pytest.fixture
def pipe():
    it = Pipe()
    yield it
    it.close()


class TestWhenAFarEndsDescriptorBecomesReadableWhileTheCpuSleeps:
    @in_either_run
    def test_it_is_serviced_before_the_longest_wait_is_up(self, run, pipe):
        platform = a_platform_whose_cpu(sleeps)
        pipe.write_after(WRITTEN_AFTER)

        assert ran_until(
            platform, pipe, lambda: "service" in pipe.events, run=run
        )
        written, _ = pipe.write_times()
        assert pipe.serviced_at - written < HEEDED_WITHIN

    def test_the_pumped_clock_has_kept_to_the_wall(self, pipe):
        platform = a_platform_whose_cpu(sleeps)
        started = time.monotonic()
        pipe.write_after(WRITTEN_AFTER)

        assert ran_until(platform, pipe, lambda: "service" in pipe.events)
        assert platform.time <= s(time.monotonic() - started)
        # 💡 The clock moves on only during a wait, and a busy machine can take
        # a while between two, or to reach the first, even from the look just
        # before it, where the timer's thread starts. So it is held to the wall
        # only from the start of the wait the byte was written in.
        written, _ = pipe.write_times()
        waiting_since = max(
            (at for at in pipe.about_to_wait_at if at <= written),
            default=written,
        )
        assert platform.time >= s(written - waiting_since) - s(SLACK)


class TestWhenAFarEndsDescriptorBecomesReadableWhileTheCpuWorks:
    @in_either_run
    def test_it_is_serviced_at_the_first_look_that_finds_it(self, run, pipe):
        platform = a_platform_whose_cpu(works)
        pipe.write_after(WRITTEN_AFTER)

        assert ran_until(
            platform, pipe, lambda: "service" in pipe.events, run=run
        )
        assert pipe.looks_between_the_write_and_its_service() <= 1
        # 💡 The looks come every LOOK_EVERY, but a busy Mac of CI's has
        # taken far longer from the write to the service: HEEDED_WITHIN is
        # the bound, as for a due far end below.
        written, _ = pipe.write_times()
        assert pipe.serviced_at - written < HEEDED_WITHIN


class TestWhenAFarEndAsksAgainAsSoonAsItIsAnsweredWhileTheCpuWorks:
    @in_either_run
    def test_it_is_looked_at_sooner_than_a_quiet_one_ever_is(self, run, pipe):
        platform = a_platform_whose_cpu(works)
        pipe.write_after(WRITTEN_AFTER)
        pipe.ask_again(times=ASKS_AGAIN, after=ASKS_AGAIN_AFTER)

        assert ran_until(
            platform,
            pipe,
            lambda: len(pipe.serviced_times) > ASKS_AGAIN,
            run=run,
        )
        # 💡 Looks at a quiet far end are never less than LOOK_EVERY apart,
        # on any machine, but for the one a free run takes at once after it
        # has serviced a far end: one for each ask, at most. So more looks
        # than asks that came sooner than LOOK_EVERY after the look before
        # are looks only a far end that talks is given: 240 of them here,
        # and 580 with six busy programs on the run's one core, where the
        # asks took twenty times as long.
        # ⚠️ Not how many looks there were for the time the asks took: the
        # looks come between the CPU's steps, so a run that is given little
        # of a core, or stalls once, has few for its time, though the ones
        # that came early are still there.
        # ⚠️ A machine so starved that the far end's thread cannot ask
        # within LOOK_EVERY of its answer leaves no far end that talks, and
        # fails this.
        # ⚠️ Not how soon each ask was answered: that is as much the far
        # end's own thread, a timer's here. A quiet machine answers in 1.2
        # ms, and CI's busy Macs took 9 ms over the quickest quarter of the
        # asks, which is nearly LOOK_EVERY.
        first, last = pipe.serviced_times[0], pipe.serviced_times[-1]
        looks = [at for at in pipe.looked_at if first <= at <= last]
        sooner = sum(
            later - earlier < LOOK_EVERY
            for earlier, later in itertools.pairwise(looks)
        )
        assert sooner > ASKS_AGAIN


class TestWhenAFarEndHasBeenServiced:
    @in_either_run
    def test_it_is_refreshed_before_the_until_condition_is_asked(
        self, run, pipe
    ):
        platform = a_platform_whose_cpu(sleeps)
        pipe.write_after(WRITTEN_AFTER)

        assert ran_until(
            platform, pipe, pipe.was_refreshed_after_its_service, run=run
        )


class TestWhenTheCpuWorksForAMomentAndThenSleeps:
    @in_either_run
    def test_what_it_did_is_put_out_before_the_longest_wait_is_up(
        self, run, pipe
    ):
        worked_at = []

        def works_for_a_moment():
            yield wait(ns(10))
            worked_at.append(time.monotonic())
            yield wait(s(10))

        platform = a_platform_whose_cpu(works_for_a_moment)

        assert ran_until(
            platform,
            pipe,
            lambda: bool(worked_at) and pipe.looked_at[-1] > worked_at[0],
            run=run,
        )
        assert pipe.looked_at[-1] - worked_at[0] < HEEDED_WITHIN


class TestWhenAFarEndIsDueWhileTheCpuSleeps:
    @in_either_run
    def test_it_is_refreshed_before_the_longest_wait_is_up(self, run):
        platform = a_platform_whose_cpu(sleeps)
        alarm = Alarm(DUE_IN)

        assert ran_until(
            platform, alarm, lambda: alarm.rang_at is not None, run=run
        )
        # 💡 A run that took no notice of it would look again only once
        # the longest wait was up, the CPU sleeping for longer.
        assert alarm.rang_at - alarm.set_at < HEEDED_WITHIN


class TestWhenARefreshHandsThePlatformSomethingWhileTheCpuSleeps:
    @in_either_run
    def test_the_cpu_has_it_before_the_longest_wait_is_up(self, run):
        heard_at = []

        def waits_for_a_key():
            yield from asks_to_be_interrupted_by_a_received_byte()
            yield wait_irq()
            heard_at.append(time.monotonic())

        platform, uart = a_platform_whose_cpu_has_a_uart(waits_for_a_key)
        held_key = Alarm(DUE_IN, as_it_rings=lambda: uart.write(b"k"))

        assert ran_until(platform, held_key, lambda: bool(heard_at), run=run)
        # 💡 A run that worked out how long the CPU sleeps before the
        # refresh would wait that out with the key in the UART: the
        # longest wait, as nothing else is due.
        assert heard_at[0] - held_key.rang_at < HEEDED_WITHIN

    @in_either_run
    def test_what_the_cpu_does_next_is_waited_for_and_no_longer(self, run):
        answered_at = []

        def answers_a_key_a_little_later():
            yield from asks_to_be_interrupted_by_a_received_byte()
            yield wait_irq()
            yield wait(ANSWERS_AFTER)
            answered_at.append(time.monotonic())

        platform, uart = a_platform_whose_cpu_has_a_uart(
            answers_a_key_a_little_later
        )
        held_key = Alarm(DUE_IN, as_it_rings=lambda: uart.write(b"k"))

        assert ran_until(platform, held_key, lambda: bool(answered_at), run=run)
        # 💡 The key wakes the CPU, so how long it sleeps is no longer what
        # it was before the refresh: a run that waited on the old answer
        # would wait the longest wait.
        assert answered_at[0] - held_key.rang_at < HEEDED_WITHIN


class TestWhenThereIsNoFarEnd:
    def test_a_sleeping_cpu_is_waited_for_on_the_wall(self):
        platform = a_platform_whose_cpu(sleeps)
        started = time.monotonic()

        pump(platform, until=lambda: time.monotonic() - started >= 0.3)

        assert s(0.3) <= platform.time <= s(time.monotonic() - started)


class TestWhenACpusNextStepIsJustPastTheQuantum:
    def test_it_is_taken_as_working_and_its_clock_runs_ahead_of_the_wall(
        self,
    ):
        # 🎓 QBox's hart ends each quantum at the end of a translation
        # block, a few instructions past the quantum: that is a CPU hard
        # at work, not one asleep.
        # 💡 A tenth of a second a step: taken as asleep, each step would
        # be waited out on the wall and the second would take a second.
        quantum = ms(100)
        platform = a_platform_whose_cpu(
            steps_just_past(quantum), quantum=quantum
        )
        started = time.monotonic()

        pump(platform, until=lambda: platform.time >= s(1))

        assert platform.time > 2 * s(time.monotonic() - started)


def a_platform_whose_cpu(script: Callable, quantum: int = us(1)) -> sp.Platform:
    """A platform with one bus master, running `script`, and its memory."""
    platform = sp.Platform()
    platform.quantum = quantum
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script=script))
    ram = platform.add("ram", sp.Memory(size=0x100))
    platform.connect(cpu.socket, ram.socket)
    platform.build()
    return platform


def a_platform_whose_cpu_has_a_uart(
    script: Callable,
) -> tuple[sp.Platform, PlacedFarEnd]:
    """A platform with one bus master, running `script`, and a UART.

    The UART is at `UART_BASE` and interrupts the bus master. Returns the
    platform and the UART.
    """
    platform = sp.Platform()
    platform.quantum = us(1)
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script=script))
    bus = platform.add("bus", sp.Router())
    uart = platform.add("uart", sp.Ns16550())
    platform.connect(cpu.socket, bus.target)
    bus.map(uart.socket, base=UART_BASE)
    platform.connect(uart.irq, cpu.irq)
    platform.build()
    return platform, uart


def asks_to_be_interrupted_by_a_received_byte():
    """What firmware does so that a byte coming in at the UART interrupts it."""
    yield write(UART_BASE + UART_INTERRUPT_ENABLE, ON_RECEIVED_DATA)


def sleeps():
    """A CPU with nothing to do for ten seconds of its clock."""
    yield wait(s(10))


def works():
    """A CPU that is never more than a nanosecond from its next step."""
    while True:
        yield wait(ns(1))


def steps_just_past(quantum: int) -> Callable:
    """A CPU whose every step is a microsecond past `quantum`."""

    def script():
        while True:
            yield wait(quantum + us(1))

    return script


def ran_until(
    platform: sp.Platform, far_end: PumpedFarEnd, condition, *, run=pump
) -> bool:
    """Run `platform` with `far_end` until `condition`, or PATIENCE runs out.

    `run` is `pump`, or `run_free`. Returns whether `condition` came true.
    """
    started = time.monotonic()
    run(
        platform,
        far_ends=[far_end],
        until=lambda: condition() or time.monotonic() - started > PATIENCE,
    )
    return condition()
