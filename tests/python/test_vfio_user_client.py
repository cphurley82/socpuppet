"""🐧 A program in this machine's Python drives a card, as a vfio-user client.

QEMU's `vfio-user-pci` is the client a guest has; this process can be one
too (socpuppet.vfio_user). Here a card is served by `sp.VfioUserHost`, and
a program that is a client drives it with the runtime's `Card`, its steps
carried out by `UserSpaceHost`: the card's registers, its DMA and its
interrupt all crossing the socket. They run only in a build with
libvfio-user.
"""

from __future__ import annotations

import contextlib
import signal
import struct
import tempfile

import pytest

from processes import start_python
from socpuppet import _core
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.boards.guest_accelerator import guest_accelerator, listen
from socpuppet.tensor_operations import MATMUL
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio_user import SharedMemory, VfioUserFunction
from vfio_user_guest import as_the_guest

pytestmark = [
    pytest.mark.platform,
    pytest.mark.skipif(
        not _core.has_vfio_user,
        reason="🐧 this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
    ),
]

#: How much memory the client shares with the card, unless a test says.
MEMORY_SIZE = 0x1_0000
#: How long, on the wall, the client is waited for: far longer than the
#: second or so a job takes, so that one that never finishes fails rather
#: than hangs.
PATIENCE = 60.0
#: A huge page, the most memory a program in M51's guest gave a card.
HUGE_PAGE = 2 * 1024 * 1024


def floats(*values: float) -> bytes:
    """`values` as the card keeps them: little-endian 32-bit floats."""
    return struct.pack(f"<{len(values)}f", *values)


#: A job with an answer worked out by hand: the 2 by 3 matrix X times the
#: 3 by 2 matrix W is Y.
X = floats(1, 0, 2, 0, 1, 1)
W = floats(1, 2, 3, 4, 5, 6)
Y = floats(11, 14, 8, 10)


def matrices() -> Program:
    """The program the card runs: its input times W."""
    program = Program()
    x = program.input(len(X))
    y = program.scratch(len(Y))
    program.step(MATMUL, [x, program.constant(W)], y, parameters=(2, 3, 2))
    program.output(y)
    return program


class TestWhenAProgramConnectsToACardsSocket:
    def test_the_function_says_it_is_the_puppets_accelerator(self):
        def program(socket):
            with VfioUserFunction(socket) as function:
                return function.identity

        assert as_a_client_of_a_card(program) == (
            VENDOR_ID,
            DEVICE_ID,
            ACCELERATOR_CLASS,
        )


class TestWhenAProgramDrivesACardServedByVfioUser:
    def test_the_card_runs_a_job_and_its_interrupt_reaches_the_program(self):
        def program(socket):
            with (
                VfioUserFunction(socket) as function,
                SharedMemory(MEMORY_SIZE) as memory,
            ):
                function.share(memory)
                host = UserSpaceHost(memory)
                card = host.open_card(function, memory_size=MEMORY_SIZE)
                handle = host.carry_out(card.load(matrices().image()))
                answer = host.carry_out(card.run(handle, X, len(Y)))
                return answer, function.interrupts()

        answer, interrupts = as_a_client_of_a_card(program)

        assert answer == Y
        # The driver waits for one only when a response is not in yet, and
        # here it was each time; but the card sent them.
        assert interrupts >= 1


class TestWhenAProgramDrivesACardThatBootsFromIt:
    def test_it_boots_the_card_which_then_runs_a_job(self):
        def program(socket):
            with (
                VfioUserFunction(socket) as function,
                SharedMemory(MEMORY_SIZE) as memory,
            ):
                function.share(memory)
                host = UserSpaceHost(memory)
                card = host.open_card(
                    function, memory_size=MEMORY_SIZE, images=scripted_images()
                )
                handle = host.carry_out(card.load(matrices().image()))
                return host.carry_out(card.run(handle, X, len(Y)))

        assert as_a_client_of_a_card(program, boot=from_host) == Y


class TestWhenAProgramIsKilledWithTheCardOpen:
    """It said nothing to the card, which it leaves enabled."""

    def test_the_card_runs_the_next_programs_job(self):
        def program(socket):
            killed = start_python(f"""
                import os, signal
                from test_vfio_user_client import *

                with opened_card({str(socket)!r}) as (host, card):
                    host.carry_out(card.load(matrices().image()))
                    os.kill(os.getpid(), signal.SIGKILL)
            """)
            _, said = killed.communicate(timeout=PATIENCE)
            assert killed.returncode == -signal.SIGKILL, said
            with opened_card(socket) as (host, card):
                handle = host.carry_out(card.load(matrices().image()))
                return host.carry_out(card.run(handle, X, len(Y)))

        assert as_a_client_of_a_card(program) == Y


class TestWhenTheSharedMemoryIsBiggerThanAHugePage:
    def test_a_job_whose_program_and_input_fill_it_is_answered(self):
        # A row of ones times a column of ones, each more than a huge page.
        count = HUGE_PAGE // 4 + 1
        ones = floats(*[1.0] * count)
        program = Program()
        row = program.input(len(ones))
        total = program.scratch(4)
        program.step(
            MATMUL,
            [row, program.constant(ones)],
            total,
            parameters=(1, count, 1),
        )
        program.output(total)
        size = 4 * HUGE_PAGE

        def client(socket):
            with (
                VfioUserFunction(socket) as function,
                SharedMemory(size) as memory,
            ):
                function.share(memory)
                host = UserSpaceHost(memory)
                card = host.open_card(function, memory_size=size)
                handle = host.carry_out(card.load(program.image()))
                return host.carry_out(card.run(handle, ones, 4))

        assert as_a_client_of_a_card(client) == floats(count)


@contextlib.contextmanager
def opened_card(socket):
    """The card at `socket`, enabled, and the host that drives it."""
    with (
        VfioUserFunction(socket) as function,
        SharedMemory(MEMORY_SIZE) as memory,
    ):
        function.share(memory)
        host = UserSpaceHost(memory)
        yield host, host.open_card(function, memory_size=MEMORY_SIZE)


def as_a_client_of_a_card(program, *, boot=None):
    """`program(socket)`'s answer, run as the client of a card at `socket`.

    The card runs 🎭 the stand-in for its firmware, and is served by its
    host while `program` runs (`as_the_guest`). `boot` is how it boots:
    itself, or `from_host`.
    """
    board = guest_accelerator(
        cards=1, firmware=[scripted_firmware().script], boot=boot
    )
    board.platform.build()
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        (socket,) = listen(board, directory)
        return as_the_guest(
            board.platform,
            board.hosts,
            lambda: program(socket),
            patience=PATIENCE,
        )
