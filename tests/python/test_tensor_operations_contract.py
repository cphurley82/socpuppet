"""The tensor engine's contract: each standard operation, on any engine.

What each operation's answer is, and which operands it refuses, is the table
in docs/models/tensor-engine.md. Each answer here is worked out in numpy from
what that page says, and never by `socpuppet.tensor_operations`, which is 🎭
the stand-in's own arithmetic. An engine's floats may be as far from numpy's
as its `tolerance` in tensor_engines.py says; what an operation only moves or
compares is exact on every engine.

A class is one operation, and its tests share one card. The registers, the
lists and the refusals that are not an operation's own are in
test_tensor_engine_contract.py.

💡 Most operands are small whole numbers, as floats: their products and sums
are exact in any order, so that an engine is not excused by rounding.
"""

import itertools

import numpy as np
import pytest

from card_with_an_engine import DONE, UNTOUCHED, refused
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import WORD
from socpuppet.tensor_operations import (
    ADD,
    ATTENTION,
    BATCH_MATMUL,
    CACHED_ATTENTION,
    CONCATENATE,
    COPY,
    GATHER,
    INTEGER,
    INTEGER_ADD,
    INTEGER_AND,
    INTEGER_AT_LEAST,
    INTEGER_BELOW,
    INTEGER_MULTIPLY,
    INTEGER_OR,
    INTEGER_SUBTRACT,
    LINEAR,
    MATMUL,
    MEAN,
    MULTIPLY,
    REARRANGE,
    RELU,
    RMS_NORM,
    RMS_NORM_EPSILON,
    SCATTER,
    SELECT,
    SOFTMAX,
    UNARY,
    UNARY_NEGATE,
    UNARY_RSQRT,
    UNARY_SIGMOID,
)

pytest_plugins = ["tensor_engine_fixtures"]

#: Rows and columns: one number, a few, and more than a vector unit takes at
#: once, with some left over.
SHAPES = [(1, 1), (2, 3), (3, 1), (5, 37), (1, 130)]
#: The same, for the three dimensions of a matrix multiply.
MULTIPLIES = [(1, 1, 1), (2, 3, 4), (1, 40, 33), (5, 37, 3), (9, 1, 35)]
#: So many rows that 4 bytes for each, in 32 bits, comes to 4: what an engine
#: works out that does not look for the overflow.
TOO_MANY = (1 << 30) + 1
#: The most a parameter can say.
MOST = 2**32 - 1


def about(operation):
    """Marks a class as about one operation, its tests to share one card."""

    def mark(its_class):
        its_class.operation = operation
        shared = pytest.mark.platform(scope="class")
        return pytest.mark.engine_needs(operation)(shared(its_class))

    return mark


@pytest.fixture
def step(request, shared_card):
    """A step of the class's operation, on the class's card."""
    return StepOf(shared_card, request.cls.operation)


class StepOf:
    """One operation, as the tests ask it of a card."""

    def __init__(self, card, operation):
        self._card, self._operation = card, operation

    def answers(
        self, operands, parameters, expected, *, exact=False, over=None
    ):
        """The step is carried out, its answer is `expected`, and nothing
        else in memory changes. `exact` is of an answer that no engine may
        round; `over` the operand whose place the result goes in."""
        answer = self._card.answer(
            self._operation,
            [operand.tobytes() for operand in operands],
            parameters,
            expected.nbytes,
            over=over,
        )
        assert answer.ended == DONE
        assert answer.rest_untouched, "It wrote outside its result's place."
        found = np.frombuffer(answer.result, expected.dtype)
        tolerance = 0 if exact else self._card.engine.tolerance
        np.testing.assert_allclose(
            found,
            expected.reshape(-1),
            rtol=0,
            atol=tolerance * largest_in(expected),
        )

    def result_of(self, operands, parameters, result_length):
        """The bytes of the step's result, for a test to compare."""
        answer = self._card.answer(
            self._operation,
            [operand.tobytes() for operand in operands],
            parameters,
            result_length,
        )
        assert answer.ended == DONE
        return answer.result

    def refuses(self, cases):
        """Each step of `cases`, by name, is refused and writes nothing.

        A case is its operands, its parameters and how many bytes it says its
        result is.
        """
        came_of = {}
        for name, (operands, parameters, result_length) in cases.items():
            answer = self._card.answer(
                self._operation,
                [operand.tobytes() for operand in operands],
                parameters,
                result_length,
            )
            came_of[name] = (
                answer.ended,
                "writes nothing"
                if answer.rest_untouched and set(answer.result) <= {UNTOUCHED}
                else "writes",
            )

        assert came_of == dict.fromkeys(cases, (refused(), "writes nothing"))


@about(MATMUL)
class TestMatmul:
    def test_is_the_first_matrix_times_the_second(self, step):
        for m, k, n in MULTIPLIES:
            a, b = whole_numbers(m, k), whole_numbers(k, n)

            step.answers([a, b], (m, k, n), floats(np.einsum("ik,kj", a, b)))

    def test_of_numbers_that_round_is_numpys(self, step):
        a, b = some_floats(7, 40), some_floats(40, 33)

        step.answers([a, b], (7, 40, 33), a @ b)

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        a, b = whole_numbers(2, 3), whole_numbers(3, 4)

        step.refuses(malformed([a, b], (2, 3, 4), 2 * 4))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1, 1)))


@about(ADD)
class TestAdd:
    def test_adds_a_matrix_of_the_same_shape(self, step):
        for shape in SHAPES:
            a, b = whole_numbers(*shape), whole_numbers(*shape)

            step.answers([a, b], shape, a + b)

    def test_adds_a_row_to_each_of_its_rows(self, step):
        for shape in SHAPES:
            a, row = whole_numbers(*shape), whole_numbers(shape[1])

            step.answers([a, row], shape, a + row)

    def test_of_numbers_that_round_is_numpys(self, step):
        a, b = some_floats(3, 40), some_floats(3, 40)

        step.answers([a, b], (3, 40), a + b)

    def test_may_put_its_sum_over_either_operand(self, step):
        a, b, row = (whole_numbers(*of) for of in ((3, 40), (3, 40), (40,)))

        step.answers([a, b], (3, 40), a + b, over=0)
        step.answers([a, b], (3, 40), a + b, over=1)
        step.answers([a, row], (3, 40), a + row, over=0)

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        a, b = whole_numbers(2, 3), whole_numbers(2, 3)

        step.refuses(malformed([a, b], (2, 3), 6))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1)))


@about(MULTIPLY)
class TestMultiply:
    def test_multiplies_by_a_matrix_of_the_same_shape(self, step):
        for shape in SHAPES:
            a, b = whole_numbers(*shape), whole_numbers(*shape)

            step.answers([a, b], shape, a * b)

    def test_multiplies_each_of_its_rows_by_a_row(self, step):
        for shape in SHAPES:
            a, row = whole_numbers(*shape), whole_numbers(shape[1])

            step.answers([a, row], shape, a * row)

    def test_of_numbers_that_round_is_numpys(self, step):
        a, b = some_floats(3, 40), some_floats(3, 40)

        step.answers([a, b], (3, 40), a * b)

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        a, b = whole_numbers(2, 3), whole_numbers(2, 3)

        step.refuses(malformed([a, b], (2, 3), 6))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1)))


@about(RELU)
class TestRelu:
    def test_makes_every_number_below_0_a_0(self, step):
        for count in (1, 3, 130):
            x = some_floats(count)

            step.answers([x], (), np.where(x < 0, np.float32(0), x))

    def test_may_put_its_answer_over_its_operand(self, step):
        x = some_floats(130)

        step.answers([x], (), np.where(x < 0, np.float32(0), x), over=0)

    def test_of_anything_but_one_operand_of_floats_is_refused(self, step):
        x = some_floats(3)

        step.refuses(malformed([x], (), 3, any_length=True))
        step.refuses({"not whole floats": ([x.view("u1")[:-1]], (), 11)})


@about(COPY)
class TestCopy:
    def test_is_its_operand_byte_for_byte(self, step):
        # What a tensor's bytes mean is not a copy's to know, nor that they
        # are whole numbers of 4.
        for length in (1, 4, 5, 127, 128, 1000):
            some_bytes = any_words(250).view("u1")[:length]

            step.answers([some_bytes], (), some_bytes, exact=True)

    def test_of_anything_but_one_operand_is_refused(self, step):
        step.refuses(malformed([any_words(3)], (), 3, any_length=True))


@about(GATHER)
class TestGather:
    def test_takes_the_row_of_the_table_that_each_index_names(self, step):
        for rows, columns in SHAPES:
            table = any_words(rows, columns)
            picked = integers(0, rows - 1, rows // 2, 0)

            step.answers(
                [table, picked],
                (rows, columns),
                np.stack([table[index] for index in picked]),
                exact=True,
            )

    def test_of_an_index_that_is_none_of_its_rows_is_refused(self, step):
        table = any_words(3, 2)

        step.refuses(
            {
                "past the last": ([table, integers(0, 3)], (3, 2), 16),
                "below 0": ([table, integers(0, -1)], (3, 2), 16),
            }
        )

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        table, picked = any_words(3, 2), integers(2, 0)

        step.refuses(malformed([table, picked], (3, 2), 4))
        step.refuses(too_many_rows([ONE, integers(0)], (TOO_MANY, 1)))


@about(RMS_NORM)
class TestRmsNorm:
    @staticmethod
    def definition(x, scale):
        mean_square = np.mean(x * x, axis=1, keepdims=True)
        return x / np.sqrt(mean_square + np.float32(RMS_NORM_EPSILON)) * scale

    def test_divides_each_row_by_its_root_mean_square_and_scales_it(self, step):
        for shape in SHAPES:
            x, scale = some_floats(*shape), some_floats(shape[1])

            step.answers([x, scale], shape, self.definition(x, scale))

    def test_of_a_row_of_zeros_is_zeros(self, step):
        x, scale = np.zeros((1, 3), np.float32), whole_numbers(3)

        step.answers([x, scale], (1, 3), x)

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        x, scale = some_floats(2, 3), some_floats(3)

        step.refuses(malformed([x, scale], (2, 3), 6))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1)))


#: Positions, heads and how many numbers a head has.
ATTENTIONS = [(1, 1, 1), (3, 1, 2), (4, 2, 3), (6, 3, 32)]


@about(ATTENTION)
class TestAttention:
    @staticmethod
    def definition(queries, keys, values, heads, size):
        mixed = np.empty_like(values)
        for head in range(heads):
            of_head = slice(head * size, (head + 1) * size)
            scores = queries[:, of_head] @ keys[:, of_head].T
            scores /= np.float32(np.sqrt(size))
            scores[np.triu_indices(len(scores), k=1)] = -np.inf
            mixed[:, of_head] = softmax(scores) @ values[:, of_head]
        return mixed

    def test_mixes_the_values_up_to_each_position_by_query_times_key(
        self, step
    ):
        for positions, heads, size in ATTENTIONS:
            operands = [some_floats(positions, heads * size) for _ in range(3)]

            step.answers(
                operands,
                (positions, heads, size),
                self.definition(*operands, heads, size),
            )

    def test_with_nothing_to_tell_positions_apart_averages_the_values(
        self, step
    ):
        # One head of one number, and queries of zeros: every position that
        # a query may look at scores the same.
        zeros, values = floats([0, 0]), floats([2, 6])

        step.answers([zeros, zeros, values], (2, 1, 1), floats([2, 4]))

    def test_has_each_head_score_with_its_own_part_of_the_queries(self, step):
        # Two positions, two heads of one number each. Head 0's queries are
        # zeros, so position 1 averages head 0's values; head 1's query at
        # position 1 favours key 0 so much that it takes the value there.
        queries, keys = floats([0, 0, 0, 200]), floats([0, 1, 0, -1])
        values = floats([2, 20, 4, 40])

        step.answers([queries, keys, values], (2, 2, 1), floats([2, 20, 3, 20]))

    def test_answers_for_a_head_the_same_to_the_bit_whatever_is_beside_it(
        self, step
    ):
        # 🎓 What lets a model's heads be split across cards, and its answer
        # stay the one that a single card gives.
        positions, heads, size = 6, 3, 32
        operands = [some_floats(positions, heads * size) for _ in range(3)]
        length = operands[0].nbytes

        together = np.frombuffer(
            step.result_of(operands, (positions, heads, size), length), "<u4"
        ).reshape(positions, heads, size)

        for head in range(heads):
            of_head = slice(head * size, (head + 1) * size)
            alone = step.result_of(
                [operand[:, of_head] for operand in operands],
                (positions, 1, size),
                length // heads,
            )
            assert alone == together[:, head].tobytes()

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        operands = [some_floats(3, 4) for _ in range(3)]

        step.refuses(malformed(operands, (3, 2, 2), 12))
        step.refuses(too_many_rows([ONE, ONE, ONE], (TOO_MANY, 1, 1)))

    def test_of_more_than_8192_positions_is_refused(self, step):
        # Each head scores each position for each, and 8192 by 8192 numbers
        # are the longest tensor. 8192 itself is not tried: its scores are 256
        # MiB, and minutes of a real core's work.
        operands = [np.zeros((8193, 1), "<f4")] * 3

        step.refuses({"8193": (operands, (8193, 1, 1), 8193 * 4)})


@about(LINEAR)
class TestLinear:
    def test_multiplies_by_the_transpose_of_the_weights(self, step):
        for m, k, n in MULTIPLIES:
            x, weights = whole_numbers(m, k), whole_numbers(n, k)

            step.answers(
                [x, weights], (m, k, n), floats(np.einsum("ik,jk", x, weights))
            )

    def test_of_numbers_that_round_is_numpys(self, step):
        x, weights = some_floats(7, 40), some_floats(33, 40)

        step.answers([x, weights], (7, 40, 33), x @ weights.T)

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        x, weights = whole_numbers(2, 3), whole_numbers(4, 3)

        step.refuses(malformed([x, weights], (2, 3, 4), 8))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1, 1)))


@about(BATCH_MATMUL)
class TestBatchMatmul:
    def test_multiplies_each_pair_of_matrices_at_the_same_place(self, step):
        for batch, (m, k, n) in itertools.product((1, 3), MULTIPLIES):
            a, b = whole_numbers(batch, m, k), whole_numbers(batch, k, n)

            step.answers(
                [a, b],
                (batch, m, k, n),
                floats(np.einsum("bik,bkj->bij", a, b)),
            )

    def test_of_numbers_that_round_is_numpys(self, step):
        a, b = some_floats(2, 7, 40), some_floats(2, 40, 33)

        step.answers([a, b], (2, 7, 40, 33), a @ b)

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        a, b = whole_numbers(2, 2, 3), whole_numbers(2, 3, 4)

        step.refuses(malformed([a, b], (2, 2, 3, 4), 16))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1, 1, 1)))


@about(UNARY)
class TestUnary:
    def test_negate_changes_every_numbers_sign(self, step):
        for count in (1, 3, 130):
            x = some_floats(count)

            step.answers([x], (UNARY_NEGATE,), -x)

    def test_rsqrt_is_one_over_each_numbers_square_root(self, step):
        x = floats([4, 0.25, 1, 2, 3])

        step.answers([x], (UNARY_RSQRT,), np.float32(1) / np.sqrt(x))

    def test_sigmoid_is_one_over_one_and_e_to_minus_each_number(self, step):
        x = floats(np.linspace(-20, 20, 41))

        step.answers(
            [x],
            (UNARY_SIGMOID,),
            np.float32(1) / (np.float32(1) + np.exp(-x)),
        )

    def test_sigmoid_is_0_and_1_far_out(self, step):
        x = floats([-1000, 0, 1000])

        step.answers([x], (UNARY_SIGMOID,), floats([0, 0.5, 1]))

    def test_of_a_function_there_is_not_is_refused(self, step):
        x = some_floats(3)

        step.refuses(
            {f"function {n}": ([x], (n,), 12) for n in (0, 4, 0xFFFF_FFFF)}
        )

    def test_of_anything_but_one_operand_of_floats_is_refused(self, step):
        x, negate = some_floats(3), (UNARY_NEGATE,)

        step.refuses(malformed([x], negate, 3, any_length=True))
        step.refuses({"not whole floats": ([x.view("u1")[:-1]], negate, 11)})


@about(MEAN)
class TestMean:
    def test_is_each_rows_mean(self, step):
        for rows, columns in SHAPES:
            x = whole_numbers(rows, columns)

            step.answers(
                [x], (rows, columns), floats(x.sum(axis=1) / floats(columns))
            )

    def test_of_a_shape_its_operand_is_not_is_refused(self, step):
        step.refuses(malformed([whole_numbers(2, 3)], (2, 3), 2))
        step.refuses(too_many_rows([ONE], (TOO_MANY, 1)))


@about(SOFTMAX)
class TestSoftmax:
    def test_makes_each_row_weights_that_add_up_to_one(self, step):
        for shape in SHAPES:
            x = some_floats(*shape)

            step.answers([x], shape, softmax(x))

    def test_of_numbers_whose_exponential_is_too_big_for_a_float_is_no_worse(
        self, step
    ):
        step.answers([floats([1000, 1000])], (1, 2), floats([0.5, 0.5]))

    def test_gives_nothing_to_minus_infinity(self, step):
        # 🎓 How a mask keeps a model from looking at a position.
        x = floats([1, -np.inf, 1, -np.inf])

        step.answers([x], (1, 4), floats([0.5, 0, 0.5, 0]))

    def test_of_a_shape_its_operand_is_not_is_refused(self, step):
        step.refuses(malformed([some_floats(2, 3)], (2, 3), 6))
        step.refuses(too_many_rows([ONE], (TOO_MANY, 1)))


@about(REARRANGE)
class TestRearrange:
    """Its second operand is a layout: where to start, then each dimension's
    size and stride."""

    @pytest.fixture
    def x(self):
        return any_words(4, 5, 6)

    def test_with_its_strides_swapped_transposes(self, step, x):
        layout = integers(0, 6, 1, 5, 6, 4, 30)

        step.answers([x, layout], (3,), x.transpose(2, 1, 0), exact=True)

    def test_from_a_start_with_fewer_of_each_takes_a_slice(self, step, x):
        layout = integers(30 + 6 + 2, 3, 30, 2, 12, 4, 1)

        step.answers([x, layout], (3,), x[1:, 1:4:2, 2:], exact=True)

    def test_with_a_stride_of_0_repeats(self, step, x):
        layout = integers(7, 3, 0, 5, 1)

        step.answers(
            [x, layout], (2,), np.stack([x.reshape(-1)[7:12]] * 3), exact=True
        )

    def test_takes_as_many_dimensions_as_its_parameter_says(self, step, x):
        picked = x.reshape(-1)[119:]

        step.answers([x, integers(119)], (0,), picked, exact=True)
        step.answers(
            [x, integers(0, 2, 60, 2, 30, 5, 6, 1, 0, 3, 2, 2, 1)],
            (6,),
            x,
            exact=True,
        )

    def test_takes_8_dimensions_and_no_more(self, step, x):
        # Each dimension but the first two is of one number.
        layout = [0, 2, 1, 3, 2]
        eight = integers(*layout, *(1, 0) * 6)
        nine = integers(*layout, *(1, 0) * 7)
        numbers = x.reshape(-1)

        step.answers(
            [x, eight],
            (8,),
            np.stack([numbers[0:5:2], numbers[1:6:2]]),
            exact=True,
        )
        step.refuses({"nine": ([x, nine], (9,), 6 * 4)})

    def test_of_a_number_outside_its_operand_is_refused(self, step, x):
        stride = 1 << 16
        step.refuses(
            {
                "past its end": ([x, integers(119, 2, 1)], (1,), 8),
                "a start past its end": ([x, integers(120, 1, 0)], (1,), 4),
                "a start below 0": ([x, integers(-1, 2, 1)], (1,), 8),
                "a stride below 0": ([x, integers(3, 2, -1)], (1,), 8),
                # In 32 bits its last number is number 0.
                "far past its end": (
                    [x, integers(0, stride + 1, stride)],
                    (1,),
                    4 * (stride + 1),
                ),
            }
        )

    def test_of_a_size_of_0_is_refused(self, step, x):
        step.refuses({"no numbers": ([x, integers(0, 0, 1)], (1,), 0)})

    def test_of_a_layout_of_other_than_its_dimensions_is_refused(self, step, x):
        layout = integers(0, 2, 1)

        step.refuses(malformed([x, layout], (1,), 2, any_length=[0]))
        # In 32 bits, a layout of so many is as long as one of 1 is.
        step.refuses({"far too many": ([x, layout], ((1 << 29) + 1,), 8)})

    def test_of_other_than_whole_numbers_is_refused(self, step, x):
        uneven = x.view("u1").reshape(-1)[:-1]

        step.refuses({"uneven": ([uneven, integers(0, 2, 1)], (1,), 8)})


@about(CONCATENATE)
class TestConcatenate:
    def test_puts_each_row_of_the_second_after_the_firsts(self, step):
        for rows, first, second in MULTIPLIES:
            a, b = any_words(rows, first), any_words(rows, second)

            step.answers(
                [a, b], (rows, first, second), np.hstack([a, b]), exact=True
            )

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        a, b = any_words(2, 3), any_words(2, 1)

        step.refuses(malformed([a, b], (2, 3, 1), 8))
        step.refuses(too_many_rows([ONE, ONE], (TOO_MANY, 1, 1), result=8))


#: Integers of both signs and the largest there are, and what to do with each.
SOME = [5, 0, -3, 7, -(2**31), 2**31 - 1]
OTHERS = [2, 2, 0, 7, 1, -1]

#: Each kind of integer step but the truths': its number, and what it is.
INTEGER_KINDS = {
    "INTEGER_ADD": (INTEGER_ADD, lambda a, b: a + b),
    "INTEGER_SUBTRACT": (INTEGER_SUBTRACT, lambda a, b: a - b),
    "INTEGER_MULTIPLY": (INTEGER_MULTIPLY, lambda a, b: a * b),
    "INTEGER_AT_LEAST": (INTEGER_AT_LEAST, lambda a, b: a >= b),
    "INTEGER_BELOW": (INTEGER_BELOW, lambda a, b: a < b),
}


@about(INTEGER)
class TestInteger:
    @staticmethod
    def each(kind, some, others):
        """Each pair worked out in Python's integers, and kept in 32 bits."""
        return integers(
            *(
                (int(kind(a, b)) + 2**31) % 2**32 - 2**31
                for a, b in zip(some, others, strict=True)
            )
        )

    @pytest.mark.parametrize("name", INTEGER_KINDS)
    def test_works_each_pair_of_integers_out(self, step, name):
        number, kind = INTEGER_KINDS[name]
        # More than a vector unit takes at once, with some left over.
        some, others = SOME * 7, OTHERS * 7

        step.answers(
            [integers(*some), integers(*others)],
            (len(some), number),
            self.each(kind, some, others),
            exact=True,
        )

    @pytest.mark.parametrize("name", INTEGER_KINDS)
    def test_works_every_one_out_with_one_number(self, step, name):
        number, kind = INTEGER_KINDS[name]
        some = SOME * 7

        step.answers(
            [integers(*some), integers(3)],
            (len(some), number),
            self.each(kind, some, [3] * len(some)),
            exact=True,
        )

    def test_works_truths_out(self, step):
        a, b = integers(1, 1, 0, 0), integers(1, 0, 1, 0)

        step.answers([a, b], (4, INTEGER_AND), integers(1, 0, 0, 0), exact=True)
        step.answers([a, b], (4, INTEGER_OR), integers(1, 1, 1, 0), exact=True)

    def test_takes_any_number_but_0_for_true_and_answers_1_for_it(self, step):
        # Bit by bit, 1 and 2 have nothing in common, and 2 or 4 is 6.
        a, b = integers(1, 2, -1, 0, 0), integers(2, 4, 0, -8, 0)

        step.answers(
            [a, b], (5, INTEGER_AND), integers(1, 1, 0, 0, 0), exact=True
        )
        step.answers(
            [a, b], (5, INTEGER_OR), integers(1, 1, 1, 1, 0), exact=True
        )

    def test_of_a_kind_there_is_not_is_refused(self, step):
        operands = [integers(1, 2), integers(3, 4)]

        step.refuses(
            {f"kind {n}": (operands, (2, n), 8) for n in (0, 8, 0xFFFF_FFFF)}
        )

    def test_of_other_than_its_count_is_refused(self, step):
        a, b = integers(1, 2, 3), integers(4, 5, 6)

        step.refuses(malformed([a, b], (3, INTEGER_ADD), 3))
        step.refuses(too_many_rows([integers(1)] * 2, (TOO_MANY, INTEGER_ADD)))


@about(SELECT)
class TestSelect:
    #: Which is true is any number but 0.
    TRUTHS = (1, 0, -1, 0, 2, 0, 0)

    def test_takes_the_second_where_the_first_is_true_and_else_the_third(
        self, step
    ):
        for rows, columns in SHAPES:
            shape = (rows, columns)
            of_each = np.resize(integers(*self.TRUTHS), shape)
            of_rows = np.resize(integers(*self.TRUTHS), (rows, 1))
            a, b, one = any_words(*shape), any_words(*shape), any_words(1)
            for truths, (first, second) in itertools.product(
                (of_each, of_rows), ((a, b), (a, one), (one, b))
            ):
                step.answers(
                    [truths, first, second],
                    shape,
                    self.chosen(shape, truths, first, second),
                    exact=True,
                )

    def test_with_a_truth_for_each_number_takes_one_number_or_another(
        self, step
    ):
        truths = np.resize(integers(*self.TRUTHS), (2, 3))
        one, other = any_words(1), any_words(1)

        step.answers(
            [truths, one, other],
            (2, 3),
            self.chosen((2, 3), truths, one, other),
            exact=True,
        )

    def test_with_a_truth_for_each_row_takes_one_number_or_another(self, step):
        one, other = any_words(1), any_words(1)

        step.answers(
            [integers(1, 0), one, other],
            (2, 3),
            self.chosen((2, 3), integers([1], [0]), one, other),
            exact=True,
        )

    @staticmethod
    def chosen(shape, truths, first, second):
        return np.where(
            np.broadcast_to(truths, shape) != 0,
            np.broadcast_to(first, shape),
            np.broadcast_to(second, shape),
        )

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        truths, a, b = np.ones((2, 3), "<i4"), any_words(2, 3), any_words(2, 3)

        step.refuses(malformed([truths, a, b], (2, 3), 6))
        step.refuses(
            {
                "a truth for each column": (
                    [integers(1, 0, 1), a, b],
                    (2, 3),
                    24,
                ),
                "a row to choose from": ([truths, a[:1], b], (2, 3), 24),
            }
        )
        step.refuses(too_many_rows([ONE, ONE, ONE], (TOO_MANY, 1)))


@about(SCATTER)
class TestScatter:
    def test_puts_each_row_at_its_index_and_leaves_the_others(self, step):
        for rows, columns in SHAPES:
            matrix = any_words(rows, columns)
            at = integers(*{rows - 1, 0, rows // 2})
            put = any_words(len(at), columns)
            expected = matrix.copy()
            for row, index in zip(put, at, strict=True):
                expected[index] = row

            step.answers(
                [matrix, put, at], (rows, columns), expected, exact=True
            )

    def test_of_two_rows_for_one_index_keeps_the_last(self, step):
        # More of them than a vector unit takes at once.
        matrix, put = any_words(2, 3), any_words(40, 3)

        step.answers(
            [matrix, put, integers(*[1] * 40)],
            (2, 3),
            np.vstack([matrix[:1], put[-1:]]),
            exact=True,
        )

    def test_of_no_rows_is_the_matrix_as_it_was(self, step):
        matrix = any_words(2, 3)

        step.answers(
            [matrix, any_words(0), integers()], (2, 3), matrix, exact=True
        )

    def test_may_put_its_answer_over_its_matrix(self, step):
        # 🎓 How a key-value cache takes a position's row.
        cache, row = any_words(4, 40), any_words(1, 40)
        expected = np.vstack([cache[:2], row, cache[3:]])

        step.answers(
            [cache, row, integers(2)], (4, 40), expected, exact=True, over=0
        )

    def test_at_an_index_that_is_none_of_its_rows_is_refused(self, step):
        matrix, put = any_words(3, 2), any_words(2, 2)

        step.refuses(
            {
                "past the last": ([matrix, put, integers(0, 3)], (3, 2), 24),
                "below 0": ([matrix, put, integers(0, -1)], (3, 2), 24),
            }
        )

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        operands = [any_words(3, 2), any_words(2, 2), integers(0, 2)]

        step.refuses(malformed(operands, (3, 2), 6))
        step.refuses(too_many_rows([ONE, ONE, integers(0)], (TOO_MANY, 1)))


@about(CACHED_ATTENTION)
class TestCachedAttention:
    """Its cache has a row for each position: its keys, then its values."""

    @staticmethod
    def definition(queries, keys, values, heads, size):
        mixed = np.empty_like(queries)
        for head in range(heads):
            of_head = slice(head * size, (head + 1) * size)
            scores = keys[:, of_head] @ queries[of_head]
            scores /= np.float32(np.sqrt(size))
            weights = np.exp(scores - scores.max())
            weights /= weights.sum()
            mixed[of_head] = weights @ values[:, of_head]
        return mixed

    def test_mixes_the_values_up_to_its_position_by_query_times_key(self, step):
        for positions, heads, size in ATTENTIONS:
            width = heads * size
            queries = some_floats(width)
            cache = some_floats(positions, 2 * width)
            for position in {0, positions // 2, positions - 1}:
                seen = cache[: position + 1]

                step.answers(
                    [queries, cache, integers(position)],
                    (positions, heads, size),
                    self.definition(
                        queries, seen[:, :width], seen[:, width:], heads, size
                    ),
                )

    def test_takes_nothing_from_the_rows_after_its_position(self, step):
        # What a row after the position holds is whatever was there before:
        # here, not even numbers. One head of two numbers.
        nan = np.nan
        cache = floats([1, 0, 10, 20, 1, 0, 30, 40, nan, nan, nan, nan])

        step.answers(
            [floats([1, 1]), cache, integers(1)], (3, 1, 2), floats([20, 30])
        )

    def test_at_a_position_the_cache_has_no_row_for_is_refused(self, step):
        queries, cache = some_floats(2), some_floats(3, 4)

        step.refuses(
            {
                "past the last": ([queries, cache, integers(3)], (3, 1, 2), 8),
                "below 0": ([queries, cache, integers(-1)], (3, 1, 2), 8),
            }
        )

    def test_of_shapes_its_operands_are_not_is_refused(self, step):
        operands = [some_floats(2), some_floats(3, 4), integers(1)]

        step.refuses(malformed(operands, (3, 1, 2), 2))
        # In 32 bits, a cache of so many positions is as long as one of 1 is.
        step.refuses(
            {
                "far too many positions": (
                    [ONE, some_floats(2), integers(0)],
                    ((1 << 29) + 1, 1, 1),
                    4,
                )
            }
        )


@pytest.mark.platform
class TestAStepWhoseResultWouldBeLongerThanAnyTensor:
    """Its operands are short, and as long as its parameters say.

    It says its result is 4 bytes, which is what the length comes to in 32
    bits.
    """

    @pytest.mark.parametrize(
        ("operation", "lengths", "parameters"),
        [
            pytest.param(
                operation,
                lengths,
                parameters,
                id=name,
                marks=pytest.mark.engine_needs(operation),
            )
            for name, operation, lengths, parameters in [
                ("MATMUL", MATMUL, (0, 0), (MOST, 0, MOST)),
                ("LINEAR", LINEAR, (0, 0), (MOST, 0, MOST)),
                ("BATCH_MATMUL", BATCH_MATMUL, (0, 0), (1, MOST, 0, MOST)),
                # A truth for each row, and one number or another for all.
                (
                    "SELECT",
                    SELECT,
                    (4 * (2**15 + 1), 4, 4),
                    (2**15 + 1, 2**32 - 2**15 + 1),
                ),
            ]
        ],
    )
    def test_is_refused(self, card, operation, lengths, parameters):
        answer = card.answer(
            operation, [bytes(length) for length in lengths], parameters, 4
        )

        assert answer.ended == refused()


@pytest.mark.platform
@pytest.mark.engine_needs(ADD)
class TestAShapeWhoseSizeComesToNothingIn32Bits:
    def test_is_refused(self, card):
        answer = card.answer(ADD, [b"", b""], (2**16, 2**16), 0)

        assert answer.ended == refused()


@pytest.mark.platform
class TestAShapeWithNothingInIt:
    """A step the firmware handed on from a program a host made.

    Nothing says whether an engine carries it out, for there is nothing to
    work out, or refuses it. It is one or the other: the list ends, and the
    firmware hears how.
    """

    @pytest.mark.parametrize(
        ("operation", "lengths", "parameters", "result_length"),
        [
            pytest.param(
                operation,
                lengths,
                parameters,
                result_length,
                id=name,
                marks=pytest.mark.engine_needs(operation),
            )
            for name, operation, lengths, parameters, result_length in [
                ("MATMUL of no rows", MATMUL, (0, 24), (0, 2, 3), 0),
                ("MATMUL of nothing between", MATMUL, (0, 0), (2, 0, 3), 24),
                ("ADD of no rows", ADD, (0, 0), (0, 2), 0),
                ("ADD of no columns", ADD, (0, 0), (2, 0), 0),
                ("MULTIPLY of no columns", MULTIPLY, (0, 0), (2, 0), 0),
                ("RELU of nothing", RELU, (0,), (), 0),
                ("COPY of nothing", COPY, (0,), (), 0),
                ("GATHER of no indices", GATHER, (8, 0), (1, 2), 0),
                ("RMS_NORM of no columns", RMS_NORM, (0, 0), (2, 0), 0),
                (
                    "ATTENTION of no positions",
                    ATTENTION,
                    (0, 0, 0),
                    (0, 1, 2),
                    0,
                ),
                ("UNARY of nothing", UNARY, (0,), (UNARY_NEGATE,), 0),
                ("MEAN of no columns", MEAN, (0,), (2, 0), 8),
                ("SOFTMAX of no rows", SOFTMAX, (0,), (0, 2), 0),
                ("SOFTMAX of no columns", SOFTMAX, (0,), (2, 0), 0),
                ("SELECT of no rows", SELECT, (0, 0, 0), (0, 2), 0),
                ("SELECT of no columns", SELECT, (0, 0, 0), (2, 0), 0),
                ("SCATTER of no columns", SCATTER, (0, 0, 4), (2, 0), 0),
                # So many of nothing that an engine that went through them,
                # or made room for them, would not come to the end.
                ("MATMUL of many empty rows", MATMUL, (0, 0), (MOST, 0, 0), 0),
                ("LINEAR of many empty rows", LINEAR, (0, 0), (MOST, 0, 0), 0),
                (
                    "CONCATENATE of many empty rows",
                    CONCATENATE,
                    (0, 0),
                    (MOST, 0, 0),
                    0,
                ),
                ("GATHER of many empty rows", GATHER, (0, 8), (MOST, 0), 0),
                ("RMS_NORM of many empty rows", RMS_NORM, (0, 0), (MOST, 0), 0),
                ("MEAN of many empty rows", MEAN, (0,), (MOST, 0), 8),
                ("SOFTMAX of many empty rows", SOFTMAX, (0,), (MOST, 0), 0),
                (
                    "SCATTER of many empty rows",
                    SCATTER,
                    (0, 0, 4),
                    (MOST, 0),
                    0,
                ),
                (
                    "ATTENTION of many empty rows",
                    ATTENTION,
                    (0, 0, 0),
                    (MOST, 1, 0),
                    0,
                ),
                (
                    "BATCH_MATMUL of no batch of many",
                    BATCH_MATMUL,
                    (0, 0),
                    (0, MOST, MOST, MOST),
                    0,
                ),
                (
                    "CACHED_ATTENTION of many empty heads",
                    CACHED_ATTENTION,
                    (0, 0, 4),
                    (1, MOST, 0),
                    0,
                ),
            ]
        ],
    )
    def test_does_not_stop_the_engine(
        self, card, operation, lengths, parameters, result_length
    ):
        answer = card.answer(
            operation,
            [bytes(length) for length in lengths],
            parameters,
            result_length,
        )

        assert answer.ended in (DONE, refused())


@pytest.mark.platform
@pytest.mark.engine_needs(REARRANGE)
class TestALayoutThereCannotBe:
    @pytest.mark.parametrize(
        ("layout", "result_length"),
        [
            pytest.param((0, -1, 1), 0, id="a size below 0"),
            pytest.param(
                (0, 2**31 - 1, 0, 2**31 - 1, 0), 4, id="sizes past all memory"
            ),
            # No dimensions are one number, and 6 is the number after them.
            pytest.param((6,), 4, id="no dimensions, from past the end"),
            # In 64 bits, so many numbers of 4 bytes come to none.
            pytest.param(
                (0, 2**30, 0, 2**30, 0, 16, 0), 0, id="sizes past 64 bits"
            ),
            # There is one of it, so nothing steps back.
            pytest.param((0, 1, -1), 4, id="a stride below 0 of a size of 1"),
        ],
    )
    def test_is_refused(self, card, layout, result_length):
        answer = card.answer(
            REARRANGE,
            [bytes(24), integers(*layout).tobytes()],
            [len(layout) // 2],
            result_length,
        )

        assert answer.ended == refused()


class TestTheContract:
    def test_has_a_class_for_every_standard_operation(self):
        held = {getattr(each, "operation", None) for each in globals().values()}

        assert set(tensor_operations.OPERATIONS) <= held


#: The seed is any: what matters is that every run has the same numbers.
SEED = 1975
RANDOM = np.random.default_rng(SEED)


@pytest.fixture(autouse=True)
def _the_same_numbers_whichever_tests_run():
    global RANDOM
    RANDOM = np.random.default_rng(SEED)


def some_floats(*shape):
    """Floats about 0, most of them between -2 and 2."""
    return RANDOM.standard_normal(shape, dtype="<f4")


def whole_numbers(*shape):
    """Small whole numbers, as floats."""
    return RANDOM.integers(-9, 10, shape).astype("<f4")


def any_words(*shape):
    """Any 32 bits at all, for what an engine only moves."""
    return RANDOM.integers(0, 2**32, shape, dtype="<u4")


def floats(values):
    return np.asarray(values, dtype="<f4")


def integers(*values):
    return np.array(values, dtype="<i4")


#: One number.
ONE = floats([1])


def softmax(x):
    """Each row's weights: e to each number, over the row's sum of them, the
    row's largest taken from each first."""
    weights = np.exp(x - x.max(axis=1, keepdims=True))
    return weights / weights.sum(axis=1, keepdims=True)


def largest_in(expected):
    """The largest number in an answer, whatever its sign."""
    return np.max(np.abs(expected.astype(np.float64)), initial=0)


def malformed(operands, parameters, numbers, *, any_length=()):
    """What is wrong with a step whose shapes are not what it says, by name.

    `operands`, `parameters` and a result of so many `numbers` are right.
    Each step here has one of its lengths a number out, or an operand
    missing, or one too many. `any_length` is which operands may be any
    length, so that it is no mistake: True for all of them.
    """
    length = numbers * WORD.size
    cases = {
        "a result a number short": (operands, parameters, length - WORD.size),
        "a result a number long": (operands, parameters, length + WORD.size),
        "an operand missing": (operands[:-1], parameters, length),
    }
    if len(operands) < 3:
        cases["an operand too many"] = ([*operands, ONE], parameters, length)
    for index, operand in enumerate(operands):
        if any_length is True or index in any_length:
            continue
        flat = operand.reshape(-1)
        for name, wrong in (
            ("short", flat[:-1]),
            ("long", np.append(flat, flat[:1])),
        ):
            others = list(operands)
            others[index] = wrong
            cases[f"operand {index} a number {name}"] = (
                others,
                parameters,
                length,
            )
    return cases


def too_many_rows(operands, parameters, *, result=4):
    """A step whose shape is far more than its operands have, and whose
    lengths in 32 bits come to theirs."""
    return {"far too many rows": (operands, parameters, result)}
