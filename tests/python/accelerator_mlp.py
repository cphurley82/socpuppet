"""A small multilayer perceptron for the accelerator card's tests: as a
program for the card, and as numpy works it out."""

import numpy as np

from socpuppet import tensor_operations
from socpuppet.accelerator_program import Program

#: A batch of two inputs of eight numbers each, through a hidden layer of
#: sixteen, to four outputs, each a 32-bit float.
BATCH, INPUTS, HIDDEN, OUTPUTS = 2, 8, 16, 4
FLOAT = 4
INPUT_LENGTH = BATCH * INPUTS * FLOAT
OUTPUT_LENGTH = BATCH * OUTPUTS * FLOAT


class Mlp:
    """A small multilayer perceptron, as a program for the card, and as
    numpy works it out: two layers, with a ReLU between."""

    def __init__(self, seed):
        rng = np.random.default_rng(seed)
        self.w1 = rng.standard_normal((INPUTS, HIDDEN), dtype=np.float32)
        self.b1 = rng.standard_normal(HIDDEN, dtype=np.float32)
        self.w2 = rng.standard_normal((HIDDEN, OUTPUTS), dtype=np.float32)
        self.b2 = rng.standard_normal(OUTPUTS, dtype=np.float32)
        self.program = self._program()

    def numpy(self, data):
        """What the MLP's output is, worked out by numpy, for the input
        whose bytes are `data`."""
        x = np.frombuffer(data, dtype="<f4").reshape(BATCH, INPUTS)
        hidden = np.maximum(x @ self.w1 + self.b1, 0)
        return hidden @ self.w2 + self.b2

    def _program(self):
        program = Program()
        x = program.input(INPUT_LENGTH)
        w1, b1 = program.constant(self.w1), program.constant(self.b1)
        w2, b2 = program.constant(self.w2), program.constant(self.b2)
        hidden = program.scratch(BATCH * HIDDEN * FLOAT)
        y = program.scratch(OUTPUT_LENGTH)
        program.step(
            tensor_operations.MATMUL,
            [x, w1],
            hidden,
            parameters=(BATCH, INPUTS, HIDDEN),
        )
        program.step(
            tensor_operations.ADD,
            [hidden, b1],
            hidden,
            parameters=(BATCH, HIDDEN),
        )
        program.step(tensor_operations.RELU, [hidden], hidden)
        program.step(
            tensor_operations.MATMUL,
            [hidden, w2],
            y,
            parameters=(BATCH, HIDDEN, OUTPUTS),
        )
        program.step(
            tensor_operations.ADD, [y, b2], y, parameters=(BATCH, OUTPUTS)
        )
        program.output(y)
        return program


def a_small_mlp():
    return Mlp(seed=0)


def an_input(*, seed):
    """A batch of inputs for the MLP, as the bytes the card takes."""
    rng = np.random.default_rng(seed)
    return rng.standard_normal((BATCH, INPUTS), dtype=np.float32).tobytes()


def from_floats(data):
    """The MLP's output, from the bytes the card gave back."""
    return np.frombuffer(data, dtype="<f4").reshape(BATCH, OUTPUTS)
