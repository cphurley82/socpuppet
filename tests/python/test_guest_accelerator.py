"""🐧 The accelerator cards with a QEMU guest as their host, without QEMU.

socpuppet.boards.guest_accelerator puts a VfioUserHost in front of each
card. These tests hold the board to what a guest will find there, with
socpuppet's own vfio-user client in QEMU's place (socpuppet.vfio_user);
the guest itself is tests/python/test_qemu_guest.py's.
"""

import functools
import json
import struct
import tempfile
from contextlib import ExitStack

import pytest

from card_programs import FLOAT, adding
from grid_talk import (
    by_the_rule,
    every_pair,
    what_was_reached,
    what_was_sent,
)
from socpuppet import _core
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
    scripted_firmware,
)
from socpuppet.boards.boot import from_host
from socpuppet.boards.grid import run_script, try_every_pair
from socpuppet.boards.guest_accelerator import (
    MOST_CARDS,
    guest_accelerator,
    guest_grid,
    listen,
    qemu_arguments,
)
from socpuppet.boards.scale_up import SWITCH_CLASS, SWITCH_DEVICE_ID
from socpuppet.errors import NoEngine
from socpuppet.fabric_manager import FabricManager
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.regs import accelerator_rings, accelerator_telemetry
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio_user import (
    SharedMemory,
    VfioUserClient,
    VfioUserFunction,
    connect_to_the_blade,
)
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


class TestAGuestAcceleratorBoardOfCardsWithDataChannels:
    def test_has_a_vector_in_front_of_each_card_for_each_of_its_channels(self):
        board = guest_accelerator(cards=2, channels=3)

        assert [
            (card.channels, host.component.vectors)
            for card, host in zip(board.cards, board.hosts, strict=True)
        ] == [(3, 1 + 3)] * 2

    def test_on_a_grid_has_one_more_for_the_links_to_its_neighbours(self):
        board = guest_grid(rows=1, columns=2, channels=3)

        assert [host.component.vectors for host in board.hosts] == [
            1 + 3 + 1
        ] * 2


class TestAGuestAcceleratorBoardOfCardsWithSeveralEngines:
    def test_gives_each_card_so_many(self):
        board = guest_accelerator(cards=2, engines=4)

        assert [len(card.engines) for card in board.cards] == [4, 4]

    def test_on_a_grid_gives_each_card_so_many_too(self):
        board = guest_grid(rows=1, columns=2, engines=4)

        assert [len(card.engines) for card in board.cards] == [4, 4]

    def test_gives_each_card_one_unless_it_is_asked_for_more(self):
        board = guest_accelerator(cards=2)

        assert [len(card.engines) for card in board.cards] == [1, 1]


class TestAGuestAcceleratorBoardOfCardsThatReportTheirErrors:
    def test_has_one_more_vector_in_front_of_each_for_its_events(self):
        board = guest_accelerator(cards=2, channels=3, errors=True)

        assert [host.component.vectors for host in board.hosts] == [
            1 + 3 + 1
        ] * 2


class TestAGuestAcceleratorBoardOfCardsWithTelemetry:
    def test_has_sensors_on_each_card(self):
        board = guest_accelerator(cards=2, errors=True, telemetry=True)

        assert all(card.sensors is not None for card in board.cards)

    def test_serves_the_telemetry_page_after_each_cards_registers(self):
        board = guest_accelerator(cards=2, errors=True, telemetry=True)

        sizes = [host.component.function_size for host in board.hosts]
        assert (
            sizes == [accelerator_rings.SIZE + accelerator_telemetry.SIZE] * 2
        )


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


class TestAGuestGrid:
    def test_has_rows_times_columns_cards_and_no_switch(self):
        board = guest_grid(rows=2, columns=3)

        assert len(board.hosts) == 6
        assert board.switch is None

    def test_with_boot_from_host_has_cards_with_no_flash(self):
        board = guest_grid(rows=1, columns=2, boot=from_host)

        assert [
            (card.frontend.component.boots_from_host, card.boot_flash)
            for card in board.cards
        ] == [(True, None)] * 2

    @pytest.mark.parametrize(
        ("rows", "columns", "says"),
        [
            pytest.param(1, 1, "at least two chips", id="one card"),
            pytest.param(-2, -2, "at least two chips", id="less than none"),
            pytest.param(
                1, MOST_CARDS + 1, f"1 to {MOST_CARDS}", id="one too many"
            ),
        ],
    )
    def test_of_a_size_a_guest_cannot_be_given_is_refused_saying_why(
        self, rows, columns, says
    ):
        with pytest.raises(ValueError, match=says):
            guest_grid(rows=rows, columns=columns)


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
        assert [device["driver"] for device in devices] == [
            "vfio-user-pci",
            "vfio-user-pci",
        ]
        assert [device["socket"] for device in devices] == [
            {"path": str(socket), "type": "unix"} for socket in sockets
        ]

    # 🎓 QEMU's own patience, 5 s, is a real card's: a simulated one answers
    # when what its process computes is done, and QEMU hangs up on it if not.
    def test_have_qemu_wait_a_minute_for_a_simulated_cards_answer(
        self, tmp_path
    ):
        arguments = qemu_arguments([tmp_path / "card0.sock"], memory_mib=256)

        (device,) = [
            json.loads(each) for each in values_of(arguments, "-device")
        ]
        assert device["x-msg-timeout"] == 60_000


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
class TestWhenAClientsUsersActivateProgramsOnACard:
    def test_each_has_the_cards_engine_in_its_turn(self):
        board = guest_accelerator(
            firmware=[scripted_firmware().script], channels=1
        )
        board.platform.build()
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            sockets = listen(board, directory)
            refusal, answers = as_the_guest(
                board.platform,
                board.hosts,
                lambda: said_as_users_activate(sockets[0]),
                patience=PATIENCE,
            )

        assert isinstance(refusal, NoEngine)
        assert answers == [a_float(1.5), a_float(2.5), a_float(10.5)]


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
            sockets = listen(board, directory)
            links = as_the_guest(
                board.platform,
                board.far_ends,
                lambda: links_once_brought_up(sockets),
                patience=PATIENCE,
            )

        assert links == [True] * cards


@pytest.mark.platform
@pytest.mark.skipif(
    not _core.has_vfio_user,
    reason=(
        "this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user"
    ),
)
class TestWhenAClientConnectsToAGridsSockets:
    def test_it_brings_the_fabric_up_and_every_card_reaches_every_other(self):
        rows, columns = 2, 3
        board = guest_grid(
            rows=rows,
            columns=columns,
            firmware=[
                scripted_firmware().script for _ in range(rows * columns)
            ],
        )
        board.platform.build()
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            sockets = listen(board, directory)
            said = as_the_guest(
                board.platform,
                board.far_ends,
                lambda: said_of_the_grid_at(sockets, columns=columns),
                patience=PATIENCE,
            )

        assert what_was_reached(said) == every_pair(rows, columns)
        assert what_was_sent(said) == by_the_rule(rows, columns)


def said_of_the_grid_at(sockets, *, columns) -> list[str]:
    """What the client says, a line each, as it brings up the grid of the
    cards at `sockets`, `columns` to a row, and tries every pair."""
    said = []

    def say(line):
        yield from ()
        said.append(line)

    with ExitStack() as opened:
        functions = [
            opened.enter_context(VfioUserFunction(socket)) for socket in sockets
        ]
        memory = opened.enter_context(SharedMemory(len(functions) * SHARE))
        for function in functions:
            function.share(memory)
        host = UserSpaceHost(memory)
        cards = [
            host.open_card(function, memory_size=SHARE)
            for function in functions
        ]
        forwarders = [
            host.carry_out(forwarder_of(host.registers_of(function)))
            for function in functions
        ]
        host.carry_out(
            run_script(
                functools.partial(try_every_pair, say=say),
                forwarders,
                cards,
                columns=columns,
                say=say,
            )
        )
    return said


def said_as_users_activate(socket):
    """What the users of the card at `socket`, of one engine, are told: how
    the card refuses one an activation while another has the engine, and the
    output of each run of theirs."""

    def steps(card):
        spam = yield from card.open_channel()
        spams = yield from spam.activate((yield from spam.load(adding(1))))
        first = yield from spam.execute(spams, a_float(0.5), FLOAT)
        second = yield from spam.execute(spams, a_float(1.5), FLOAT)
        handle = yield from card.load(adding(10))
        try:
            yield from card.activate(handle)
        except NoEngine as error:
            refusal = error
        answers = []
        # The later first, which has to keep the other's.
        answers.append((yield from spam.wait(second)))
        answers.insert(0, (yield from spam.wait(first)))
        yield from spam.deactivate(spams)
        cards = yield from card.activate(handle)
        answers.append((yield from card.run(cards, a_float(0.5), FLOAT)))
        yield from spam.close()
        return refusal, answers

    with VfioUserFunction(socket) as function, SharedMemory(SHARE) as memory:
        function.share(memory)
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=SHARE)
        return host.carry_out(steps(card))


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def links_once_brought_up(sockets) -> list[bool]:
    """Whether each of the switch's ports' links is up, as the fabric
    manager says once it has brought the fabric of the cards at `sockets`
    up."""
    with connect_to_the_blade(sockets, memory_per_card=SHARE) as blade:
        fabric = FabricManager(blade.switch, blade.cards)
        ids = [0x0A + number for number in range(len(blade.cards))]
        blade.host.carry_out(fabric.bring_up(ids))
        return blade.host.carry_out(fabric.links())


def values_of(arguments: list[str], option: str) -> list[str]:
    """What each of `option` in `arguments` is given, in order."""
    return [
        arguments[index + 1]
        for index, each in enumerate(arguments)
        if each == option
    ]
