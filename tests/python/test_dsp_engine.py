"""What is the DSP engine's own, beside the contract it shares.

That it is a tensor engine, register by register and operation by operation,
is test_tensor_engine_contract.py's and test_tensor_operations_contract.py's
to say. Here is what those cannot ask of every engine: the memory it is
given, the firmware it is loaded with, and a list that takes the core time
(docs/models/dsp-engine.md).
"""

import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

import socpuppet as sp
from card_with_an_engine import (
    DONE,
    ENGINE_BASE,
    MEMORY_BASE,
    MEMORY_SIZE,
    NOWHERE,
    TENSORS,
    At,
    CardWithAnEngine,
    Step,
    refused,
)
from socpuppet.regs import tensor_engine
from socpuppet.tensor_operations import (
    CACHED_ATTENTION,
    COPY,
    LINEAR,
    MATMUL,
    MEAN,
    RMS_NORM,
    RMS_NORM_EPSILON,
    SOFTMAX,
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
    return lambda platform: platform.add(
        "engine", sp.DspEngine(memory_base=base, memory_size=size)
    )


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
        from socpuppet import _core

        image = bytearray(Path(_core.dsp_engine_firmware).read_bytes())
        # Where a 32-bit ELF file says the program starts.
        image[24:28] = (0x1000).to_bytes(4, "little")
        elsewhere = tmp_path / "elsewhere.elf"
        elsewhere.write_bytes(image)

        with pytest.raises(ValueError, match="no firmware for a dsp_engine"):
            a_card(load=lambda _, engine: engine.load_firmware(elsewhere))

    def test_that_is_not_there_is_refused_by_its_name(self, tmp_path):
        with pytest.raises(FileNotFoundError, match=r"spam\.elf"):
            a_card(
                load=lambda _, engine: engine.load_firmware(
                    tmp_path / "spam.elf"
                )
            )


def _load_the_firmware_with_accidents(_, engine):
    from socpuppet import _core

    engine.load_firmware(
        Path(_core.dsp_engine_firmware).with_name(
            "dsp_engine_with_accidents.elf"
        )
    )


#: The operations that go wrong, as tests/cpp/dsp/accidents.c numbers them.
STORE, LOAD, CALL = 0x1000, 0x1001, 0x1002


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

    def test_carries_the_next_list_out(self, card):
        def part():
            yield from card.carry_out(self.around(STORE, NOWHERE))
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return ended, (yield sp.read32(B.address))

        assert card.play(part()) == (DONE, SPAM)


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


class TestAListThatTakesTheCoreAWhile:
    def test_stops_between_two_steps_when_the_cpu_aborts_it(self):
        card = a_card()

        def part():
            yield from card.start(LONG_LIST)
            yield sp.wait(sp.us(300))
            yield from card.abort()
            return (yield from card.until_ended())

        ended = card.play(part())

        assert ended == refused(tensor_engine.FAULT_ABORTED, at=ended.failed_at)
        assert 0 < ended.failed_at < len(LONG_LIST)

    def test_is_forgotten_by_a_reset_and_the_next_carried_out(self):
        card = a_card()

        def part():
            yield from card.start(LONG_LIST)
            yield sp.wait(sp.us(300))
            yield from card.reset()
            after = yield from card.how_it_ended()
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([Step(COPY, [A], B)])
            return after, ended, (yield sp.read32(B.address))

        assert card.play(part()) == ((0, 0, 0), DONE, SPAM)
