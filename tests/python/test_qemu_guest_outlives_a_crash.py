"""🐧 A workload crashes on a card in a QEMU guest, and is restarted.

The guest and its board are test_qemu_guest_reads_a_cards_errors.py's. The
card contains the crash (docs/models/card-crashes.md), and its driver
(drivers/accel/socpuppet) has little to do about it. The guest runs tools/guest/outlive_a_crash.py, which has a
workload crash, a scene at a time, and says what its user and its neighbour
have of it.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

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
    return what_the_guest_says("given_back")


@pytest.mark.platform(scope="class")
class TestWhenAWorkloadInTheGuestCrashes:
    def test_once_restarted_and_deactivated_it_cannot_be_run(self, scenes):
        assert scenes["given back"] == ["ENOENT"]
