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

💡 An operation is handed each operand as a read-only view of the bytes
where the engine has them, with no copy made, and numpy reads them there
(`numpy.frombuffer`). The view is good while the operation runs: what an
operation returns is copied out before it ends.

⚠️ numpy is not one of socpuppet's own dependencies: install it with
`pip install "socpuppet[numpy]"`. It is imported when an operation is
first carried out, so a board with these operations is described, and
built, without it.
"""

from __future__ import annotations

import math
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
#: `COPY`: the operand as it is, from no parameters: how a tensor is
#: moved, from one place to another or to another card.
COPY = 4
#: `GATHER`: a row of a rows by columns table for each index of the
#: second operand, 32-bit integers, in their order, from parameters
#: (rows, columns). 🎓 It is how a language model looks its tokens up in
#: its table of embeddings.
GATHER = 5
#: `RMS_NORM`: each row of a rows by columns matrix divided by its root
#: mean square, then times the second operand, a row of `columns`, number
#: by number, from parameters (rows, columns). 🎓 Root mean square
#: normalization keeps the numbers in a network's layers to a size it can
#: work with; Llama's models have it before every block.
RMS_NORM = 6
#: `ATTENTION`: causal attention of the queries, keys and values, the three
#: operands, each a positions by (heads times head size) matrix, from
#: parameters (positions, heads, head size). Each head of each position
#: takes a mix of the values of its own and the earlier positions,
#: weighted by how well its query matches each one's key. 🎓 It is how a
#: transformer lets each word look at the words before it.
ATTENTION = 7

#: `MULTIPLY`: a rows by columns matrix times a second of the same shape,
#: number by number, or times a row of `columns` (every row by it), from
#: parameters (rows, columns), as `ADD` adds.
MULTIPLY = 8

#: `LINEAR`: the m by k matrix times the transpose of the n by k one, from
#: parameters (m, k, n), into an m by n matrix. 🎓 It is how PyTorch's
#: `nn.Linear` keeps its weights, a row for each output, so they are
#: carried as they are.
LINEAR = 9

#: `BATCH_MATMUL`: `batch` matrix multiplies, each m by k matrix of the
#: first operand times the k by n one of the second at its place in the
#: batch, from parameters (batch, m, k, n). 🎓 Attention multiplies each
#: head's queries by its keys, a batch of heads at once.
BATCH_MATMUL = 10

#: `UNARY`: a function of each of the operand's numbers, which parameter 0
#: names: `UNARY_NEGATE`, `UNARY_RSQRT` (one over its square root) or
#: `UNARY_SIGMOID`, from the operand alone.
UNARY = 11
UNARY_NEGATE = 1
UNARY_RSQRT = 2
#: 🎓 The sigmoid, 1 / (1 + e^-x), squeezes a number between 0 and 1; a
#: number times its sigmoid is SiLU, the activation of Llama's
#: feed-forward blocks.
UNARY_SIGMOID = 3

#: `MEAN`: the mean of each row of a rows by columns matrix, a number for
#: each row, from parameters (rows, columns).
MEAN = 12

#: `SOFTMAX`: each row of a rows by columns matrix made weights that add up
#: to one, each e to its number over the row's sum of them, from parameters
#: (rows, columns). 🎓 How attention turns its scores into how much of
#: each value to take.
SOFTMAX = 13

#: `REARRANGE`: the first operand's numbers, picked out and laid out
#: afresh, row by row: the second operand, 32-bit integers, says where to
#: start, then each dimension's size and stride (how many numbers apart
#: its neighbours are), of as many dimensions as parameter 0 says, 8 at
#: most. 🎓 One operation for a transpose (strides swapped), a slice (a
#: start, and fewer of each), and a broadcast (a stride of 0 repeats), as
#: numpy's `as_strided` views an array.
REARRANGE = 14

#: `CONCATENATE`: each row of the first operand, `first` numbers, then
#: the same row of the second, `second` numbers, from parameters (rows,
#: first, second).
CONCATENATE = 15

#: `INTEGER`: each of the first operand's 32-bit integers with the
#: second's, number by number, or with its one number, by the kind
#: parameter 1 names, from parameters (count, kind): `INTEGER_ADD`,
#: `INTEGER_SUBTRACT`, `INTEGER_MULTIPLY`, and, of truths (1 for true, or
#: any number but 0; 0 for false), `INTEGER_AND` and `INTEGER_OR`, and the
#: truths `INTEGER_AT_LEAST` (the first is no less than the second) and
#: `INTEGER_BELOW`. 🎓 What a model works out of its tokens before it looks
#: them up: which rows of a table split across cards are this card's.
INTEGER = 16
INTEGER_ADD = 1
INTEGER_SUBTRACT = 2
INTEGER_MULTIPLY = 3
INTEGER_AND = 4
INTEGER_OR = 5
INTEGER_AT_LEAST = 6
INTEGER_BELOW = 7

#: `SELECT`: a rows by columns matrix of floats, each number the second
#: operand's where the first's 32-bit integer is not 0 and the third's
#: where it is, from parameters (rows, columns). The first has a number
#: for each, or one for each row; the second and third have one for
#: each, or one for all. 🎓 PyTorch's `where`: how a card puts 0s in the
#: rows of the tokens that are not its own.
SELECT = 17

#: `SCATTER`: a rows by columns matrix with the rows of the second operand
#: put in place of its own at the indices of the third, 32-bit integers,
#: one for each row put, from parameters (rows, columns): what `GATHER`
#: takes out, put in. Of two rows with the same index the later one stays.
#: 🎓 How a card keeps a position's keys and values in its key-value cache: a
#: row of them at the position's index.
SCATTER = 18

#: `CACHED_ATTENTION`: one position's causal attention, from a key-value
#: cache, from parameters (positions, heads, head size). The operands are
#: the position's queries, a row of heads times head size; the cache, a
#: row for each of `positions`, its keys and then its values; and the
#: position, a 32-bit integer. Each head takes a mix of the values of the
#: rows up to the position's own, as `ATTENTION` does for that position,
#: and nothing of the rows after it. 🎓 How a language model works a token
#: out from the new token alone: the keys and values of the tokens before
#: it were worked out when they were new, and kept.
CACHED_ATTENTION = 19

#: What `RMS_NORM` adds to the mean square before it takes its root, so
#: that a row of zeros is not divided by zero.
RMS_NORM_EPSILON = 1e-5

#: A 32-bit float, little-endian, as the card keeps one.
_FLOAT = "<f4"
#: How many bytes one is.
_FLOAT_BYTES = 4
#: A 32-bit integer, little-endian: an index.
_INDEX = "<i4"
_INDEX_BYTES = 4
#: How many bytes the longest tensor is, 256 MiB: the engine refuses a step
#: that says its operand or its result is longer (`kLargestTensor`, in
#: src/socpuppet/core/tensor_engine_logic.h, which this is to be the same as).
_LONGEST_TENSOR = 256 * 1024 * 1024
#: The most dimensions a `REARRANGE` has.
_MOST_DIMENSIONS = 8
#: The answer of a shape with nothing in it: a matrix of no rows, or of rows
#: with no numbers. An operation gives it without asking numpy, which raises
#: for the largest of no numbers, and makes room for an answer from each empty
#: row, of which a step can say there are billions.
_NOTHING = b""


def _too_long(*shape: int) -> bool:
    """Whether a tensor of this shape is longer than the longest there is.

    💡 A few operands, each short, can say a result of more numbers than
    any memory has: an m by 1 matrix times a 1 by n one. numpy would raise,
    or take all the memory there is, so an operation asks this first.
    """
    return math.prod(shape) * _FLOAT_BYTES > _LONGEST_TENSOR


def matmul(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `MATMUL`: the first operand times the second.

    None, which fails the step, for operands that are not the shapes the
    parameters say, or a result longer than a tensor may be.
    """
    np = _numpy()
    m, k, n = parameters[:3]
    if [len(operand) for operand in operands] != [
        m * k * _FLOAT_BYTES,
        k * n * _FLOAT_BYTES,
    ]:
        return None
    if _too_long(m, n):
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(m, k)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(k, n)
    return a @ b  # type: ignore[no-any-return]


def add(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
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
    if rows * columns == 0:
        return _NOTHING
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(-1, columns)
    return a + b  # type: ignore[no-any-return]


def relu(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `RELU`: the operand with every number below 0 made 0.

    None, which fails the step, for anything but one operand of floats.
    """
    np = _numpy()
    if len(operands) != 1 or len(operands[0]) % _FLOAT_BYTES:
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT)
    return np.maximum(a, np.float32(0))  # type: ignore[no-any-return]


def copy(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `COPY`: the operand, unchanged.

    None, which fails the step, for anything but one operand.
    """
    if len(operands) != 1:
        return None
    return operands[0]


def gather(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `GATHER`: the table's rows that the indices name.

    None, which fails the step, for a table that is not the shape the
    parameters say, an index that is not one of its rows, or a result longer
    than a tensor may be.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    # A table, and its indices.
    if (
        len(operands) != 2
        or len(operands[0]) != rows * columns * _FLOAT_BYTES
        or len(operands[1]) % _FLOAT_BYTES
    ):
        return None
    table = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    picked = np.frombuffer(operands[1], dtype=_INDEX)
    if _too_long(picked.size, columns):
        return None
    if np.any((picked < 0) | (picked >= rows)):
        return None
    return table[picked]  # type: ignore[no-any-return]


def rms_norm(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `RMS_NORM`: each row over its root mean square, scaled.

    None, which fails the step, for operands that are not the shapes the
    parameters say.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    if [len(operand) for operand in operands] != [
        rows * columns * _FLOAT_BYTES,
        columns * _FLOAT_BYTES,
    ]:
        return None
    if rows * columns == 0:
        return _NOTHING
    x = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    scale = np.frombuffer(operands[1], dtype=_FLOAT)
    mean_square = np.mean(x * x, axis=1, keepdims=True)
    return (  # type: ignore[no-any-return]
        x / np.sqrt(mean_square + np.float32(RMS_NORM_EPSILON)) * scale
    )


def attention(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `ATTENTION`: causal attention, a head at a time.

    Each head's scores are its queries times its keys over the square root
    of the head's size; a position's scores for the positions after it
    are left out, and the rest made weights that add up to one (a
    softmax), which mix the head's values. None, which fails the step, for
    operands that are not the shapes the parameters say, or for so many
    positions that a head's scores, one for each pair, are longer than a
    tensor may be: more than 8192.

    💡 Each head is worked out on its own, so a head's answer is the same
    to the last bit whichever heads are worked out beside it.
    """
    np = _numpy()
    positions, heads, size = parameters[:3]
    width = heads * size
    if [len(operand) for operand in operands] != [
        positions * width * _FLOAT_BYTES
    ] * 3:
        return None
    if positions * width == 0:
        return _NOTHING
    if _too_long(positions, positions):
        return None
    queries, keys, values = (
        np.frombuffer(operand, dtype=_FLOAT).reshape(positions, width)
        for operand in operands
    )
    later = np.triu(np.ones((positions, positions), dtype=bool), k=1)
    mixed = np.empty((positions, width), dtype=np.float32)
    for head in range(heads):
        part = slice(head * size, (head + 1) * size)
        scores = queries[:, part] @ keys[:, part].T / np.float32(np.sqrt(size))
        scores[later] = -np.inf
        weights = np.exp(scores - scores.max(axis=1, keepdims=True))
        weights /= weights.sum(axis=1, keepdims=True)
        mixed[:, part] = weights @ values[:, part]
    return mixed  # type: ignore[no-any-return]


def multiply(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `MULTIPLY`: the first operand times the second, or its rows.

    None, which fails the step, for operands that are not the shapes the
    parameters say.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    lengths = [len(operand) for operand in operands]
    matrix, row = rows * columns * _FLOAT_BYTES, columns * _FLOAT_BYTES
    if lengths not in ([matrix, matrix], [matrix, row]):
        return None
    if rows * columns == 0:
        return _NOTHING
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(-1, columns)
    return a * b  # type: ignore[no-any-return]


def linear(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `LINEAR`: the first operand times the second's transpose.

    None, which fails the step, for operands that are not the shapes the
    parameters say, or a result longer than a tensor may be.
    """
    np = _numpy()
    m, k, n = parameters[:3]
    if [len(operand) for operand in operands] != [
        m * k * _FLOAT_BYTES,
        n * k * _FLOAT_BYTES,
    ]:
        return None
    if _too_long(m, n):
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(m, k)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(n, k)
    return a @ b.T  # type: ignore[no-any-return]


def batch_matmul(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `BATCH_MATMUL`: each matrix of a batch times its pair.

    None, which fails the step, for operands that are not the shapes the
    parameters say, or a result longer than a tensor may be.
    """
    np = _numpy()
    batch, m, k, n = parameters[:4]
    if [len(operand) for operand in operands] != [
        batch * m * k * _FLOAT_BYTES,
        batch * k * n * _FLOAT_BYTES,
    ]:
        return None
    if _too_long(batch, m, n):
        return None
    if batch * m * n == 0:
        return _NOTHING
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(batch, m, k)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(batch, k, n)
    return a @ b  # type: ignore[no-any-return]


def unary(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `UNARY`: the function parameter 0 names, of each number.

    None, which fails the step, for a function there is not, or anything
    but one operand of floats.
    """
    np = _numpy()
    functions = {
        UNARY_NEGATE: np.negative,
        UNARY_RSQRT: lambda x: np.float32(1) / np.sqrt(x),
        UNARY_SIGMOID: lambda x: np.float32(1) / (np.float32(1) + np.exp(-x)),
    }
    function = functions.get(parameters[0])
    if (
        function is None
        or len(operands) != 1
        or len(operands[0]) % _FLOAT_BYTES
    ):
        return None
    x = np.frombuffer(operands[0], dtype=_FLOAT)
    # e^-x is infinite for x far below 0, and the sigmoid 0 there, rightly.
    with np.errstate(over="ignore"):
        return function(x)  # type: ignore[no-any-return]


def mean(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `MEAN`: each row's mean.

    None, which fails the step, for anything but one operand of the shape
    the parameters say, or for rows of no numbers, which have no mean.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    if columns == 0 or [len(operand) for operand in operands] != [
        rows * columns * _FLOAT_BYTES
    ]:
        return None
    x = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    return x.mean(axis=1, dtype=np.float32)  # type: ignore[no-any-return]


def softmax(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `SOFTMAX`: each row as weights that add up to one.

    The row's largest number is taken from each first, as PyTorch does, so
    that e to it is never too big for a float. None, which fails the step,
    for anything but one operand of the shape the parameters say.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    if [len(operand) for operand in operands] != [
        rows * columns * _FLOAT_BYTES
    ]:
        return None
    if rows * columns == 0:
        return _NOTHING
    x = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    weights = np.exp(x - x.max(axis=1, keepdims=True))
    return weights / weights.sum(axis=1, keepdims=True)  # type: ignore[no-any-return]


def rearrange(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `REARRANGE`: the operand's numbers, as its layout says.

    None, which fails the step, for a layout of other than parameter 0's
    dimensions or of more than 8, a size below 1, a stride below 0, a number
    past the operand's end, or a result longer than a tensor may be.
    """
    np = _numpy()
    dimensions = parameters[0]
    if (
        len(operands) != 2
        or dimensions > _MOST_DIMENSIONS
        or len(operands[0]) % _FLOAT_BYTES
        or len(operands[1]) != (1 + 2 * dimensions) * np.dtype(_INDEX).itemsize
    ):
        return None
    source = np.frombuffer(operands[0], dtype=_FLOAT)
    start, *pairs = np.frombuffer(operands[1], dtype=_INDEX).tolist()
    sizes, strides = pairs[0::2], pairs[1::2]
    last = start + sum(
        (size - 1) * stride for size, stride in zip(sizes, strides, strict=True)
    )
    if (
        start < 0
        or min(strides, default=0) < 0
        or last >= len(source)
        or min(sizes, default=1) < 1
        or _too_long(*sizes)
    ):
        return None
    return np.lib.stride_tricks.as_strided(  # type: ignore[no-any-return]
        source[start:],
        shape=sizes,
        strides=[stride * _FLOAT_BYTES for stride in strides],
        writeable=False,
    ).copy()


def concatenate(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `CONCATENATE`: the two operands' rows, side by side.

    None, which fails the step, for operands that are not the shapes the
    parameters say.
    """
    np = _numpy()
    rows, first, second = parameters[:3]
    if [len(operand) for operand in operands] != [
        rows * first * _FLOAT_BYTES,
        rows * second * _FLOAT_BYTES,
    ]:
        return None
    a = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, first)
    b = np.frombuffer(operands[1], dtype=_FLOAT).reshape(rows, second)
    return np.concatenate([a, b], axis=1)  # type: ignore[no-any-return]


def integer(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `INTEGER`: each pair of integers, worked out by its kind.

    None, which fails the step, for a kind there is not, or operands that
    are not `count` integers and `count` integers or one.
    """
    np = _numpy()
    count, kind = parameters[:2]
    kinds = {
        INTEGER_ADD: np.add,
        INTEGER_SUBTRACT: np.subtract,
        INTEGER_MULTIPLY: np.multiply,
        INTEGER_AND: np.logical_and,
        INTEGER_OR: np.logical_or,
        INTEGER_AT_LEAST: np.greater_equal,
        INTEGER_BELOW: np.less,
    }
    function = kinds.get(kind)
    whole, one = count * _INDEX_BYTES, _INDEX_BYTES
    lengths = [len(operand) for operand in operands]
    if function is None or lengths not in ([whole, whole], [whole, one]):
        return None
    a, b = (np.frombuffer(each, dtype=_INDEX) for each in operands)
    return function(a, b).astype(_INDEX)  # type: ignore[no-any-return]


def select(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `SELECT`: the second's number where the first is true.

    None, which fails the step, for operands that are not the shapes the
    parameters say, or a result longer than a tensor may be.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    if len(operands) != 3:
        return None
    truths, first, second = operands
    if len(truths) not in (rows * columns * _INDEX_BYTES, rows * _INDEX_BYTES):
        return None
    if any(
        len(each) not in (rows * columns * _FLOAT_BYTES, _FLOAT_BYTES)
        for each in (first, second)
    ):
        return None
    if _too_long(rows, columns):
        return None
    if rows * columns == 0:
        return _NOTHING
    condition = np.frombuffer(truths, dtype=_INDEX).reshape(rows, -1) != 0
    a = np.frombuffer(first, dtype=_FLOAT)
    b = np.frombuffer(second, dtype=_FLOAT)
    shape = (rows, columns)
    return np.where(  # type: ignore[no-any-return]
        # A row's truth is every number's of it, though neither of the
        # others has a number for each.
        np.broadcast_to(condition, shape),
        a.reshape(shape) if a.size > 1 else a[0],
        b.reshape(shape) if b.size > 1 else b[0],
    ).astype(_FLOAT)


def scatter(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `SCATTER`: the matrix, with rows put at the indices.

    None, which fails the step, for operands that are not the shapes the
    parameters say, or an index that is not one of the matrix's rows.
    """
    np = _numpy()
    rows, columns = parameters[:2]
    if (
        len(operands) != 3
        or len(operands[0]) != rows * columns * _FLOAT_BYTES
        or len(operands[2]) % _INDEX_BYTES
    ):
        return None
    at = np.frombuffer(operands[2], dtype=_INDEX)
    if len(operands[1]) != at.size * columns * _FLOAT_BYTES:
        return None
    if np.any((at < 0) | (at >= rows)):
        return None
    if rows * columns == 0:
        return _NOTHING
    matrix = np.frombuffer(operands[0], dtype=_FLOAT).reshape(rows, columns)
    put = matrix.copy()
    put[at] = np.frombuffer(operands[1], dtype=_FLOAT).reshape(-1, columns)
    return put  # type: ignore[no-any-return]


def cached_attention(
    operands: Sequence[memoryview], parameters: tuple[int, ...]
) -> Buffer | None:
    """The standard `CACHED_ATTENTION`: one position's, a head at a time.

    Each head's scores are its query times the keys of the cache's rows up
    to the position's, over the square root of the head's size, made
    weights that add up to one (a softmax), which mix those rows' values.
    None, which fails the step, for operands that are not the shapes the
    parameters say, or a position the cache has no row for.

    💡 The rows after the position are not read, so whatever they hold, of
    an earlier request or of none, is no part of the answer.
    """
    np = _numpy()
    positions, heads, size = parameters[:3]
    width = heads * size
    if [len(operand) for operand in operands] != [
        width * _FLOAT_BYTES,
        positions * 2 * width * _FLOAT_BYTES,
        _INDEX_BYTES,
    ]:
        return None
    (position,) = np.frombuffer(operands[2], dtype=_INDEX)
    if not 0 <= position < positions:
        return None
    if width == 0:
        return _NOTHING
    queries = np.frombuffer(operands[0], dtype=_FLOAT)
    cache = np.frombuffer(operands[1], dtype=_FLOAT).reshape(
        positions, 2 * width
    )[: position + 1]
    keys, values = cache[:, :width], cache[:, width:]
    mixed = np.empty(width, dtype=np.float32)
    for head in range(heads):
        part = slice(head * size, (head + 1) * size)
        scores = keys[:, part] @ queries[part] / np.float32(np.sqrt(size))
        weights = np.exp(scores - scores.max())
        weights /= weights.sum()
        mixed[part] = weights @ values[:, part]
    return mixed  # type: ignore[no-any-return]


#: 🧵 The standard operations, by number, for `sp.TensorEngine`.
OPERATIONS: MappingProxyType[int, TensorOperation] = MappingProxyType(
    {
        MATMUL: matmul,
        ADD: add,
        RELU: relu,
        COPY: copy,
        GATHER: gather,
        RMS_NORM: rms_norm,
        ATTENTION: attention,
        MULTIPLY: multiply,
        LINEAR: linear,
        BATCH_MATMUL: batch_matmul,
        UNARY: unary,
        MEAN: mean,
        SOFTMAX: softmax,
        REARRANGE: rearrange,
        CONCATENATE: concatenate,
        INTEGER: integer,
        SELECT: select,
        SCATTER: scatter,
        CACHED_ATTENTION: cached_attention,
    }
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
