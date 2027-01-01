"""🎭 What is the stand-in tensor engine's alone: 🧵 its arithmetic in Python.

What every engine does, whatever carries the steps out, is the contract, and
its tests are test_tensor_engine_contract.py and
test_tensor_operations_contract.py. Here is what only `sp.TensorEngine` has:
its table of operations, which Python gives it; the operands it lends them; and
how it keeps time (docs/models/tensor-engine.md). A script stands in for the
card's CPU (card_with_an_engine.py).
"""

import itertools
import pickle

import numpy as np
import pytest

import socpuppet as sp
from card_with_an_engine import (
    DONE,
    LIST,
    STILL_BUSY,
    TENSORS,
    At,
    CardWithAnEngine,
    Step,
    refused,
    reset_it_alone,
)
from card_with_engines import CardWithEngines
from socpuppet.regs import tensor_descriptor, tensor_engine
from socpuppet.tensor_operations import COPY, OPERATIONS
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


#: What a register reads as whose engine talks nonsense.
ALL_ONES = 0xFFFF_FFFF
#: Where the tensors of these are: each a word.
SPAM, EGGS = At(TENSORS), At(TENSORS + 0x100)

HUNG, DEAF, TRAPPED, NONSENSE = sp.EngineFailure


def every_failure(test):
    """Runs a test for each way that an engine can fail."""
    return pytest.mark.parametrize(
        "failure", sp.EngineFailure, ids=lambda failure: failure.name
    )(test)


def card_whose_engine_fails(failure):
    """A card with an operation 7 that has its engine fail."""
    return CardWithAnEngine(
        stand_in_with({COPY: OPERATIONS[COPY], 7: lambda *_: failure})
    )


def its_engine_fails(card):
    """The CPU's part that has it fail, at step 1 of a list of three. A word
    of ones is in the place of the first step's result, SPAM, and of the
    others', EGGS."""
    yield sp.write(SPAM.address, b"\xff" * SPAM.length)
    yield sp.write(EGGS.address, b"\xff" * EGGS.length)
    yield from card.start(
        [
            Step(COPY, [At(TENSORS + 0x200)], SPAM),
            Step(7, [SPAM], EGGS),
            Step(COPY, [SPAM], EGGS),
        ]
    )
    yield sp.wait(sp.us(1))


def looks(card, times=30):
    """What PROGRESS says, every 10 ms."""
    found = []
    for _ in range(times):
        found.append(card.play(card.read(tensor_engine.PROGRESS)))
        card.platform.run(sp.ms(10))
    return found


@pytest.mark.platform
class TestWhenAnOperationHasTheEngineFail:
    @every_failure
    def test_the_step_writes_nothing_and_no_other_is_begun(self, failure):
        card = card_whose_engine_fails(failure)

        def part():
            yield from its_engine_fails(card)
            return (
                (yield sp.read(SPAM.address, 4)),
                (yield sp.read(EGGS.address, 4)),
            )

        assert card.play(part()) == (bytes(4), b"\xff" * 4)

    def test_one_that_hangs_is_busy_and_shows_no_sign_of_life(self):
        card = card_whose_engine_fails(HUNG)
        card.play(its_engine_fails(card))

        assert set(looks(card)) == {1}
        assert card.play(card.how_it_ended()) == STILL_BUSY

    def test_one_that_is_deaf_is_busy_and_shows_that_it_is_alive(self):
        card = card_whose_engine_fails(DEAF)
        card.play(its_engine_fails(card))

        seen = looks(card)

        assert all(a != b for a, b in itertools.pairwise(seen))
        assert card.play(card.how_it_ended()) == STILL_BUSY

    @pytest.mark.parametrize(
        "failure", [HUNG, DEAF], ids=lambda failure: failure.name
    )
    def test_one_that_hangs_or_is_deaf_does_not_heed_an_abort(self, failure):
        card = card_whose_engine_fails(failure)

        def part():
            yield from its_engine_fails(card)
            yield from card.abort()
            yield from card.a_while()
            return (yield from card.how_it_ended())

        assert card.play(part()) == STILL_BUSY

    def test_one_that_traps_says_so_and_at_which_step(self):
        card = card_whose_engine_fails(TRAPPED)

        def part():
            yield from its_engine_fails(card)
            return (yield from card.how_it_ended())

        assert card.play(part()) == refused(tensor_engine.FAULT_TRAPPED, at=1)

    def test_one_that_talks_nonsense_says_what_cannot_be(self):
        card = card_whose_engine_fails(NONSENSE)

        def part():
            yield from its_engine_fails(card)
            # Nor does it take back what it said.
            yield from card.write(tensor_engine.STATUS, ALL_ONES)
            return (
                (yield from card.how_it_ended()),
                (yield from card.read(tensor_engine.PROGRESS)),
            )

        all_at_once = (
            tensor_engine.STATUS_BUSY
            | tensor_engine.STATUS_DONE
            | tensor_engine.STATUS_ERROR
        )
        assert card.play(part()) == (
            (all_at_once, ALL_ONES, ALL_ONES),
            ALL_ONES,
        )

    @pytest.mark.parametrize(
        ("failure", "interrupts"),
        [(HUNG, False), (DEAF, False), (TRAPPED, True), (NONSENSE, True)],
        ids=lambda value: getattr(value, "name", ""),
    )
    def test_only_one_that_says_its_list_is_over_interrupts(
        self, failure, interrupts
    ):
        card = card_whose_engine_fails(failure)

        def part():
            yield from card.write(
                tensor_engine.INTERRUPT_ENABLE,
                tensor_engine.INTERRUPT_ENABLE_ERROR,
            )
            yield from its_engine_fails(card)
            return (yield from card.is_interrupted())

        assert card.play(part()) == interrupts

    def test_one_that_talks_nonsense_does_not_stop_interrupting(self):
        card = card_whose_engine_fails(NONSENSE)

        def part():
            yield from card.write(
                tensor_engine.INTERRUPT_ENABLE,
                tensor_engine.INTERRUPT_ENABLE_ERROR,
            )
            yield from its_engine_fails(card)
            yield from card.write(tensor_engine.STATUS, ALL_ONES)
            return (yield from card.is_interrupted())

        assert card.play(part())

    @every_failure
    def test_it_takes_no_other_list(self, failure):
        card = card_whose_engine_fails(failure)

        def part():
            yield from its_engine_fails(card)
            # What the firmware does with a list that has ended.
            yield from card.write(tensor_engine.STATUS, ALL_ONES)
            yield from card.start([Step(COPY, [SPAM], EGGS)])

        with pytest.raises(sp.BusError):
            card.play(part())

    @every_failure
    @pytest.mark.parametrize("whose", ["its own", "the card's"])
    def test_a_reset_mends_it(self, failure, whose):
        card = card_whose_engine_fails(failure)

        def part():
            yield from its_engine_fails(card)
            if whose == "its own":
                yield from reset_it_alone(card)
            else:
                yield from card.reset()
            said = yield from card.how_it_ended()
            yield sp.write(SPAM.address, b"spam")
            ended = yield from card.carry_out([Step(COPY, [SPAM], EGGS)])
            return said, ended, (yield sp.read(EGGS.address, 4))

        assert card.play(part()) == ((0, 0, 0), DONE, b"spam")

    @every_failure
    def test_the_cards_other_engines_work_on(self, failure):
        card = CardWithEngines(
            2, operations={COPY: OPERATIONS[COPY], 7: lambda *_: failure}
        )
        other = card.of(1)

        def part():
            yield from its_engine_fails(card)
            yield sp.write(SPAM.address, b"spam")
            ended = yield from other.carry_out(
                [Step(COPY, [SPAM], EGGS)], at=LIST + 0x1000
            )
            return ended, (yield sp.read(EGGS.address, 4))

        assert card.play(part()) == (DONE, b"spam")


def poke(address, value):
    """The CPU's part that writes a word."""
    yield sp.write32(address, value)


def broken_card():
    """A card whose engine is broken, and that engine."""
    card = CardWithAnEngine(STAND_IN)
    card.placed_engine.broken = True
    return card, card.placed_engine


@pytest.mark.platform
class TestAnEngineThatIsBroken:
    def test_is_only_so_once_it_is_said_to_be(self):
        card = CardWithAnEngine(STAND_IN)
        before = card.placed_engine.broken

        card.placed_engine.broken = True

        assert (before, card.placed_engine.broken) == (False, True)

    @pytest.mark.parametrize(
        "steps", [[], [Step(COPY, [SPAM], EGGS)]], ids=["empty", "one step"]
    )
    def test_hangs_with_whatever_list_it_is_given(self, steps):
        card, _ = broken_card()
        card.play(card.start(steps))

        assert set(looks(card)) == {0}
        assert card.play(card.how_it_ended()) == STILL_BUSY

    @pytest.mark.parametrize("whose", ["its own", "the card's"])
    def test_is_not_mended_by_a_reset(self, whose):
        card, _ = broken_card()

        def part():
            yield from card.start([])
            if whose == "its own":
                yield from reset_it_alone(card)
            else:
                yield from card.reset()
            said = yield from card.how_it_ended()
            yield from card.start([])
            yield from card.a_while()
            return said, (yield from card.how_it_ended())

        assert card.play(part()) == ((0, 0, 0), STILL_BUSY)

    def test_once_mended_is_well_after_a_reset(self):
        card, engine = broken_card()
        card.play(card.start([]))

        engine.broken = False
        card.play(reset_it_alone(card))

        assert card.play(card.carry_out([Step(COPY, [SPAM], EGGS)])) == DONE

    def test_ends_the_list_that_it_was_on_when_it_broke(self):
        card = CardWithAnEngine(STAND_IN)
        wait = Step(tensor_descriptor.OPERATION_WAIT, [SPAM], EGGS, [1])

        def part():
            yield sp.write32(SPAM.address, 0)
            yield from card.start([wait])

        card.play(part())
        card.placed_engine.broken = True
        card.play(poke(SPAM.address, 1))

        assert card.play(card.until_ended()) == DONE

    def test_is_one_of_a_card_whose_others_are_well(self):
        card = CardWithEngines(2)
        card.card.engines[0].broken = True
        copy = [Step(COPY, [SPAM], EGGS)]

        def part():
            yield from card.start(copy)
            well = yield from card.of(1).carry_out(copy, at=LIST + 0x1000)
            return well, (yield from card.how_it_ended())

        assert card.play(part()) == (DONE, STILL_BUSY)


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


def stand_in_with(operations):
    """The stand-in, with a table of the test's."""
    return EngineUnderContract(
        name="the stand-in, with a table of the test's",
        add=lambda platform, name: platform.add(
            name, sp.TensorEngine(operations=operations)
        ),
        operations=frozenset(operations),
    )


def result_of_one_step(
    operations, operation, operands, result_length, parameters=(0, 0, 0, 0)
):
    """Builds a card whose engine has `operations`, runs one step of
    `operation` on `operands`, and returns its result, or None if the engine
    refused the step."""
    answer = CardWithAnEngine(stand_in_with(operations)).answer(
        operation, operands, parameters, result_length
    )
    if answer.ended == refused():
        return None
    assert answer.ended == DONE
    return answer.result
