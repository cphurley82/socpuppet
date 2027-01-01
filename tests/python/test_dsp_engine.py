"""What is the DSP engine's own, beside the contract it shares.

That it is a tensor engine, register by register and operation by operation,
is test_tensor_engine_contract.py's and test_tensor_operations_contract.py's
to say. Here is what those cannot ask of every engine: the memory it is
given, the firmware it is loaded with, and a list that takes the core time
(docs/models/dsp-engine.md).
"""

import itertools
import math
import re
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

import socpuppet as sp
from card_with_an_engine import (
    DONE,
    ENGINE_BASE,
    LIST,
    MEMORY_BASE,
    MEMORY_SIZE,
    NOWHERE,
    RESET_HELD,
    TENSORS,
    At,
    CardWithAnEngine,
    Step,
    refused,
    reset_it_alone,
)
from socpuppet.regs import dsp_engine_mailbox, tensor_engine
from socpuppet.tensor_operations import (
    ADD,
    BATCH_MATMUL,
    CACHED_ATTENTION,
    CONCATENATE,
    COPY,
    GATHER,
    INTEGER,
    INTEGER_ADD,
    LINEAR,
    MATMUL,
    MEAN,
    REARRANGE,
    RELU,
    RMS_NORM,
    RMS_NORM_EPSILON,
    SCATTER,
    SELECT,
    SOFTMAX,
    UNARY,
    UNARY_NEGATE,
    UNARY_SIGMOID,
)
from tensor_engines import DSP_ENGINE, why_there_is_no_dsp_engine

pytestmark = pytest.mark.platform

A, B, C = (At(TENSORS + 0x100 * place) for place in range(3))
SPAM, EGGS = 0x5A5A_1975, 0x0BAD_C0DE

#: Copies that take the core a millisecond or so in all.
LARGE = 0x1_0000
LONG_LIST = [
    Step(COPY, [At(TENSORS, LARGE)], At(TENSORS + LARGE, LARGE))
] * 1000


@pytest.fixture(autouse=True)
def _only_where_there_is_one():
    missing = why_there_is_no_dsp_engine()
    if missing is not None:
        pytest.skip(missing)


def a_card(**changes):
    """A card with a DSP engine, but for `changes` as the contract has it."""
    return CardWithAnEngine(replace(DSP_ENGINE, **changes))


def given(base, size):
    """How to add an engine that is given that memory, whatever there is."""
    return lambda platform, name: platform.add(
        name, sp.DspEngine(memory_base=base, memory_size=size)
    )


def with_more_memory(base, size, add):
    """How to `add` an engine to a card with that memory as well."""

    def add_both(platform, name):
        more = platform.add("more", sp.Memory(size=size))
        platform.port("bus.target").placed.map(more.socket, base=base)
        return add(platform, name)

    return add_both


def with_no_quantum(add):
    """How to `add` an engine to a card no part of which runs ahead of the
    rest."""

    def add_it(platform, name):
        platform.quantum = 0
        return add(platform, name)

    return add_it


def the_engines(name):
    """An address of the engine's own, as the build has it."""
    cmake = Path(__file__).parents[2] / "cmake" / "DspFirmware.cmake"
    found = re.search(
        rf"set\(SOCPUPPET_DSP_ENGINE_{name} (0x\w+)\)", cmake.read_text()
    )
    assert found, f"{cmake} does not say where the engine's {name} is."
    return int(found[1], 16)


#: Where the card's memory may start: past all that is the engine's own.
FIRST_OF_THE_CARDS = 0x0400_0000


class TestTheMemoryAnEngineIsGiven:
    def test_is_all_that_a_step_may_name(self):
        # There is more, and the engine leaves it alone.
        card = a_card(add=given(MEMORY_BASE, MEMORY_SIZE // 2))
        last = MEMORY_BASE + MEMORY_SIZE // 2 - 4

        def part():
            yield sp.write32(A.address, SPAM)
            yield sp.write32(last + 4, EGGS)
            within = yield from card.carry_out([Step(COPY, [A], At(last))])
            past = yield from card.carry_out([Step(COPY, [A], At(last + 4))])
            return within, past, (yield sp.read32(last + 4))

        assert card.play(part()) == (DONE, refused(), EGGS)

    def test_does_not_let_a_tensor_begin_before_it(self):
        # Of the table, the row that is picked is the engine's to read, and
        # the row before it is not.
        base = MEMORY_BASE + MEMORY_SIZE // 2
        card = a_card(add=given(base, MEMORY_SIZE // 2))
        table, pick, row = At(base - 0x100, 0x200), base + 0x200, base + 0x300

        def part():
            yield sp.write32(pick, 1)
            return (
                yield from card.carry_out(
                    [
                        Step(
                            GATHER,
                            [table, At(pick)],
                            At(row, 0x100),
                            [2, 0x40],
                        )
                    ],
                    at=base + 0x1000,
                )
            )

        assert card.play(part()) == refused()

    @pytest.mark.parametrize(
        ("length", "ended", "written"),
        [
            pytest.param(0x100, DONE, SPAM, id="to its end"),
            # Not a word of it, up to the end either.
            pytest.param(0x200, refused(), 0, id="past its end"),
        ],
    )
    def test_may_end_at_4_gib(self, length, ended, written):
        base, size = 0xFFFF_0000, 0x1_0000
        card = a_card(add=with_more_memory(base, size, given(base, size)))
        last = base + size - 0x100
        operand = At(base + 0x1000, length)

        def part():
            yield sp.write32(operand.address, SPAM)
            how = yield from card.carry_out(
                [Step(COPY, [operand], At(last, length))], at=base
            )
            return how, (yield sp.read32(last))

        assert card.play(part()) == (ended, written)

    def test_may_be_the_rest_of_one_that_begins_at_the_engines_own(self):
        # ⚠️ A memory hands out a pointer to all of its bytes, and the core
        # is to have its own program and mailbox at some of the addresses.
        first = FIRST_OF_THE_CARDS
        card = a_card(add=with_more_memory(0, 2 * first, given(first, first)))
        operand, result = At(first + 0x1000), At(first + 0x2000)
        lists = first + 0x4000

        def part():
            yield sp.write32(operand.address, SPAM)
            for _ in range(3):
                ended = yield from card.carry_out(
                    [Step(COPY, [operand], result)], at=lists
                )
            return ended, (yield sp.read32(result.address))

        assert card.play(part()) == (DONE, SPAM)

    @pytest.mark.parametrize(
        ("skipped", "size"),
        [
            pytest.param(0x1000, 0x1000, id="one page"),
            pytest.param(0x3000, 0xF_A000, id="pages of every size"),
        ],
    )
    def test_may_be_any_whole_pages(self, skipped, size):
        base = MEMORY_BASE + skipped
        card = a_card(add=given(base, size))
        last = base + size - 4

        def part():
            yield sp.write32(base + 0x200, SPAM)
            ended = yield from card.carry_out(
                [Step(COPY, [At(base + 0x200)], At(last))], at=base
            )
            return ended, (yield sp.read32(last))

        assert card.play(part()) == (DONE, SPAM)

    @pytest.mark.parametrize(
        ("base", "size"),
        [
            pytest.param(0x03FF_F000, 0x2000, id="where the engine's own is"),
            pytest.param(0xFFFF_F000, 0x2000, id="past 4 GiB"),
            pytest.param(0x4000_0800, 0x1000, id="from inside a page"),
            pytest.param(0x4000_0000, 0x1800, id="to inside a page"),
            pytest.param(0x4000_0000, 0, id="none"),
        ],
    )
    def test_is_refused_where_the_core_could_not_reach_it(self, base, size):
        with pytest.raises(ValueError, match="cannot be given"):
            a_card(add=given(base, size))


class TestFirmware:
    def test_that_was_linked_for_elsewhere_is_refused(self, tmp_path):
        elsewhere = firmware_that_starts_at(0x1000, tmp_path)

        with pytest.raises(ValueError, match="no firmware for a dsp_engine"):
            a_card(load=lambda _, engine: engine.load_firmware(elsewhere))

    def test_that_is_too_long_is_refused(self, tmp_path):
        end = the_engines("PROGRAM") + the_engines("PROGRAM_SIZE")
        too_long = firmware_whose_first_part_is_at(end - 16, tmp_path)

        with pytest.raises(ValueError, match="no firmware for a dsp_engine"):
            a_card(load=lambda _, engine: engine.load_firmware(too_long))

    def test_that_is_loaded_late_finds_the_list_that_was_waiting(self):
        card = a_card(load=lambda _, engine: None)

        def without_it():
            yield sp.write32(A.address, SPAM)
            yield from card.start([Step(COPY, [A], B)])
            yield from card.a_while()
            return (yield from card.read(tensor_engine.STATUS))

        def with_it():
            ended = yield from card.until_ended()
            return ended, (yield sp.read32(B.address))

        assert card.play(without_it()) == tensor_engine.STATUS_BUSY
        card.placed_engine.load_firmware()
        assert card.play(with_it()) == (DONE, SPAM)

    def test_that_is_not_there_is_refused_by_its_name(self, tmp_path):
        with pytest.raises(FileNotFoundError, match=r"spam\.elf"):
            a_card(
                load=lambda _, engine: engine.load_firmware(
                    tmp_path / "spam.elf"
                )
            )


def firmware_that_starts_at(address, directory):
    """The engine's firmware, but for where its ELF file says it starts."""
    return _patched_firmware(lambda image: 24, address, directory)


def firmware_whose_first_part_is_at(address, directory):
    """The same, but for where its first segment is to go: what the first of
    the file's program headers says."""
    return _patched_firmware(
        lambda image: int.from_bytes(image[28:32], "little") + 12,
        address,
        directory,
    )


def _patched_firmware(where, word, directory):
    from socpuppet import _core

    image = bytearray(Path(_core.dsp_engine_firmware).read_bytes())
    at = where(image)
    image[at : at + 4] = word.to_bytes(4, "little")
    patched = directory / "patched.elf"
    patched.write_bytes(image)
    return patched


def _load_the_firmware_with_accidents(_, engine):
    from socpuppet import _core

    engine.load_firmware(
        Path(_core.dsp_engine_firmware).with_name(
            "dsp_engine_with_accidents.elf"
        )
    )


#: The operations that go wrong, as tests/cpp/dsp/accidents.c numbers them.
STORE, LOAD, CALL, LOOP = 0x1000, 0x1001, 0x1002, 0x1003


class TestFirmwareThatGoesWhereItMayNot:
    """⚠️ What the MMU is for: a DSP core's bus says nothing of a store that
    nobody answered, and one to somebody else's registers does its harm."""

    @pytest.fixture
    def card(self):
        return a_card(load=_load_the_firmware_with_accidents)

    @staticmethod
    def around(accident, address):
        """A list with that accident between two copies."""
        return [
            Step(COPY, [A], B),
            Step(accident, [], C, [address]),
            Step(COPY, [A], C),
        ]

    def test_does_as_it_is_told_where_it_may(self, card):
        # So that a refusal below is of the address, and not of the step.
        def part():
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out(
                [
                    Step(LOAD, [], C, [A.address]),
                    Step(STORE, [], C, [A.address]),
                ]
            )
            return ended, (yield sp.read32(A.address))

        assert card.play(part()) == (DONE, 0)

    @pytest.mark.parametrize(
        ("accident", "address"),
        [
            pytest.param(STORE, 0, id="a store through no pointer"),
            pytest.param(STORE, NOWHERE, id="a store past the memory"),
            pytest.param(
                STORE,
                ENGINE_BASE + tensor_engine.LIST_LENGTH,
                id="a store to the card's own registers",
            ),
            pytest.param(LOAD, NOWHERE, id="a load from past the memory"),
            pytest.param(CALL, NOWHERE, id="a call past the memory"),
        ],
    )
    def test_fails_the_step_and_the_cpu_reads_which(
        self, card, accident, address
    ):
        steps = self.around(accident, address)

        def part():
            yield sp.write32(A.address, SPAM)
            yield sp.write32(C.address, EGGS)
            ended = yield from card.carry_out(steps)
            length = yield from card.read(tensor_engine.LIST_LENGTH)
            return (
                ended,
                length,
                (yield sp.read32(B.address)),
                (yield sp.read32(C.address)),
            )

        assert card.play(part()) == (
            refused(at=1),
            len(steps),
            SPAM,
            EGGS,
        )

    def test_reaches_nothing_of_the_cards_past_its_mailbox(self):
        # The page the mailbox is in is mapped, and the mailbox does not
        # fill it.
        past_the_mailbox = the_engines("MAILBOX") + dsp_engine_mailbox.SIZE
        card = CardWithAnEngine(
            replace(DSP_ENGINE, load=_load_the_firmware_with_accidents),
            traced=True,
        )

        # The core is not told that nothing took it, so the step is done.
        ended = card.play(card.carry_out(self.around(STORE, past_the_mailbox)))

        assert ended == DONE
        reached = {record.address for record in card.platform.trace}
        assert A.address in reached
        assert past_the_mailbox not in reached

    def test_carries_the_next_list_out(self, card):
        def part():
            yield from card.carry_out(self.around(STORE, NOWHERE))
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return ended, (yield sp.read32(B.address))

        assert card.play(part()) == (DONE, SPAM)


#: Enough numbers, or rows, for a loop that takes over 10 ms: for most, for
#: one that is quick about each, and for one that is slow. The quickest of
#: all takes as many as a tensor may have.
MANY = 4 * 1024 * 1024
MANY_MORE = 8 * MANY
SLOW_ROWS = MANY // 8
LONGEST = 64 * 1024 * 1024


class TestALongStep:
    """Each loop of the firmware that can be long, made so: of as many
    numbers as it takes, or of as many rows of one number."""

    @pytest.mark.parametrize(
        ("operation", "operands", "result", "parameters"),
        [
            pytest.param(operation, operands, result, parameters, id=name)
            for name, operation, operands, result, parameters in [
                ("GATHER", GATHER, [1, MANY], MANY, [1, 1]),
                ("SCATTER", SCATTER, [1, MANY, MANY], 1, [1, 1]),
                (
                    "CONCATENATE",
                    CONCATENATE,
                    [MANY, MANY],
                    2 * MANY,
                    [MANY, 1, 1],
                ),
                ("REARRANGE", REARRANGE, [1, 3], MANY, [1]),
                ("SELECT", SELECT, [MANY, 1, 1], MANY, [1, MANY]),
                ("SELECT rows", SELECT, [MANY, 1, 1], MANY, [MANY, 1]),
                ("INTEGER", INTEGER, [MANY, 1], MANY, [MANY, INTEGER_ADD]),
                ("UNARY", UNARY, [MANY], MANY, [UNARY_SIGMOID]),
                ("RELU", RELU, [MANY_MORE], MANY_MORE, []),
                ("ADD", ADD, [MANY_MORE, MANY_MORE], MANY_MORE, [1, MANY_MORE]),
                ("ADD rows", ADD, [SLOW_ROWS, 1], SLOW_ROWS, [SLOW_ROWS, 1]),
                ("MEAN", MEAN, [LONGEST], 1, [1, LONGEST]),
                ("MEAN rows", MEAN, [SLOW_ROWS], SLOW_ROWS, [SLOW_ROWS, 1]),
                (
                    "RMS_NORM",
                    RMS_NORM,
                    [MANY_MORE, MANY_MORE],
                    MANY_MORE,
                    [1, MANY_MORE],
                ),
                (
                    "RMS_NORM rows",
                    RMS_NORM,
                    [SLOW_ROWS, 1],
                    SLOW_ROWS,
                    [SLOW_ROWS, 1],
                ),
                ("SOFTMAX", SOFTMAX, [MANY], MANY, [1, MANY]),
                (
                    "SOFTMAX rows",
                    SOFTMAX,
                    [SLOW_ROWS],
                    SLOW_ROWS,
                    [SLOW_ROWS, 1],
                ),
                ("MATMUL", MATMUL, [MANY, MANY], 1, [1, MANY, 1]),
                (
                    "MATMUL columns",
                    MATMUL,
                    [1, MANY_MORE],
                    MANY_MORE,
                    [1, 1, MANY_MORE],
                ),
                (
                    "LINEAR",
                    LINEAR,
                    [1, SLOW_ROWS],
                    SLOW_ROWS,
                    [1, 1, SLOW_ROWS],
                ),
                (
                    "BATCH_MATMUL",
                    BATCH_MATMUL,
                    [SLOW_ROWS, SLOW_ROWS],
                    SLOW_ROWS,
                    [SLOW_ROWS, 1, 1, 1],
                ),
                (
                    "CACHED_ATTENTION",
                    CACHED_ATTENTION,
                    [1, 2 * SLOW_ROWS, 1],
                    1,
                    [SLOW_ROWS, 1, 1],
                ),
                (
                    "CACHED_ATTENTION numbers",
                    CACHED_ATTENTION,
                    [MANY, 2 * MANY, 1],
                    MANY,
                    [1, 1, MANY],
                ),
            ]
        ],
    )
    def test_shows_signs_of_life_as_often_as_the_contract_says(
        self, operation, operands, result, parameters
    ):
        beats = beats_during(operation, operands, result, parameters)

        assert len(beats) > 10, "The step was too short to tell."
        assert all(a != b for a, b in zip(beats, beats[10:], strict=False))
        # Nor so often that they come round in under 200 ms.
        all_of_them = sum((b - a) % BEATS for a, b in itertools.pairwise(beats))
        assert all_of_them <= BEATS * len(beats) / 200


#: How many beats there are before they come round.
BEATS = (
    tensor_engine.PROGRESS_BEAT_MASK >> tensor_engine.PROGRESS_BEAT_SHIFT
) + 1


def beats_during(operation, operands, result, parameters):
    """Has a card carry out one step on so many numbers, which are zeros but
    where the operation needs others. Returns the beat at each millisecond."""
    # Room for three of the longest tensors, and the process for the card's
    # memory on top of what it has anyway.
    card = CardWithAnEngine(
        replace(DSP_ENGINE, memory_limit=5 << 30), memory_size=1 << 30
    )
    places = []
    free = TENSORS
    for numbers in [*operands, result]:
        places.append(At(free, 4 * numbers))
        free += 4 * numbers + 0x80
    *of_operands, of_result = places

    def part():
        if operation == REARRANGE:
            # Where to start, and how many, each from the same place.
            yield sp.write(
                of_operands[1].address,
                np.array([0, MANY, 0], "<i4").tobytes(),
            )
        elif operation == CACHED_ATTENTION:
            # The last position, which is to look at all of them.
            yield sp.write32(of_operands[2].address, parameters[0] - 1)
        yield from card.start(
            [Step(operation, of_operands, of_result, parameters)]
        )

    card.play(part())
    beats = []
    while card.play(card.read(tensor_engine.STATUS)) == (
        tensor_engine.STATUS_BUSY
    ):
        progress = card.play(card.read(tensor_engine.PROGRESS))
        beats.append(progress >> tensor_engine.PROGRESS_BEAT_SHIFT)
        card.platform.run(sp.ms(1))
    assert card.play(card.how_it_ended()) == DONE
    return beats


class TestFirmwareThatGoesRoundInCircles:
    def test_shows_no_sign_of_life(self):
        card = a_card(load=_load_the_firmware_with_accidents)

        def part():
            yield sp.write32(A.address, SPAM)
            yield from card.start([Step(COPY, [A], B), Step(LOOP, [], C)])
            yield from card.until_word(B.address, SPAM)
            # The step has begun.
            yield sp.wait(sp.ms(1))

        card.play(part())
        seen = set()
        # Twenty times as long as the contract gives a well one.
        for _ in range(20):
            seen.add(card.play(card.read(tensor_engine.PROGRESS)))
            card.platform.run(sp.ms(10))

        (progress,) = seen
        assert progress & tensor_engine.PROGRESS_STEP_MASK == 1


class TestAStep:
    @pytest.mark.parametrize(
        ("operand", "result"),
        [
            pytest.param(At(A.address + 2), B, id="operand"),
            pytest.param(A, At(B.address + 2), id="result"),
        ],
    )
    def test_with_a_tensor_that_starts_inside_a_number_is_refused(
        self, operand, result
    ):
        # ⚠️ The core faults at a load of a number that is not at a multiple
        # of its size, so its firmware refuses one, and says so.
        card = a_card()

        assert (
            card.play(card.carry_out([Step(COPY, [operand], result)]))
            == refused()
        )

    def test_of_relu_leaves_a_nan_a_nan_whatever_its_sign(self):
        # 🎓 A NaN is what a sum gone wrong leaves behind, with a sign that
        # means nothing. The vector unit's comparison goes by the sign.
        card = a_card()

        found = card.answer(
            RELU, [np.array([np.nan, -np.nan, -1, 2], "<f4").tobytes()], (), 16
        )

        np.testing.assert_equal(
            np.frombuffer(found.result, "<f4"), [np.nan, np.nan, 0, 2]
        )

    def test_may_have_its_result_go_where_the_list_is(self):
        # A row of it covers the descriptor, and a row is still to come.
        card = a_card()
        ones = np.ones((2, 16), "<f4").tobytes()
        x, scale = At(TENSORS, len(ones)), At(TENSORS + 0x1000, 16 * 4)
        result = At(LIST, len(ones))

        def part():
            yield sp.write(x.address, ones)
            yield sp.write(scale.address, ones[: scale.length])
            ended = yield from card.carry_out(
                [Step(RMS_NORM, [x, scale], result, [2, 16])]
            )
            return ended, (yield sp.read(result.address, result.length))

        ended, found = card.play(part())

        assert ended == DONE
        np.testing.assert_allclose(
            np.frombuffer(found, "<f4"),
            1 / (1 + RMS_NORM_EPSILON) ** 0.5,
            rtol=DSP_ENGINE.tolerance,
        )


class TestALongSum:
    """🎓 Each time a float is added to a sum, the sum is rounded. Of many
    numbers alike each rounding goes the same way, and a sum that is added
    to one number at a time drifts off."""

    @pytest.mark.parametrize(
        ("operation", "operands", "parameters", "answer"),
        [
            pytest.param(
                MEAN, [[0.3] * 200_000], (1, 200_000), [0.3], id="MEAN"
            ),
            pytest.param(
                MATMUL,
                [[0.1] * 16_384, [1.0] * 16_384],
                (1, 16_384, 1),
                [1638.4],
                id="MATMUL",
            ),
            pytest.param(
                LINEAR,
                [[0.3] * 60_000, [1.0] * 60_000],
                (1, 60_000, 1),
                [18_000],
                id="LINEAR",
            ),
            pytest.param(
                RMS_NORM,
                [[0.3] * 60_000, [1.0] * 60_000],
                (1, 60_000),
                [0.3 / (0.3**2 + RMS_NORM_EPSILON) ** 0.5] * 60_000,
                id="RMS_NORM",
            ),
            pytest.param(
                SOFTMAX,
                [[math.log(0.3)] * 32_000 + [0.0]],
                (1, 32_001),
                [0.3 / 9601] * 32_000 + [1 / 9601],
                id="SOFTMAX",
            ),
            pytest.param(
                CACHED_ATTENTION,
                [[0.3], [0.1] * 2 * 8192, np.array([8191], "<i4")],
                (8192, 1, 1),
                [0.1],
                id="CACHED_ATTENTION",
            ),
        ],
    )
    def test_is_within_the_engines_tolerance(
        self, operation, operands, parameters, answer
    ):
        card = a_card()

        found = card.answer(
            operation,
            [
                each.tobytes()
                if isinstance(each, np.ndarray)
                else np.array(each, "<f4").tobytes()
                for each in operands
            ],
            parameters,
            4 * len(answer),
        )

        assert found.ended == DONE
        np.testing.assert_allclose(
            np.frombuffer(found.result, "<f4"),
            answer,
            rtol=DSP_ENGINE.tolerance,
        )


def partway_through_a_long_list(card):
    """Starts the list, and waits until the core is some way into it."""
    yield from card.start(LONG_LIST)
    yield sp.wait(sp.us(300))
    status = yield from card.read(tensor_engine.STATUS)
    assert status == tensor_engine.STATUS_BUSY, "The list was too short."


class TestAListThatTakesTheCoreAWhile:
    def test_stops_between_two_steps_when_the_cpu_aborts_it(self):
        card = a_card()

        def part():
            yield from partway_through_a_long_list(card)
            yield from card.abort()
            return (yield from card.until_ended())

        ended = card.play(part())

        assert ended == refused(tensor_engine.FAULT_ABORTED, at=ended.failed_at)
        assert 0 < ended.failed_at < len(LONG_LIST)

    def test_is_forgotten_by_a_reset_and_the_next_carried_out(self):
        card = a_card()

        def part():
            yield from partway_through_a_long_list(card)
            yield from card.reset()
            after = yield from card.how_it_ended()
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return after, ended, (yield sp.read32(B.address))

        assert card.play(part()) == ((0, 0, 0), DONE, SPAM)

    @pytest.mark.parametrize(
        "after",
        [
            pytest.param(RESET_HELD // 2, id="while the reset is held"),
            pytest.param(RESET_HELD + sp.ns(100), id="just after it"),
        ],
    )
    def test_loses_no_list_that_is_given_soon_after_a_reset(self, after):
        card = a_card()

        def part():
            yield from partway_through_a_long_list(card)
            yield from card.ask_for_a_reset()
            yield sp.wait(after)
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return ended, (yield sp.read32(B.address))

        assert card.play(part()) == (DONE, SPAM)


def beside_one_that_lets_go(at):
    """How to add a DSP engine to a card where somebody else lets go of the
    engine's RESET at that time."""

    def lets_go():
        yield sp.wait(at)
        yield sp.write32(ENGINE_BASE + tensor_engine.RESET, 0)

    def add(platform, name):
        another = platform.add("another", sp.ScriptedBusMaster(lets_go))
        bus = platform.port("bus.target").placed
        platform.connect(another.socket, bus.add_input())
        return DSP_ENGINE.add(platform, name)

    return add


class TestAResetOfItsOwn:
    """It has to reach a core that has run ahead of it, or is in the middle of
    an access, and nothing of what that core does then may count."""

    @pytest.mark.parametrize(
        ("add", "steps", "every"),
        [
            # The list lasts for several quanta, 100 us each: the core may be
            # one ahead, and seem to take no time over anything shorter.
            pytest.param(
                DSP_ENGINE.add, LONG_LIST[:300], sp.us(3), id="far ahead"
            ),
            # Each of the core's accesses waits here until its time has come,
            # the one that says that the list is done among them.
            pytest.param(
                with_no_quantum(DSP_ENGINE.add),
                LONG_LIST[:20],
                sp.ns(300),
                id="in the middle of an access",
            ),
        ],
    )
    def test_at_any_moment_of_a_list_is_followed_by_the_next(
        self, add, steps, every
    ):
        # Two writes with no time between them, and then a list at once, all
        # through the list that is reset and up to its very end.
        card = a_card(add=add)

        def part(after, value):
            yield sp.write32(A.address, value)
            yield sp.write32(B.address, 0)
            yield from card.start(steps)
            yield sp.wait(after)
            before = yield from card.read(tensor_engine.STATUS)
            yield from reset_it_alone(card)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return before, ended, (yield sp.read32(B.address))

        before = tensor_engine.STATUS_BUSY
        number = 0
        while before == tensor_engine.STATUS_BUSY:
            after = every * number
            before, *followed = card.play(part(after, SPAM + number))
            assert followed == [DONE, SPAM + number], (
                f"A reset {after / sp.us(1):g} us into the list."
            )
            number += 1
        assert number > 50, "The list was too short to tell."

    def test_of_no_time_at_all_is_one_all_the_same(self):
        # Two that write in one instant, so that nothing in the engine has a
        # turn between the two writes.
        then = sp.us(500)
        card = a_card(add=beside_one_that_lets_go(then))

        def part():
            yield from partway_through_a_long_list(card)
            yield sp.wait(then - card.platform.time)
            yield from card.write(tensor_engine.RESET, tensor_engine.RESET_HELD)
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return ended, (yield sp.read32(B.address))

        assert card.play(part()) == (DONE, SPAM)

    def test_has_it_write_nothing_more(self):
        length = 0x4_0000
        card = a_card()

        def part():
            yield sp.write(TENSORS, b"\xff" * length)
            to = TENSORS + length
            yield from card.start(
                [
                    Step(
                        UNARY,
                        [At(TENSORS, length)],
                        At(to, length),
                        [UNARY_NEGATE],
                    )
                ]
            )
            yield sp.wait(sp.us(200))
            yield from card.write(tensor_engine.RESET, tensor_engine.RESET_HELD)
            at_once = yield sp.read(to, length)
            yield sp.wait(sp.ms(5))
            held = yield sp.read(to, length)
            yield from card.write(tensor_engine.RESET, 0)
            yield sp.wait(sp.ms(5))
            return at_once, held, (yield sp.read(to, length))

        at_once, held, after = card.play(part())

        assert bytes(4) != at_once[:4]
        assert at_once[-4:] == bytes(4), "The step was done before the reset."
        assert at_once == held == after

    def test_mends_firmware_that_goes_round_in_circles(self):
        card = a_card(load=_load_the_firmware_with_accidents)

        def part():
            yield from card.start([Step(LOOP, [], C)])
            yield sp.wait(sp.ms(1))
            yield from reset_it_alone(card)
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return ended, (yield sp.read32(B.address))

        assert card.play(part()) == (DONE, SPAM)
