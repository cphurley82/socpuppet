"""🎭 A stand-in for another machine, played by this one, for the tests.

`sp.run_on_cores(..., other_machines=[...])` starts a far process on
another machine by the command that machine gives it (`command`), and
reaches it by the network alone. A real machine is reached by ssh
(`sp.Machine`); this stand-in starts its processes here, in a directory of
its own, with an environment that has nothing of this process's but where
Python finds socpuppet, and hands them no descriptor: so they share
nothing with the run's own processes but the network, as another
machine's would.
"""

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path


class AStandInMachine:
    """Another machine, played by processes of this one."""

    def __init__(
        self,
        *,
        cores: int,
        directory: Path,
        python_path: Sequence[str] | None = None,
    ) -> None:
        #: How many cores the board may use on it.
        self.cores = cores
        #: Where its processes run, as a machine's home directory.
        self.directory = directory
        #: Where its Python looks for modules: where this one does, unless
        #: told.
        self.python_path = python_path

    @property
    def name(self) -> str:
        """What a message calls it."""
        return "the stand-in machine"

    def command(self, arguments: Sequence[str]) -> list[str]:
        """What runs this machine's Python with `arguments`, from here."""
        return [
            "sh",
            "-c",
            'cd "$1" && shift && exec "$@"',
            "sh",
            str(self.directory),
            "env",
            "-i",
            "PYTHONPATH="
            + os.pathsep.join(
                sys.path if self.python_path is None else self.python_path
            ),
            sys.executable,
            *arguments,
        ]

    def cores_it_has(self) -> int:
        """How many cores its Python says it has.

        ⚠️ Not always what this one says: its Python starts with an
        environment of its own, so a PYTHON_CPU_COUNT given to this one
        is not there.
        """
        asked = subprocess.run(
            self.command(["-c", "import os; print(os.cpu_count())"]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )
        return int(asked.stdout)

    def reaches_this_one_at(self) -> str:
        """The address it reaches this machine at: its own, here."""
        return "127.0.0.1"
