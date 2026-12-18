"""Several consoles, heard as one story."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple, Protocol

from socpuppet import terminal
from socpuppet.placed import PlacedUart
from socpuppet.platform import Platform
from socpuppet.time import ms


class Line(NamedTuple):
    """One line that a console printed."""

    #: The simulated time when the transcript found the line whole, in the
    #: unit `ns` and `us` return. A far process's line has its own
    #: process's time: on a clock of its own running free, and on the same
    #: clock in step.
    time: int
    #: Whose console it was, by the name the transcript was given for it.
    who: str
    #: What it said, without the end of the line.
    text: str


class FarConsoles(Protocol):
    """What a transcript hears another process's consoles through."""

    def hear(self) -> list[Line]:
        """The lines printed since last asked."""
        ...


class Transcript:
    """What several consoles say during a run, as one story.

    A transcript hears nothing by itself: `listen()` notes what is new.
    Its own `run_until` runs the platform and listens as the run goes on.

    Lines heard by different listens are in the order they were said.
    ⚠️ Lines from two consoles heard by the same `listen` have the same
    time and are in the order the consoles were given, because nothing
    says which came first. With a CPU behind each console that is
    anything said within a quantum, the time one CPU may run ahead of
    another.

    🧵 It hears the consoles of `far_processes` too, SoCs in processes of
    their own (`sp.run_on_cores`). ⚠️ Their lines are in the order they
    were heard here, and each has its own process's time: running free,
    the processes' clocks do not agree. In step they do, and
    `put_in_order` puts the lines in the order of their times.
    """

    def __init__(
        self,
        platform: Platform,
        consoles: Mapping[str, PlacedUart],
        far_processes: Iterable[FarConsoles] = (),
    ) -> None:
        self.lines: list[Line] = []
        self._platform = platform
        self._consoles = consoles
        self._far_processes = tuple(far_processes)
        # How much of each console's output has been noted.
        self._heard = dict.fromkeys(consoles, 0)

    def listen(self) -> None:
        """Note the lines each console has printed since the last time."""
        for who, console in self._consoles.items():
            output = console.output
            # A line that has not ended yet is left for the next time.
            whole = output.rfind("\n") + 1
            self.lines += [
                Line(self._platform.time, who, text)
                for text in output[self._heard[who] : whole].splitlines()
            ]
            self._heard[who] = whole
        for far_process in self._far_processes:
            self.lines += far_process.hear()

    def put_in_order(self) -> None:
        """Put the lines in the order of their times, for processes in step.

        Those of one time are in the order of their consoles' names: this
        process cannot know in what order a far process's consoles were
        given, and the names are the same each run. So two runs of a board
        in step give the same lines in the same order.
        """
        self.lines.sort(key=lambda line: (line.time, line.who))

    def run_until(
        self, condition: Callable[[], bool], timeout: int | None = None
    ) -> bool:
        """Run the platform until `condition()` is true, listening as it goes.

        It is `Platform.run_until` with a `listen()` before each look at
        the condition, so the condition can ask what has been said.
        """

        def heard() -> bool:
            self.listen()
            return condition()

        return self._platform.run_until(heard, timeout)


def render(lines: Iterable[Line], color: bool | None = None) -> str:
    """Lines of a transcript as a table for people: when, who, what.

    The time is in milliseconds. `color` defaults to whether standard
    output wants it (see `terminal.wants_color`).
    """
    return terminal.table(
        ("ms", "who", "said"),
        [(f"{line.time / ms(1):.1f}", line.who, line.text) for line in lines],
        styles=(terminal.DIM, terminal.CYAN, ""),
        color=color,
    )
