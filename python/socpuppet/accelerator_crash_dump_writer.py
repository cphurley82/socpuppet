"""🎭 How the stand-in for a card's firmware saves what explains a crash.

A crash dump goes straight into the host's memory, by DMA
(docs/models/card-crashes.md). It is made for one question, what the engine
was doing: it has the engine's registers, the steps around the one that it
crashed at, and the start of each tensor of that step. `CrashDumpWriter`
writes one a piece at a time, so that the firmware can see to everybody else
in between.
"""

from __future__ import annotations

from collections import deque
from typing import NamedTuple

from socpuppet import command_device
from socpuppet.accelerator_crashes import Crash
from socpuppet.accelerator_messages import WORD, word, words
from socpuppet.ops import Steps, read, write
from socpuppet.regs import (
    accelerator_dump,
    accelerator_dump_section,
    dma_engine,
    tensor_descriptor,
)

#: How many steps go in a dump, at most, before the one that the engine had got
#: to, and from that one on.
_STEPS_BEFORE = 8
_STEPS_FROM_IT = 8
#: The most that goes in of a tensor. It is also the longest piece that is
#: written at a time.
_MOST_OF_A_TENSOR = 4096
#: What each section is made up to a multiple of.
_ALIGNMENT = 16
_MOST_OPERANDS = tensor_descriptor.OPERAND_ADDRESS_SIZE // WORD.size


class _Section(NamedTuple):
    """One part of a dump, which is a copy of something in the card."""

    kind: int
    address: int
    length: int
    whole: int
    #: What is no longer there to be copied: an engine's registers.
    saved: bytes | None = None


class _Piece(NamedTuple):
    """What is written to the host's memory at a time."""

    offset: int
    #: Where in the card's memory it is, or what it is.
    source: int | bytes
    length: int


class CrashDumpWriter:
    """🎭 The dump of `crash`, on its way to `into` in the host's memory.

    `dma` is where the DMA engine's registers are, and `scratch` a place in the
    card's memory for what the dump says of itself to pass through.
    """

    def __init__(
        self, crash: Crash, *, dma: int, scratch: int, into: int
    ) -> None:
        self._crash = crash
        self._dma = dma
        self._scratch = scratch
        self._into = into
        self._pieces: deque[_Piece] = deque()
        self._sections = 0
        #: How many bytes it has, once it is planned.
        self.length = 0
        #: Whether all that was written so far has arrived, and may.
        self.has_arrived = True

    @property
    def is_under_way(self) -> bool:
        """Whether there is more of it to write, before its header."""
        return self.has_arrived and bool(self._pieces)

    def abandon(self) -> None:
        """Write no more of it: the host has taken its room back."""
        self.has_arrived = False

    def plan(self) -> Steps[None]:
        """Decide what is in it. Nothing is written yet."""
        sections = [
            self._registers(),
            self._descriptors(),
            *(yield from self._tensors()),
        ]
        self._sections = len(sections)
        at = accelerator_dump.SIZE
        # What lies between two copies goes in one piece, a section's zeros and
        # what the next says of itself: each piece takes a time round.
        between = b""
        for section in sections:
            between += words(
                accelerator_dump_section.SIZE,
                {
                    accelerator_dump_section.KIND: section.kind,
                    accelerator_dump_section.LENGTH: section.length,
                    accelerator_dump_section.ADDRESS: section.address,
                    accelerator_dump_section.WHOLE: section.whole,
                },
            )
            if section.saved is not None:
                between += section.saved
            else:
                self._pieces.append(_Piece(at, between, len(between)))
                at += len(between)
                between = b""
                self._pieces.append(_Piece(at, section.address, section.length))
                at += section.length
            between += bytes(-section.length % _ALIGNMENT)
        if between:
            self._pieces.append(_Piece(at, between, len(between)))
        self.length = at + len(between)

    def write_a_piece(self) -> Steps[None]:
        """Write the next of it."""
        yield from self._write(self._pieces.popleft())

    def finish(self, error: int, missed: int) -> Steps[bool]:
        """Write its header. Whether the whole of it has arrived.

        `error` is the number of the error that it is of, and `missed` how many
        crashes since the last dump had none.
        """
        if not self.has_arrived:
            return False
        crash = self._crash
        header = words(
            accelerator_dump.SIZE,
            {
                accelerator_dump.MAGIC: accelerator_dump.MAGIC_NUMBER,
                accelerator_dump.VERSION: accelerator_dump.VERSION_FIRST,
                accelerator_dump.LENGTH: self.length,
                accelerator_dump.SECTIONS: self._sections,
                accelerator_dump.REASON: crash.reason,
                accelerator_dump.ENGINE: crash.engine,
                accelerator_dump.STEP: crash.step_or_unknown,
                accelerator_dump.STEPS: crash.steps,
                accelerator_dump.CHANNEL: crash.channel,
                accelerator_dump.REQUEST: crash.request,
                accelerator_dump.PROGRAM: crash.program,
                accelerator_dump.ACTIVATION: crash.activation,
                accelerator_dump.ERROR: error,
                accelerator_dump.MISSED: missed,
                accelerator_dump.TIME_LOW: crash.time & 0xFFFF_FFFF,
                accelerator_dump.TIME_HIGH: crash.time >> 32,
            },
        )
        yield from self._write(_Piece(0, header, len(header)))
        return self.has_arrived

    def _registers(self) -> _Section:
        """The engine's registers, as they were before its reset."""
        saved = self._crash.registers
        return _Section(
            accelerator_dump_section.KIND_REGISTERS,
            self._crash.at,
            len(saved),
            len(saved),
            saved,
        )

    def _descriptors(self) -> _Section:
        """The steps around the one that the engine had got to.

        They are the first ones if it could not say which that was.
        """
        crash = self._crash
        step = _STEPS_BEFORE if crash.step is None else crash.step
        first = max(0, step - _STEPS_BEFORE)
        steps = min(crash.steps, step + _STEPS_FROM_IT) - first
        return _Section(
            accelerator_dump_section.KIND_DESCRIPTORS,
            crash.list_at + first * tensor_descriptor.SIZE,
            steps * tensor_descriptor.SIZE,
            crash.steps * tensor_descriptor.SIZE,
        )

    def _tensors(self) -> Steps[list[_Section]]:
        """The tensors of the step that the engine had got to.

        ⚠️ Those in the program's own memory, whole. They all were when it was
        loaded, or in another card's, and an engine that has crashed may have
        written over its steps.
        """
        crash = self._crash
        if crash.step is None:
            return []
        step = yield read(
            crash.list_at + crash.step * tensor_descriptor.SIZE,
            tensor_descriptor.SIZE,
        )
        remote = word(step, tensor_descriptor.REMOTE)
        operands = min(word(step, tensor_descriptor.OPERANDS), _MOST_OPERANDS)
        tensors = [
            (
                accelerator_dump_section.KIND_OPERAND_0 + number,
                word(
                    step,
                    tensor_descriptor.OPERAND_ADDRESS + number * WORD.size,
                ),
                word(
                    step, tensor_descriptor.OPERAND_LENGTH + number * WORD.size
                ),
            )
            for number in range(operands)
            if not remote
            & (1 << (tensor_descriptor.REMOTE_OPERANDS_SHIFT + number))
        ]
        if not remote & tensor_descriptor.REMOTE_RESULT:
            tensors.append(
                (
                    accelerator_dump_section.KIND_RESULT,
                    word(step, tensor_descriptor.RESULT_ADDRESS),
                    word(step, tensor_descriptor.RESULT_LENGTH),
                )
            )
        return [
            _Section(kind, address, min(length, _MOST_OF_A_TENSOR), length)
            for kind, address, length in tensors
            if length
            and crash.memory.start <= address
            and address + length <= crash.memory.stop
        ]

    def _write(self, piece: _Piece) -> Steps[None]:
        """Copy `piece` to its place, if the host's memory takes it."""
        source = piece.source
        if isinstance(source, bytes):
            yield write(self._scratch, source)
            source = self._scratch
        self.has_arrived &= yield from command_device.copy(
            self._dma,
            dma_engine.COMMAND_TO_HOST,
            host_address=self._into + piece.offset,
            local_address=source,
            length=piece.length,
        )
