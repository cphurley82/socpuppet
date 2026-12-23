"""🎭 A fake host for a fabric manager's steps: a clock, and an interrupt.

The steps are played with no simulator (`scripts.play`). Nothing takes time
but a wait, which moves the clock on, and what a test wants to happen
meanwhile happens when the clock gets there.
"""

import socpuppet as sp
from scripts import play


class FakeHost:
    """🎭 The clock, `now`, and the interrupt messages that have come and
    nobody has taken yet, `messages`."""

    def __init__(self) -> None:
        self.now = 0
        self.messages = 0
        self._then: list[tuple[int, object]] = []

    def at(self, time: int, news) -> None:
        """Have `news()` happen once the clock reaches `time`."""
        self._then.append((time, news))

    def play(self, steps):
        """Play the manager's steps: a wait moves the clock on."""
        return play(steps, self._carry_out)

    def interrupt(self, *, timeout=None):
        """Steps that wait for a message and take all there are, for a
        manager's `interrupt`. They return how many: none, once `timeout` is
        up."""
        yield sp.wait_irq(timeout=timeout)
        came, self.messages = self.messages, 0
        return came

    def another_device_interrupts(self) -> None:
        """A message comes that is not the fabric's."""
        self.messages += 1

    def _carry_out(self, operation):
        if operation.kind == "wait":
            self._pass_until(self.now + operation.operands[0])
            return
        assert operation.kind == "wait_irq", f"Only waits, not {operation}."
        until = self.now + operation.operands[0]
        while not self.messages and self.now < until:
            self._pass_until(min([until, *(time for time, _ in self._then)]))

    def _pass_until(self, time: int) -> None:
        """The clock moves on to `time`, and what is due by then happens."""
        self.now = max(self.now, time)
        for due, news in [each for each in self._then if each[0] <= self.now]:
            self._then.remove((due, news))
            news()


class FakeInterrupt:
    """🎭 The interrupt of a switch or a forwarder, whose ports' `changed`
    these are: a message to `host` as its line rises, and only then.

    `sent` counts its messages. `enabled` has a bit for each port that may
    raise it.
    """

    def __init__(self, host: FakeHost, changed: list[bool]) -> None:
        self.sent = 0
        self.enabled = 0
        self._host = host
        self._changed = changed
        self._high = False

    def update(self) -> None:
        """A port has changed: the line rises, unless it is high already."""
        high = any(
            changed and self.enabled >> port & 1
            for port, changed in enumerate(self._changed)
        )
        if high and not self._high:
            self.sent += 1
            self._host.messages += 1
        self._high = high

    def rearm(self) -> None:
        """The host has acknowledged a change, or written `enabled`: the line
        falls, and rises again if there is still something to say."""
        self._high = False
        self.update()
