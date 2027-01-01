"""🧵 What a card saved of an engine's crash, taken apart for a person to read.

A card whose engine crashes saves what may explain it, a **crash dump**, and
gives it to its host as bytes (docs/models/card-crashes.md). `CrashDump` is
those bytes by their names, and printed, it is a page to read:

    print(sp.CrashDump.from_bytes(card.crash_dumps[-1]))
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple, Self

from socpuppet.accelerator_messages import WORD, word
from socpuppet.components.accelerator import ENGINES_OWN
from socpuppet.regs import (
    accelerator_dump,
    accelerator_dump_section,
    tensor_descriptor,
    tensor_engine,
)
from socpuppet.tensor_operations import OPERATIONS
from socpuppet.time import ms, us

#: What each section is made up to a multiple of.
_ALIGNMENT = 16
_MOST_OPERANDS = tensor_descriptor.OPERAND_ADDRESS_SIZE // WORD.size
_PARAMETERS = tensor_descriptor.PARAMETER_SIZE // WORD.size
#: How an engine crashed, in words that follow its number.
_HOW = {
    accelerator_dump.REASON_HUNG: "hung",
    accelerator_dump.REASON_DEAF: "was deaf",
    accelerator_dump.REASON_TRAPPED: "trapped",
    accelerator_dump.REASON_NONSENSE: "made no sense",
}
#: The engine's registers that say what it was doing.
_TELLING = {
    "STATUS": tensor_engine.STATUS,
    "LIST_ADDRESS": tensor_engine.LIST_ADDRESS,
    "LIST_LENGTH": tensor_engine.LIST_LENGTH,
    "FAILED_AT": tensor_engine.FAILED_AT,
    "FAULT": tensor_engine.FAULT,
    "PROGRESS": tensor_engine.PROGRESS,
}
#: How much of a tensor is printed, and how much in a line.
_MOST_PRINTED = 64
_A_LINE = 16


class CopiedMemory(NamedTuple):
    """A piece of the card's memory, or of its registers, in a crash dump."""

    #: Where it was, in the card's address map.
    address: int
    data: bytes
    #: How many bytes the whole of it was: more than `data` has if only the
    #: start of it is here.
    whole: int


class StepTensor(NamedTuple):
    """A tensor that a step names: where it is, and how long."""

    address: int
    length: int
    #: The accelerator ID of the card that it is on, and `address` then counts
    #: from the start of that card's window. None if it is on this card.
    peer: int | None = None

    def __str__(self) -> str:
        where = "" if self.peer is None else f"card {self.peer:#x}'s "
        return f"{where}{self.address:#x} ({self.length} bytes)"


class DumpedStep(NamedTuple):
    """A step of the program that the engine was on, as the engine read it."""

    #: Which step, counted from 0, or None if the dump does not say.
    number: int | None
    #: Which operation, one of `socpuppet.tensor_operations`'s or a number of
    #: the program's own.
    operation: int
    operands: tuple[StepTensor, ...]
    result: StepTensor
    parameters: tuple[int, ...]

    def __str__(self) -> str:
        operands = ", ".join(str(operand) for operand in self.operands)
        return f"{_name_of(self.operation)}: {operands} -> {self.result}"


class CrashDump(NamedTuple):
    """🧵 What a card saved of an engine's crash.

    `from_bytes` makes one of what a card gave its host. ⚠️ It has a user's
    data in it: the start of each tensor of the step that the engine was at.
    """

    #: How the engine crashed, one of
    #: `socpuppet.regs.accelerator_dump`'s `REASON_*`, and which engine it was.
    reason: int
    engine: int
    #: The step it had got to, counted from 0, or None if it could not say, and
    #: how many steps it had to do.
    step: int | None
    steps: int
    #: Whose run it was on: the channel it came by, its request's ID there, the
    #: handle of its program, and that of its activation, or None if it had
    #: none and had borrowed the engine.
    channel: int
    request: int
    program: int
    activation: int | None
    #: The number of the error that this is the dump of, as in its record.
    error: int
    #: How many crashes since the dump before this had none.
    missed: int
    #: When, in simulated time since the card's CPU started.
    time: int
    #: The engine's registers, as they were before its reset.
    registers: CopiedMemory | None
    #: The step it had got to, and those around it.
    descriptors: tuple[DumpedStep, ...]
    #: The step's operands, each by its number. ⚠️ One that is on another card,
    #: or is empty, is not here.
    operands: dict[int, CopiedMemory]
    #: What was where its result goes. The engine may have written part of it.
    result: CopiedMemory | None

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """The dump that `data` is, as a card gave it to its host.

        A section of a kind that this does not know is passed over. Raises
        ValueError if `data` is no crash dump, or not the whole of one.
        """
        _refuse_what_is_no_dump(data)
        sections = dict(_sections_of(data))
        registers = sections.get(accelerator_dump_section.KIND_REGISTERS)
        step = word(data, accelerator_dump.STEP)
        steps = word(data, accelerator_dump.STEPS)
        operands = {
            number: sections[kind]
            for number in range(_MOST_OPERANDS)
            if (kind := accelerator_dump_section.KIND_OPERAND_0 + number)
            in sections
        }
        return cls(
            reason=word(data, accelerator_dump.REASON),
            engine=word(data, accelerator_dump.ENGINE),
            step=None if step == accelerator_dump.STEP_UNKNOWN else step,
            steps=steps,
            channel=word(data, accelerator_dump.CHANNEL),
            request=word(data, accelerator_dump.REQUEST),
            program=word(data, accelerator_dump.PROGRAM),
            activation=word(data, accelerator_dump.ACTIVATION) or None,
            error=word(data, accelerator_dump.ERROR),
            missed=word(data, accelerator_dump.MISSED),
            time=us(
                word(data, accelerator_dump.TIME_LOW)
                | word(data, accelerator_dump.TIME_HIGH) << 32
            ),
            registers=registers,
            descriptors=_steps_in(
                sections.get(accelerator_dump_section.KIND_DESCRIPTORS),
                registers,
                steps,
            ),
            operands=operands,
            result=sections.get(accelerator_dump_section.KIND_RESULT),
        )

    def __str__(self) -> str:
        return "\n".join(self._page())

    def _page(self) -> Iterator[str]:
        """The lines of the page for a person."""
        crash = what_crashed(self.engine, self.reason, self.step)
        yield f"Crash dump: {crash}, of {self.steps} steps"
        by = (
            "on an engine it had borrowed"
            if self.activation is None
            else f"activation {self.activation}"
        )
        yield (
            f"  run      request {self.request} of channel {self.channel}, "
            f"program {self.program}, {by}"
        )
        missed = (
            f", and {self.missed} since the last dump have none"
            if self.missed
            else ""
        )
        yield f"  error    {self.error}{missed}"
        yield (
            f"  time     {self.time / ms(1):.3f} ms after the card's CPU "
            "started"
        )
        if self.registers is not None:
            yield "The engine's registers:"
            for name, register in _TELLING.items():
                if register + WORD.size <= len(self.registers.data):
                    value = word(self.registers.data, register)
                    yield f"  {name:<12}  {value:#010x}"
        if self.descriptors:
            yield "Its steps, and > where it crashed:"
            for step in self.descriptors:
                is_it = step.number is not None and step.number == self.step
                number = "?" if step.number is None else step.number
                yield f"  {'>' if is_it else ' '} {number:>5}  {step}"
        for number, operand in self.operands.items():
            yield from _bytes_of(f"Operand {number}", operand)
        if self.result is not None:
            yield from _bytes_of("Where its result goes", self.result)


def what_crashed(engine: int, reason: int, step: int | None) -> str:
    """Which engine crashed, how, and where: "engine 0 hung at step 2".

    `reason` is one of `accelerator_dump.REASON_*`, and `step` is None if the
    engine could not say.
    """
    how = _HOW.get(reason, f"crashed (reason {reason})")
    where = "a step it could not say" if step is None else f"step {step}"
    return f"engine {engine} {how} at {where}"


def _refuse_what_is_no_dump(data: bytes) -> None:
    """Raise ValueError unless `data` begins as a dump that can be read."""
    if (
        len(data) < accelerator_dump.SIZE
        or word(data, accelerator_dump.MAGIC) != accelerator_dump.MAGIC_NUMBER
    ):
        raise ValueError(
            "This is no crash dump: one begins with the four bytes SOCK, and "
            f"has {accelerator_dump.SIZE} bytes at least. Give the whole of "
            "what the card gave, one of its card.crash_dumps or the file "
            "that it was saved to."
        )
    version = word(data, accelerator_dump.VERSION)
    if version != accelerator_dump.VERSION_FIRST:
        raise ValueError(
            f"This crash dump is laid out as version {version}, and this "
            f"socpuppet reads version {accelerator_dump.VERSION_FIRST}. Read "
            "it with the socpuppet that the card's firmware came with."
        )
    length = word(data, accelerator_dump.LENGTH)
    if len(data) < length:
        raise ValueError(
            f"This crash dump is cut short: it says that it has {length} "
            f"bytes, and only {len(data)} are here. Was the whole file copied?"
        )


def _sections_of(data: bytes) -> Iterator[tuple[int, CopiedMemory]]:
    """Each section of a dump: its kind, and what it is a copy of."""
    at = accelerator_dump.SIZE
    for _ in range(word(data, accelerator_dump.SECTIONS)):
        head = data[at : at + accelerator_dump_section.SIZE]
        at += accelerator_dump_section.SIZE
        if (
            len(head) < accelerator_dump_section.SIZE
            or (length := word(head, accelerator_dump_section.LENGTH))
            > len(data) - at
        ):
            raise ValueError(
                "This crash dump says that it has a section where there is no "
                "more of it. The card's firmware wrote it wrong."
            )
        yield (
            word(head, accelerator_dump_section.KIND),
            CopiedMemory(
                word(head, accelerator_dump_section.ADDRESS),
                data[at : at + length],
                word(head, accelerator_dump_section.WHOLE),
            ),
        )
        at += -(-length // _ALIGNMENT) * _ALIGNMENT


def _steps_in(
    copied: CopiedMemory | None, registers: CopiedMemory | None, steps: int
) -> tuple[DumpedStep, ...]:
    """The steps that were `copied` from a list of so many `steps`."""
    if copied is None:
        return ()
    first = _first_step_in(copied, registers, steps)
    return tuple(
        _step_from(
            copied.data[at : at + tensor_descriptor.SIZE],
            None if first is None else first + place,
        )
        for place, at in enumerate(
            range(
                0,
                len(copied.data) - tensor_descriptor.SIZE + 1,
                tensor_descriptor.SIZE,
            )
        )
    )


def _first_step_in(
    copied: CopiedMemory, registers: CopiedMemory | None, steps: int
) -> int | None:
    """The number of the first step that was `copied`.

    The engine's registers say where its list began. None if what they say
    cannot be, as it may be of an engine that crashed.
    """
    at = tensor_engine.LIST_ADDRESS
    if registers is None or at + WORD.size > len(registers.data):
        return None
    first, rest = divmod(
        copied.address - word(registers.data, at), tensor_descriptor.SIZE
    )
    return first if rest == 0 and first in range(steps) else None


def _step_from(descriptor: bytes, number: int | None) -> DumpedStep:
    """Step `number`, from its tensor descriptor."""
    remote = word(descriptor, tensor_descriptor.REMOTE)
    peer = remote & tensor_descriptor.REMOTE_PEER_MASK
    operands = min(word(descriptor, tensor_descriptor.OPERANDS), _MOST_OPERANDS)
    return DumpedStep(
        number,
        word(descriptor, tensor_descriptor.OPERATION),
        tuple(
            StepTensor(
                word(
                    descriptor,
                    tensor_descriptor.OPERAND_ADDRESS + which * WORD.size,
                ),
                word(
                    descriptor,
                    tensor_descriptor.OPERAND_LENGTH + which * WORD.size,
                ),
                peer
                if remote
                & 1 << (tensor_descriptor.REMOTE_OPERANDS_SHIFT + which)
                else None,
            )
            for which in range(operands)
        ),
        StepTensor(
            word(descriptor, tensor_descriptor.RESULT_ADDRESS),
            word(descriptor, tensor_descriptor.RESULT_LENGTH),
            peer if remote & tensor_descriptor.REMOTE_RESULT else None,
        ),
        tuple(
            word(descriptor, tensor_descriptor.PARAMETER + which * WORD.size)
            for which in range(_PARAMETERS)
        ),
    )


def _name_of(operation: int) -> str:
    """What an operation is called, or its number if it is a program's own."""
    if operation in OPERATIONS:
        return OPERATIONS[operation].__name__
    return ENGINES_OWN.get(operation, f"operation {operation:#x}")


def _bytes_of(what: str, copied: CopiedMemory) -> Iterator[str]:
    """The lines that show the start of a tensor."""
    shown = copied.data[:_MOST_PRINTED]
    size = (
        f"{copied.whole} bytes"
        if len(shown) == copied.whole
        else f"the first {len(shown)} of {copied.whole} bytes"
    )
    yield f"{what}, {size}:"
    for at in range(0, len(shown), _A_LINE):
        line = shown[at : at + _A_LINE].hex(" ")
        yield f"  {copied.address + at:#010x}  {line}"
