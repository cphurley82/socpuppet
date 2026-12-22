"""Keeps a SIL Kit registry for `silkit.Registry`, and no longer than asked.

`silkit.Registry` runs this program, `python -I _registry_keeper.py`, with
the registry's command as its arguments and its standard input a pipe from
the process that started it. It starts the registry, then stops it when
that process asks (SIGTERM, or the pipe closed), when that process goes,
however it goes (the pipe is closed then too, by the system), or when the
registry ends by itself. So a registry outlives no `Registry`, on any
system, with nothing in it but Python's own library.
"""

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable

#: How long the registry has to stop when asked, before it is killed.
STOPS_WITHIN = 10


def main(command: list[str]) -> int:
    """Run `command`, the registry, until it is time to stop; its status."""
    registry = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    time_to_stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: time_to_stop.set())
    for watch in (_until_the_pipe_closes, lambda: registry.wait()):
        threading.Thread(
            target=_then_set, args=(watch, time_to_stop), daemon=True
        ).start()
    # 💡 A timeout, so that the SIGTERM handler runs while this waits.
    while not time_to_stop.wait(timeout=1):
        pass
    registry.terminate()
    try:
        return registry.wait(timeout=STOPS_WITHIN)
    except subprocess.TimeoutExpired:
        registry.kill()
        return registry.wait()


def _until_the_pipe_closes() -> None:
    """Return once nothing more can come on standard input."""
    while os.read(sys.stdin.fileno(), 4096):
        pass


def _then_set(watch: Callable[[], object], event: threading.Event) -> None:
    """Call `watch`, then set `event`."""
    watch()
    event.set()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
