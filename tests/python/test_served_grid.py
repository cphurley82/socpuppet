"""🧦 A grid's cards, served from a process of their own to connect to.

A program of this machine's that is the grid's head node, as a client of
vfio-user, needs the simulation running beside it: the cards in rows and
columns, joined by their links, a socket listening for each. That is
`serve_in_a_process` with `rows` and `columns`, and `connect_to_the_grid`
is the client's half. Here the client brings the fabric up with `sp.GridFabricManager` and
has every card try every other, on 🎭 the stand-in for the cards' firmware
and on their Zephyr firmware, with the cards in one process and with each
in a process of its own (`cores=`). These need a build with libvfio-user.
"""

import contextlib
import functools
import tempfile

import pytest

import socpuppet as sp
from card_with_a_cpu import boots_from_its_host, images_for
from counting_reads import ONLY_THE_RESET, CountingReads, idle_then_reset
from grid_talk import by_the_rule, every_pair, what_was_reached, what_was_sent
from socpuppet import _core
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    MEMORY_SIZE,
    VENDOR_ID,
)
from socpuppet.boards.grid import (
    load_every_pair,
    pairs_that_do_not_reach,
    run_script,
    try_every_pair,
)
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.fabric_manager import LOOKS, CardBooted
from socpuppet.grid_fabric_manager import GridFabricManager
from socpuppet.vfio_user import (
    VfioUserClient,
    connect_to_the_blade,
    connect_to_the_grid,
)

pytestmark = pytest.mark.skipif(
    not _core.has_vfio_user,
    reason="🐧 this build has no libvfio-user: uv run python "
    "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
)

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: Memory for a card, more than a card has unless it is given it.
MORE = 4 * MEMORY_SIZE
#: Memory shared with each card: a little, for its rings and two programs.
SHARE = 64 * 1024


class TestWhenAGridIsServedInAProcess:
    def test_a_client_finds_a_card_at_each_socket_and_no_switch(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(directory, rows=2, columns=3) as served,
        ):
            found = [identity_at(socket) for socket in served.sockets]

        assert found == [(VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS)] * 6

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize(
        "cores",
        [
            pytest.param(1, id="one process"),
            pytest.param(6, id="a process a card"),
        ],
    )
    def test_its_fabric_comes_up_and_every_card_reaches_every_other(
        self, firmware, cards_run, cores
    ):
        rows, columns = 2, 3
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory,
                rows=rows,
                columns=columns,
                card_image=firmware(IMAGE) if cards_run == "Zephyr" else None,
                cores=cores,
            ) as served,
            connect_to_the_grid(served.sockets, memory_per_card=SHARE) as grid,
        ):
            said = said_as_every_pair_is_tried(grid, columns=columns)

        assert what_was_reached(said) == every_pair(rows, columns)
        assert what_was_sent(said) == by_the_rule(rows, columns)


class TestWhenAGridsCardsBootFromTheProcessThatOpensThem:
    @pytest.mark.parametrize(
        ("cards_run", "cores"),
        [
            pytest.param("the stand-in", 1, id="the stand-in, one process"),
            pytest.param("Zephyr", 4, id="Zephyr, a process a card"),
        ],
    )
    def test_one_that_is_reset_is_booted_again_and_reaches_every_other(
        self, firmware, cards_run, cores
    ):
        ids = [0x0A, 0x0B, 0x0C, 0x0D]
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory,
                rows=2,
                columns=2,
                cores=cores,
                **boots_from_its_host(firmware, cards_run),
            ) as served,
            connect_to_the_grid(
                served.sockets,
                memory_per_card=SHARE,
                images=images_for(firmware, cards_run),
            ) as grid,
        ):
            fabric = GridFabricManager(grid.forwarders, grid.cards, columns=2)
            grid.host.carry_out(fabric.bring_up(ids))
            served.tell("reset 1")
            said = grid.host.carry_out(until_it_has_booted(fabric, card=1))
            loaded = grid.host.carry_out(load_every_pair(grid.cards, ids))
            unreached = grid.host.carry_out(
                pairs_that_do_not_reach(grid.cards, ids, loaded)
            )

        assert CardBooted(1) in said
        assert unreached == []


class TestWhenAGridsManagerWaitsForTheForwardersInterrupts:
    @pytest.mark.parametrize(
        "cores",
        [
            pytest.param(1, id="one process"),
            pytest.param(4, id="a process a card"),
        ],
    )
    def test_it_reads_nothing_while_no_link_changes_and_sees_a_card_reset(
        self, cores
    ):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, rows=2, columns=2, cores=cores
            ) as served,
            connect_to_the_grid(served.sockets, memory_per_card=SHARE) as grid,
        ):
            forwarders = [CountingReads(each) for each in grid.forwarders]
            fabric = GridFabricManager(
                forwarders,
                grid.cards,
                columns=2,
                interrupt=grid.host.interrupt,
            )
            grid.host.carry_out(fabric.bring_up([0x0A, 0x0B, 0x0C, 0x0D]))
            watched = grid.host.carry_out(
                idle_then_reset(fabric, forwarders, grid.cards[1].reset())
            )

        assert watched == ONLY_THE_RESET


class TestWhenAGridsCardsAreServedWithMoreMemory:
    def test_each_says_it_has_more(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, rows=1, columns=2, memory_size=MORE
            ) as served,
            connect_to_the_grid(served.sockets, memory_per_card=SHARE) as grid,
        ):
            sizes = [
                grid.host.carry_out(card.identify()).memory_size
                for card in grid.cards
            ]

        assert all(size > MEMORY_SIZE for size in sizes), sizes


class TestWhenCardsAreServedForSeveralUsers:
    @pytest.mark.parametrize(
        ("cards", "connect"),
        [
            pytest.param(
                {"cards": 2, "scale_up": True},
                connect_to_the_blade,
                id="on a switch",
            ),
            pytest.param(
                {"rows": 1, "columns": 2}, connect_to_the_grid, id="on a grid"
            ),
        ],
    )
    def test_each_card_has_the_channels_and_the_engines_asked_for(
        self, cards, connect
    ):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, **cards, channels=2, engines=3
            ) as served,
            connect(served.sockets, memory_per_card=SHARE) as there,
        ):
            engines = [
                there.host.carry_out(card.identify()).engines
                for card in there.cards
            ]
            channels = [
                there.host.carry_out(channels_of(card)) for card in there.cards
            ]

        assert engines == [3, 3]
        assert channels == [2, 2]


def channels_of(card):
    """Steps that open every channel `card` has to give: how many."""
    opened = 0
    with contextlib.suppress(sp.NoChannel):
        while True:
            yield from card.open_channel()
            opened += 1
    return opened


def until_it_has_booted(fabric, *, card):
    """Steps that mend `fabric` until it has booted `card` again: the word
    that resets the card is on its way to it meanwhile."""
    said = []
    for _ in range(LOOKS):
        said += yield from fabric.mend_until_whole()
        if CardBooted(card) in said:
            break
        yield from fabric.watch()
    return said


def identity_at(socket):
    """Who the function at `socket` says it is."""
    with VfioUserClient(socket) as client:
        return client.identity()


def said_as_every_pair_is_tried(grid, *, columns) -> list[str]:
    """What the head node says, a line each, as it brings the fabric up
    and has every card read and write a word of every other's memory."""
    said = []

    def say(line):
        yield from ()
        said.append(line)

    grid.host.carry_out(
        run_script(
            functools.partial(try_every_pair, say=say),
            grid.forwarders,
            grid.cards,
            columns=columns,
            say=say,
            interrupt=grid.host.interrupt,
        )
    )
    return said
