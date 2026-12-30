"""🐧 A program in a QEMU guest gives a card its ID beside the card's users.

The ID a card is known by on its scale-up link is the whole card's, and each
file opened on a card with data channels is one user's. So the card's driver
(drivers/accel/socpuppet) takes the ID through a file in sysfs, and sends it
on the control channel, which is its own. The guest runs
tools/guest/give_a_card_its_id.py, which says how each of its scenes went.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

from functools import partial

import pytest

from socpuppet.accelerator_firmware import AcceleratorFirmware
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator
from socpuppet.regs import accelerator_response
from test_qemu_guest import IMAGE, REPO, pytestmark
from test_qemu_guest_boots_cards import the_files
from test_qemu_guest_shares_a_card import (
    CHANNELS,
    a_shared_card,
    a_slow_card,
    the_scenes,
)

__all__ = ["pytestmark", "the_files"]

GUEST_PROGRAMS = REPO / "tools" / "guest"
the_scenes_of_the_id = partial(
    the_scenes,
    program=GUEST_PROGRAMS / "give_a_card_its_id.py",
    says="guest: id: ",
)


@pytest.fixture(
    scope="class",
    params=["the stand-in", "Zephyr", "Zephyr, which the driver boots"],
)
def scenes(request, firmware, the_files) -> dict[str, str]:
    """How each of the program's scenes went, by its name, with a card on
    each firmware."""
    board = a_shared_card(request.param, firmware, channels=CHANNELS)
    return the_scenes_of_the_id(board, files=the_files)


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAProgramGivesACardWithDataChannelsItsIdByItsDriver:
    def test_it_needs_no_channel_and_disturbs_no_user(self, scenes):
        assert scenes["with every channel in use"] == (
            "nothing fails, the ID 7; a program loaded before it right"
        )

    def test_one_that_is_no_id_is_refused(self, scenes):
        assert scenes["one that is no ID"] == "EINVAL, EINVAL, the ID 7"

    def test_one_with_no_privileges_may_not(self, scenes):
        assert scenes["by nobody"] == "EACCES"

    def test_it_need_not_wait_for_a_run_and_is_to_be_given_after_a_reset(
        self, scenes
    ):
        assert scenes["in a long run"] == (
            "nothing fails, the ID 8, the run goes on; "
            "after a reset the ID None, given again nothing fails, the ID 12"
        )


@pytest.fixture(scope="class")
def slow_scenes() -> dict[str, str]:
    """How each of the scenes went that are of a card that is slow to hear its
    users, by its name."""
    return the_scenes_of_the_id(
        a_slow_card(),
        "held_up",
        "many_at_once",
        "given_up",
        "reset_by_a_user",
        "reset_beneath",
        "unbound",
    )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenACardThatIsSlowToHearItsUsersIsGivenItsId:
    def test_an_answer_too_late_for_one_call_is_not_taken_for_the_nexts(
        self, slow_scenes
    ):
        assert slow_scenes["a long run in the way"] == (
            "ETIMEDOUT, and with the run over the ID 8; "
            "one that is no ID then EINVAL, another nothing, the ID 9"
        )

    def test_many_at_once_are_each_told_of_their_own(self, slow_scenes):
        assert slow_scenes["many at once"] == (
            "nothing, EINVAL, nothing, EINVAL, nothing, EINVAL; "
            "the ID one of theirs"
        )

    def test_those_that_are_killed_go_at_once_and_hold_up_no_reset(
        self, slow_scenes
    ):
        assert slow_scenes["given up on"] == (
            "each killed at once, the ring full; a reset done at once"
        )

    def test_a_reset_ends_a_call_that_waits_for_room(self, slow_scenes):
        assert slow_scenes["one more, which waits for room"] == "EIO"

    def test_a_reset_takes_the_id_and_it_can_be_given_again(self, slow_scenes):
        assert slow_scenes["after that reset"] == (
            "the ID None, given again nothing fails, the ID 12"
        )

    def test_a_users_reset_ends_a_call_though_the_card_is_soon_back(
        self, slow_scenes
    ):
        assert slow_scenes["a reset by a user"] == "EIO"

    def test_a_reset_behind_the_drivers_back_ends_a_call(self, slow_scenes):
        assert slow_scenes["a reset beneath"] == "EIO"

    def test_a_card_that_nobody_has_open_is_brought_up_for_it(
        self, slow_scenes
    ):
        assert slow_scenes["a card that is not up"] == (
            "nothing fails, the ID 15, eggs's job right"
        )

    def test_a_driver_that_goes_ends_a_call_and_the_one_behind_it(
        self, slow_scenes
    ):
        assert slow_scenes["the driver goes"] == (
            "at once, the calls ENODEV, ENODEV"
        )

    def test_a_driver_that_goes_takes_its_file_with_it(self, slow_scenes):
        assert slow_scenes["its file then"] == "gone"

    def test_a_driver_that_is_back_can_give_it_again(self, slow_scenes):
        assert slow_scenes["the driver is back"] == (
            "the ID None, given again nothing fails, the ID 17"
        )


@pytest.mark.long
@pytest.mark.platform
class TestWhenACardWithDataChannelsCannotBeGivenItsId:
    def test_one_that_its_host_cannot_boot_fails_with_the_boots_error(
        self, firmware, the_files
    ):
        said = the_scenes_of_the_id(
            a_shared_card(
                "Zephyr, which the driver boots", firmware, channels=CHANNELS
            ),
            "with_no_loader",
            files=the_files,
        )

        assert said["a card that cannot boot"] == "ENOENT"

    def test_one_that_refuses_what_is_an_id_is_told_apart(
        self, firmware, monkeypatch
    ):
        def refuse(firmware, channel, accelerator_id):
            yield from ()
            return accelerator_response.STATUS_UNKNOWN_OPCODE

        # 🎭 Of the cards there are, none would: the stand-in is taught to.
        monkeypatch.setattr(AcceleratorFirmware, "_assign_id", refuse)
        said = the_scenes_of_the_id(
            a_shared_card("the stand-in", firmware, channels=CHANNELS),
            "refused",
        )

        assert said["a card that knows no IDs"] == "EREMOTEIO"


@pytest.fixture(scope="class", params=["the stand-in", "Zephyr"])
def shared_blade(request, firmware) -> dict[str, str]:
    """How each of share_the_blade.py's scenes went, by its name: two cards of
    two data channels each on a scale-up link, on each firmware."""
    zephyr = request.param == "Zephyr"
    board = guest_accelerator(
        cards=2,
        firmware=None
        if zephyr
        else [scripted_firmware().script for _ in range(2)],
        scale_up=True,
        channels=2,
    )
    board.platform.build()
    if zephyr:
        for card in board.cards:
            board.platform.load_elf(firmware(IMAGE), via=card.cpu.socket)
    return the_scenes(
        board,
        program=GUEST_PROGRAMS / "share_the_blade.py",
        says="guest: shared blade: ",
    )


@pytest.mark.long
@pytest.mark.platform(scope="class")
class TestWhenAFabricManagerBringsCardsWithDataChannelsUpByTheirDriver:
    def test_the_fabric_is_ready_while_a_users_run_goes_on(self, shared_blade):
        assert shared_blade["beside spam's run"] == (
            "ready, and the run goes on"
        )

    def test_the_user_has_its_answers_and_its_programs_still(
        self, shared_blade
    ):
        assert shared_blade["spam's"] == (
            "run ends ABORTED as spam has it, the job behind it right, "
            "the same program again right"
        )

    def test_the_cards_have_their_ids_and_reach_each_other(self, shared_blade):
        assert shared_blade["the cards"] == "IDs as given"
        assert shared_blade["their all-reduce"] == "right"


@pytest.mark.long
@pytest.mark.platform
class TestWhenACardHasNoDataChannels:
    def test_its_one_file_gives_it_its_id(self, firmware):
        said = the_scenes_of_the_id(
            a_shared_card("the stand-in", firmware, channels=0),
            "with_no_data_channels",
        )

        assert said["no data channels"] == "its file not there, the ID 7"
