"""🧵 The machines a placed board's processes run on: this one, and others.

`sp.run_on_cores` places a board onto this machine's cores, and with
`other_machines` onto theirs too (`sp.place_onto_machines`). It starts a far
process on another machine by a command run here (`AnotherMachine.command`),
and that process then reaches this machine's by the network alone: so
between machines a link is carried by SIL Kit, whose registry listens
where each other machine reaches this one (docs/placement.md).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class AnotherMachine(Protocol):
    """What a placed board needs of another machine (`sp.Machine` is one)."""

    @property
    def name(self) -> str:
        """What a message calls it."""
        ...

    @property
    def cores(self) -> int:
        """How many of its cores a board may use."""
        ...

    def command(self, arguments: Sequence[str]) -> list[str]:
        """What, run here, runs that machine's Python with `arguments`."""
        ...

    def reaches_this_one_at(self) -> str:
        """This machine's address on the network, as that one reaches it."""
        ...
