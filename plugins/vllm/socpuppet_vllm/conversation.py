"""🧵 vLLM in a process of its own, asked one thing after another.

A fault is played between two requests or in the middle of one, so whoever
plays it has to say when each request starts, and hear when each is
answered. `Conversation` is that: `python -m socpuppet_vllm.generate MODEL
--prompt -`, which answers each line of its standard input in turn, and
both ends of what is said to it:

    with Conversation([model, "--tensor-parallel", "4"], told) as vllm:
        vllm.ask("The puppet show begins")
        first = vllm.answer()      # {"prompt": ..., "tokens": ..., ...}
        ...                        # vLLM waits; whatever goes wrong, now
        vllm.ask("The puppet show begins")
        second = vllm.answer()
        vllm.ask("The parrot", "Nobody expects")    # two, at once
        third, fourth = vllm.answer(), vllm.answer()
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import Any, Self


class Conversation:
    """🧵 vLLM, started with `arguments` for `socpuppet_vllm.generate`.

    `environment` is the process's, in which SOCPUPPET_CARDS says where the
    cards are. What vLLM writes besides its answers is printed. With
    `patience`, it and its workers are killed once they have run that many
    seconds, so that one that hangs ends what waits for it.
    """

    def __init__(
        self,
        arguments: Sequence[str],
        environment: Mapping[str, str],
        *,
        patience: float | None = None,
    ) -> None:
        self._vllm = subprocess.Popen(
            [
                *(sys.executable, "-m", "socpuppet_vllm.generate"),
                *(*arguments, "--prompt", "-"),
            ],
            env=dict(environment),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            # A group of its own, its workers in it, to be killed whole.
            start_new_session=True,
        )
        self._too_long = threading.Timer(patience or 0, self._kill)
        if patience is not None:
            self._too_long.start()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if error is not None:
            self._kill()
        self.end()

    def ask(self, *prompts: str) -> None:
        """Ask vLLM `prompts`, each a line of text. It starts at once.

        Several are asked at once, and answered in their order, an
        `answer` each. If vLLM has ended, `answer` says so.
        """
        assert self._vllm.stdin is not None
        with contextlib.suppress(BrokenPipeError):
            print("\t".join(prompts), file=self._vllm.stdin, flush=True)

    def answer(self) -> dict[str, Any]:
        """VLLM's next answer, waiting for it.

        Raises RuntimeError if vLLM ended without one.
        """
        assert self._vllm.stdout is not None
        for line in self._vllm.stdout:
            if line.startswith("{"):
                answered: dict[str, Any] = json.loads(line)
                return answered
            print(line, end="", flush=True)
        raise RuntimeError(
            f"vLLM ended with {self._vllm.wait()} before it answered. What it "
            "wrote says why."
        )

    def end(self) -> int:
        """Ask no more, and wait for vLLM to end: its status."""
        assert self._vllm.stdin is not None
        assert self._vllm.stdout is not None
        if not self._vllm.stdout.closed:
            with contextlib.suppress(BrokenPipeError):
                self._vllm.stdin.close()
            for line in self._vllm.stdout:
                print(line, end="", flush=True)
            self._vllm.stdout.close()
        ended = self._vllm.wait()
        self._too_long.cancel()
        return ended

    def _kill(self) -> None:
        # Its workers may outlive it, and hold its output open.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self._vllm.pid, signal.SIGKILL)
