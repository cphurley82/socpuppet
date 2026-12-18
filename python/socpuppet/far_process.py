"""🧵 A process this one starts to run SoCs in, and what it says back.

A process has one SystemC kernel, so a SoC that is to run beside this
one's, on a core of its own, is built in another process
(`sp.run_on_cores`). That process builds its SoCs by calling a function
this one names (`import_path_of`, `imported`), and sends back each line
their consoles print (`teller`), which a `sp.Transcript` here hears with
its own (`FarProcess`).
"""

from __future__ import annotations

import importlib
import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from typing import TextIO

from socpuppet.transcript import Line, Transcript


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
        heard, said = os.pipe()
        try:
            process = subprocess.Popen(
                [sys.executable, "-c", program, str(said), *arguments],
                pass_fds=(*keep, said),
                env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            )
        finally:
            os.close(said)
        return cls(process, heard)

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
