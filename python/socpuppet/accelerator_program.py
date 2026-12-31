"""🧵 Programs for socpuppet's accelerator card, put together in Python.

A program is what the card runs for each `EXECUTE`: a list of steps for
its tensor engine, and the weights they use. This writes one by hand,
step by step, which is what a compiler would do from a model:

    program = Program()
    x = program.input(2 * 8 * 4)
    w = program.constant(weights)          # anything with the buffer protocol
    y = program.scratch(2 * 4 * 4)
    program.step(MATMUL, [x, w], y, parameters=(2, 8, 4))
    program.output(y)
    handle = yield from card.load(program.image())

🎓 The image is the program as the card takes it: a header
(regs/accelerator_program.rdl), the steps as the tensor engine's
descriptors (regs/tensor_descriptor.rdl), and the constants. Every
address in a step is counted from the image's first byte; the card's
firmware copies the image into its memory and adds where it put it. After
the image the program has room for its input and its scratch tensors,
which the image does not carry: `MEMORY` says how much it takes in all.

On a card with a scale-up link a program may also reach other cards'
memory, and let them reach a piece of its own (docs/models/scale-up-link.md):

    shared = program.export(4 * 1024)       # what other cards may reach
    theirs = program.peer(1, 0, 4 * 1024)   # card 1's export, from its start
    program.step(ADD, [x, theirs], y, parameters=(1, 1024))
    program.atomic_add(program.peer(1, 0x40, 4), 1, old)

and wait for another card to add to a word of its own, which is how one
card's program waits for another's:

    program.wait_for(program.part(shared, 0x40, 4), at_least=1, seen=old)
"""

from __future__ import annotations

import dataclasses
from collections.abc import Buffer, Sequence
from dataclasses import dataclass

from socpuppet.accelerator_messages import WORD, word, words
from socpuppet.regs import (
    accelerator_entry,
    accelerator_program,
    tensor_descriptor,
)

#: The most operands a step has, and the most parameters: as many as a
#: descriptor has room for.
_MOST_OPERANDS = tensor_descriptor.OPERAND_ADDRESS_SIZE // WORD.size
_MOST_PARAMETERS = tensor_descriptor.PARAMETER_SIZE // WORD.size
#: Where each tensor starts: at a multiple of this, so that a tensor of
#: floats is aligned however a step reads it.
_ALIGNMENT = 16


@dataclass(eq=False)
class Tensor:
    """A tensor of a program: so many bytes, somewhere in its memory.

    Where is for the program to say, once it is laid out.
    """

    length: int
    #: The bytes of a constant, which the image carries. None for the
    #: input and scratch tensors, which take room and carry nothing.
    data: bytes | None = None


@dataclass(frozen=True)
class PeerTensor:
    """A tensor in another card's memory, across the scale-up link.

    `peer` is that card's accelerator ID, and `offset` where the tensor is
    in the memory that card's program exports, counted from its start.
    """

    peer: int
    offset: int
    length: int


#: Where a step's tensor may be: in the program's memory, or another card's.
type AnyTensor = Tensor | PeerTensor


@dataclass(frozen=True)
class _Step:
    operation: int
    operands: tuple[AnyTensor, ...]
    result: AnyTensor
    parameters: tuple[int, ...]
    #: The card whose memory the step reaches, if it reaches one.
    peer: int | None


@dataclass
class _Entry:
    """One way into a program: some of its steps, their input and output.

    The steps are those from `first_step` to the next entry's first.
    """

    first_step: int
    input: Tensor | None = None
    output: Tensor | None = None


class _Layout:
    """Where everything of a program goes.

    In order: the header, the table of entries if it has more than one,
    the steps, the constants (which end the image), then the inputs and
    the scratch tensors.
    """

    def __init__(
        self,
        entries: int,
        steps: int,
        carried: list[Tensor],
        uncarried: list[Tensor],
        parts: dict[Tensor, tuple[Tensor, int]],
    ) -> None:
        self.entries_offset = _aligned(accelerator_program.SIZE)
        table = entries * accelerator_entry.SIZE if entries > 1 else 0
        self.steps_offset = _aligned(self.entries_offset + table)
        end = self.steps_offset + steps * tensor_descriptor.SIZE
        self.at: dict[Tensor, int] = {}
        for tensor in carried:
            self.at[tensor] = end = _aligned(end)
            end += tensor.length
        self.image_length = end
        for tensor in uncarried:
            self.at[tensor] = end = _aligned(end)
            end += tensor.length
        self.memory = end
        # A part is where its whole is, so far in.
        for part, (whole, offset) in parts.items():
            self.at[part] = self.at[whole] + offset


class Program:
    """🧵 A program for the accelerator card, step by step."""

    def __init__(self) -> None:
        self._constants: list[Tensor] = []
        #: The input and the scratch tensors: what the image has no bytes
        #: for.
        self._uncarried: list[Tensor] = []
        self._steps: list[_Step] = []
        #: Its entries, in order: the last is the one being written.
        self._entries = [_Entry(first_step=0)]
        self._export: Tensor | None = None
        #: Each part of another tensor: its whole, and how far into it.
        self._parts: dict[Tensor, tuple[Tensor, int]] = {}

    def input(self, length: int) -> Tensor:
        """The program's input: `length` bytes, which each `EXECUTE` gives.

        A program has one, or one for each of its entries (`entry`).
        """
        entry = self._entries[-1]
        if entry.input is not None:
            raise ValueError(
                "This program has an input already, and a program has one. "
                "Make one input, and lay out what goes in it yourself; or "
                "begin another entry, which has an input of its own."
            )
        entry.input = self.scratch(length)
        return entry.input

    def entry(self) -> int:
        """Begin another entry, and return its number: the first is 0.

        🎓 An **entry** is one way into a program: the steps written from
        here to the next `entry`, with an input and an output of their
        own, which an `EXECUTE` runs by its number (`Card.run(...,
        entry=)`). Entries share everything else the program has: its
        constants, its scratch tensors, which keep what a run leaves in
        them, and what it exports. It is how one model is compiled for
        several shapes that share its weights and its state: a prompt's
        tokens together, say, and then a token at a time.
        """
        if len(self._entries) == accelerator_program.ENTRIES_MOST:
            raise ValueError(
                "This program has "
                f"{accelerator_program.ENTRIES_MOST} entries already, and a "
                f"card keeps {accelerator_program.ENTRIES_MOST} of a "
                "program: put the rest in another program, or have fewer "
                "shapes."
            )
        self._entries.append(_Entry(first_step=len(self._steps)))
        return len(self._entries) - 1

    @property
    def entries(self) -> int:
        """How many entries it has so far: one, until `entry` begins more."""
        return len(self._entries)

    def copy(self) -> Program:
        """A program that has what this one has so far, and goes its own way.

        What is written to either after is not the other's. The copy knows
        this one's tensors as its own, so a step of the copy's may name
        them: it is how another entry is tried without spoiling the
        program if it cannot be written (`socpuppet.lowering`).
        """
        other = Program()
        other._constants = list(self._constants)
        other._uncarried = list(self._uncarried)
        other._steps = list(self._steps)
        other._entries = [dataclasses.replace(each) for each in self._entries]
        other._export = self._export
        other._parts = dict(self._parts)
        return other

    def constant(self, data: Buffer) -> Tensor:
        """A tensor the program carries, such as a layer's weights."""
        carried = bytes(data)
        tensor = Tensor(len(carried), carried)
        self._constants.append(tensor)
        return tensor

    def scratch(self, length: int) -> Tensor:
        """A tensor of `length` bytes for the steps to work in.

        💡 It is the program's from its load to its unload, and nothing
        clears it between runs: what a step wrote there in one run is
        there for the next, which is how a program keeps something, a
        key-value cache say. ⚠️ Before the program has written it, it
        holds whatever that memory held before.
        """
        tensor = Tensor(length)
        self._uncarried.append(tensor)
        return tensor

    @property
    def exports(self) -> bool:
        """Whether it lets other cards reach some of its memory (`export`)."""
        return self._export is not None

    def export(self, length: int) -> Tensor:
        """A tensor of `length` bytes that other cards may reach.

        It is what the program lets other cards on the scale-up link read,
        write and update atomically, while it is loaded: their addresses
        count from its start. A program has one at most.
        """
        if self._export is not None:
            raise ValueError(
                "This program exports a tensor already, and a card lets "
                "other cards reach one piece of its memory. Export one "
                "tensor, and lay out what goes in it yourself."
            )
        self._export = self.scratch(length)
        return self._export

    def part(self, tensor: Tensor, offset: int, length: int) -> Tensor:
        """`length` bytes of `tensor`, from `offset` of it.

        To a step it is a tensor of its own, and it is the same bytes.
        💡 What a program exports is one tensor, and its parts are what it
        lays out in it.
        """
        if tensor in self._parts or not (
            offset >= 0 and offset + length <= tensor.length
        ):
            raise ValueError(
                f"A part of {length} bytes from {offset} was asked of a "
                f"tensor of {tensor.length}. A part is inside a tensor "
                "that is not itself a part."
            )
        part = Tensor(length)
        self._parts[part] = (tensor, offset)
        return part

    @staticmethod
    def peer(card: int, offset: int, length: int) -> PeerTensor:
        """`length` bytes at `offset` of what card `card` exports.

        `card` is its accelerator ID on the scale-up link. A step may name
        one card's tensors, beside the program's own.
        """
        if not 0 <= card <= tensor_descriptor.REMOTE_PEER_MASK:
            raise ValueError(
                f"Card {card} was named as a peer, and an accelerator ID is "
                f"ten bits: 0 to {tensor_descriptor.REMOTE_PEER_MASK}."
            )
        return PeerTensor(card, offset, length)

    def step(
        self,
        operation: int,
        operands: Sequence[AnyTensor],
        result: AnyTensor,
        *,
        parameters: Sequence[int] = (),
    ) -> None:
        """A step: `operation` on `operands`, into `result`.

        `operation` is the number the card's tensor engine knows it by
        (`socpuppet.tensor_operations` has the standard ones), and
        `parameters` are up to four numbers it is handed, such as shapes.
        Any of the tensors may be another card's (`peer`), so long as they
        are all one card's.
        """
        if len(operands) > _MOST_OPERANDS:
            raise ValueError(
                f"A step has at most {_MOST_OPERANDS} operands, and this one "
                f"was given {len(operands)}. Split it into steps."
            )
        if len(parameters) > _MOST_PARAMETERS:
            raise ValueError(
                f"A step has at most {_MOST_PARAMETERS} parameters, and this "
                f"one was given {len(parameters)}."
            )
        peers = {
            tensor.peer
            for tensor in (*operands, result)
            if isinstance(tensor, PeerTensor)
        }
        if len(peers) > 1:
            raise ValueError(
                f"A step reaches one other card at most, and this one names "
                f"cards {sorted(peers)}. Split it into steps, or copy one "
                "card's tensor here first."
            )
        self._steps.append(
            _Step(
                operation,
                tuple(operands),
                result,
                tuple(parameters),
                peers.pop() if peers else None,
            )
        )

    def atomic_add(self, target: AnyTensor, value: int, old: AnyTensor) -> None:
        """A step that adds `value` to the 32-bit word `target`, in one go.

        `old` is where the word's value before goes: 4 bytes. 🎓 Done on
        another card's word, no add of another card's is lost.
        """
        self.step(
            tensor_descriptor.OPERATION_ATOMIC_ADD,
            [target],
            old,
            parameters=(value,),
        )

    def compare_and_swap(
        self, target: AnyTensor, new: int, expected: int, old: AnyTensor
    ) -> None:
        """A step that swaps the 32-bit word `target` for `new`, in one go.

        It does if the word was `expected`, and leaves it if not. `old` is
        where the word's value before goes: 4 bytes.
        """
        self.step(
            tensor_descriptor.OPERATION_COMPARE_AND_SWAP,
            [target],
            old,
            parameters=(new, expected),
        )

    def wait_for(self, word: Tensor, *, at_least: int, seen: Tensor) -> None:
        """A step that waits until the 32-bit word `word` is `at_least`.

        `word` is in the program's own memory, and other cards add to it
        across the scale-up link meanwhile: 🎓 it is how one card's
        program waits for another's. `seen` is where the word's value
        goes once it is big enough: 4 bytes.

        ⚠️ It waits as long as the word takes: a peer that never adds
        leaves the engine waiting until the host aborts the run
        (`Card.abort`), or the card's link goes down.
        """
        self.step(
            tensor_descriptor.OPERATION_WAIT,
            [word],
            seen,
            parameters=(at_least,),
        )

    def output(self, tensor: Tensor) -> None:
        """Which tensor the program's output is, once its steps are done.

        Or its entry's, for a program of several: the one being written.
        """
        self._entries[-1].output = tensor

    @property
    def output_length(self) -> int:
        """How many bytes its output is: what a host asks a run for.

        Of a program of several entries, the one being written.
        """
        output = self._entries[-1].output
        if output is None:
            raise ValueError(
                "This program has no output yet: say which tensor it is "
                "with `program.output(tensor)`."
            )
        return output.length

    @property
    def memory(self) -> int:
        """How many bytes of the card's memory the program takes."""
        return self._layout().memory

    def image(self) -> bytes:
        """The program, as the bytes a `LOAD` hands the card."""
        layout = self._layout()
        image = bytearray(layout.image_length)
        ends = [entry.first_step for entry in self._entries[1:]]
        table = [
            self._entry_words(entry, end, layout)
            for entry, end in zip(
                self._entries, [*ends, len(self._steps)], strict=True
            )
        ]
        for number, entry in enumerate(table):
            if len(table) > 1 and entry[accelerator_entry.STEPS] == 0:
                raise ValueError(
                    f"The program's entry {number} has no steps, and a card "
                    "runs at least one: give it a step, a COPY of its input "
                    "to its output if it does nothing else."
                )
        # 💡 A program that knows nothing of the link is in the first
        # layout, and one of a single entry in the first or the second:
        # every card takes those.
        export = (
            {}
            if self._export is None
            else {
                accelerator_program.EXPORT_OFFSET: layout.at[self._export],
                accelerator_program.EXPORT_LENGTH: self._export.length,
            }
        )
        if len(table) > 1:
            version = accelerator_program.VERSION_THIRD
            entries = {
                accelerator_program.ENTRIES_OFFSET: layout.entries_offset,
                accelerator_program.ENTRIES: len(table),
            }
            for number, entry in enumerate(table):
                at = layout.entries_offset + number * accelerator_entry.SIZE
                image[at : at + accelerator_entry.SIZE] = words(
                    accelerator_entry.SIZE, entry
                )
        else:
            version = (
                accelerator_program.VERSION_SECOND
                if export
                else accelerator_program.VERSION_FIRST
            )
            (only,) = table
            entries = {
                accelerator_program.INPUT_OFFSET: only[
                    accelerator_entry.INPUT_OFFSET
                ],
                accelerator_program.INPUT_LENGTH: only[
                    accelerator_entry.INPUT_LENGTH
                ],
                accelerator_program.OUTPUT_OFFSET: only[
                    accelerator_entry.OUTPUT_OFFSET
                ],
                accelerator_program.OUTPUT_LENGTH: only[
                    accelerator_entry.OUTPUT_LENGTH
                ],
            }
        image[: accelerator_program.SIZE] = words(
            accelerator_program.SIZE,
            {
                accelerator_program.MAGIC: accelerator_program.MAGIC_NUMBER,
                accelerator_program.VERSION: version,
                **export,
                **entries,
                accelerator_program.MEMORY: layout.memory,
                accelerator_program.STEPS_OFFSET: layout.steps_offset,
                accelerator_program.STEPS: len(self._steps),
                accelerator_program.IMAGE_LENGTH: layout.image_length,
            },
        )
        for index, step in enumerate(self._steps):
            at = layout.steps_offset + index * tensor_descriptor.SIZE
            image[at : at + tensor_descriptor.SIZE] = _descriptor(
                step, layout.at
            )
        for constant in self._constants:
            assert constant.data is not None
            at = layout.at[constant]
            image[at : at + constant.length] = constant.data
        return bytes(image)

    def _entry_words(
        self, entry: _Entry, end: int, layout: _Layout
    ) -> dict[int, int]:
        """`entry` as the words of the table, its steps up to step `end`."""
        if entry.input is None or entry.output is None:
            raise ValueError(
                "A program needs an input and an output, and so does each "
                "of its entries: give it one with `program.input(length)` "
                "and say which tensor its output is with "
                "`program.output(tensor)`."
            )
        return {
            accelerator_entry.FIRST_STEP: entry.first_step,
            accelerator_entry.STEPS: end - entry.first_step,
            accelerator_entry.INPUT_OFFSET: layout.at[entry.input],
            accelerator_entry.INPUT_LENGTH: entry.input.length,
            accelerator_entry.OUTPUT_OFFSET: layout.at[entry.output],
            accelerator_entry.OUTPUT_LENGTH: entry.output.length,
        }

    def _layout(self) -> _Layout:
        return _Layout(
            len(self._entries),
            len(self._steps),
            self._constants,
            self._uncarried,
            self._parts,
        )


def exports_memory(image: bytes) -> bool:
    """Whether a program's image lets other cards reach some of its memory.

    `image` is the program as `Program.image` makes it, and what is not one
    exports nothing.
    """
    return (
        len(image) >= accelerator_program.SIZE
        and word(image, accelerator_program.VERSION)
        != accelerator_program.VERSION_FIRST
        and word(image, accelerator_program.EXPORT_LENGTH) != 0
    )


def uses_the_link(image: bytes) -> bool:
    """Whether a program's image reaches other cards: a step of it does.

    `image` is the program as `Program.image` makes it. 💡 Of an image that
    is not one, only what is there is looked at: whether it is a program
    at all is the card's to say.
    """
    if len(image) < accelerator_program.SIZE:
        return False
    steps_offset = word(image, accelerator_program.STEPS_OFFSET)
    for index in range(word(image, accelerator_program.STEPS)):
        at = (
            steps_offset
            + index * tensor_descriptor.SIZE
            + tensor_descriptor.REMOTE
        )
        if at + WORD.size > len(image):
            return False
        if word(image, at) != 0:
            return True
    return False


def _descriptor(step: _Step, at: dict[Tensor, int]) -> bytes:
    """A step as the tensor engine's descriptor.

    Its addresses are counted from the image's first byte, or from the
    start of what the other card exports for a tensor of another card's.
    """

    def address(tensor: AnyTensor) -> int:
        return tensor.offset if isinstance(tensor, PeerTensor) else at[tensor]

    values = {
        tensor_descriptor.OPERATION: step.operation,
        tensor_descriptor.OPERANDS: len(step.operands),
        tensor_descriptor.RESULT_ADDRESS: address(step.result),
        tensor_descriptor.RESULT_LENGTH: step.result.length,
    }
    remote = 0 if step.peer is None else step.peer
    for index, operand in enumerate(step.operands):
        values[tensor_descriptor.OPERAND_ADDRESS + index * WORD.size] = address(
            operand
        )
        values[tensor_descriptor.OPERAND_LENGTH + index * WORD.size] = (
            operand.length
        )
        if isinstance(operand, PeerTensor):
            remote |= 1 << (tensor_descriptor.REMOTE_OPERANDS_SHIFT + index)
    if isinstance(step.result, PeerTensor):
        remote |= tensor_descriptor.REMOTE_RESULT
    if remote:
        values[tensor_descriptor.REMOTE] = remote
    for index, parameter in enumerate(step.parameters):
        values[tensor_descriptor.PARAMETER + index * WORD.size] = parameter
    return words(tensor_descriptor.SIZE, values)


def _aligned(offset: int) -> int:
    return -(-offset // _ALIGNMENT) * _ALIGNMENT
