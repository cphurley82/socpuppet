"""🧵 A fabric's registers, with a count of how often a manager reads them.

And what tells a manager that waits for the fabric's interrupt from one that
looks every so often: how much each reads while nothing changes.
"""

from typing import NamedTuple

import socpuppet as sp

#: How long a manager watches links that do not change. One that looks every
#: so often reads at once, so any length shows it up; on the wall, this is
#: longer than a message a card has already sent takes to come.
A_WHILE = sp.ms(50)
#: Far longer than a reset takes to show, on however busy a machine: only a
#: run that is to fail waits as long.
PLENTY = sp.ms(10_000)


class CountingReads:
    """`registers`, a `socpuppet.fabric_manager.FabricRegisters`, passed on
    to, with a count of the `reads` of them."""

    def __init__(self, registers):
        self._registers = registers
        self.reads = 0

    def read(self, register):
        self.reads += 1
        return self._registers.read(register)

    def write(self, register, value):
        return self._registers.write(register, value)


class Watched(NamedTuple):
    """What a manager's watches said, and how much it read meanwhile."""

    saw_a_change_while_idle: bool
    reads_while_idle: int
    saw_the_reset: bool


#: What a manager that waits for the fabric's interrupt is to do.
ONLY_THE_RESET = Watched(
    saw_a_change_while_idle=False, reads_while_idle=0, saw_the_reset=True
)


def idle_then_reset(fabric, counted, reset):
    """Steps in which `fabric`'s manager watches links that do not change,
    and then a card that is reset by the steps `reset`. The fabric is up, and
    `counted` has all of its registers, a `CountingReads` each."""
    # What the cards sent as they answered may not all have been taken yet,
    # and each such message has the manager look once.
    yield from fabric.watch(timeout=A_WHILE)
    before = sum(each.reads for each in counted)
    idle = yield from fabric.watch(timeout=A_WHILE)
    reads = sum(each.reads for each in counted) - before
    yield from reset
    return Watched(idle, reads, (yield from fabric.watch(timeout=PLENTY)))
