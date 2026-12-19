"""🐧 The accelerator card's driver over VFIO, from a program in user space.

`VfioCardDriver` is what a program in a QEMU guest drives a card with: the
scripted host's ring protocol (`PcieCardDriver`), its register reads and
writes carried out on the function's BAR0 and its memory a buffer whose
physical address the card's DMA is given. Here its function is 🎭 a fake,
and then, in a build with libvfio-user, a card served by `sp.VfioUserHost`
to the tests' own client in QEMU's place: the card's registers, its DMA
and its interrupt all crossing the socket.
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
from socpuppet.accelerator_host import Card
from socpuppet.accelerator_messages import HostBuffer
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator, listen
from socpuppet.ops import finish
from socpuppet.regs import accelerator_response, accelerator_rings
from socpuppet.tensor_operations import MATMUL
from socpuppet.vfio import VfioCardDriver
from socpuppet.vfio_user import BAR0, MSIX, VfioUserClient
from vfio_user_guest import as_the_guest, memory_to_share

#: Where the fakes' memory is, as the card would reach it.
PHYSICAL = 0x1234_0000
#: How much of it there is.
MEMORY_SIZE = 0x1_0000
#: How long, on the wall, the client is waited for: far longer than the
#: second or so a job takes, so that one that never finishes fails rather
#: than hangs.
PATIENCE = 60.0


class FakeFunction:
    """🎭 A card's registers, as a dict, and its interrupt, as a callback.

    The card says it is ready as soon as it is asked.
    """

    def __init__(self) -> None:
        self.registers = {accelerator_rings.STATUS: 0}
        self.on_interrupt = lambda: None

    def read32(self, offset: int) -> int:
        if offset == accelerator_rings.STATUS:
            return accelerator_rings.STATUS_READY
        return self.registers.get(offset, 0)

    def write32(self, offset: int, value: int) -> None:
        self.registers[offset] = value

    def wait_for_interrupt(self) -> None:
        self.on_interrupt()

    def register64(self, low: int, high: int) -> int:
        """The 64-bit value the driver wrote in two halves, `low` first."""
        return self.registers[high] << 32 | self.registers[low]


class FakeMemory:
    """🎭 Memory the card can reach, at `PHYSICAL`."""

    address = PHYSICAL

    def __init__(self) -> None:
        self.view = memoryview(bytearray(MEMORY_SIZE))

    def at(self, buffer: HostBuffer) -> bytes:
        """What is in `buffer`."""
        start = buffer.address - self.address
        return bytes(self.view[start : start + buffer.length])

    def put(self, address: int, data: bytes) -> None:
        """Put `data` at the physical `address`, as the card's DMA would."""
        start = address - self.address
        self.view[start : start + len(data)] = data


@pytest.fixture
def function():
    return FakeFunction()


@pytest.fixture
def memory():
    return FakeMemory()


@pytest.fixture
def driver(function, memory):
    driver = VfioCardDriver(function, memory)
    finish(driver.enable())
    return driver


class TestWhenTheDriverEnablesTheCard:
    def test_it_sets_the_enable_bit_in_control(self, driver, function):
        control = function.registers[accelerator_rings.CONTROL]

        assert control & accelerator_rings.CONTROL_ENABLE

    def test_the_rings_are_in_its_memory_at_their_physical_address(
        self, driver, function
    ):
        rings = [
            function.register64(
                accelerator_rings.REQUEST_BASE_LOW,
                accelerator_rings.REQUEST_BASE_HIGH,
            ),
            function.register64(
                accelerator_rings.RESPONSE_BASE_LOW,
                accelerator_rings.RESPONSE_BASE_HIGH,
            ),
        ]

        assert all(PHYSICAL <= ring < PHYSICAL + MEMORY_SIZE for ring in rings)


class TestWhenTheDriverFillsABuffer:
    def test_the_bytes_are_in_its_memory_where_the_buffer_says(
        self, driver, memory
    ):
        buffer = driver.allocate(4)

        finish(driver.fill(buffer, b"spam"))

        assert memory.at(buffer) == b"spam"


class TestWhenTheDriverReadsABuffer:
    def test_it_reads_what_the_card_put_there(self, driver, memory):
        buffer = driver.allocate(4)
        memory.put(buffer.address, b"eggs")

        assert finish(driver.contents(buffer)) == b"eggs"


class TestWhenTheDriverWaitsForAResponse:
    def test_it_waits_for_the_interrupt_then_takes_the_response(
        self, driver, function, memory
    ):
        ring = function.register64(
            accelerator_rings.RESPONSE_BASE_LOW,
            accelerator_rings.RESPONSE_BASE_HIGH,
        )
        response = bytes(range(accelerator_response.SIZE))

        def the_card_answers():
            memory.put(ring, response)
            function.registers[accelerator_rings.RESPONSE_TAIL] = 1

        function.on_interrupt = the_card_answers

        assert finish(driver.receive()) == response
        assert function.registers[accelerator_rings.RESPONSE_HEAD] == 1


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
                    driver = VfioCardDriver(function, memory)
                    finish(driver.enable())
                    card = Card(driver)
                    handle = finish(card.load(MATRICES.image()))
                    answer = finish(card.run(handle, X, len(Y)))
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
