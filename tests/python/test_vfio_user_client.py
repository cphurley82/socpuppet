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
import mmap
import os
import select
import struct
import tempfile

import pytest

from socpuppet import _core
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator, listen
from socpuppet.tensor_operations import MATMUL
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio_user import BAR0, MSIX, VfioUserClient
from vfio_user_guest import as_the_guest, memory_to_share

#: How much memory the client shares with the card.
MEMORY_SIZE = 0x1_0000
#: How long, on the wall, the client is waited for: far longer than the
#: second or so a job takes, so that one that never finishes fails rather
#: than hangs.
PATIENCE = 60.0


@pytest.mark.skipif(
    not _core.has_vfio_user,
    reason="🐧 this build has no libvfio-user: uv run python "
    "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
)
@pytest.mark.platform
class TestWhenAProgramDrivesACardServedByVfioUser:
    def test_the_card_runs_a_job_and_answers_by_its_interrupt(self):
        board = guest_accelerator(
            cards=1, firmware=[scripted_firmware().script]
        )
        board.platform.build()
        with tempfile.TemporaryDirectory() as directory:
            (socket,) = listen(board, directory)

            def program() -> tuple[bytes, int]:
                with (
                    VfioUserClient(socket) as client,
                    SharedMemory(client) as memory,
                    ClientFunction(client) as function,
                ):
                    host = UserSpaceHost(memory)
                    card = host.open_card(function, memory_size=MEMORY_SIZE)
                    handle = host.carry_out(card.load(MATRICES.image()))
                    answer = host.carry_out(card.run(handle, X, len(Y)))
                    return answer, function.interrupts()

            answer, interrupts = as_the_guest(
                board.platform, board.hosts, program, patience=PATIENCE
            )

        assert answer == Y
        # The driver waits for one only when a response is not in yet, and
        # here it was each time; but the card sent them.
        assert interrupts >= 1


def floats(*values: float) -> bytes:
    """`values` as the card keeps them: little-endian 32-bit floats."""
    return struct.pack(f"<{len(values)}f", *values)


#: A job with an answer worked out by hand: the 2 by 3 matrix X times the
#: 3 by 2 matrix W is Y.
X = floats(1, 0, 2, 0, 1, 1)
W = floats(1, 2, 3, 4, 5, 6)
Y = floats(11, 14, 8, 10)
MATRICES = Program()
_x = MATRICES.input(len(X))
_y = MATRICES.scratch(len(Y))
MATRICES.step(MATMUL, [_x, MATRICES.constant(W)], _y, parameters=(2, 3, 2))
MATRICES.output(_y)

#: Where the client shares its memory, as the card reaches it.
SHARED_AT = 0x4000_0000


class SharedMemory:
    """Memory the client shares with the card, at `SHARED_AT`."""

    address = SHARED_AT

    def __init__(self, client: VfioUserClient) -> None:
        self._descriptor = memory_to_share(MEMORY_SIZE)
        client.map_dma(self._descriptor, SHARED_AT, MEMORY_SIZE)
        self._map = mmap.mmap(self._descriptor, MEMORY_SIZE)
        self.view = memoryview(self._map)

    def __enter__(self) -> SharedMemory:
        return self

    def __exit__(self, *_: object) -> None:
        self.view.release()
        self._map.close()
        os.close(self._descriptor)


class ClientFunction:
    """The card's BAR0 and its interrupt, through the client."""

    def __init__(self, client: VfioUserClient) -> None:
        self._client = client
        self._eventfd = os.eventfd(0, os.EFD_NONBLOCK)
        self._interrupts = 0
        client.set_irqs(MSIX, [self._eventfd])

    def __enter__(self) -> ClientFunction:
        return self

    def __exit__(self, *_: object) -> None:
        os.close(self._eventfd)

    def read32(self, offset: int) -> int:
        return int.from_bytes(self._client.read(BAR0, offset, 4), "little")

    def write32(self, offset: int, value: int) -> None:
        self._client.write(BAR0, offset, value.to_bytes(4, "little"))

    def wait_for_interrupt(self) -> None:
        ready, _, _ = select.select([self._eventfd], [], [], PATIENCE)
        assert ready, f"No interrupt came in {PATIENCE} s."
        self._interrupts += os.eventfd_read(self._eventfd)

    def interrupts(self) -> int:
        """How many times the card's interrupt has come."""
        with contextlib.suppress(BlockingIOError):
            self._interrupts += os.eventfd_read(self._eventfd)
        return self._interrupts
