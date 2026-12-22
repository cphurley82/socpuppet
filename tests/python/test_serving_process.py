"""🧵 The cards' simulation, as a process of its own to connect to.

A program that drives the cards from outside the simulation, as a client
of vfio-user, needs the simulation running beside it: the cards' board
built, a socket listening for each card (and the switch), and the
platform pumped. `serve_in_a_process` starts that process and hands back
the sockets; it ends when it is told to, or when the program that
started it goes, and leaves nothing behind. These need a build with
libvfio-user; the program here is a plain process that builds no
platform of its own.
"""

from __future__ import annotations

import os
import signal
import tempfile
import time

import pytest

from processes import start_python
from socpuppet import _core
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    MEMORY_SIZE,
    VENDOR_ID,
)
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.boards.scale_up import SWITCH_CLASS, SWITCH_DEVICE_ID
from socpuppet.errors import StaleHandle
from socpuppet.tensor_operations import COPY
from socpuppet.vfio_user import VfioUserClient, connect_to_the_blade

pytestmark = pytest.mark.skipif(
    not _core.has_vfio_user,
    reason="🐧 this build has no libvfio-user: uv run python "
    "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
)

#: Memory for a card, more than a card has unless it is given it.
MORE = 4 * MEMORY_SIZE
#: Memory shared with each card: a little, as nothing is loaded.
SHARE = 64 * 1024

#: How long, on the wall, a process is given to end once it should:
#: far longer than the moment it takes, so that one that never ends fails.
PATIENCE = 30.0


class TestWhenTheCardsAreServedInAProcess:
    def test_a_client_finds_a_card_at_each_socket_and_the_switch_last(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(directory, cards=2, scale_up=True) as served,
        ):
            found = [identity_at(socket) for socket in served.sockets]

        assert found == [
            (VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS),
            (VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS),
            (VENDOR_ID, SWITCH_DEVICE_ID, SWITCH_CLASS),
        ]


class TestWhenACardIsServedWithMoreMemory:
    def test_it_says_it_has_more(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=1, scale_up=True, memory_size=MORE
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            identity = blade.host.carry_out(blade.cards[0].identify())

        assert identity.memory_size > MEMORY_SIZE


class TestWhenTheProcessIsToldToResetACard:
    def test_the_program_that_has_the_card_finds_it_was_reset(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(directory, cards=2, scale_up=True) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            kept, reset = (
                blade.host.carry_out(card.load(a_program().image()))
                for card in blade.cards
            )

            served.tell("reset 1")

            assert goes_stale_within(PATIENCE, blade, card=1, handle=reset)
            assert not goes_stale_within(0, blade, card=0, handle=kept)

    def test_a_line_it_does_not_know_ends_nothing(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(directory, cards=1) as served,
        ):
            served.tell("reset the parrot")

            assert identity_at(served.sockets[0])[1] == DEVICE_ID


class TestWhenTheProcessIsToldToStop:
    def test_it_ends_well_and_takes_its_sockets_with_it(self):
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            with serve_in_a_process(directory, cards=1) as served:
                status = served.stop()

            assert status == 0
            assert not any(socket.exists() for socket in served.sockets)


class TestWhenTheProcessIsSentSigterm:
    def test_it_ends_well(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(directory, cards=1) as served,
        ):
            os.kill(served.pid, signal.SIGTERM)
            assert served.wait(PATIENCE) == 0


class TestWhenTheProcessCannotServe:
    def test_starting_it_fails_saying_so(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            pytest.raises(RuntimeError, match="before it said where"),
        ):
            serve_in_a_process(directory, card_image="nothing-at-all.elf")


class TestWhenTheProgramThatStartedItGoesWithoutAWord:
    def test_the_process_ends_too(self):
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            program = start_python(
                f"""
                import os
                from socpuppet.boards.guest_accelerator import (
                    serve_in_a_process,
                )

                served = serve_in_a_process({directory!r}, cards=1)
                print(served.pid, flush=True)
                os._exit(0)
                """
            )
            pid = int(program.stdout.readline())
            program.wait()

            assert ended_within(pid, PATIENCE)


def identity_at(socket):
    """Who the function at `socket` says it is."""
    with VfioUserClient(socket) as client:
        return client.identity()


def a_program():
    """The least program there is: it copies its input to its output."""
    program = Program()
    output = program.scratch(16)
    program.step(COPY, [program.input(16)], output)
    program.output(output)
    return program


def goes_stale_within(seconds: float, blade, *, card: int, handle) -> bool:
    """Whether `handle` goes stale within `seconds`: its card was reset."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            blade.host.carry_out(blade.cards[card].check(handle))
        except StaleHandle:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)


def ended_within(pid: int, seconds: float) -> bool:
    """Whether the process `pid` has ended, or does within `seconds`.

    It is not this process's child, so it is looked for rather than waited.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False
