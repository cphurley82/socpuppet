"""🐧 A session at the guest's console: each line shown, and then run.

For the programs in the QEMU guest that a lab walks through
(look_at_a_boot.py, look_at_the_users.py and look_at_the_errors.py), so that
what the reader sees is what they would have typed: `#` at a root shell and
`>>>` in Python.
"""

import subprocess
from typing import Any


def say(line: str) -> None:
    """Say `line` on the console, before whatever comes after it."""
    print(line, flush=True)


def shell(command: str) -> None:
    """Run `command` in the guest's shell, showing it first."""
    say(f"# {command}")
    subprocess.run(command, shell=True, check=True)


class Python:
    """Python's prompt: call it with a line to be typed there."""

    def __init__(self, names: dict[str, Any]) -> None:
        """A prompt where `names` are there from the start."""
        self._names = names

    def __call__(
        self, line: str, *, raises: type[Exception] | None = None
    ) -> None:
        """Run `line` as Python's prompt does, showing it first.

        What it comes to is printed. A line that is there to show an error
        says which it `raises`, and of that the last line of what Python would
        print is shown. Any other error ends the session, and so does none
        where one was to come.
        """
        say(f">>> {line}")
        code = compile(line, "<console>", "single")
        if raises is None:
            exec(code, self._names)
            return
        try:
            exec(code, self._names)
        except raises as error:
            say(f"{type(error).__name__}: {error}")
        else:
            raise AssertionError(f"That was to raise {raises.__name__}.")
