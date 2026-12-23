"""🧵 The machines a placed board's processes run on: this one, and others.

`sp.run_on_cores` places a board onto this machine's cores, and with
`other_machines` onto theirs too (`sp.place_onto_machines`). It starts a far
process on another machine by a command run here (`AnotherMachine.command`),
and that process then reaches this machine's by the network alone: so
between machines a link is carried by SIL Kit, whose registry listens
where each other machine reaches this one (docs/placement.md).
"""

from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
from collections.abc import Mapping, Sequence
from typing import NamedTuple, Protocol

from socpuppet import silkit
from socpuppet.far_process import imported

# What another machine runs to say what it lacks: one line of JSON, last.
_ASKED_WHAT_IT_LACKS = (
    "import json, os, sys\n"
    "try:\n"
    "    from socpuppet.machines import what_this_machine_lacks\n"
    "except ImportError as error:\n"
    "    lacks = [f'its Python cannot import socpuppet ({error}): give it the "
    "same socpuppet as this one, built with SIL Kit, and name the command "
    "that starts that Python']\n"
    "else:\n"
    "    files = json.loads(sys.argv[2])\n"
    "    lacks = what_this_machine_lacks(sys.argv[1], files)\n"
    "print(json.dumps({'cores': os.cpu_count(), 'lacks': lacks}))\n"
)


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
        # 💡 `--` ends ssh's options, so that the address is an address
        # even if it starts with a dash.
        return ["ssh", "-o", "BatchMode=yes", "--", self.address, there]

    def reaches_this_one_at(self) -> str:
        """This machine's address on the network, as that one reaches it.

        The address of the way out of this machine towards it: ssh says
        which host its address names, and the system which of this
        machine's addresses a packet to that host leaves from. No packet is
        sent. ⚠️ An IPv4 address: a machine reached by IPv6 alone is not
        yet reached.
        """
        configured = subprocess.run(
            ["ssh", "-G", "--", self.address],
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


def refuse_what_cannot_hold(
    machine: AnotherMachine, where: str, arguments: Mapping[str, object]
) -> None:
    """Refuse `machine`, saying why, if it cannot hold its part of a board.

    It is asked, by its command, whether its Python imports socpuppet,
    built with SIL Kit, and the board's function at `where`
    ("module:function"); whether it has each file the board's `arguments`
    name that this machine has; and how many cores it has.
    """
    files = [
        value
        for value in arguments.values()
        if isinstance(value, str) and os.path.isfile(value)
    ]
    command = machine.command(
        ["-c", _ASKED_WHAT_IT_LACKS, where, json.dumps(files)]
    )
    try:
        asked = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True
        )
    except FileNotFoundError as missing:
        raise RuntimeError(
            f"{command[0]} is not installed here, and {machine.name} is "
            "reached by it. Install it: on Debian and Ubuntu, ssh is `sudo "
            "apt install openssh-client`."
        ) from missing
    said = asked.stdout.strip().splitlines()
    if asked.returncode != 0 or not said:
        raise RuntimeError(
            f"{machine.name} did not say whether it can hold its part of "
            f"the board: asking it ended with status {asked.returncode}, "
            f"saying {asked.stderr.strip()!r}. Check that its command runs "
            "there by itself: for an `sp.Machine`, that `ssh -o "
            "BatchMode=yes` and its address reach it, and its Python starts."
        )
    answer = json.loads(said[-1])
    lacks: list[str] = answer["lacks"]
    if answer["cores"] is not None and answer["cores"] < machine.cores:
        lacks.append(
            f"it has {answer['cores']} cores, and was given {machine.cores}: "
            f"give it at most {answer['cores']}"
        )
    if lacks:
        raise RuntimeError(
            f"{machine.name} cannot hold its part of the board: "
            + "; ".join(lacks)
            + " (docs/placement.md#across-machines)."
        )


def what_this_machine_lacks(where: str, files: Sequence[str]) -> list[str]:
    """What this machine lacks to hold its part of a board, and the fix.

    Run on another machine (`refuse_what_cannot_hold`): whether socpuppet
    has SIL Kit, whether the board's function at `where` imports, and which
    of `files` are not here.
    """
    lacks = []
    try:
        silkit.refuse_without_silkit()
    except RuntimeError as without:
        lacks.append(f"its socpuppet has no SIL Kit: {without}")
    except ImportError as error:
        lacks.append(
            f"its socpuppet's simulator does not load ({error}): build it "
            "there as this one's was, with SIL Kit"
        )
    try:
        imported(where)
    except (ImportError, AttributeError) as error:
        lacks.append(
            f"its Python cannot import the board's function {where} "
            f"({error}): its module must be found there as it is here"
        )
    lacks += [
        f"it has no file {file}, which the board is given: copy it there, "
        + (
            "to the same path"
            if os.path.isabs(file)
            else "to the same path from the directory its processes run in"
        )
        for file in files
        if not os.path.isfile(file)
    ]
    return lacks
