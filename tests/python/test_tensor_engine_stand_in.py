"""🎭 What is the stand-in tensor engine's alone: 🧵 its arithmetic in Python.

What every engine does, whatever carries the steps out, is the contract, and
its tests are test_tensor_engine_contract.py and
test_tensor_operations_contract.py. Here is what only `sp.TensorEngine` has:
its table of operations, which Python gives it; the operands it lends them; and
how it keeps time (docs/models/tensor-engine.md). A script stands in for the
card's CPU (card_with_an_engine.py).
"""

import pickle

import numpy as np
import pytest

import socpuppet as sp
from card_with_an_engine import (
    DONE,
    TENSORS,
    At,
    CardWithAnEngine,
    Step,
    refused,
)
from socpuppet.regs import tensor_descriptor
from socpuppet.tensor_operations import COPY
from tensor_engines import STAND_IN, EngineUnderContract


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
class TestAnEngineGivenNoTable:
    def test_refuses_every_step(self):
        assert result_of_one_step({}, COPY, [b"spam"], 4) is None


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
class TestAnEngineWhoseWayToTheMemoryIsTraced:
    def test_is_seen_to_read_its_operand(self):
        # An operand that is lent where it lies crosses no connection.
        card = CardWithAnEngine(STAND_IN, traced=True)
        tensor, other = At(TENSORS, 12), At(TENSORS + 0x100, 12)

        card.play(card.carry_out([Step(COPY, [tensor], other)]))

        assert (tensor.address, tensor.length) in [
            (record.address, len(record.data))
            for record in card.platform.trace
            if record.command == "read"
        ]


@pytest.mark.platform
class TestHowTheStandInKeepsTime:
    def test_a_list_takes_no_simulated_time(self):
        card = CardWithAnEngine(STAND_IN)
        tensor, other = At(TENSORS, 0x1_0000), At(TENSORS + 0x2_0000, 0x1_0000)

        def part():
            yield from card.start([Step(COPY, [tensor], other)] * 100)
            started = card.platform.time
            ended = yield from card.until_ended()
            return ended, card.platform.time - started

        assert card.play(part()) == (DONE, 0)

    def test_a_wait_sees_its_word_within_a_microsecond(self):
        card = CardWithAnEngine(STAND_IN)
        word, seen = At(TENSORS), At(TENSORS + 0x100)

        def part():
            yield from card.start(
                [Step(tensor_descriptor.OPERATION_WAIT, [word], seen, [1])]
            )
            yield sp.wait(sp.ns(300))
            yield sp.write32(word.address, 1)
            yield sp.wait(sp.us(1))
            return (yield from card.how_it_ended())

        assert card.play(part()) == DONE


def result_of_one_step(
    operations, operation, operands, result_length, parameters=(0, 0, 0, 0)
):
    """Builds a card whose engine has `operations`, runs one step of
    `operation` on `operands`, and returns its result, or None if the engine
    refused the step."""
    engine = EngineUnderContract(
        name="the stand-in, with a table of the test's",
        add=lambda platform: platform.add(
            "engine", sp.TensorEngine(operations=operations)
        ),
        operations=frozenset(operations),
    )
    answer = CardWithAnEngine(engine).answer(
        operation, operands, parameters, result_length
    )
    if answer.ended == refused():
        return None
    assert answer.ended == DONE
    return answer.result
