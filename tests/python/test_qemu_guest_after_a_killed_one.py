"""🐧 A QEMU guest finds the card as one that was killed left it.

The guest and its board are test_qemu_guest.py's. A QEMU that is killed says
nothing to the card, which the simulation goes on with: it is enabled still,
its rings in the memory of a guest that has gone, and a run may be under way.
Another QEMU then connects to the same socket, and its Linux has a card that
somebody else brought up. Both guests run
tools/guest/find_a_card_left_enabled.py, and the second says how the card did.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

import tempfile
from functools import partial

import pytest

from socpuppet.boards.guest_accelerator import listen
from test_qemu_guest import (
    KERNEL_ARGUMENTS,
    REPO,
    pytestmark,
    run_the_small_guest,
)
from test_qemu_guest_boots_cards import the_files
from test_qemu_guest_reads_a_cards_errors import (
    OF_THE_ERRORS,
    READS_A_CARDS_ERRORS,
    THE_FIRMWARES,
    THE_STAND_IN,
    ZEPHYR,
    ZEPHYR_FROM_HOST,
    a_card_that_fails,
)
from test_qemu_guest_shares_a_card import CHANNELS, a_shared_card, the_scenes

__all__ = ["pytestmark", "the_files"]

pytestmark = [pytestmark, pytest.mark.long]

FINDS_A_CARD = REPO / "tools" / "guest" / "find_a_card_left_enabled.py"
#: What the program says before the name of each scene.
OF_THE_CARD = "guest: left: "
KINDS = [THE_STAND_IN, ZEPHYR, ZEPHYR_FROM_HOST]


def after_a_killed_guest(
    board,
    *,
    left,
    files,
    program=FINDS_A_CARD,
    asked="find",
    says=OF_THE_CARD,
    meanwhile=lambda: None,
) -> dict[str, str]:
    """How each scene of the second guest's went, by its name.

    The first guest plays `left`, and its QEMU is killed once it has the card
    in use. The second runs `program`, which is `asked` for its scenes, and
    says each after `says`. Between the two, `meanwhile` is called.
    """
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        boot = partial(
            run_the_small_guest,
            board,
            listen(board, directory),
            directory,
            files=files,
        )
        boot(
            program=FINDS_A_CARD,
            kernel_arguments=f"{KERNEL_ARGUMENTS} SCENES={left}",
            is_over=lambda said: any(
                line.startswith(f"{OF_THE_CARD}in use: ") for line in said
            ),
        )
        meanwhile()
        said = boot(
            program=program,
            kernel_arguments=f"{KERNEL_ARGUMENTS} SCENES={asked}",
        )
    if f"{says}the end" not in said:
        pytest.fail(
            "The program did not get to its end. The guest said:\n"
            + "\n".join(said[-300:])
        )
    return dict(
        line.removeprefix(says).split(": ", 1)
        for line in said
        if line.startswith(says) and ": " in line.removeprefix(says)
    )


@pytest.fixture(scope="class", params=KINDS)
def found_with_a_program(request, firmware, the_files) -> dict[str, str]:
    """A card with no data channels, left with a program in it."""
    return after_a_killed_guest(
        a_shared_card(request.param, firmware, channels=0),
        left="leave_a_program",
        files=the_files,
    )


@pytest.fixture(scope="class", params=KINDS)
def found_with_a_run(request, firmware, the_files) -> dict[str, str]:
    """A card with data channels, left with two in use, and on one of them a
    run that never ends."""
    return after_a_killed_guest(
        a_shared_card(request.param, firmware, channels=CHANNELS),
        left="leave_a_run",
        files=the_files,
    )


#: How a card does that nobody had before.
AS_NEW = {
    "as found": "0 programs, 1 idle of 1 engines, the ID None",
    "the first guest's handle": "BAD_HANDLE",
    "a job": "right",
    "an activation": "right",
    "an ID": "11",
    "a job after that": "right",
}


@pytest.mark.platform(scope="class")
class TestWhenAGuestIsKilledWithAProgramInTheCard:
    def test_the_next_guest_has_the_card_as_new(self, found_with_a_program):
        assert found_with_a_program == AS_NEW | {"every user's job": "right"}


@pytest.mark.platform(scope="class")
class TestWhenAGuestIsKilledWithARunUnderWayOnADataChannel:
    def test_the_next_guest_has_the_card_as_new(self, found_with_a_run):
        assert found_with_a_run == AS_NEW | {
            "every user's job": "right, right, right"
        }


@pytest.mark.platform
class TestWhenAGuestIsKilledWithACardThatReportsItsErrors:
    def test_the_next_guests_kernel_logs_an_error_of_the_cards(
        self, firmware, the_files
    ):
        scenes = after_a_killed_guest(
            a_card_that_fails(THE_STAND_IN, firmware),
            left="leave_a_program",
            files=the_files,
            program=READS_A_CARDS_ERRORS,
            asked="one_corrected",
            says=OF_THE_ERRORS,
        )

        assert scenes["one corrected"] == (
            "error 1: MEMORY CORRECTED, at 0x800000"
        )

    def test_it_says_what_a_card_died_of_with_no_guest_there(
        self, firmware, the_files
    ):
        board = a_card_that_fails(THE_STAND_IN, firmware)

        scenes = after_a_killed_guest(
            board,
            left="leave_a_program",
            files=the_files,
            asked="say_the_log",
            meanwhile=lambda: board.card.memory_errors.inject(
                THE_FIRMWARES, corrected=False
            ),
        )

        assert scenes["it died"] == (
            "MEMORY, at 0x10. It is reset, and its users' programs are gone"
        )
        assert scenes["a job"] == "right"


@pytest.mark.platform
class TestWhenTheDriverTakesACardAgainThatItLetGoOf:
    def test_it_is_not_enabled_and_so_not_reset(self, firmware):
        scenes = the_scenes(
            a_shared_card(THE_STAND_IN, firmware, channels=0),
            "taken_again",
            program=FINDS_A_CARD,
            says=OF_THE_CARD,
        )

        assert scenes["taken again"] == "the ID 9, a job right"
