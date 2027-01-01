"""🎭 How the stand-in for a card's firmware notices that an engine crashed.

A crash is an engine that can no longer be believed: it hangs, it is deaf, it
says that it has trapped, or what it says is nonsense
(docs/models/card-crashes.md). This is how the firmware tells, from what the
engine's registers say. What it does about it is for the firmware itself
(`socpuppet.accelerator_firmware`).
"""

from __future__ import annotations

from typing import NamedTuple

from socpuppet.accelerator_messages import WORD, word
from socpuppet.ops import Steps, now, read32
from socpuppet.regs import (
    accelerator_dump,
    accelerator_event,
    accelerator_response,
    tensor_engine,
)
from socpuppet.time import ms

NONE = accelerator_event.ENGINE_CRASH_NONE
HUNG = accelerator_event.ENGINE_CRASH_HUNG
DEAF = accelerator_event.ENGINE_CRASH_DEAF
TRAPPED = accelerator_event.ENGINE_CRASH_TRAPPED
NONSENSE = accelerator_event.ENGINE_CRASH_NONSENSE

#: How long an engine may show no sign of life, go on after it was told to
#: stop, or leave a question unanswered, before it is taken to have crashed.
PATIENCE = ms(100)
#: How soon a beat may come round to where it was. Two looks that far apart
#: cannot tell an engine that is alive from one that hangs.
_A_BEATS_ROUND = ms(200)
#: The faults that an engine has a name for, but for the one that says it has
#: crashed. ⚠️ One that is missing here is taken for `NONSENSE`.
_REFUSALS = (
    tensor_engine.FAULT_STEP,
    tensor_engine.FAULT_OUTSIDE_WINDOW,
    tensor_engine.FAULT_NO_ROUTE,
    tensor_engine.FAULT_LINK_DOWN,
    tensor_engine.FAULT_ABORTED,
)


class EngineSays(NamedTuple):
    """What an engine that was given a list says of it."""

    status: int
    #: Which step it could not carry out, and why, if it says `ERROR`.
    failed_at: int = 0
    fault: int = tensor_engine.FAULT_NONE

    @property
    def is_busy(self) -> bool:
        """Whether it is on its list."""
        return bool(self.status & tensor_engine.STATUS_BUSY)

    @property
    def has_failed(self) -> bool:
        """Whether a step of its list was not carried out."""
        return bool(self.status & tensor_engine.STATUS_ERROR)


class Crash(NamedTuple):
    """What a card knows of an engine's crash."""

    #: How it crashed (`accelerator_event.ENGINE_CRASH_*`), and the step it had
    #: got to, or None if it could not say.
    reason: int
    step: int | None
    #: The number of the engine, and its registers as they were, from `at`.
    engine: int
    at: int
    registers: bytes
    #: Where the list that it was on is in the card's memory, and how many
    #: steps that has.
    list_at: int
    steps: int
    #: Whose run it was: the handles of the program and of its activation, or 0.
    channel: int
    request: int
    program: int
    activation: int
    #: The program's own memory, in the card's address map.
    memory: range
    #: When, in microseconds since the card's CPU started.
    time: int

    @property
    def step_or_unknown(self) -> int:
        """The step, as the error's record, the dump and the answer say it."""
        return (
            accelerator_event.WHERE_UNKNOWN if self.step is None else self.step
        )


# One number says so in all three.
assert (
    accelerator_event.WHERE_UNKNOWN
    == accelerator_dump.STEP_UNKNOWN
    == accelerator_response.DETAIL_UNKNOWN_STEP
)


def ask(engine: int) -> Steps[EngineSays]:
    """What the engine whose registers are at `engine` says of its list."""
    says = EngineSays((yield read32(engine + tensor_engine.STATUS)))
    if not says.has_failed:
        return says
    return says._replace(
        failed_at=(yield read32(engine + tensor_engine.FAILED_AT)),
        fault=(yield read32(engine + tensor_engine.FAULT)),
    )


def what_it_says_of_itself(says: EngineSays, steps: int) -> int:
    """How the engine has crashed, if that is plain from what it `says`.

    `steps` is how many its list has. It is `TRAPPED`, `NONSENSE` or `NONE`.
    """
    if says.status not in (
        tensor_engine.STATUS_BUSY,
        tensor_engine.STATUS_DONE,
        tensor_engine.STATUS_ERROR,
    ):
        return NONSENSE
    if not says.has_failed:
        return NONE
    if says.failed_at >= steps:
        return NONSENSE
    if says.fault == tensor_engine.FAULT_TRAPPED:
        return TRAPPED
    return NONE if says.fault in _REFUSALS else NONSENSE


def registers_of(engine: int) -> Steps[bytes]:
    """All the registers of the engine at `engine`, from its first."""
    registers = b""
    for register in range(0, tensor_engine.RESET + WORD.size, WORD.size):
        registers += WORD.pack((yield read32(engine + register)))
    return registers


def where_it_crashed(reason: int, registers: bytes, steps: int) -> int | None:
    """The step of its list of `steps` that the engine had got to.

    It is what its `registers` say, as it crashed for `reason`, or None if they
    do not.
    """
    if reason == NONSENSE:
        return None
    if reason == TRAPPED:
        return word(registers, tensor_engine.FAILED_AT)
    step = (
        word(registers, tensor_engine.PROGRESS)
        & tensor_engine.PROGRESS_STEP_MASK
    )
    return step if step < steps else None


class Watch:
    """What the firmware has seen of an engine that is on a list."""

    def __init__(self) -> None:
        #: What `PROGRESS` was at the last look, and since which look.
        self._progress: int | None = None
        self._since = 0
        self._last_look = 0
        #: When the engine was told to stop, if it was.
        self._told_to_stop: int | None = None

    def tell_to_stop(self, time: int) -> None:
        """Note that the engine was told to stop, at `time`."""
        self._told_to_stop = time

    def look(self, progress: int, time: int) -> int:
        """How the engine has crashed, which is on its list at `time`.

        `progress` is what its register says then. It is `HUNG`, `DEAF` or
        `NONE`.

        💡 One look is never enough. Whatever held the firmware up, an engine
        hangs only if two looks that are `PATIENCE` apart find it where it was.
        """
        if (
            progress != self._progress
            or time - self._last_look >= _A_BEATS_ROUND
        ):
            self._progress = progress
            self._since = time
        self._last_look = time
        if time - self._since >= PATIENCE:
            return HUNG
        if (
            self._told_to_stop is not None
            and time - self._told_to_stop >= PATIENCE
        ):
            return DEAF
        return NONE


def look_at(
    engine: int, watch: Watch, steps: int
) -> Steps[tuple[EngineSays, int]]:
    """See how the engine at `engine` does on its list of `steps`.

    Returns what it says of the list, and how it has crashed, if it has.
    `watch` is what the firmware has seen of it since it began.
    """
    says = yield from ask(engine)
    crash = what_it_says_of_itself(says, steps)
    if crash == NONE and says.is_busy:
        progress = yield read32(engine + tensor_engine.PROGRESS)
        crash = watch.look(progress, (yield now()))
    return says, crash
