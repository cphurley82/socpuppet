"""🧵 The stand-in's arithmetic: its Python functions, called directly.

What is here is 🎭 the stand-in's alone. Each standard operation is a function
of its operands, as bytes, and the step's parameters, which answers with its
result or None to refuse the step (`socpuppet.tensor_operations`): the stand-in
engine calls it, and so does a card made of numpy (numpy_card.py), with no
simulator. What any engine's answers are is the contract, in
test_tensor_operations_contract.py.
"""

import struct
import sys

import numpy as np
import pytest

import socpuppet as sp
from socpuppet import tensor_operations


class TestWhereNumpyIsNotInstalled:
    @pytest.fixture(autouse=True)
    def _numpy_is_not_installed(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "numpy", None)

    def test_an_engine_with_these_operations_is_described_all_the_same(self):
        engine = sp.TensorEngine(operations=tensor_operations.OPERATIONS)

        assert engine.operations == tensor_operations.OPERATIONS

    def test_an_operation_says_how_to_install_it(self):
        with pytest.raises(
            ModuleNotFoundError, match=r'pip install "socpuppet\[numpy\]"'
        ):
            tensor_operations.relu([floats(1)], (0, 0, 0, 0))


def zeros(count):
    """An operand of so many zeros, which are floats and indices alike."""
    return memoryview(bytes(4 * count))


class TestAResultLongerThanTheLongestTensor:
    """256 MiB is 8192 by 8192 numbers, and each of these is a row more."""

    @pytest.mark.parametrize(
        ("operation", "operands", "parameters"),
        [
            pytest.param(
                tensor_operations.matmul,
                [zeros(8193), zeros(8192)],
                (8193, 1, 8192, 0),
                id="MATMUL",
            ),
            pytest.param(
                tensor_operations.linear,
                [zeros(8193), zeros(8192)],
                (8193, 1, 8192, 0),
                id="LINEAR",
            ),
            pytest.param(
                tensor_operations.batch_matmul,
                [zeros(3 * 2731), zeros(3 * 8192)],
                (3, 2731, 1, 8192),
                id="BATCH_MATMUL",
            ),
            pytest.param(
                tensor_operations.gather,
                [zeros(8192), zeros(8193)],
                (1, 8192, 0, 0),
                id="GATHER",
            ),
            pytest.param(
                tensor_operations.rearrange,
                [zeros(1), np.array([0, 8193, 0, 8192, 0], "<i4").tobytes()],
                (2, 0, 0, 0),
                id="REARRANGE",
            ),
            pytest.param(
                tensor_operations.select,
                [zeros(8193), zeros(1), zeros(1)],
                (8193, 8192, 0, 0),
                id="SELECT",
            ),
        ],
    )
    def test_is_refused(self, operation, operands, parameters):
        assert operation(operands, parameters) is None


@pytest.mark.filterwarnings("error")
class TestAShapeWithNothingInIt:
    """⚠️ A warning of numpy's is an exception where Python is told so."""

    def test_of_rows_of_no_numbers_has_no_mean(self):
        assert tensor_operations.mean([floats()], (2, 0, 0, 0)) is None

    @pytest.mark.parametrize(
        ("operation", "operands", "parameters"),
        [
            pytest.param(operation, operands, parameters, id=operation.__name__)
            for operation, operands, parameters in [
                (tensor_operations.matmul, 2, (2, 0, 0, 0)),
                (tensor_operations.add, 2, (2, 0, 0, 0)),
                (tensor_operations.multiply, 2, (2, 0, 0, 0)),
                (tensor_operations.rms_norm, 2, (2, 0, 0, 0)),
                (tensor_operations.softmax, 1, (2, 0, 0, 0)),
                (tensor_operations.attention, 3, (0, 1, 2, 0)),
                (tensor_operations.select, 3, (0, 2, 0, 0)),
                (tensor_operations.scatter, 3, (2, 0, 0, 0)),
            ]
        ],
    )
    def test_is_answered_with_nothing(self, operation, operands, parameters):
        nothing = [floats()] * operands

        assert as_floats(operation(nothing, parameters)) == []

    def test_between_two_matrices_multiplies_to_zeros(self):
        result = tensor_operations.matmul([floats(), floats()], (1, 0, 2, 0))

        assert as_floats(result) == [0, 0]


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


class TestLinear:
    def test_multiplies_by_the_transpose_of_the_weights_as_pytorch_keeps_them(
        self,
    ):
        # Two inputs of three numbers; two outputs, each a row of weights.
        x = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.float32)
        weights = np.array([[1, 0, 1], [0, 2, 0]], dtype=np.float32)

        result = tensor_operations.linear(
            [x.tobytes(), weights.tobytes()], (2, 3, 2, 0)
        )

        assert as_floats(result) == [4, 4, 10, 10]

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.linear(
            [floats(1, 2, 3, 4, 5, 6), floats(1, 2, 3)], (2, 3, 2, 0)
        )

        assert result is None


class TestBatchMatmul:
    def test_multiplies_each_pair_of_matrices_of_the_batch(self):
        # Two pairs: a 1 by 2 times a 2 by 1, twice.
        result = tensor_operations.batch_matmul(
            [floats(1, 2, 3, 4), floats(10, 100, 1, -1)], (2, 1, 2, 1)
        )

        assert as_floats(result) == [210, -1]

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.batch_matmul(
            [floats(1, 2, 3, 4), floats(10, 100)], (2, 1, 2, 1)
        )

        assert result is None


class TestUnary:
    def test_negate_changes_every_numbers_sign(self):
        result = tensor_operations.unary(
            [floats(1.5, -2, 0)], (tensor_operations.UNARY_NEGATE, 0, 0, 0)
        )

        assert as_floats(result) == [-1.5, 2, 0]

    def test_rsqrt_is_one_over_each_numbers_square_root(self):
        result = tensor_operations.unary(
            [floats(4, 0.25)], (tensor_operations.UNARY_RSQRT, 0, 0, 0)
        )

        assert as_floats(result) == [0.5, 2]

    def test_sigmoid_is_one_half_at_0_and_near_0_and_1_far_out(self):
        result = tensor_operations.unary(
            [floats(0, -100, 100)], (tensor_operations.UNARY_SIGMOID, 0, 0, 0)
        )

        assert as_floats(result) == pytest.approx([0.5, 0, 1])

    def test_of_a_function_there_is_not_fails(self):
        result = tensor_operations.unary([floats(1)], (0xBAD, 0, 0, 0))

        assert result is None


class TestMean:
    def test_is_each_rows_mean(self):
        result = tensor_operations.mean(
            [floats(1, 2, 3, 10, 20, 30)], (2, 3, 0, 0)
        )

        assert as_floats(result) == [2, 20]

    def test_of_a_shape_its_operand_is_not_fails(self):
        result = tensor_operations.mean([floats(1, 2, 3)], (2, 3, 0, 0))

        assert result is None


class TestSoftmax:
    def test_makes_each_row_weights_that_add_up_to_one(self):
        # ln 3: the second number is three times as likely as the first.
        result = tensor_operations.softmax(
            [floats(0, np.log(3), 5, 5)], (2, 2, 0, 0)
        )

        assert as_floats(result) == pytest.approx([0.25, 0.75, 0.5, 0.5])

    def test_gives_nothing_to_minus_infinity(self):
        result = tensor_operations.softmax([floats(1, -np.inf)], (1, 2, 0, 0))

        assert as_floats(result) == [1, 0]

    def test_of_a_shape_its_operand_is_not_fails(self):
        result = tensor_operations.softmax([floats(1, 2, 3)], (2, 2, 0, 0))

        assert result is None


class TestRearrange:
    # Each takes the matrix of `two_by_three` and a layout: where to start,
    # then each dimension's size and stride, in numbers.
    def test_with_its_strides_swapped_transposes(self):
        result = tensor_operations.rearrange(
            [two_by_three(), indices(0, 3, 1, 2, 3)], (2, 0, 0, 0)
        )

        assert as_floats(result) == [1, 4, 2, 5, 3, 6]

    def test_from_a_start_takes_a_slice(self):
        # The last two columns of each row.
        result = tensor_operations.rearrange(
            [two_by_three(), indices(1, 2, 3, 2, 1)], (2, 0, 0, 0)
        )

        assert as_floats(result) == [2, 3, 5, 6]

    def test_with_a_stride_of_0_repeats(self):
        # The first row, twice.
        result = tensor_operations.rearrange(
            [two_by_three(), indices(0, 2, 0, 3, 1)], (2, 0, 0, 0)
        )

        assert as_floats(result) == [1, 2, 3, 1, 2, 3]

    def test_past_the_operands_end_fails(self):
        result = tensor_operations.rearrange(
            [two_by_three(), indices(5, 2, 1)], (1, 0, 0, 0)
        )

        assert result is None

    def test_with_a_layout_of_other_than_its_dimensions_fails(self):
        result = tensor_operations.rearrange(
            [two_by_three(), indices(0, 6, 1)], (2, 0, 0, 0)
        )

        assert result is None


class TestConcatenate:
    def test_puts_each_row_of_the_second_after_the_firsts(self):
        result = tensor_operations.concatenate(
            [floats(1, 2, 3, 4), floats(10, 20)], (2, 2, 1, 0)
        )

        assert as_floats(result) == [1, 2, 10, 3, 4, 20]

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.concatenate(
            [floats(1, 2, 3, 4), floats(10)], (2, 2, 1, 0)
        )

        assert result is None


class TestInteger:
    @pytest.mark.parametrize(
        ("kind", "expected"),
        [
            ("INTEGER_ADD", [7, 2, -3]),
            ("INTEGER_SUBTRACT", [3, -2, -3]),
            ("INTEGER_MULTIPLY", [10, 0, 0]),
            ("INTEGER_AT_LEAST", [1, 0, 0]),
            ("INTEGER_BELOW", [0, 1, 1]),
        ],
    )
    def test_works_each_pair_of_integers_out(self, kind, expected):
        result = tensor_operations.integer(
            [indices(5, 0, -3), indices(2, 2, 0)],
            (3, getattr(tensor_operations, kind), 0, 0),
        )

        assert as_integers(result) == expected

    @pytest.mark.parametrize(
        ("kind", "expected"),
        [("INTEGER_AND", [1, 0, 0, 0]), ("INTEGER_OR", [1, 1, 1, 0])],
    )
    def test_works_each_pair_of_truths_out(self, kind, expected):
        result = tensor_operations.integer(
            [indices(1, 1, 0, 0), indices(1, 0, 1, 0)],
            (4, getattr(tensor_operations, kind), 0, 0),
        )

        assert as_integers(result) == expected

    def test_with_one_number_works_every_one_out_with_it(self):
        result = tensor_operations.integer(
            [indices(5, 8, 11), indices(8)],
            (3, tensor_operations.INTEGER_BELOW, 0, 0),
        )

        assert as_integers(result) == [1, 0, 0]

    def test_of_a_kind_there_is_not_fails(self):
        result = tensor_operations.integer(
            [indices(1), indices(1)], (1, 0xBAD, 0, 0)
        )

        assert result is None

    def test_of_lengths_its_count_is_not_fails(self):
        result = tensor_operations.integer(
            [indices(1, 2), indices(1, 2)],
            (3, tensor_operations.INTEGER_ADD, 0, 0),
        )

        assert result is None


class TestSelect:
    def test_takes_the_second_where_the_first_is_true_and_else_the_third(
        self,
    ):
        result = tensor_operations.select(
            [indices(1, 0, 0, 1), floats(1, 2, 3, 4), floats(5, 6, 7, 8)],
            (2, 2, 0, 0),
        )

        assert as_floats(result) == [1, 6, 7, 4]

    def test_with_a_truth_for_each_row_takes_whole_rows(self):
        result = tensor_operations.select(
            [indices(0, 1), floats(0), two_by_three()], (2, 3, 0, 0)
        )

        assert as_floats(result) == [1, 2, 3, 0, 0, 0]

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.select(
            [indices(1, 0, 1), floats(0), two_by_three()], (2, 3, 0, 0)
        )

        assert result is None


class TestScatter:
    def test_puts_a_row_where_the_index_says_and_leaves_the_others(self):
        result = tensor_operations.scatter(
            [floats(1, 2, 3, 4, 5, 6), floats(8, 9), indices(1)], (3, 2, 0, 0)
        )

        assert as_floats(result) == [1, 2, 8, 9, 5, 6]

    def test_puts_each_of_several_rows_at_its_own_index(self):
        result = tensor_operations.scatter(
            [floats(1, 2, 3, 4, 5, 6), floats(8, 9, 10, 11), indices(2, 0)],
            (3, 2, 0, 0),
        )

        assert as_floats(result) == [10, 11, 3, 4, 8, 9]

    def test_at_an_index_that_is_none_of_its_rows_fails(self):
        result = tensor_operations.scatter(
            [floats(1, 2, 3, 4, 5, 6), floats(8, 9), indices(3)], (3, 2, 0, 0)
        )

        assert result is None

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.scatter(
            [floats(1, 2, 3, 4, 5, 6), floats(8, 9, 10), indices(1)],
            (3, 2, 0, 0),
        )

        assert result is None


class TestCachedAttention:
    """A cache with room for three positions: a row for each, its keys and
    then its values. One head of two numbers, unless a test says."""

    def test_at_the_first_position_takes_that_positions_values(self):
        cache = floats(1, 0, 10, 20, 7, 7, 7, 7, 7, 7, 7, 7)

        result = tensor_operations.cached_attention(
            [floats(1, 1), cache, indices(0)], (3, 1, 2, 0)
        )

        assert as_floats(result) == [10, 20]

    def test_mixes_the_values_up_to_its_position_as_attention_does(self):
        # Two heads of two numbers.
        rng = np.random.default_rng(1975)
        queries, keys, values = (
            rng.standard_normal((3, 4), dtype=np.float32) for _ in range(3)
        )
        whole = tensor_operations.attention(
            [queries.tobytes(), keys.tobytes(), values.tobytes()], (3, 2, 2, 0)
        )

        result = tensor_operations.cached_attention(
            [
                queries[1].tobytes(),
                np.hstack([keys, values]).tobytes(),
                indices(1),
            ],
            (3, 2, 2, 0),
        )

        # 💡 Not to the last bit: one multiplies a matrix by a row, and the
        # other by a matrix.
        assert as_floats(result) == pytest.approx(
            np.asarray(whole)[1].tolist(), rel=1e-5, abs=1e-5
        )

    def test_takes_nothing_from_the_rows_after_its_position(self):
        # What a row after the position holds is whatever was there
        # before: here, not even numbers.
        nan = float("nan")
        cache = floats(1, 0, 10, 20, 1, 0, 30, 40, nan, nan, nan, nan)

        result = tensor_operations.cached_attention(
            [floats(1, 1), cache, indices(1)], (3, 1, 2, 0)
        )

        assert as_floats(result) == [20, 30]

    def test_at_a_position_the_cache_has_no_row_for_fails(self):
        result = tensor_operations.cached_attention(
            [floats(1, 1), floats(*[0] * 12), indices(3)], (3, 1, 2, 0)
        )

        assert result is None

    def test_of_shapes_its_operands_are_not_fails(self):
        result = tensor_operations.cached_attention(
            [floats(1, 1), floats(*[0] * 8), indices(0)], (3, 1, 2, 0)
        )

        assert result is None


def two_by_three():
    """The 2 by 3 matrix [[1, 2, 3], [4, 5, 6]], as the card keeps it."""
    return floats(1, 2, 3, 4, 5, 6)


def floats(*values):
    """`values` as the card keeps them: little-endian 32-bit floats."""
    return struct.pack(f"<{len(values)}f", *values)


def indices(*values):
    """`values` as 32-bit little-endian integers."""
    return struct.pack(f"<{len(values)}i", *values)


def as_floats(result):
    """A result, as a list of Python floats."""
    return np.frombuffer(bytes(memoryview(result)), dtype="<f4").tolist()


def as_integers(result):
    """A result, as a list of Python ints."""
    return np.frombuffer(bytes(memoryview(result)), dtype="<i4").tolist()
