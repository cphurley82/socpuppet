"""🎭 A card in numpy: a program's steps, carried out with no simulator.

It lays a program's image out in a bytearray as the card's firmware lays
it out in the card's memory (from address 0), puts the input where the
header says, and carries each step out with the engine's standard
operations (`socpuppet.tensor_operations`), as the tensor engine does.
It knows nothing of the scale-up link, the engine's own operations, or
the card's firmware: a test of what a program says, not of the card.
A program that is `Loaded` keeps its memory from run to run, as on a card.
"""

import itertools
import struct

from socpuppet import tensor_operations
from socpuppet.regs import (
    accelerator_entry,
    accelerator_program,
    tensor_descriptor,
)


def run(image, input_, *, entry=0):
    """The output of the program `image` run on `input_`, as bytes: from
    its first entry, unless `entry` names another."""
    return Loaded(image).run(input_, entry=entry)


class Loaded:
    """A program loaded on the card: its memory is kept from run to run, as
    a card keeps it."""

    def __init__(self, image):
        self._header = words(image, 0, accelerator_program.SIZE)
        self._memory = bytearray(self._header[accelerator_program.MEMORY // 4])
        self._memory[: len(image)] = image

    def run(self, input_, *, entry=0):
        """The output of a run of its entry `entry` on `input_`, as bytes."""
        header, memory = self._header, self._memory
        words_of = self._entries[entry]
        at = words_of[accelerator_entry.INPUT_OFFSET]
        memory[at : at + len(input_)] = input_
        first = (
            header[accelerator_program.STEPS_OFFSET // 4]
            + words_of[accelerator_entry.FIRST_STEP] * tensor_descriptor.SIZE
        )
        for step in range(words_of[accelerator_entry.STEPS]):
            carry_out(memory, first + step * tensor_descriptor.SIZE)
        at = words_of[accelerator_entry.OUTPUT_OFFSET]
        return bytes(
            memory[at : at + words_of[accelerator_entry.OUTPUT_LENGTH]]
        )

    @property
    def _entries(self):
        """Each entry's words, by their offsets in regs/accelerator_entry.rdl:
        the table's, or the header's for a program that has no table."""
        header = self._header
        if (
            header[accelerator_program.VERSION // 4]
            != accelerator_program.VERSION_THIRD
        ):
            return [
                {
                    accelerator_entry.FIRST_STEP: 0,
                    accelerator_entry.STEPS: header[
                        accelerator_program.STEPS // 4
                    ],
                    accelerator_entry.INPUT_OFFSET: header[
                        accelerator_program.INPUT_OFFSET // 4
                    ],
                    accelerator_entry.OUTPUT_OFFSET: header[
                        accelerator_program.OUTPUT_OFFSET // 4
                    ],
                    accelerator_entry.OUTPUT_LENGTH: header[
                        accelerator_program.OUTPUT_LENGTH // 4
                    ],
                }
            ]
        table = header[accelerator_program.ENTRIES_OFFSET // 4]
        return [
            dict(
                zip(
                    range(0, accelerator_entry.SIZE, 4),
                    words(
                        self._memory,
                        table + entry * accelerator_entry.SIZE,
                        accelerator_entry.SIZE,
                    ),
                    strict=True,
                )
            )
            for entry in range(header[accelerator_program.ENTRIES // 4])
        ]


class Card:
    """What `socpuppet.torch_backend.CardBackend` asks of a card, done in
    numpy at once: with `Host`, which carries nothing out, a backend for a
    test with no simulator."""

    def __init__(self):
        self.loaded = {}
        self._handles = itertools.count(1)

    def load(self, image):
        handle = self.next_handle()
        self.loaded[handle] = Loaded(image)
        return handle

    def next_handle(self):
        """A handle it has given nobody: a program's, or what a kind of card
        of a test's has handles for."""
        return next(self._handles)

    def unload(self, handle):
        del self.loaded[handle]

    def run(self, handle, given, output_length, *, entry=0):
        return self.loaded[handle].run(given, entry=entry)


class Host:
    """A host that carries out what `Card` did already: it hands it back."""

    def carry_out(self, steps):
        return steps


def carry_out(memory, at):
    """Carry out the step whose descriptor is at `at` of `memory`."""
    descriptor = words(memory, at, tensor_descriptor.SIZE)

    def word(offset, index=0):
        return descriptor[offset // 4 + index]

    operation = tensor_operations.OPERATIONS[word(tensor_descriptor.OPERATION)]
    operands = [
        bytes(
            memory[
                word(tensor_descriptor.OPERAND_ADDRESS, n) : word(
                    tensor_descriptor.OPERAND_ADDRESS, n
                )
                + word(tensor_descriptor.OPERAND_LENGTH, n)
            ]
        )
        for n in range(word(tensor_descriptor.OPERANDS))
    ]
    parameters = tuple(word(tensor_descriptor.PARAMETER, n) for n in range(4))
    result = operation(operands, parameters)
    assert result is not None, f"the step at {at:#x} failed"
    result = memoryview(result).cast("B").tobytes()
    length = word(tensor_descriptor.RESULT_LENGTH)
    assert len(result) == length, f"the step at {at:#x} gave the wrong length"
    address = word(tensor_descriptor.RESULT_ADDRESS)
    memory[address : address + length] = result


def words(data, at, length):
    """The 32-bit little-endian words of `length` bytes of `data` at `at`."""
    return struct.unpack_from(f"<{length // 4}I", data, at)
