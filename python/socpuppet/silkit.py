"""🧵 SIL Kit, the process bridge's second pipe: a registry, and joining it.

🎓 SIL Kit is Vector's open-source library for joining simulators: each
process is a participant, and finds the others through a registry, a small
program they all connect to first. Over it, a process bridge's messages go
by SIL Kit's publish and subscribe, between processes on this machine or on
several (docs/models/process-bridge.md). `sp.run_on_cores(...,
pipe="silkit")` does all of this for a placed board; this module is what it
does it with.

⚠️ Only a build with SIL Kit has it (docs/setup.md, step 7): in one
without, each of these refuses, saying how to get it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import TracebackType

#: How long a registry has to say where it listens, in seconds of the wall.
_REGISTRY_LISTENS_WITHIN = 10
#: How long a registry has to stop once asked, in seconds of the wall.
_REGISTRY_STOPS_WITHIN = 10

# What starts a registry: this Python, which asks Linux to end it when the
# thread that started it ends (prctl's PR_SET_PDEATHSIG, 1), unless that has
# already happened, then becomes the registry. The request outlives the
# change of program, so a registry outlives no `Registry`, however the
# process that held it ends.
_ENDING_WITH_THIS_PROCESS = (
    "import ctypes, os, signal, sys\n"
    "if sys.platform == 'linux':\n"
    "    ctypes.CDLL(None).prctl(1, signal.SIGTERM)\n"
    "if os.getppid() != int(sys.argv[1]):\n"
    "    sys.exit(0)\n"
    "os.execv(sys.argv[2], sys.argv[2:])\n"
)


def refuse_without_silkit() -> None:
    """Refuse, saying how to get it, in a build without SIL Kit."""
    from socpuppet import _core  # the simulator loads here, not on import

    if not _core.has_silkit:
        raise RuntimeError(
            "This build of socpuppet has no SIL Kit, the process bridge's "
            "second pipe. Build SIL Kit with `uv run tools/build_silkit.py`, "
            "then socpuppet with `uv run cmake --preset silkit` and "
            "`uv run cmake --build --preset silkit` (docs/setup.md, step 7). "
            "Or leave pipe= out, and a local socket carries the bridge."
        )


class Registry:
    """A SIL Kit registry this process runs, on this machine, while it is open.

    It listens at the address `listen_at`, on a port the system picks, and
    says which in `uri`, for participants to join (`Participant`). Use it in
    a `with`: it is stopped at the end, and on Linux, if the thread that
    started it ends first, it ends with it.

    ⚠️ SIL Kit asks nothing of whoever connects: listen at an address other
    machines reach only on a network you trust.
    """

    def __init__(self, listen_at: str = "localhost") -> None:
        refuse_without_silkit()
        self._listen_at = listen_at
        self._process: subprocess.Popen[bytes] | None = None
        self._uri = ""

    def __enter__(self) -> Registry:
        from socpuppet import _core  # the simulator loads here, not on import

        with tempfile.TemporaryDirectory(prefix="socpuppet-silkit-") as where:
            said = Path(where) / "registry.yaml"
            self._process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    _ENDING_WITH_THIS_PROCESS,
                    str(os.getpid()),
                    _core.silkit_registry_program,
                    "--listen-uri",
                    f"silkit://{self._listen_at}:0",
                    "--generate-configuration",
                    str(said),
                    "--log",
                    "off",
                ],
                stdout=subprocess.DEVNULL,
            )
            self._uri = self._listening_at(said)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=_REGISTRY_STOPS_WITHIN)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

    @property
    def uri(self) -> str:
        """Where it listens, as `silkit://`, its address, `:` and its port."""
        return self._uri

    @property
    def port(self) -> int:
        """The port it listens on."""
        return int(self._uri.rpartition(":")[2])

    @property
    def pid(self) -> int:
        """The id of its process."""
        assert self._process is not None, "a registry runs once entered"
        return self._process.pid

    def _listening_at(self, said: Path) -> str:
        """Where the registry listens, once it has written it to `said`."""
        from socpuppet import _core  # the simulator loads here, not on import

        assert self._process is not None
        deadline = time.monotonic() + _REGISTRY_LISTENS_WITHIN
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError(
                    f"SIL Kit's registry ({_core.silkit_registry_program}) "
                    f"ended with status {self._process.returncode} before it "
                    "listened. What it wrote, above, says why."
                )
            for line in said.read_text().splitlines() if said.exists() else ():
                _, found, uri = line.partition("RegistryUri:")
                if found:
                    return uri.strip().strip("'\"")
            time.sleep(0.01)
        self._process.kill()
        self._process.wait()
        raise RuntimeError(
            f"SIL Kit's registry did not say where it listens within "
            f"{_REGISTRY_LISTENS_WITHIN} seconds."
        )


class Participant:
    """This process, joined to a SIL Kit simulation through its registry.

    `name` is this participant's, and no other in the simulation may have
    it. A process joins once, and its pipes keep it joined while they last.
    """

    def __init__(self, name: str, registry: str) -> None:
        refuse_without_silkit()
        from socpuppet import _core  # the simulator loads here, not on import

        self._joined = _core.SilKitParticipant(name=name, registry=registry)

    def hand_over_pipe_to(self, far: str, link: str) -> int:
        """Make this one's end of the pipe `link` to the participant `far`.

        The far participant makes its own end with this one's name and the
        same `link`. Returns the number the pipe was handed over by, which
        a `sp.ProcessBridgeEnd`'s `handed_pipe` takes it by.
        """
        return self._joined.hand_over_pipe_to(far=far, link=link)
