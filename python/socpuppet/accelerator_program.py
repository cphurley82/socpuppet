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
"""

from __future__ import annotations

from collections.abc import Buffer, Sequence
from dataclasses import dataclass

from socpuppet.accelerator_messages import WORD, words
from socpuppet.regs import accelerator_program, tensor_descriptor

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
class _Step:
    operation: int
    operands: tuple[Tensor, ...]
    result: Tensor
    parameters: tuple[int, ...]


class _Layout:
    """Where everything of a program goes.

    In order: the header, the steps, the constants (which end the image),
    then the input and the scratch tensors.
    """

    def __init__(
        self, steps: int, carried: list[Tensor], uncarried: list[Tensor]
    ) -> None:
        self.steps_offset = _aligned(accelerator_program.SIZE)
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


class Program:
    """🧵 A program for the accelerator card, step by step."""

    def __init__(self) -> None:
        self._constants: list[Tensor] = []
        #: The input and the scratch tensors: what the image has no bytes
        #: for.
        self._uncarried: list[Tensor] = []
        self._steps: list[_Step] = []
        self._input: Tensor | None = None
        self._output: Tensor | None = None

    def input(self, length: int) -> Tensor:
        """The program's input: `length` bytes, which each `EXECUTE` gives.

        A program has one.
        """
        if self._input is not None:
            raise ValueError(
                "This program has an input already, and a program has one. "
                "Make one input, and lay out what goes in it yourself."
            )
        self._input = self.scratch(length)
        return self._input

    def constant(self, data: Buffer) -> Tensor:
        """A tensor the program carries, such as a layer's weights."""
        carried = bytes(data)
        tensor = Tensor(len(carried), carried)
        self._constants.append(tensor)
        return tensor

    def scratch(self, length: int) -> Tensor:
        """A tensor of `length` bytes for the steps to work in."""
        tensor = Tensor(length)
        self._uncarried.append(tensor)
        return tensor

    def step(
        self,
        operation: int,
        operands: Sequence[Tensor],
        result: Tensor,
        *,
        parameters: Sequence[int] = (),
    ) -> None:
        """A step: `operation` on `operands`, into `result`.

        `operation` is the number the card's tensor engine knows it by
        (`socpuppet.tensor_operations` has the standard ones), and
        `parameters` are up to four numbers it is handed, such as shapes.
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
        self._steps.append(
            _Step(operation, tuple(operands), result, tuple(parameters))
        )

    def output(self, tensor: Tensor) -> None:
        """Which tensor the program's output is, once its steps are done."""
        self._output = tensor

    @property
    def memory(self) -> int:
        """How many bytes of the card's memory the program takes."""
        return self._layout().memory

    def image(self) -> bytes:
        """The program, as the bytes a `LOAD` hands the card."""
        if self._input is None or self._output is None:
            raise ValueError(
                "A program needs an input and an output: give it one with "
                "`program.input(length)` and say which tensor its output is "
                "with `program.output(tensor)`."
            )
        layout = self._layout()
        image = bytearray(layout.image_length)
        image[: accelerator_program.SIZE] = words(
            accelerator_program.SIZE,
            {
                accelerator_program.MAGIC: accelerator_program.MAGIC_NUMBER,
                accelerator_program.VERSION: accelerator_program.VERSION_FIRST,
                accelerator_program.MEMORY: layout.memory,
                accelerator_program.STEPS_OFFSET: layout.steps_offset,
                accelerator_program.STEPS: len(self._steps),
                accelerator_program.INPUT_OFFSET: layout.at[self._input],
                accelerator_program.INPUT_LENGTH: self._input.length,
                accelerator_program.OUTPUT_OFFSET: layout.at[self._output],
                accelerator_program.OUTPUT_LENGTH: self._output.length,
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

    def _layout(self) -> _Layout:
        return _Layout(len(self._steps), self._constants, self._uncarried)


def _descriptor(step: _Step, at: dict[Tensor, int]) -> bytes:
    """A step as the tensor engine's descriptor.

    Its addresses are counted from the image's first byte.
    """
    values = {
        tensor_descriptor.OPERATION: step.operation,
        tensor_descriptor.OPERANDS: len(step.operands),
        tensor_descriptor.RESULT_ADDRESS: at[step.result],
        tensor_descriptor.RESULT_LENGTH: step.result.length,
    }
    for index, operand in enumerate(step.operands):
        values[tensor_descriptor.OPERAND_ADDRESS + index * WORD.size] = at[
            operand
        ]
        values[tensor_descriptor.OPERAND_LENGTH + index * WORD.size] = (
            operand.length
        )
    for index, parameter in enumerate(step.parameters):
        values[tensor_descriptor.PARAMETER + index * WORD.size] = parameter
    return words(tensor_descriptor.SIZE, values)


def _aligned(offset: int) -> int:
    return -(-offset // _ALIGNMENT) * _ALIGNMENT
