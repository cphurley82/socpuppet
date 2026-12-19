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
from socpuppet.boards.scale_up import SWITCH_CLASS, SWITCH_DEVICE_ID
from socpuppet.fabric_manager import FabricManager
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio_user import SharedMemory, VfioUserClient, VfioUserFunction
from vfio_user_guest import as_the_guest

#: How long, on the wall, a client is waited for: far longer than the
#: second it takes, so that one that never finishes fails rather than
#: hangs.
PATIENCE = 30.0
#: How much of the client's memory each card's driver is given.
SHARE = 0x1_0000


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

    def test_has_no_switch_unless_it_is_asked_for_one(self):
        board = guest_accelerator(cards=2)

        assert board.switch is None


class TestAGuestAcceleratorBoardWithTheScaleUpLink:
    def test_serves_the_switchs_management_function_from_a_host_of_its_own(
        self,
    ):
        board = guest_accelerator(cards=4, scale_up=True)

        assert board.switch.host.path == "switch.host"

    def test_has_the_switch_and_every_cards_host_to_pump(self):
        board = guest_accelerator(cards=2, scale_up=True)

        assert [far_end.path for far_end in board.far_ends] == [
            "card.host",
            "card1.host",
            "switch.host",
        ]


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


@pytest.mark.platform
@pytest.mark.skipif(
    not _core.has_vfio_user,
    reason=(
        "this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user"
    ),
)
class TestWhenAClientConnectsToTheScaleUpLinksSockets:
    def test_the_last_says_it_is_the_switch(self):
        board = guest_accelerator(
            cards=2,
            firmware=[scripted_firmware().script for _ in range(2)],
            scale_up=True,
        )
        board.platform.build()
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            sockets = listen(board, directory)

            def guest() -> tuple[int, int, int]:
                with VfioUserClient(sockets[-1]) as client:
                    return client.identity()

            found = as_the_guest(
                board.platform, board.far_ends, guest, patience=PATIENCE
            )

        assert found == (VENDOR_ID, SWITCH_DEVICE_ID, SWITCH_CLASS)

    def test_a_fabric_manager_finds_each_cards_link_up_on_the_switch(self):
        cards = 2
        board = guest_accelerator(
            cards=cards,
            firmware=[scripted_firmware().script for _ in range(cards)],
            scale_up=True,
        )
        board.platform.build()
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            *at_cards, at_switch = listen(board, directory)

            def guest() -> list[bool]:
                with (
                    SharedMemory(cards * SHARE) as memory,
                    VfioUserFunction(at_switch) as switch,
                    VfioUserFunction(at_cards[0]) as one,
                    VfioUserFunction(at_cards[1]) as other,
                ):
                    host = UserSpaceHost(memory)
                    opened = []
                    for card in (one, other):
                        card.share(memory)
                        opened.append(host.open_card(card, memory_size=SHARE))
                    fabric = FabricManager(host.open_switch(switch), opened)
                    host.carry_out(fabric.bring_up([0x0A, 0x2B]))
                    return host.carry_out(fabric.links())

            links = as_the_guest(
                board.platform, board.far_ends, guest, patience=PATIENCE
            )

        assert links == [True] * cards


def values_of(arguments: list[str], option: str) -> list[str]:
    """What each of `option` in `arguments` is given, in order."""
    return [
        arguments[index + 1]
        for index, each in enumerate(arguments)
        if each == option
    ]
