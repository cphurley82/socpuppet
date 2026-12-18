"""🧵 A board in a process of its own, at the far end of a process bridge.

A process has one SystemC kernel, so a second SoC that is to run beside
this one, free on its own clock, is built in a second process. This one
starts it (`FarSide.start`), and gives its own `sp.ProcessBridgeEnd` the
socket that joins the two (`FarSide.socket`). The far process builds its
board by calling a function this one names, runs it free until every far
end of its bridges has said goodbye, and sends back each line its
consoles print, which a `sp.Transcript` here hears with its own.

"""

from __future__ import annotations

import importlib
import json
import os
import queue
import socket as sockets
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple, TextIO

from socpuppet.placed import PlacedUart
from socpuppet.platform import Platform
from socpuppet.transcript import Line, Transcript

# What the far process runs: `_run`, with what `FarSide.start` passes it.
_FAR_PROCESS = (
    "import sys\n"
    "from socpuppet.far_side import _run\n"
    "_run(int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4])\n"
)


class FarBoard(NamedTuple):
    """What a far side's build function returns: a board, built and loaded."""

    platform: Platform
    #: The consoles whose lines go back to the process that started it, by
    #: the name each is heard by.
    consoles: Mapping[str, PlacedUart]


class FarProcess:
    """A process this one started, whose consoles' lines come back to it."""

    def __init__(self, process: subprocess.Popen[bytes], lines: int) -> None:
        self._process = process
        self._heard: queue.SimpleQueue[Line] = queue.SimpleQueue()
        self._listener = threading.Thread(
            target=self._listen, args=(lines,), daemon=True
        )
        self._listener.start()

    @classmethod
    def launch(
        cls, program: str, arguments: Sequence[str], keep: Sequence[int] = ()
    ) -> FarProcess:
        """Start this Python running `program`, with `arguments` after it.

        The far process's first argument is the descriptor it writes its
        consoles' lines to, one JSON object to a line (`teller`), and
        `arguments` come after it. It is handed the descriptors `keep` too,
        which this process may close once this returns.
        """
        return cls(*_launch(program, arguments, keep))

    def hear(self) -> list[Line]:
        """The lines the far side's consoles have printed since last asked.

        Each line's time is the far side's simulated time, on its own clock.
        """
        lines = []
        while not self._heard.empty():
            lines.append(self._heard.get())
        return lines

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the far process to end, and return its exit status.

        Every line it sent has been heard by the time this returns.
        """
        status = self._process.wait(timeout)
        self._listener.join()
        return status

    def kill(self) -> None:
        """End the far process at once, if it has not ended, and wait for it."""
        self._process.kill()
        self.wait()

    @property
    def returncode(self) -> int | None:
        """The far process's exit status, or None if it has not ended."""
        return self._process.returncode

    def _listen(self, lines: int) -> None:
        with os.fdopen(lines) as said:
            for each in said:
                self._heard.put(Line(**json.loads(each)))


class FarSide(FarProcess):
    """A board in another process, joined to this one by a process bridge."""

    def __init__(
        self, process: subprocess.Popen[bytes], lines: int, socket: int
    ) -> None:
        super().__init__(process, lines)
        self._socket = socket

    @classmethod
    def start(
        cls, build: Callable[..., FarBoard], **arguments: object
    ) -> FarSide:
        """Start a process that builds a board and runs it free.

        `build` is the function that builds it, called in the far process
        with the far side's socket as its one argument by position and
        `arguments` by name, which must be what JSON can carry. It returns
        a `FarBoard`, whose platform has a `sp.ProcessBridgeEnd` given that
        socket, built and loaded. The far process imports it as this one
        can, so it is a function at the top of a module that is not the
        program itself.
        """
        where = import_path_of(build)
        near, far = sockets.socketpair()
        with far:
            process, lines = _launch(
                _FAR_PROCESS,
                [where, str(far.fileno()), json.dumps(arguments)],
                keep=(far.fileno(),),
            )
        return cls(process, lines, near.detach())

    @property
    def socket(self) -> int:
        """This process's half of the socket, for its `sp.ProcessBridgeEnd`.

        ⚠️ The end takes it and closes it when done, so give it to one.
        """
        return self._socket


def _launch(
    program: str, arguments: Sequence[str], keep: Sequence[int]
) -> tuple[subprocess.Popen[bytes], int]:
    """Start this Python running `program`, as `FarProcess.launch` says.

    Returns the process, and the descriptor its lines come back through.
    """
    heard, said = os.pipe()
    try:
        process = subprocess.Popen(
            [sys.executable, "-c", program, str(said), *arguments],
            pass_fds=(*keep, said),
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
    finally:
        os.close(said)
    return process, heard


def import_path_of(function: Callable[..., object]) -> str:
    """Where a far process finds `function`, as "module:function".

    A far process imports it as this one can, so it is a function at the
    top of a module that is not the program itself.
    """
    module = function.__module__
    name = function.__qualname__
    if "<locals>" in name or "." in name or module == "__main__":
        raise ValueError(
            f"A function a far process calls is imported by that process, "
            f"and it cannot import {name} from {module}. Make it a function "
            "at the top of a module of its own, not inside another function "
            "or class, nor in the program being run."
        )
    return f"{module}:{name}"


def imported(where: str) -> Callable[..., object]:
    """The function `import_path_of` gave `where` for."""
    module, _, function = where.partition(":")
    found: Callable[..., object] = getattr(
        importlib.import_module(module), function
    )
    return found


def teller(transcript: Transcript, said: TextIO) -> Callable[[], None]:
    """What tells the process that started this one what has been said.

    Each call has `transcript` listen, and writes each line that is new
    since the last call to `said`, one JSON object to a line, as a
    `FarProcess` hears them.
    """
    told = 0

    def tell() -> None:
        nonlocal told
        transcript.listen()
        if told == len(transcript.lines):
            return
        for line in transcript.lines[told:]:
            said.write(json.dumps(line._asdict()) + "\n")
        said.flush()
        told = len(transcript.lines)

    return tell


def _run(lines: int, build: str, socket: int, arguments: str) -> None:
    """Build the board `build` names, and run it free until its far ends go.

    Each line its consoles print is written to the pipe `lines`, one JSON
    object to a line, as it is heard.
    """
    board = imported(build)(socket, **json.loads(arguments))
    assert isinstance(board, FarBoard)
    platform = board.platform
    with os.fdopen(lines, "w") as said:
        tell = teller(Transcript(platform, board.consoles), said)

        def every_far_end_is_done() -> bool:
            tell()
            return platform.every_far_end_has_said_goodbye()

        platform.run_free(until=every_far_end_is_done)
        tell()
