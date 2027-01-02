"""🐧 A workload crashes on a card in a QEMU guest, and Linux has its dump.

The guest and its board are test_qemu_guest_reads_a_cards_errors.py's. The
card contains the crash (docs/models/card-crashes.md), and its driver
(drivers/accel/socpuppet) logs it and hands its dump to devcoredump, the
kernel's collector. The guest runs tools/guest/outlive_a_crash.py, which has a
workload crash, a scene at a time, and says what its user, its neighbour and
root have of it.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

import re
import struct
from functools import partial

import pytest

import socpuppet as sp
from old_card import firmware_that_speaks
from socpuppet.regs import (
    accelerator_dump,
    accelerator_event,
    accelerator_identity,
    tensor_engine,
)
from socpuppet.tensor_operations import ADD, OPERATIONS, RELU
from test_qemu_guest import REPO, pytestmark
from test_qemu_guest_reads_a_cards_errors import (
    CHANNELS,
    THE_STAND_IN,
    a_card_that_fails,
    the_scenes,
    with_words_in_its_records,
)

pytestmark = [pytestmark, pytest.mark.long]

OUTLIVES_A_CRASH = REPO / "tools" / "guest" / "outlive_a_crash.py"
OF_THE_CRASH = "guest: crash: "
#: What the program's operations are, which are its own of these names.
TRAPS, HANGS, BREAKS, TALKS_NONSENSE = 0x100, 0x101, 0x102, 0x103
THIRTEEN = struct.pack("<f", 13)
#: How many steps its program has, and which is the one that crashes.
STEPS = 3
CRASHES_AT = 1
ROOM = accelerator_dump.LENGTH_MOST


def a_copy_unless_it_is_thirteen(failure, operands, _parameters):
    return failure if bytes(operands[0]) == THIRTEEN else bytes(operands[0])


def what_the_guest_says(*scenes, channels=CHANNELS, script=None):
    """The `scenes` of a card with two engines, some of whose programs
    crash."""

    def breaks(operands, parameters):
        # Its workload is the card's first, and so on the first engine.
        if bytes(operands[0]) == THIRTEEN:
            board.card.engines[0].broken = True
        return a_copy_unless_it_is_thirteen(
            sp.EngineFailure.TRAPPED, operands, parameters
        )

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
            BREAKS: breaks,
            TALKS_NONSENSE: partial(
                a_copy_unless_it_is_thirteen, sp.EngineFailure.NONSENSE
            ),
        },
    )
    return the_scenes(
        board, *scenes, files=None, program=OUTLIVES_A_CRASH, says=OF_THE_CRASH
    )


def word(data, offset):
    return int.from_bytes(data[offset : offset + 4], "little")


def the_dump_of(said):
    [dump] = said
    return sp.CrashDump.from_bytes(bytes.fromhex(dump))


@pytest.fixture(scope="class")
def scenes():
    """The scenes of a card with a channel for each of its users."""
    # ⚠️ The log takes ten errors of a kind in five seconds: what is said of it
    # comes before the many crashes of the last. The first has to be first: it
    # is known by its number, 1.
    return what_the_guest_says(
        "a_crash",
        "a_hang",
        "one_after_another",
        "given_back",
        "after_resets",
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

    def test_it_is_one_line_in_the_log_with_the_length_of_its_dump(
        self, scenes
    ):
        [line] = scenes["the log"]
        [dump] = scenes["the dump"]
        length = len(bytes.fromhex(dump))

        assert re.fullmatch(
            "error 1: ENGINE CONTAINED, engine 0 trapped at step 1, hit "
            f"channel 1, failed request [0-9]+; its dump has {length} bytes",
            line,
        )

    def test_it_is_counted_as_an_engines_error(self, scenes):
        assert scenes["counted"] == ["1"]

    def test_an_engine_that_hung_is_said_to_have(self, scenes):
        [line] = scenes["a hang"]

        assert "ENGINE CONTAINED, engine 0 hung at step 1, hit channel" in line

    def test_root_alone_may_read_its_dump(self, scenes):
        assert scenes["the dump's mode"] == ["600"]

    def test_its_dump_says_what_crashed_and_whose_it_was(self, scenes):
        dump = the_dump_of(scenes["the dump"])

        assert dump.reason == accelerator_dump.REASON_TRAPPED
        assert (dump.engine, dump.step, dump.steps) == (0, CRASHES_AT, STEPS)
        assert (dump.channel, dump.error, dump.missed) == (1, 1, 0)
        [line] = scenes["the log"]
        assert f"failed request {dump.request};" in line

    def test_its_dump_has_the_engine_the_steps_and_what_they_were_given(
        self, scenes
    ):
        dump = the_dump_of(scenes["the dump"])

        assert [step.operation for step in dump.descriptors] == [
            RELU,
            TRAPS,
            ADD,
        ]
        assert dump.operands[0].data == THIRTEEN
        fault = word(dump.registers.data, tensor_engine.FAULT)
        assert fault == tensor_engine.FAULT_TRAPPED

    def test_its_dump_has_nothing_of_its_neighbours(self, scenes):
        [dump] = scenes["the first crash's file"]

        assert b"eggs" not in bytes.fromhex(dump)

    def test_its_neighbours_runs_are_answered_all_the_while(self, scenes):
        assert scenes["eggs runs"] == ["right", "right", "right"]

    def test_its_neighbour_sleeps_on_in_a_call_that_does_not_fail(self, scenes):
        assert scenes["eggs sleeps"] == ["asleep"]
        assert scenes["eggs's call"] == ["nothing"]

    def test_it_runs_as_ever_after_many_crashes(self, scenes):
        assert scenes["spam, after all that"] == ["right"]

    def test_once_restarted_and_deactivated_it_cannot_be_run(self, scenes):
        assert scenes["given back"] == ["ENOENT"]


@pytest.mark.platform(scope="class")
class TestWhenWorkloadsInTheGuestCrashOneAfterAnother:
    def test_the_second_is_thrown_away_while_the_first_is_there(self, scenes):
        [line] = scenes["the second crash"]
        assert "; its dump has" in line
        first, second = (
            scenes[f"the {which} crash's file"] for which in ("first", "second")
        )

        assert second == first

    def test_the_card_has_room_again_at_once_for_the_one_after(self, scenes):
        first, third = (
            the_dump_of(scenes[f"the {which} crash's file"])
            for which in ("first", "third")
        )

        assert third.error == first.error + 2
        # None went without, the one that the collector threw away neither.
        assert third.missed == 0


@pytest.mark.platform(scope="class")
class TestWhenAWorkloadCrashesOnceTheGuestsCardWasReset:
    @pytest.mark.parametrize(
        "how", ["by its user", "by its death", "beneath its driver"]
    )
    def test_its_dump_reaches_the_collector_as_before(self, scenes, how):
        assert scenes[f"after a reset {how}"] == ["a dump"]


@pytest.mark.platform
class TestWhenAWorkloadCrashesOnACardWithNoDataChannels:
    def test_its_one_user_is_told_and_the_collector_has_the_dump(self):
        scenes = what_the_guest_says("a_crash", channels=0)

        assert scenes["the run"] == ["CRASHED"]
        assert scenes["once restarted"] == ["right"]
        dump = the_dump_of(scenes["the dump"])
        assert (dump.channel, dump.operands[0].data) == (0, THIRTEEN)


@pytest.mark.platform
class TestWhenACardSaysItsDumpIsLongerThanThereIsRoomFor:
    def test_the_driver_takes_as_much_as_there_is_room_for_and_says_so(self):
        scenes = what_the_guest_says(
            "too_long",
            script=with_words_in_its_records(
                {accelerator_event.DUMP: 2 * ROOM}
            ),
        )

        [line] = scenes["too long"]
        assert line.endswith(
            f"; its dump has {2 * ROOM} bytes, it says, and there is room for "
            f"{ROOM}"
        )
        assert scenes["too long, its file"] == [str(ROOM)]


@pytest.mark.platform(scope="class")
class TestWhenTheEngineThatCrashedIsPastMending:
    @pytest.fixture(scope="class")
    def scenes(self):
        return what_the_guest_says("past_mending")

    def test_the_log_says_that_it_is_used_no_more(self, scenes):
        [crash, retired] = scenes["past mending"]

        assert "engine 0 trapped at step 1" in crash
        assert retired == (
            "error 2: ENGINE CONTAINED, engine 0 did not come back from its "
            "reset, and is used no more"
        )

    def test_it_is_counted_as_another_error(self, scenes):
        assert scenes["past mending, counted"] == ["2"]

    def test_its_workload_runs_on_another_once_restarted(self, scenes):
        assert scenes["past mending, once restarted"] == ["right"]


@pytest.mark.platform
class TestWhenTheEngineThatCrashedCannotSayAtWhichStep:
    def test_the_log_says_that_it_could_not(self):
        scenes = what_the_guest_says("who_knows_where")

        [line] = scenes["who knows where"]
        assert re.match(
            "error 1: ENGINE CONTAINED, engine 0 made no sense at a step it "
            "could not say, hit channel 1, ",
            line,
        )


@pytest.mark.platform
class TestWhenACardThatWasGivenNoRoomSaysThatItHasADump:
    def test_the_driver_takes_none(self):
        # What lies where the room would be is no dump of this crash.
        says_so = with_words_in_its_records(
            {accelerator_event.DUMP: accelerator_dump.SIZE},
            firmware_of=lambda: firmware_that_speaks(
                accelerator_identity.INTERFACE_VERSION_SEVENTH
            ),
        )
        scenes = what_the_guest_says("a_dump_from_nowhere", script=says_so)

        assert scenes["from nowhere, its room"] == ["none"]
        [line] = scenes["from nowhere"]
        assert line.startswith("error 1: ENGINE CONTAINED, engine 0 trapped at")
        assert "dump" not in line
        assert scenes["from nowhere, the collector has"] == ["none"]


@pytest.mark.platform
class TestWhenTheFirmwareOfACardIsFromBeforeThereWereDumps:
    def test_the_driver_gives_it_no_room_until_a_reset_brings_newer(self):
        before_dumps_and_after = firmware_that_speaks(
            accelerator_identity.INTERFACE_VERSION_SEVENTH,
            accelerator_identity.INTERFACE_VERSION_EIGHTH,
        )
        scenes = what_the_guest_says(
            "by_what_it_speaks", script=before_dumps_and_after.script
        )

        # Real firmware of that age has no use for the bit. The stand-in would
        # dump all the same, and so the log tells of it.
        assert scenes["from before, its room"] == ["none"]
        [line] = scenes["from before, the log"]
        assert line.startswith("error 1: ENGINE CONTAINED, engine 0 trapped at")
        assert "dump" not in line
        assert scenes["once it is newer"] == ["a dump"]
