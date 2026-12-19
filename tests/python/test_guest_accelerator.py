"""🐧 The accelerator cards with a QEMU guest as their host, without QEMU.

socpuppet.boards.guest_accelerator puts a VfioUserHost in front of each
card. These tests hold the board to what a guest will find there, with
socpuppet's own vfio-user client in QEMU's place (socpuppet.vfio_user);
the guest itself is tests/python/test_qemu_guest.py's.
"""

import json
import tempfile

import pytest

from socpuppet import _core
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
    scripted_firmware,
)
from socpuppet.boards.guest_accelerator import (
    MOST_CARDS,
    guest_accelerator,
    listen,
    qemu_arguments,
)
from socpuppet.vfio_user import VfioUserClient
from vfio_user_guest import as_the_guest

#: How long, on the wall, a client is waited for: far longer than the
#: second it takes, so that one that never finishes fails rather than
#: hangs.
PATIENCE = 30.0


class TestAGuestAcceleratorBoard:
    def test_has_a_host_in_each_cards_group(self):
        board = guest_accelerator(cards=3)

        assert [host.path for host in board.hosts] == [
            "card.host",
            "card1.host",
            "card2.host",
        ]

    def test_says_each_card_is_the_puppets_accelerator(self):
        board = guest_accelerator(cards=2)

        for host in board.hosts:
            assert host.component.vendor_id == VENDOR_ID
            assert host.component.device_id == DEVICE_ID
            assert host.component.class_code == ACCELERATOR_CLASS

    @pytest.mark.parametrize("cards", [0, MOST_CARDS + 1])
    def test_with_a_number_of_cards_a_guest_has_no_room_for_is_refused(
        self, cards
    ):
        with pytest.raises(ValueError, match=f"1 to {MOST_CARDS}"):
            guest_accelerator(cards=cards)

    def test_given_a_script_for_each_card_but_one_is_refused(self):
        with pytest.raises(ValueError, match="one for each card"):
            guest_accelerator(cards=2, firmware=[scripted_firmware().script])


class TestQemusArguments:
    def test_share_the_guests_memory_and_ask_for_all_of_it(self):
        arguments = qemu_arguments([], memory_mib=256)

        (backend,) = [
            each.split(",")
            for each in values_of(arguments, "-object")
            if "id=mem" in each.split(",")
        ]
        assert backend[0] == "memory-backend-memfd"
        assert "size=256M" in backend
        assert "share=on" in backend
        assert values_of(arguments, "-m") == ["256M"]
        assert "memory-backend=mem" in values_of(arguments, "-machine")

    def test_put_a_vfio_user_device_at_each_socket(self, tmp_path):
        sockets = [tmp_path / "card0.sock", tmp_path / "card1.sock"]

        arguments = qemu_arguments(sockets, memory_mib=256)

        devices = [json.loads(each) for each in values_of(arguments, "-device")]
        assert devices == [
            {
                "driver": "vfio-user-pci",
                "socket": {"path": str(socket), "type": "unix"},
            }
            for socket in sockets
        ]


@pytest.mark.platform
@pytest.mark.skipif(
    not _core.has_vfio_user,
    reason=(
        "this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user"
    ),
)
class TestWhenAClientConnectsToEachCardsSocket:
    def test_each_says_it_is_the_puppets_accelerator(self):
        board = guest_accelerator(
            cards=2, firmware=[scripted_firmware().script for _ in range(2)]
        )
        board.platform.build()
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            sockets = listen(board, directory)

            def guest() -> list[tuple[int, int, int]]:
                found = []
                for socket in sockets:
                    with VfioUserClient(socket) as client:
                        found.append(client.identity())
                return found

            found = as_the_guest(
                board.platform, board.hosts, guest, patience=PATIENCE
            )

        assert found == [(VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS)] * 2


def values_of(arguments: list[str], option: str) -> list[str]:
    """What each of `option` in `arguments` is given, in order."""
    return [
        arguments[index + 1]
        for index, each in enumerate(arguments)
        if each == option
    ]
