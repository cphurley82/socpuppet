"""🐧 A workload crashes on a card in a QEMU guest, and is restarted.

The guest and its board are test_qemu_guest_reads_a_cards_errors.py's. The
card contains the crash (docs/models/card-crashes.md), and its driver
(drivers/accel/socpuppet) has little to do about it. The guest runs tools/guest/outlive_a_crash.py, which has a
workload crash, a scene at a time, and says what its user and its neighbour
have of it.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

import re
import struct
from functools import partial

import pytest

import socpuppet as sp
from socpuppet.tensor_operations import OPERATIONS
from test_qemu_guest import REPO, pytestmark
from test_qemu_guest_reads_a_cards_errors import (
    CHANNELS,
    THE_STAND_IN,
    a_card_that_fails,
    the_scenes,
)

pytestmark = [pytestmark, pytest.mark.long]

OUTLIVES_A_CRASH = REPO / "tools" / "guest" / "outlive_a_crash.py"
OF_THE_CRASH = "guest: crash: "
#: What the program's operations are, which are its own `TRAPS` and `HANGS`.
TRAPS, HANGS = 0x100, 0x101
THIRTEEN = struct.pack("<f", 13)


def a_copy_unless_it_is_thirteen(failure, operands, _parameters):
    return failure if bytes(operands[0]) == THIRTEEN else bytes(operands[0])


def what_the_guest_says(*scenes, channels=CHANNELS, script=None):
    """The `scenes` of a card with two engines, some of whose programs
    crash."""
    board = a_card_that_fails(
        THE_STAND_IN,
        None,
        channels=channels,
        script=script,
        operations={
            **OPERATIONS,
            TRAPS: partial(
                a_copy_unless_it_is_thirteen, sp.EngineFailure.TRAPPED
            ),
            HANGS: partial(a_copy_unless_it_is_thirteen, sp.EngineFailure.HUNG),
        },
    )
    return the_scenes(
        board, *scenes, files=None, program=OUTLIVES_A_CRASH, says=OF_THE_CRASH
    )


@pytest.fixture(scope="class")
def scenes():
    """The scenes of a card with a channel for each of its users."""
    # ⚠️ The log takes ten errors of a kind in five seconds: what is said of it
    # comes before the many crashes of the last. The first has to be first: it
    # is known by its number, 1.
    return what_the_guest_says(
        "a_crash",
        "a_hang",
        "given_back",
        "beside_a_neighbour",
    )


@pytest.mark.platform(scope="class")
class TestWhenAWorkloadInTheGuestCrashes:
    def test_its_user_is_told_by_the_runs_answer(self, scenes):
        assert scenes["the run"] == ["CRASHED"]

    def test_it_takes_no_more_runs_until_it_is_restarted(self, scenes):
        assert scenes["the next run"] == ["CRASHED"]

    def test_its_user_has_it_back_by_a_restart(self, scenes):
        assert scenes["once restarted"] == ["right"]

    def test_it_is_one_line_in_the_log(self, scenes):
        [line] = scenes["the log"]

        assert re.fullmatch(
            "error 1: ENGINE CONTAINED, engine 0 trapped at step 1, hit "
            "channel 1, failed request [0-9]+",
            line,
        )

    def test_it_is_counted_as_an_engines_error(self, scenes):
        assert scenes["counted"] == ["1"]

    def test_an_engine_that_hung_is_said_to_have(self, scenes):
        [line] = scenes["a hang"]

        assert "ENGINE CONTAINED, engine 0 hung at step 1, hit channel" in line

    def test_its_neighbours_runs_are_answered_all_the_while(self, scenes):
        assert scenes["eggs runs"] == ["right", "right", "right"]

    def test_its_neighbour_sleeps_on_in_a_call_that_does_not_fail(self, scenes):
        assert scenes["eggs sleeps"] == ["asleep"]
        assert scenes["eggs's call"] == ["nothing"]

    def test_it_runs_as_ever_after_many_crashes(self, scenes):
        assert scenes["spam, after all that"] == ["right"]

    def test_once_restarted_and_deactivated_it_cannot_be_run(self, scenes):
        assert scenes["given back"] == ["ENOENT"]
