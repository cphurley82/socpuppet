"""Small programs for the accelerator card's tests, by what each is for."""

import numpy as np

import socpuppet as sp
from socpuppet import tensor_operations

FLOAT = 4


def adding(number):
    """The image of a program that answers a float with `number` more."""
    program = sp.Program()
    x = program.input(FLOAT)
    more = program.constant(np.array([number], dtype=np.float32))
    y = program.scratch(FLOAT)
    program.step(tensor_operations.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()


def taking(memory):
    """The image of a program that takes `memory` bytes of the card's, and a
    little for itself."""
    program = sp.Program()
    x = program.input(FLOAT)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    program.scratch(memory)
    return program.image()


def exporting(length=16):
    """A program that exports `length` bytes of its memory, 16 unless
    told."""
    program = sp.Program()
    x = program.input(16)
    program.export(length)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    return program


def waiting_for_nobody():
    """The image of a program that waits for a word of its export that no
    card adds to, at its first step: a run of it ends only if it is stopped.
    Its input and its output are 16 bytes each."""
    program = sp.Program()
    x = program.input(16)
    exported = program.export(16)
    program.wait_for(
        program.part(exported, 0, 4), at_least=1, seen=program.scratch(4)
    )
    program.output(x)
    return program.image()
