"""How 🎭 the stand-in for a card's firmware tells that an engine has crashed.

What the card then does is a contract of both firmwares
(test_accelerator_crashes_contract.py). Here is what no engine of ours can be
made to say, and what takes a firmware that was held up for just so long.
"""

import pytest

import socpuppet as sp
from socpuppet.accelerator_crashes import (
    DEAF,
    HUNG,
    NONE,
    NONSENSE,
    TRAPPED,
    EngineSays,
    Watch,
    what_it_says_of_itself,
)
from socpuppet.regs import tensor_engine

BUSY = tensor_engine.STATUS_BUSY
DONE = tensor_engine.STATUS_DONE
ERROR = tensor_engine.STATUS_ERROR
STEP = tensor_engine.FAULT_STEP
A_BEAT = 1 << tensor_engine.PROGRESS_BEAT_SHIFT


class TestWhatAnEngineSaysOfAListOfFourSteps:
    @pytest.mark.parametrize(
        "says",
        [
            pytest.param(EngineSays(BUSY), id="it is on it"),
            pytest.param(EngineSays(DONE), id="it has done it"),
            pytest.param(
                EngineSays(ERROR, failed_at=3, fault=STEP),
                id="it could not do the last step",
            ),
            pytest.param(
                EngineSays(ERROR, fault=tensor_engine.FAULT_ABORTED),
                id="it was stopped",
            ),
        ],
    )
    def test_is_no_crash_if_it_makes_sense(self, says):
        assert what_it_says_of_itself(says, steps=4) == NONE

    def test_is_that_it_has_trapped_if_that_is_its_fault(self):
        says = EngineSays(ERROR, failed_at=3, fault=tensor_engine.FAULT_TRAPPED)

        assert what_it_says_of_itself(says, steps=4) == TRAPPED

    @pytest.mark.parametrize(
        "says",
        [
            pytest.param(EngineSays(BUSY | DONE), id="busy and done"),
            pytest.param(
                EngineSays(BUSY | ERROR, fault=STEP), id="busy and failed"
            ),
            pytest.param(
                EngineSays(DONE | ERROR, fault=STEP), id="done and failed"
            ),
            pytest.param(EngineSays(0), id="it has no list"),
            pytest.param(
                EngineSays(ERROR, failed_at=4, fault=STEP),
                id="a step that the list does not have",
            ),
            pytest.param(
                EngineSays(ERROR, fault=0xFFFF_FFFF),
                id="a fault with no name",
            ),
            pytest.param(EngineSays(ERROR), id="an error with no fault"),
        ],
    )
    def test_is_nonsense_if_it_contradicts_itself_or_the_list(self, says):
        assert what_it_says_of_itself(says, steps=4) == NONSENSE


def looks(watch, *each):
    """What `watch` makes of each (progress, time) in turn."""
    return [watch.look(progress, time) for progress, time in each]


class TestTheWatchOnAnEngine:
    def test_finds_it_hung_when_two_looks_100_ms_apart_are_the_same(self):
        seen = looks(Watch(), (2, sp.ms(1)), (2, sp.ms(100)), (2, sp.ms(101)))

        assert seen == [NONE, NONE, HUNG]

    def test_finds_it_well_for_as_long_as_it_beats(self):
        beats = [(beat * A_BEAT, beat * sp.ms(10)) for beat in range(200)]

        assert set(looks(Watch(), *beats)) == {NONE}

    def test_finds_it_well_for_as_long_as_it_gets_from_step_to_step(self):
        steps = [(step, step * sp.ms(99)) for step in range(20)]

        assert set(looks(Watch(), *steps)) == {NONE}

    def test_does_not_take_a_beat_that_has_come_round_for_a_hang(self):
        # The firmware was held up for longer than it takes the beat to be
        # where it was.
        seen = looks(Watch(), (A_BEAT, sp.ms(1)), (A_BEAT, sp.ms(201)))

        assert seen == [NONE, NONE]

    def test_finds_a_hang_though_it_was_held_up_once(self):
        seen = looks(Watch(), (2, sp.ms(1)), (2, sp.ms(300)), (2, sp.ms(400)))

        assert seen == [NONE, NONE, HUNG]

    def test_finds_it_deaf_100_ms_after_it_was_told_to_stop(self):
        watch = Watch()
        before = looks(watch, (1 * A_BEAT, sp.ms(500)))

        watch.tell_to_stop(sp.ms(500))
        after = looks(watch, (2 * A_BEAT, sp.ms(599)), (3 * A_BEAT, sp.ms(600)))

        assert before + after == [NONE, NONE, DEAF]
