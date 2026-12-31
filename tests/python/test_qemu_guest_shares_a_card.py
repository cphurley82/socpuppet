"""🐧 Several programs in a QEMU guest share a card, by its Linux driver.

The guest and its board are test_qemu_guest.py's. The card is made with data
channels (docs/models/accelerator-frontend.md#channels), and its driver
(drivers/accel/socpuppet) gives one to each file that is opened on it. The
guest runs tools/guest/share_a_card.py, whose users come, go, and get in each
other's way, a scene at a time, and which says how each scene went.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

from importlib.metadata import distribution
from pathlib import Path

import pytest

from cast import ROM_FOR_A_32_BIT_CPU
from old_card import CONTROL_CHANNEL, OF_ACTIVATIONS, firmware_that_speaks
from slow_card import slow_firmware
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.boot import from_host, from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.guest_accelerator import (
    guest_accelerator,
    guest_grid,
)
from socpuppet.regs import accelerator_request
from test_qemu_guest import IMAGE, KERNEL_ARGUMENTS, REPO, booted, pytestmark
from test_qemu_guest_boots_cards import built_with_no_flash, the_files

__all__ = ["pytestmark", "the_files"]

SHARES_A_CARD = REPO / "tools" / "guest" / "share_a_card.py"
#: What the program says before the name of each scene.
OF_THE_SHARING = "guest: share: "
HEARS_A_NEIGHBOUR = REPO / "tools" / "guest" / "hear_a_neighbour.py"
#: The runtime's tests of a card's users and of their activations, what runs
#: them in the guest, and what they need there.
RUNS_THE_USERS_TESTS = REPO / "tools" / "guest" / "run_the_users_tests.py"
TESTS = Path(__file__).parent
THE_USERS_TESTS = {
    "tests/test_accelerator_users.py": "test_accelerator_users.py",
    "tests/users_play.py": "users_play_in_a_guest.py",
    "tests/test_accelerator_activations.py": "test_accelerator_activations.py",
    "tests/activations_play.py": "activations_play_in_a_guest.py",
    "tests/card_programs.py": "card_programs.py",
    "tests/fake_card.py": "fake_card.py",
}
#: How many data channels their card has: two for the users that most of the
#: tests have, and the runtime's own `Card`'s.
CHANNELS_FOR_THE_USERS = 3
#: pytest, and what it is made of: all of it Python.
PYTEST = ["pytest", "pluggy", "iniconfig", "packaging", "pygments"]
#: How many data channels the program's card has.
CHANNELS = 3


def a_shared_card(cards_run, firmware, *, channels, engines=1):
    """A guest's board, built, whose one card has so many data channels, and so
    many engines. It runs the firmware named. ⚠️ Zephyr's starts from its ROM, as a card that is
    reset needs, or `the_files` in the guest are what its driver boots it with.
    """
    if cards_run == "Zephyr, which the driver boots":
        return built_with_no_flash(
            guest_accelerator(
                boot=from_host, channels=channels, engines=engines
            ),
            firmware,
        )
    zephyr = cards_run == "Zephyr"
    board = guest_accelerator(
        firmware=None if zephyr else [scripted_firmware().script],
        boot=from_rom if zephyr else None,
        channels=channels,
        engines=engines,
    )
    board.platform.build()
    if zephyr:
        load_firmware(
            board.platform,
            firmware(IMAGE),
            via=board.card.cpu.socket,
            rom=firmware(ROM_FOR_A_32_BIT_CPU),
        )
    return board


def a_slow_card():
    """A guest's board, built, whose one card hears no user while another's run
    goes on (slow_card.py)."""
    board = guest_accelerator(
        firmware=[slow_firmware().script], channels=CHANNELS
    )
    board.platform.build()
    return board


@pytest.fixture(
    scope="class",
    params=["the stand-in", "Zephyr", "Zephyr, which the driver boots"],
)
def scenes(request, firmware, the_files) -> dict[str, str]:
    """How each of the program's scenes went, by its name, with a card on
    each firmware."""
    board = a_shared_card(request.param, firmware, channels=CHANNELS)
    return the_scenes(board, files=the_files)


def the_scenes(
    board, *asked, files=None, program=SHARES_A_CARD, says=OF_THE_SHARING
) -> dict[str, str]:
    """How each scene went that `program` was asked for, or all of them if
    it was asked for none, by its name, which it says after `says`."""
    said = booted(
        board,
        program=program,
        kernel_arguments=f'{KERNEL_ARGUMENTS} SCENES="{" ".join(asked)}"',
        files=files,
    )
    if f"{says}the end" not in said:
        pytest.fail(
            "The program did not get to its end. The guest said:\n"
            + "\n".join(said)
        )
    scenes = [
        line.removeprefix(says).split(": ", 1)
        for line in said
        if line.startswith(says)
    ]
    return {name: how for name, *how_it_went in scenes for how in how_it_went}


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenProgramsInTheGuestShareACardByItsDriver:
    def test_two_users_runs_at_once_each_have_their_own_answer(self, scenes):
        assert scenes["at once"] == "spam's job right, eggs's job right"

    def test_a_users_answers_interrupt_on_its_own_vector_alone(self, scenes):
        assert scenes["eggs runs a job"] == "interrupts -channel2"

    def test_a_user_asleep_until_its_answer_is_woken_by_it(self, scenes):
        assert scenes["spam sleeps"] == "asleep, then woken"

    def test_one_more_than_there_are_channels_is_refused_until_one_closes(
        self, scenes
    ):
        assert scenes["one too many"] == (
            "EBUSY; with spam's closed [2, 3]; "
            "then [1, 2, 3], the newcomer's job right"
        )

    def test_an_abort_stops_its_own_users_run_and_no_other(self, scenes):
        assert scenes["spam aborts"] == (
            "IDs the same; spam's ABORTED, eggs's right"
        )

    def test_a_program_is_refused_to_all_but_the_file_that_loaded_it(
        self, scenes
    ):
        assert scenes["spam's program"] == (
            "eggs runs it ENOENT, unloads it ENOENT; "
            "spam's job right, once unloaded ENOENT"
        )

    def test_no_user_may_give_the_card_its_id(self, scenes):
        assert scenes["the card's ID"] == "EPERM; spam's job right"

    def test_a_user_with_no_privileges_may_not_reset_the_card(self, scenes):
        assert scenes["a reset by nobody"] == "EPERM; spam's job right"

    def test_a_program_that_is_killed_leaves_its_channel_free(self, scenes):
        assert scenes["spam is killed"] == (
            "channels [1], then jobs ['right', 'right', 'right']"
        )

    def test_others_come_and_go_while_a_run_goes_on(self, scenes):
        assert scenes["in a long run"] == (
            "ham comes and loads, channels [1, 2, 3]; ham and spam go, in "
            "time, memory given back, the log says nothing; eggs's run goes on"
        )

    def test_each_that_closes_gives_its_memory_back(self, scenes):
        assert scenes["they come and go"] == (
            "nothing fails, memory given back"
        )

    def test_a_reset_by_one_user_ends_the_others_wait(self, scenes):
        assert scenes["eggs resets the card"] == (
            "spam's wait ['EIO'], eggs's job right"
        )

    # 💡 What ends the channels is no parameter: tests with different ones
    # share no guest, and each would boot.
    def test_a_card_that_goes_beneath_its_users_works_for_the_next(
        self, scenes
    ):
        ends = ["a reset beneath", "a disabling beneath"]

        assert {end: scenes[end] for end in ends} == dict.fromkeys(
            ends, "the newcomer's job right"
        )

    def test_one_whose_channel_was_lost_is_told_and_can_enable_it_again(
        self, scenes
    ):
        ends = [
            "eggs resets the card",
            "a reset beneath",
            "a disabling beneath",
        ]

        assert {end: scenes[f"spam after {end}"] for end in ends} == (
            dict.fromkeys(
                ends,
                "not enabled, SEND EIO, ABORT EIO, enabled again its job right",
            )
        )

    def test_a_driver_that_goes_tells_its_users_and_works_once_back(
        self, scenes
    ):
        assert scenes["the driver goes"] == (
            "spam's wait ['ENODEV'], eggs's SEND ENODEV, the card reset; "
            "back again, the newcomer's job right"
        )

    def test_the_runtime_opens_channels_and_closes_them_with_the_card(
        self, scenes
    ):
        assert scenes["by the runtime"] == (
            "jobs right [True, True], one more NoChannel, "
            "channels [1, 2, 3], and with the card closed []"
        )


@pytest.fixture(scope="class")
def slow_scenes() -> dict[str, str]:
    """How each of the scenes went that are of a card that is slow to hear its
    users, by its name."""
    return the_scenes(
        a_slow_card(), "held_up", "comes_late", "in_the_way", "full_and_busy"
    )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenProgramsInTheGuestShareACardThatIsSlowToHearThem:
    def test_a_long_run_that_holds_one_up_holds_up_no_kill_and_no_reset(
        self, slow_scenes
    ):
        assert slow_scenes["held up"] == (
            "one that is killed goes at once; a reset is done at once, "
            "the other's ENABLE ['EIO'], spam's job right"
        )

    def test_one_that_comes_in_a_long_run_is_told_and_can_try_again(
        self, slow_scenes
    ):
        assert slow_scenes["ham comes late"] == (
            "ETIMEDOUT, and is not enabled later; asking again, ham's job right"
        )

    def test_a_long_run_in_the_way_of_a_close_keeps_what_the_card_may_use(
        self, slow_scenes
    ):
        assert slow_scenes["in the way"] == (
            "spam goes in time, its memory kept, another file EBUSY"
        )
        assert slow_scenes["the log says"].startswith(
            "the card has not let go of channel 1"
        )

    def test_once_the_run_has_ended_all_of_it_is_given_back(self, slow_scenes):
        assert slow_scenes["then it says"] == "the card has let go of channel 1"
        assert slow_scenes["out of the way"] == (
            "memory given back, channels [1, 2, 3], the newcomer's job right"
        )

    def test_with_each_channel_taken_the_runtime_says_so_in_a_long_run_too(
        self, slow_scenes
    ):
        assert slow_scenes["full and busy"] == (
            "open_channel NoChannel at once, open_card NoChannel at once"
        )


@pytest.mark.long
@pytest.mark.platform
class TestWhenAUserResetsACardThatItsHostCannotBoot:
    def test_the_others_are_told_and_a_reset_mends_it(
        self, firmware, the_files
    ):
        said = the_scenes(
            a_shared_card(
                "Zephyr, which the driver boots", firmware, channels=CHANNELS
            ),
            "reset_with_no_loader",
            files=the_files,
        )

        assert said["a reset with no loader"] == (
            "CardBootError, spam's wait ['EIO']"
        )
        assert said["a reset with one"] == "eggs's job right"


@pytest.mark.long
@pytest.mark.platform
class TestWhenTheOneUserOfACardWithNoDataChannelsActivates:
    def test_the_card_answers_for_itself_and_its_engine_is_idle_once_closed(
        self, firmware
    ):
        said = the_scenes(
            a_shared_card("the stand-in", firmware, channels=0, engines=2),
            "activated_by_its_one_user",
        )

        assert said["its one user activates"] == (
            "the job right, deactivated again BAD_HANDLE; once closed, idle 2"
        )


@pytest.mark.long
@pytest.mark.platform
class TestWhenTheDriverGoesFromACardWithNoDataChannels:
    def test_a_run_under_way_has_the_card_reset_before_its_memory_goes(
        self, firmware
    ):
        said = the_scenes(
            a_shared_card("the stand-in", firmware, channels=0),
            "unbound_from_its_one_user",
        )

        assert said["the driver goes with a run under way"] == (
            "the card reset; back again, the newcomer's job right"
        )


@pytest.fixture(scope="class", params=["the stand-in", "Zephyr"])
def scenes_of_activations(request, firmware) -> dict[str, str]:
    """How each of the scenes went that are of activations, by its name, on a
    card with two engines."""
    return the_scenes(
        a_shared_card(request.param, firmware, channels=CHANNELS, engines=2),
        "an_engine_each",
        "anothers_activation",
        "killed_with_activations",
    )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenProgramsInTheGuestActivateOnACardByItsDriver:
    def test_ones_run_is_over_in_the_middle_of_anothers(
        self, scenes_of_activations
    ):
        assert scenes_of_activations["an engine each"] == (
            "engines [0, 1]; eggs's job right, spam's run goes on"
        )

    def test_an_activation_is_refused_to_all_but_the_file_that_has_it(
        self, scenes_of_activations
    ):
        assert scenes_of_activations["spam's activation"] == (
            "eggs runs it ENOENT, deactivates it ENOENT, activates its program "
            "ENOENT; spam's job right, once deactivated ENOENT, and by the "
            "program's handle right"
        )

    def test_a_program_that_is_killed_leaves_its_engines_idle(
        self, scenes_of_activations
    ):
        assert scenes_of_activations["spam is killed with both engines"] == (
            "idle 0, then 2, the card's memory given back"
        )


@pytest.mark.long
@pytest.mark.platform
class TestWhenTheFirmwareOfACardIsFromBeforeThereWereActivations:
    def test_the_driver_asks_it_once_and_sends_it_none_until_a_reset(self):
        firmware = firmware_that_speaks(6, 7, 6, 7)
        board = guest_accelerator(firmware=[firmware.script], channels=CHANNELS)
        board.platform.build()

        said = the_scenes(board, "from_before_activations")

        assert said["from before activations"] == (
            "EINVAL and EINVAL, then nothing and nothing, "
            "then EINVAL and EINVAL; with the card reset beneath it EIO"
        )
        # A life of the card's to each: what its driver asked for itself, and
        # what it sent of the user's.
        lives = firmware.heard[:3]
        assert [life[CONTROL_CHANNEL] for life in lives] == [
            [accelerator_request.OPCODE_IDENTIFY]
        ] * 3
        assert [
            [opcode for opcode in life[1] if opcode in OF_ACTIVATIONS]
            for life in lives
        ] == [[], [*OF_ACTIVATIONS], []]

    # Its one pair of rings is the user's, and the driver has none to ask by.
    def test_with_no_data_channels_it_is_asked_and_says_so_itself(self):
        firmware = firmware_that_speaks(6)
        board = guest_accelerator(firmware=[firmware.script])
        board.platform.build()

        said = the_scenes(board, "from_before_with_one_user")

        assert said["from before, with one user"] == (
            "the runtime UNKNOWN_OPCODE, "
            "the card UNKNOWN_OPCODE and UNKNOWN_OPCODE; "
            "by the program's handle right"
        )
        [life] = firmware.heard
        assert life[0] == [
            accelerator_request.OPCODE_LOAD,
            # The runtime's question, and none of the driver's.
            accelerator_request.OPCODE_IDENTIFY,
            *OF_ACTIVATIONS,
            accelerator_request.OPCODE_EXECUTE,
        ]


@pytest.mark.long
@pytest.mark.platform
class TestWhenACardRefusesToSayWhichVersionItsFirmwareSpeaks:
    def test_each_request_that_needs_to_know_fails_until_it_has_said(self):
        firmware = firmware_that_speaks(7, refusals=2)
        board = guest_accelerator(firmware=[firmware.script], channels=CHANNELS)
        board.platform.build()

        said = the_scenes(board, "refuses_to_say")

        assert said["refuses to say"] == (
            "EREMOTEIO and EREMOTEIO; asked again, its engine 0; "
            "by the activation right"
        )
        [life] = firmware.heard
        # The driver asked for itself each time, and then knew.
        assert life[CONTROL_CHANNEL] == [
            accelerator_request.OPCODE_IDENTIFY
        ] * (2 + 1)
        # Of the user's that it could not tell of, it sent none.
        assert [opcode for opcode in life[1] if opcode in OF_ACTIVATIONS] == [
            *OF_ACTIVATIONS
        ]


@pytest.mark.long
@pytest.mark.platform
class TestWhenTheRuntimesUsersShareACardByItsDriver:
    # 🧵 They are the tests that have a scripted host's users share one. Those
    # of a card with another number of engines are skipped in the guest.
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("engines", [1, 2])
    def test_they_find_what_a_scripted_hosts_users_do(
        self, firmware, cards_run, engines
    ):
        said = booted(
            a_shared_card(
                cards_run,
                firmware,
                channels=CHANNELS_FOR_THE_USERS,
                engines=engines,
            ),
            program=RUNS_THE_USERS_TESTS,
            files={
                name: (TESTS / source).read_bytes()
                for name, source in THE_USERS_TESTS.items()
            }
            | {
                f"program/{file}": Path(file.locate()).read_bytes()
                for name in PYTEST
                for file in distribution(name).files or []
                if ".." not in file.parts and "__pycache__" not in file.parts
            },
        )

        assert "guest: the users' tests: OK" in said, "\n".join(said)


@pytest.mark.long
@pytest.mark.platform
class TestWhenALinkOfACardWithDataChannelsChanges:
    def test_whoever_listens_for_it_is_woken(self):
        board = guest_grid(
            rows=1,
            columns=2,
            firmware=[scripted_firmware().script for _ in range(2)],
            channels=2,
        )
        board.platform.build()

        said = booted(board, program=HEARS_A_NEIGHBOUR)

        assert "guest: neighbour: woken True" in said, "\n".join(said)
