"""🧵 The tensor engine's standard operations, in numpy.

The accelerator card's tensor engine (`sp.TensorEngine`) knows a tensor
only as bytes in its card's memory. What the bytes mean, and the
arithmetic on them, is the operation's: a Python callable, looked up by
the number a step names. These are the standard ones, on matrices of
32-bit floats, row by row, which is what the card's programs are written
with:

    engine = card.add("engine", sp.TensorEngine(operations=OPERATIONS))

A table of one's own is a dict, so an operation is a Python function away:
the same matrix multiply in torch, a convolution, or a deliberately wrong
answer, to watch what the firmware makes of it.

⚠️ numpy is not one of socpuppet's own dependencies: install it with
`pip install "socpuppet[numpy]"`. It is imported when an operation is
first carried out, so a board with these operations is described, and
built, without it.
"""

from __future__ import annotations

from collections.abc import Buffer, Sequence
from types import MappingProxyType, ModuleType

from socpuppet.components import TensorOperation

#: What each standard operation is, by the number a step names. Each step's
#: parameters say its shape.
#: `MATMUL`: the m by k matrix times the k by n one, from parameters
#: (m, k, n), into an m by n matrix.
MATMUL = 1
#: `ADD`: a rows by columns matrix plus a second of the same shape, or
#: plus a row of `columns` added to every row of it (a bias), from
#: parameters (rows, columns).
ADD = 2
#: `RELU`: each of the operand's numbers, or 0 where it is below 0, from no
#: parameters. 🎓 ReLU, the rectified linear unit, is the activation
#: between a network's layers that keeps it from being one big multiply.
RELU = 3


#: A 32-bit float, little-endian, as the card keeps one.
_FLOAT = "<f4"
#: How many bytes one is.
_FLOAT_BYTES = 4


def matmul(
    operands: Sequence[bytes], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `MATMUL`: the first operand times the second.

    None, which fails the step, for operands that are not the shapes the
    parameters say.
    """
    np = _numpy()
    m, k, n = parameters[:3]
    if [len(operand) for operand in operands] != [
        m * k * _FLOAT_BYTES,
        k * n * _FLOAT_BYTES,
    ]:
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(m, k)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(k, n)
    return a @ b  # type: ignore[no-any-return]


def add(
    operands: Sequence[bytes], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `ADD`: the first operand plus the second, or its rows.

    None, which fails the step, for operands that are not the shapes the
    parameters say.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    lengths = [len(operand) for operand in operands]
    matrix, row = rows * columns * _FLOAT_BYTES, columns * _FLOAT_BYTES
    if lengths not in ([matrix, matrix], [matrix, row]):
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(-1, columns)
    return a + b  # type: ignore[no-any-return]


def relu(
    operands: Sequence[bytes], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `RELU`: the operand with every number below 0 made 0.

    None, which fails the step, for anything but one operand of floats.
    """
    np = _numpy()
    if len(operands) != 1 or len(operands[0]) % _FLOAT_BYTES:
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT)
    return np.maximum(a, np.float32(0))  # type: ignore[no-any-return]


#: 🧵 The standard operations, by number, for `sp.TensorEngine`.
OPERATIONS: MappingProxyType[int, TensorOperation] = MappingProxyType(
    {MATMUL: matmul, ADD: add, RELU: relu}
)


def _numpy() -> ModuleType:
    """numpy, or an error that says how to install it."""
    try:
        import numpy
    except ModuleNotFoundError as missing:
        raise ModuleNotFoundError(
            "The tensor engine's standard operations are numpy's, and "
            "numpy is not installed. Install it with "
            '`pip install "socpuppet[numpy]"`, or give the engine '
            "operations of your own."
        ) from missing
    return numpy
