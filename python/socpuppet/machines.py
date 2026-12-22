"""🧵 The machines a placed board's processes run on: this one, and others.

`sp.run_on_cores` places a board onto this machine's cores, and with
`other_machines` onto theirs too (`sp.place_onto_machines`). It starts a far
process on another machine by a command run here (`AnotherMachine.command`),
and that process then reaches this machine's by the network alone: so
between machines a link is carried by SIL Kit, whose registry listens
where each other machine reaches this one (docs/placement.md).
"""

from __future__ import annotations

import shlex
import socket
import subprocess
from collections.abc import Sequence
from typing import NamedTuple, Protocol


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


class Machine(NamedTuple):
    """🧵 Another machine, reached by ssh, that a board's SoCs may run on.

    `address` is what ssh is given: a host name, an address, or a name of
    `~/.ssh/config`'s. ssh must reach it without asking for a password, by
    a key. `python` is the command, as that machine's shell reads it, that
    starts a Python which imports the same socpuppet as this one, built
    with SIL Kit; and `directory` is where its processes run, from its
    user's home, which a relative path the board is given is read from
    there. ⚠️ So a far process is the user's own, started by their own ssh:
    nothing listens there for whoever asks.
    """

    #: Where ssh reaches it.
    address: str
    #: How many of its cores a board may use.
    cores: int
    #: What starts its Python, read by its shell.
    python: str = "python3"
    #: Where its processes run, from its user's home.
    directory: str = "."

    @property
    def name(self) -> str:
        """What a message calls it: its address."""
        return self.address

    def command(self, arguments: Sequence[str]) -> list[str]:
        """What, run here, runs its Python with `arguments` in its directory.

        ssh hands the far user's shell one line, which it reads again, so
        each argument is quoted for it.
        """
        there = (
            f"cd {shlex.quote(self.directory)} && "
            f"exec {self.python} {shlex.join(arguments)}"
        )
        return ["ssh", "-o", "BatchMode=yes", self.address, there]

    def reaches_this_one_at(self) -> str:
        """This machine's address on the network, as that one reaches it.

        The address of the way out of this machine towards it: ssh says
        which host its address names, and the system which of this
        machine's addresses a packet to that host leaves from. No packet is
        sent.
        """
        configured = subprocess.run(
            ["ssh", "-G", self.address],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        host = next(
            line.split()[1]
            for line in configured.splitlines()
            if line.startswith("hostname ")
        )
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((host, 9))
            address: str = probe.getsockname()[0]
            return address
