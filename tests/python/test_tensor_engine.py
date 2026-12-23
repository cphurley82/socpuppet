"""🎭 The tensor engine, with 🧵 its arithmetic in Python.

 script ─▶ bus ─┬─▶ memory    (the card's: the steps, and their tensors)
  (the  ▲       └─▶ engine    (its registers)
   CPU) └───────── engine     (its way into the memory)

A script stands in for the card's CPU: it writes a step into the memory,
tells the engine where it is, and reads the result back.
"""

import pickle
import struct

import numpy as np
import pytest

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.regs import tensor_descriptor, tensor_engine

MEMORY = 0x4000_0000
ENGINE = 0x1004_0000
#: Where the script puts the one step, and the tensors after it.
STEP = MEMORY
A = MEMORY + 0x1000
B = MEMORY + 0x2000
RESULT = MEMORY + 0x3000
C = MEMORY + 0x4000
#: Each word of a descriptor is 32 bits wide.
WORD = 4


@pytest.mark.platform
class TestWhenTheEngineRunsAStepWhoseOperationIsAPythonFunction:
    def test_the_result_is_what_the_function_returned(self):
        def reversed_operand(operands, parameters):
            return operands[0][::-1]

        result = result_of_one_step({7: reversed_operand}, 7, [b"spam"], 4)

        assert result == b"maps"

    def test_the_function_is_handed_the_steps_parameters(self):
        def parameters_as_bytes(operands, parameters):
            return bytes(parameters)

        result = result_of_one_step(
            {7: parameters_as_bytes}, 7, [], 4, parameters=(1, 2, 3, 4)
        )

        assert result == b"\x01\x02\x03\x04"

    def test_a_result_whose_elements_are_not_side_by_side_is_taken_in_order(
        self,
    ):
        # Every other float of an array: a view numpy makes without
        # copying, whose buffer is not one piece of memory.
        every_other = np.arange(8, dtype="<f4")[::2]

        result = result_of_one_step(
            {7: lambda *_: every_other}, 7, [], every_other.nbytes
        )

        assert result == every_other.tobytes()


@pytest.mark.platform
class TestWhenTheEngineHandsAPythonFunctionAStepsOperands:
    def test_each_is_a_read_only_view_of_the_operands_bytes(self):
        handed = []

        def looks_at_its_operands(operands, parameters):
            handed.extend(
                (type(operand), operand.readonly, bytes(operand))
                for operand in operands
            )
            return b"done"

        result_of_one_step({7: looks_at_its_operands}, 7, [b"spam", b"eggs"], 4)

        assert handed == [
            (memoryview, True, b"spam"),
            (memoryview, True, b"eggs"),
        ]

    def test_one_of_no_bytes_is_a_view_of_none(self):
        handed = []

        def looks_at_its_operand(operands, parameters):
            handed.append(bytes(operands[0]))
            return b"done"

        result_of_one_step({7: looks_at_its_operand}, 7, [b""], 4)

        assert handed == [b""]

    @pytest.mark.parametrize(
        "kept_of",
        [
            pytest.param(lambda operand: operand, id="the operand"),
            pytest.param(lambda operand: operand[1:], id="a part of it"),
            pytest.param(
                lambda operand: np.frombuffer(operand, dtype=np.uint8),
                id="a numpy array of its bytes",
            ),
            pytest.param(pickle.PickleBuffer, id="a buffer of it"),
        ],
    )
    def test_a_function_that_keeps_one_past_its_return_is_told_to_keep_a_copy(
        self, kept_of
    ):
        kept = []

        def keeps_of_its_operand(operands, parameters):
            kept.append(kept_of(operands[0]))
            return b"done"

        with pytest.raises(
            BufferError, match=r"Operation 7 kept .*Keep a copy"
        ):
            result_of_one_step({7: keeps_of_its_operand}, 7, [b"spam"], 4)

    def test_one_that_a_function_kept_can_no_longer_be_read(self):
        kept = []

        def keeps_its_operand(operands, parameters):
            kept.append(operands[0])
            return b"done"

        with pytest.raises(BufferError):
            result_of_one_step({7: keeps_its_operand}, 7, [b"spam"], 4)

        with pytest.raises(ValueError, match="released"):
            bytes(kept[0])

    def test_one_kept_by_a_function_that_raised_can_no_longer_be_read(self):
        kept = []

        def keeps_its_operand_and_raises(operands, parameters):
            kept.append(operands[0])
            raise ZeroDivisionError("spam")

        with pytest.raises(ZeroDivisionError):
            result_of_one_step(
                {7: keeps_its_operand_and_raises}, 7, [b"spam"], 4
            )

        with pytest.raises(ValueError, match="released"):
            bytes(kept[0])


class TestATableOfOperations:
    def test_whose_key_is_not_a_number_is_refused_and_told_why(self):
        with pytest.raises(ValueError, match=r"'relu'.*a number"):
            sp.TensorEngine(operations={"relu": lambda *_: b""})

    def test_whose_key_is_more_than_32_bits_is_refused(self):
        with pytest.raises(ValueError, match=r"0x100000000.*32 bits"):
            sp.TensorEngine(operations={1 << 32: lambda *_: b""})

    @pytest.mark.parametrize(
        "number",
        [
            tensor_descriptor.OPERATION_ATOMIC_ADD,
            tensor_descriptor.OPERATION_COMPARE_AND_SWAP,
            tensor_descriptor.OPERATION_WAIT,
        ],
    )
    def test_with_a_number_of_the_engines_own_is_refused(self, number):
        with pytest.raises(ValueError, match=rf"{number:#x}.*engine's own"):
            sp.TensorEngine(operations={number: lambda *_: b""})

    def test_whose_operation_cannot_be_called_is_refused_and_told_why(self):
        with pytest.raises(ValueError, match=r"Operation 7 .*callable"):
            sp.TensorEngine(operations={7: b"spam"})


@pytest.mark.platform
class TestWhenAStepNamesAnOperationTheTableHasNot:
    def test_the_engine_says_it_failed(self):
        result = result_of_one_step({7: lambda *_: b"eggs"}, 8, [b"spam"], 4)

        assert result is None


@pytest.mark.platform
class TestWhenAnOperationAnswersNone:
    def test_the_engine_says_the_step_failed(self):
        result = result_of_one_step({7: lambda *_: None}, 7, [b"spam"], 4)

        assert result is None


@pytest.mark.platform
class TestWhenAnOperationRaises:
    def test_the_run_stops_with_its_exception(self):
        def broken(operands, parameters):
            raise ZeroDivisionError("spam")

        with pytest.raises(ZeroDivisionError, match="spam"):
            result_of_one_step({7: broken}, 7, [b"spam"], 4)


@pytest.mark.platform
class TestWhenTheEngineHasTheStandardOperations:
    def test_a_matrix_multiply_is_numpys(self):
        a = np.arange(6, dtype=np.float32).reshape(2, 3)
        b = np.arange(12, dtype=np.float32).reshape(3, 4) - 5

        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.MATMUL,
            [a.tobytes(), b.tobytes()],
            (a @ b).nbytes,
            parameters=(2, 3, 4, 0),
        )

        assert result == (a @ b).tobytes()

    def test_a_matrix_multiply_of_shapes_its_operands_are_not_fails(self):
        # Two numbers, and parameters that say a 2 by 3 times a 3 by 4.
        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.MATMUL,
            [floats(1, 2), floats(3, 4)],
            2 * 4 * 4,
            parameters=(2, 3, 4, 0),
        )

        assert result is None

    def test_adding_a_row_adds_it_to_every_row(self):
        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.ADD,
            [floats(1, 2, 3, 4), floats(10, 20)],
            len(floats(1, 2, 3, 4)),
            parameters=(2, 2, 0, 0),
        )

        assert result == floats(11, 22, 13, 24)

    def test_relu_makes_every_number_below_0_a_0(self):
        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.RELU,
            [floats(-1.5, 0, 2.5)],
            len(floats(-1.5, 0, 2.5)),
        )

        assert result == floats(0, 0, 2.5)

    def test_a_copy_is_its_operand(self):
        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.COPY,
            [floats(-1.5, 0, 2.5)],
            len(floats(-1.5, 0, 2.5)),
        )

        assert result == floats(-1.5, 0, 2.5)

    def test_a_gather_takes_the_tables_rows_its_indices_name(self):
        table = floats(1, 2, 3, 4, 5, 6)  # three rows of two

        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.GATHER,
            [table, indices(2, 0, 2)],
            len(floats(5, 6, 1, 2, 5, 6)),
            parameters=(3, 2, 0, 0),
        )

        assert result == floats(5, 6, 1, 2, 5, 6)

    def test_a_gather_of_an_index_past_the_tables_rows_fails(self):
        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.GATHER,
            [floats(1, 2, 3, 4, 5, 6), indices(3)],
            len(floats(1, 2)),
            parameters=(3, 2, 0, 0),
        )

        assert result is None

    def test_rms_norm_divides_each_row_by_its_root_mean_square_and_scales_it(
        self,
    ):
        # 3 and 4: their mean square is 12.5.
        rms = np.sqrt(12.5)

        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.RMS_NORM,
            [floats(3, 4, 4, 3), floats(1, 10)],
            len(floats(3, 4, 4, 3)),
            parameters=(2, 2, 0, 0),
        )

        assert as_floats(result) == pytest.approx(
            [3 / rms, 40 / rms, 4 / rms, 30 / rms], rel=1e-5
        )

    def test_attention_with_nothing_to_tell_positions_apart_averages_the_values(
        self,
    ):
        # Every query is zeros, so every position a query may look at
        # scores the same: its output is the mean of their values. One
        # head of one number, three positions.
        queries = keys = floats(0, 0, 0)

        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.ATTENTION,
            [queries, keys, floats(3, 6, 9)],
            len(floats(0, 0, 0)),
            parameters=(3, 1, 1, 0),
        )

        assert as_floats(result) == pytest.approx([3, 4.5, 6])

    def test_attention_has_each_head_score_with_its_own_part_of_the_queries(
        self,
    ):
        # Two positions, two heads of one number each. Head 0's queries
        # and keys are zeros, so position 1 averages head 0's values; head
        # 1's query at position 1 favours key 0 so much that it takes head
        # 1's value at position 0.
        queries = floats(0, 0, 0, 100)
        keys = floats(0, 1, 0, -1)
        values = floats(2, 20, 4, 40)

        result = result_of_one_step(
            tensor_operations.OPERATIONS,
            tensor_operations.ATTENTION,
            [queries, keys, values],
            len(values),
            parameters=(2, 2, 1, 0),
        )

        assert as_floats(result) == pytest.approx([2, 20, 3, 20])


def result_of_one_step(
    operations, operation, operands, result_length, parameters=(0, 0, 0, 0)
):
    """Builds a card with an engine with `operations`, runs one step of
    `operation` on `operands`, and returns its result, or None if the
    engine said the step failed."""
    results = []

    def script():
        results.append(
            (
                yield from run_one_step(
                    operation, operands, result_length, parameters
                )
            )
        )

    card_with_an_engine(script, operations).run()
    (result,) = results
    return result


def card_with_an_engine(script, operations):
    """The card's memory and its tensor engine, with a script in the CPU's
    place. Built."""
    platform = sp.Platform()
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script))
    bus = platform.add("bus", sp.Router())
    memory = platform.add("memory", sp.Memory(size=0x1_0000))
    engine = platform.add("engine", sp.TensorEngine(operations=operations))
    platform.connect(cpu.socket, bus.target)
    bus.map(memory.socket, base=MEMORY)
    bus.map(engine.cpu, base=ENGINE)
    platform.connect(engine.local, bus.add_input())
    platform.build()
    return platform


def run_one_step(operation, operands, result_length, parameters):
    """Steps that put `operands` at A, B and C, run one step of `operation`
    on them, and return its result, or None if the engine said it failed."""
    at = (A, B, C)
    for address, operand in zip(at, operands, strict=False):
        yield sp.write(address, operand)
    words = {
        tensor_descriptor.OPERATION: operation,
        tensor_descriptor.OPERANDS: len(operands),
        tensor_descriptor.RESULT_ADDRESS: RESULT,
        tensor_descriptor.RESULT_LENGTH: result_length,
    }
    for index, operand in enumerate(operands):
        words[tensor_descriptor.OPERAND_ADDRESS + WORD * index] = at[index]
        words[tensor_descriptor.OPERAND_LENGTH + WORD * index] = len(operand)
    for index, parameter in enumerate(parameters):
        words[tensor_descriptor.PARAMETER + WORD * index] = parameter
    for offset, value in words.items():
        yield sp.write32(STEP + offset, value)
    yield sp.write32(ENGINE + tensor_engine.LIST_ADDRESS, STEP)
    yield sp.write32(ENGINE + tensor_engine.LIST_LENGTH, 1)
    yield sp.write32(ENGINE + tensor_engine.COMMAND, tensor_engine.COMMAND_RUN)
    while (status := (yield sp.read32(ENGINE + tensor_engine.STATUS))) & (
        tensor_engine.STATUS_BUSY
    ):
        pass
    if status & tensor_engine.STATUS_ERROR:
        return None
    return (yield sp.read(RESULT, result_length))


def floats(*values):
    """Numbers as 32-bit floats, one after the other."""
    return struct.pack(f"<{len(values)}f", *values)


def indices(*values):
    """Numbers as 32-bit integers, one after the other."""
    return struct.pack(f"<{len(values)}i", *values)


def as_floats(data):
    """The 32-bit floats in `data`, as a list."""
    return list(np.frombuffer(data, dtype="<f4"))
