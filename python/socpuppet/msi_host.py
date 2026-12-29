"""🎭 The part of a host's firmware that takes message-signalled interrupts.

A PCIe device interrupts by writing a message to an address the host
chose. On this platform an `MsiReceiver` is at that address, and turns the
message into a rise of the host's interrupt line. This is the host's side
of that arrangement, in one place: what a device is to be told to send,
and what the host does when the line rises.
"""

from __future__ import annotations

from socpuppet.components import MsiReceiver
from socpuppet.ops import Steps, read32, wait_irq


class MsiHost:
    """🎭 Stand-in for the host's handling of an `MsiReceiver`.

    `receiver` is where the receiver is in the host's address map. `first`
    is the first of the receiver's numbers that a device routed through
    this is told to send: 0, unless more than one device sends to the
    receiver. Then each needs an `MsiHost` of its own, with numbers of its
    own, so that a message says which device it is from:
    `MsiHost(receiver=..., first=2)` for a device after one with two
    vectors. ⚠️ `wait` takes every number that is waiting, whichever
    device's it is, so a script waits on one device at a time.

    💡 Two devices may share a number if each one's driver looks at its own
    device before it waits, as the accelerator card's does. What `wait`
    returns then does not say which of them it was.
    """

    def __init__(self, *, receiver: int, first: int = 0) -> None:
        self._receiver = receiver
        self._first = first

    @property
    def address(self) -> int:
        """Where a device is to send its interrupt messages."""
        return self._receiver

    def data_for(self, vector: int) -> int:
        """What the message for one of a device's vectors is to say.

        The receiver takes a message's data as the number of what
        interrupted, and a device's vectors have the numbers from `first`
        on, one each. After its last number comes its first again.
        """
        return (self._first + vector) % MsiReceiver.NUMBERS

    def wait(self, *, timeout: int | None = None) -> Steps[int]:
        """Wait for an interrupt, and take it.

        With `timeout`, wait no longer than that much simulated time: then
        what is taken may be nothing.

        Returns which of the receiver's numbers have had a message since
        the last time, one bit each, whichever device sent them: a
        device's vector `v` is bit `data_for(v)`. Reading that from the
        receiver is also what makes the interrupt line fall again.
        """
        yield wait_irq(timeout=timeout)
        waiting: int = yield read32(self._receiver)
        return waiting
