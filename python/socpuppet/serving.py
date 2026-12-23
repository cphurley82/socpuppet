"""🧵 A simulation in a process of its own, serving its devices at sockets.

A program that is a client of the simulation's devices, as QEMU is or a
program of this machine's own Python (`socpuppet.vfio_user`), needs the
simulation running beside it, built, serving at its sockets and pumped.
A board's module is run to do that (`python -m
socpuppet.boards.guest_accelerator` is one), and this is what it shares
with the program that starts it:

    the program                         the simulation's process
    ServingProcess.start(module, …) ─▶  builds, listens on its sockets
                      ◀── tell_where ─  "[sockets…]", on a pipe of its own
    tell("reset 2") ─▶                  a line, for the board to act on
    stop(): its standard input ends ─▶  UntilToldToStop: the pump stops

💡 The simulation stops when its standard input ends, and that input is a
pipe from the program that started it, so it ends as well when that
program goes without a word: nothing is left running.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import FrameType, TracebackType
from typing import Self

from socpuppet.far_process import environment_of_a_started_process

#: How many seconds, on the wall, a simulation's process is given to end
#: once it is told to: far longer than the moment it takes.
ENDS_WITHIN = 30.0


class ServingProcess:
    """🧵 A simulation in a process of its own, serving at its sockets.

    `sockets` are where, as it said (`tell_where`), and `pid` is the
    process's. It ends when `stop` is called, at the end of a `with`, or
    when this process goes, since its standard input is a pipe from this
    one.
    """

    def __init__(self, process: subprocess.Popen[bytes], told: int) -> None:
        self._process = process
        self.pid = process.pid
        with os.fdopen(told, "rb") as where:
            said = where.readline()
        if not said:
            status = process.wait()
            raise RuntimeError(
                f"The simulation's process ended with status {status} before "
                "it said where it serves. What it wrote, above, says why."
            )
        self.sockets = [Path(each) for each in json.loads(said)]

    @classmethod
    def start(cls, module: str, arguments: Sequence[str]) -> ServingProcess:
        """Run the module `module` with `arguments`, and wait till it serves.

        It is given `--tell` and a descriptor to say where on.
        """
        told, tell = os.pipe()
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    *("-m", module),
                    *arguments,
                    *("--tell", str(tell)),
                ],
                stdin=subprocess.PIPE,
                pass_fds=(tell,),
                # It imports the package this process did, from where it did.
                env=environment_of_a_started_process(os.environ),
            )
        finally:
            os.close(tell)
        return cls(process, told)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    def tell(self, line: str) -> None:
        """Say `line` to the simulation, which acts on it if it knows it.

        What it knows is its board's to say. This returns once the line is
        said, which is before it is acted on.
        """
        assert self._process.stdin is not None
        self._process.stdin.write(f"{line}\n".encode())
        self._process.stdin.flush()

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the process to end, and return its exit status."""
        return self._process.wait(timeout)

    def stop(self) -> int:
        """Tell the process to end, wait for it, and return its status.

        ⚠️ One that has not ended within `ENDS_WITHIN` seconds is killed.
        """
        assert self._process.stdin is not None
        self._process.stdin.close()
        try:
            return self._process.wait(ENDS_WITHIN)
        except subprocess.TimeoutExpired:
            self._process.kill()
            return self._process.wait()


def tell_where(sockets: Sequence[Path], tell: int | None) -> None:
    """Say where the simulation serves, on the descriptor `tell`.

    It is one line, a JSON list of `sockets`' paths, on standard output if
    `tell` is None, for someone who ran the simulation by hand.
    """
    line = json.dumps([str(socket) for socket in sockets])
    if tell is None:
        print(line, flush=True)
        return
    with os.fdopen(tell, "w") as where:
        print(line, file=where)


class UntilToldToStop:
    """🧵 A far end to pump: the process's standard input, and its signals.

    The simulation is to stop once `told`: once its input ends, as it does
    when the program that started it goes, or once it is sent SIGTERM or
    SIGINT. Each line that comes before then is handed to `hear`, which
    does nothing about it until it is set.
    """

    #: What does something about a line.
    hear: Callable[[str], None]

    def __init__(self) -> None:
        self.told = False
        self.hear = lambda line: None
        self._partial = b""
        for each in (signal.SIGTERM, signal.SIGINT):
            signal.signal(each, self._signalled)

    def fileno(self) -> int | None:
        """Standard input, until it has ended."""
        return None if self.told else sys.stdin.fileno()

    def due_in(self) -> None:
        """Nothing: what it is told comes on the descriptor, or a signal."""
        return None

    def service(self) -> None:
        """Read what came: lines to hear, or the input's end."""
        came = os.read(sys.stdin.fileno(), 4096)
        if not came:
            self.told = True
        *lines, self._partial = (self._partial + came).split(b"\n")
        for line in lines:
            self.hear(line.decode(errors="replace").strip())

    def refresh(self) -> None:
        """Nothing: it has nothing to bring up to date."""

    def _signalled(self, number: int, frame: FrameType | None) -> None:
        self.told = True
