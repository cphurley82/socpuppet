"""🧵 A process this one starts to run SoCs in, and what it says back.

A process has one SystemC kernel, so a SoC that is to run beside this
one's, on a core of its own, is built in another process
(`sp.run_on_cores`). That process builds its SoCs by calling a function
this one names (`import_path_of`, `imported`), and sends back each line
their consoles print (`teller`) over its standard output, which a
`sp.Transcript` here hears with its own (`FarProcess`). It makes itself a
far process first (`as_a_far_process`), which also ends it once the process
that started it goes, and has it hear the lines that one tells it.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TextIO

from socpuppet.transcript import Line, Transcript

#: What a far process says in place of a line, once its SoCs are loaded.
_LOADED = b"loaded\n"


class FarProcess:
    """A process this one started, whose consoles' lines come back to it."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._process = process
        self._heard: queue.SimpleQueue[Line] = queue.SimpleQueue()
        self._loaded: queue.SimpleQueue[bool] = queue.SimpleQueue()
        self._listener = threading.Thread(target=self._listen, daemon=True)
        self._listener.start()

    @classmethod
    def start(
        cls,
        command: Sequence[str],
        *,
        keep: Sequence[int] = (),
        environment: Mapping[str, str] | None = None,
    ) -> FarProcess:
        """Start `command`, which runs a far process's program.

        The far process makes itself one (`as_a_far_process`), and writes
        its consoles' lines to what that gives it (`teller`). It is handed
        the descriptors `keep`, which this process may close once this
        returns, and `environment`, or else this process's.
        """
        return cls(
            subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                pass_fds=keep,
                env=environment,
                # 🎓 A terminal sends Ctrl-C to the group of the command it
                # runs. It is this process's to answer, and the far one, in
                # a group of its own, ends as this one does.
                process_group=0,
            )
        )

    def hear(self) -> list[Line]:
        """The lines the far side's consoles have printed since last asked.

        Each line's time is the far side's simulated time, on its own clock.
        """
        lines = []
        while not self._heard.empty():
            lines.append(self._heard.get())
        return lines

    def tell(self, line: str) -> None:
        """Say `line` to the far process, which hears it as it runs.

        ⚠️ One that has gone hears nothing: that it went is the run's error.
        """
        assert self._process.stdin is not None
        # 💡 To the descriptor: the buffer would keep a line that could not
        # be written, and fail again when it is closed.
        with contextlib.suppress(BrokenPipeError):
            os.write(self._process.stdin.fileno(), f"{line}\n".encode())

    def wait_until_loaded(self) -> bool:
        """Wait until its SoCs are loaded (`say_it_is_loaded`).

        Returns False if it ended first.
        """
        return self._loaded.get()

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the far process to end, and return its exit status.

        Every line it sent has been heard by the time this returns.
        """
        status = self._process.wait(timeout)
        self._listener.join()
        # It has ended, so closing its standard input ends nothing.
        assert self._process.stdin is not None
        assert self._process.stdout is not None
        self._process.stdin.close()
        self._process.stdout.close()
        return status

    def kill(self) -> None:
        """End the far process at once, if it has not ended, and wait for it."""
        self._process.kill()
        self.wait()

    @property
    def returncode(self) -> int | None:
        """The far process's exit status, or None if it has not ended."""
        return self._process.returncode

    def _listen(self) -> None:
        assert self._process.stdout is not None
        for each in self._process.stdout:
            if each == _LOADED:
                self._loaded.put(True)
            else:
                self._heard.put(Line(**json.loads(each)))
        self._loaded.put(False)


def as_a_far_process(told: int) -> TextIO:
    """Make this process a far one, and give where its lines go.

    What the process that started it says (`FarProcess.tell`) goes to the
    descriptor `told`, a pipe's, for the run to hear. 💡 It comes on this
    one's standard input, which only the process that started it holds the
    other end of.

    Its lines go to its standard output, which the process that started
    it reads (`FarProcess`); what else it prints goes to its standard error
    instead. And it ends once its standard input closes, which happens when
    the process that started it goes, however that ends: so a far process
    outlives no run, even one stuck where it looks at nothing else.
    """
    said = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    threading.Thread(
        target=_end_once_the_starter_goes, args=[told], daemon=True
    ).start()
    return said


def _end_once_the_starter_goes(told: int) -> None:
    """Pass on what comes to `told`, and end this process once no more can."""
    # ⚠️ From the descriptor, not sys.stdin: a daemon thread holding the
    # buffer's lock as Python shuts down stops Python with a fatal error.
    while said := os.read(sys.stdin.fileno(), 4096):
        os.write(told, said)
    # 💡 At once, from this thread: the kernel's thread may be stuck.
    os._exit(1)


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


def environment_of_a_started_process(
    environment: Mapping[str, str],
) -> dict[str, str]:
    """What a process this one starts for the simulation is started with.

    It is `environment`, with two things said. It finds the modules this
    process finds. And numpy is kept to one thread, unless `environment`
    says how many (`OPENBLAS_NUM_THREADS`).

    🎓 A card's arithmetic is numpy's, whose OpenBLAS starts a thread for
    every core of the machine in every process that uses it. A simulation
    in several processes then has many times more threads than cores, and
    they get in each other's way far more than they help with matrices as
    small as these.
    """
    return {
        "OPENBLAS_NUM_THREADS": "1",
        **environment,
        "PYTHONPATH": os.pathsep.join(sys.path),
    }


def say_it_is_loaded(said: TextIO) -> None:
    """Tell the process that started this one that its SoCs are loaded.

    `said` is where its lines go (`as_a_far_process`), and a `FarProcess`
    hears it (`wait_until_loaded`).
    """
    said.write(_LOADED.decode())
    said.flush()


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
