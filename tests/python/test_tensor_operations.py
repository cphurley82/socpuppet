"""🧵 The tensor engine's standard operations, called as the engine calls them.

Each is a Python function of its operands, as bytes, and the step's
parameters, which answers with its result or None
(`socpuppet.tensor_operations`). test_tensor_engine.py runs some through
the simulated engine; these call them directly, which is all the engine
does with them.
"""

import struct

import numpy as np

from socpuppet import tensor_operations


class TestMultiply:
    def test_multiplies_two_matrices_number_by_number(self):
        result = tensor_operations.multiply(
            [floats(1, 2, 3, 4), floats(10, 20, 30, 40)], (2, 2, 0, 0)
        )

        assert as_floats(result) == [10, 40, 90, 160]

    def test_multiplies_every_row_by_a_row(self):
        result = tensor_operations.multiply(
            [floats(1, 2, 3, 4), floats(10, 100)], (2, 2, 0, 0)
        )

        assert as_floats(result) == [10, 200, 30, 400]

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.multiply(
            [floats(1, 2, 3, 4), floats(10, 20, 30)], (2, 2, 0, 0)
        )

        assert result is None


def floats(*values):
    """`values` as the card keeps them: little-endian 32-bit floats."""
    return struct.pack(f"<{len(values)}f", *values)


def indices(*values):
    """`values` as 32-bit little-endian integers."""
    return struct.pack(f"<{len(values)}i", *values)


def as_floats(result):
    """A result, as a list of Python floats."""
    return np.frombuffer(bytes(memoryview(result)), dtype="<f4").tolist()
