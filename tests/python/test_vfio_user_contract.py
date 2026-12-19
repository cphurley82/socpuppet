"""🐧 What socpuppet relies on of libvfio-user, through sp.VfioUserHost.

libvfio-user (https://github.com/nutanix/libvfio-user) serves a PCI
function to a QEMU guest over a UNIX socket, by the vfio-user protocol:
`sp.VfioUserHost` uses it to put a function of the platform's on the
guest's bus, and these tests hold it to what VfioUserHost relies on. The
guest is 🎭 socpuppet's own client in QEMU's place (socpuppet.vfio_user),
in a thread of its own while the platform is pumped (vfio_user_guest.py),
and the function is a memory as its registers and a script as what it does:
the guest writes a command to its doorbell, and the script carries it out,
with the function's DMA or its interrupt, and clears the doorbell when it is
done. They run only in a build with libvfio-user.
"""

from __future__ import annotations

import dataclasses
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import socpuppet as sp
from socpuppet import _core
from socpuppet.placed import PlacedVfioUserHost
from socpuppet.pump import pump
from socpuppet.vfio_user import (
    BAR0,
    BAR2,
    MSIX,
    REGION_READABLE,
    REGION_WRITABLE,
    VfioUserClient,
)
from vfio_user_guest import as_the_guest, memory_to_share

pytestmark = [
    pytest.mark.platform,
    pytest.mark.skipif(
        not _core.has_vfio_user,
        reason=(
            "this build has no libvfio-user: uv run python "
            "tools/build_vfio_user.py, then uv run cmake --preset vfio-user"
        ),
    ),
]

#: Who the function says it is: the puppet's vendor, a device of its own,
#: and a class no driver of a real guest's would bind ("other").
VENDOR_ID = 0x5350
DEVICE_ID = 0x7E57
CLASS_CODE = 0xFF0000
#: How many bytes its register block takes, and how many of them it
#: answers for: a register past those is one it refuses.
FUNCTION_SIZE = 0x1000
ANSWERED = 0x800
#: Its interrupt vectors, and the one its script raises: not the first, so
#: that sending it is not sending the one there would be anyway.
VECTORS = 2
RAISED_VECTOR = 1

#: The function's registers, as the guest and its script both see them.
#: The guest writes a command to DOORBELL, with an address in the guest's
#: memory at ADDRESS; the script carries it out with BUFFER, 16 bytes, and
#: writes 0 to DOORBELL when it is done.
DOORBELL = 0x00
ADDRESS = 0x08
BUFFER = 0x20
BUFFER_SIZE = 16
#: The commands: copy the guest's memory at ADDRESS into BUFFER, copy
#: BUFFER into the guest's memory at ADDRESS, and raise RAISED_VECTOR.
READ_GUEST = 1
WRITE_GUEST = 2
RAISE = 3

#: Where things are on the bus of the function's script: its registers
#: from 0, the receiver its interrupt is raised by, and the guest's memory,
#: in which an address is the guest's own.
MSI = 0x10_0000
GUEST = 0x1_0000_0000
GUEST_SPAN = 0x1_0000_0000

#: Where the client shares the guest's memory with the function, and how
#: much of it.
SHARED_AT = 0x4000_0000
SHARED_SIZE = 0x10000

#: The configuration space, where PCI has its registers: where its
#: capabilities' list starts, and MSI-X's capability, with its message
#: control (the table's size less one), and where its table and its pending
#: bits are, each a BAR's number (BIR) and an offset.
CAPABILITIES = 0x34
MSIX_CAPABILITY = 0x11
MSIX_CONTROL = 2
MSIX_TABLE = 4
MSIX_PENDING = 8
TABLE_SIZE = 0x7FF
BIR = 0x7

#: How long, on the wall, a client of these tests is waited for: far
#: longer than the second or so the slowest takes on a busy machine, so
#: that one that never finishes fails rather than hangs.
PATIENCE = 30.0


def function():
    """🎭 What the function does: carries out the guest's commands."""
    while True:
        command = yield sp.read32(DOORBELL)
        if command == 0:
            yield sp.wait(sp.us(100))
            continue
        address = yield from sp.read64(ADDRESS)
        if command == READ_GUEST:
            data = yield sp.read(GUEST + address, BUFFER_SIZE)
            yield sp.write(BUFFER, data)
        elif command == WRITE_GUEST:
            data = yield sp.read(BUFFER, BUFFER_SIZE)
            yield sp.write(GUEST + address, data)
        elif command == RAISE:
            yield sp.write32(MSI, RAISED_VECTOR)
        yield sp.write32(DOORBELL, 0)


@dataclasses.dataclass
class Rig:
    """The function, on the host, served at `socket`."""

    platform: sp.Platform
    host: PlacedVfioUserHost
    socket: Path


@pytest.fixture
def rig() -> Iterator[Rig]:
    """The function, served at a socket in a directory of its own.

    🎓 A UNIX socket's path is at most 107 bytes, so the directory is a
    short one rather than pytest's own, which is named for the test.
    """
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        platform = sp.Platform()
        host = platform.add(
            "host",
            sp.VfioUserHost(
                vendor_id=VENDOR_ID,
                device_id=DEVICE_ID,
                class_code=CLASS_CODE,
                function_size=FUNCTION_SIZE,
                vectors=VECTORS,
            ),
        )
        script = platform.add("script", sp.ScriptedBusMaster(function))
        registers = platform.add("registers", sp.Memory(size=ANSWERED))
        msi = platform.add("msi", sp.MsiReceiver())
        bus = platform.add("bus", sp.Router())
        platform.connect(script.socket, bus.target)
        platform.connect(host.bar0, bus.add_input())
        bus.map(registers.socket, 0)
        bus.map(msi.socket, MSI)
        bus.map(host.dma, GUEST, GUEST_SPAN)
        platform.connect(msi.irq, getattr(host, f"irq{RAISED_VECTOR}"))
        platform.build()
        socket = Path(directory) / "function.sock"
        host.listen(socket)
        yield Rig(platform=platform, host=host, socket=socket)


@pytest.fixture
def shared_memory() -> Iterator[int]:
    """A descriptor of memory for the guest to share with the function."""
    memory = memory_to_share(SHARED_SIZE)
    yield memory
    os.close(memory)


@pytest.fixture
def eventfds() -> Iterator[list[int]]:
    """An eventfd for each of the function's vectors, which reads at once."""
    made = [os.eventfd(0, os.EFD_NONBLOCK) for _ in range(VECTORS)]
    yield made
    for each in made:
        os.close(each)


class TestWhenAClientConnects:
    def test_the_function_says_who_it_is(self, rig):
        def guest():
            with VfioUserClient(rig.socket) as client:
                return client.identity()

        assert guest_of(rig, guest) == (VENDOR_ID, DEVICE_ID, CLASS_CODE)

    def test_bar0_holds_the_functions_registers_for_reading_and_writing(
        self, rig
    ):
        def guest():
            with VfioUserClient(rig.socket) as client:
                return client.region_info(BAR0)

        bar0 = guest_of(rig, guest)

        assert bar0.size >= FUNCTION_SIZE
        assert bar0.flags & (REGION_READABLE | REGION_WRITABLE) == (
            REGION_READABLE | REGION_WRITABLE
        )

    def test_the_function_has_msix_with_each_vector_its_table_in_bar2(
        self, rig
    ):
        def guest():
            with VfioUserClient(rig.socket) as client:
                return msix(client)

        assert guest_of(rig, guest) == (VECTORS, BAR2, BAR2)


class TestWhenTheGuestWritesARegister:
    def test_the_function_has_it(self, rig):
        def guest():
            with VfioUserClient(rig.socket) as client:
                client.write(BAR0, BUFFER, b"spam")

        guest_of(rig, guest)

        assert rig.platform.peek(BUFFER, 4, via=rig.host.bar0) == b"spam"


class TestWhenTheGuestReadsARegister:
    def test_it_reads_what_the_function_says(self, rig):
        rig.platform.poke(BUFFER, b"eggs", via=rig.host.bar0)

        def guest():
            with VfioUserClient(rig.socket) as client:
                return client.read(BAR0, BUFFER, 4)

        assert guest_of(rig, guest) == b"eggs"


class TestWhenTheGuestReadsARegisterTheFunctionRefuses:
    def test_it_reads_all_ones_and_the_host_counts_it(self, rig):
        def guest():
            with VfioUserClient(rig.socket) as client:
                return client.read(BAR0, ANSWERED, 4)

        assert guest_of(rig, guest) == b"\xff" * 4
        assert rig.host.refused_accesses == 1


class TestWhenTheFunctionReadsTheGuestsMemory:
    def test_it_reads_what_the_guest_put_there(self, rig, shared_memory):
        os.pwrite(shared_memory, b"spam and eggs!!!", 0x100)

        def guest():
            with VfioUserClient(rig.socket) as client:
                client.map_dma(shared_memory, SHARED_AT, SHARED_SIZE)
                carry_out(client, READ_GUEST, SHARED_AT + 0x100)
                return client.read(BAR0, BUFFER, BUFFER_SIZE)

        assert guest_of(rig, guest) == b"spam and eggs!!!"

    def test_across_two_pieces_the_guest_shared_apart_it_reads_both(
        self, rig, shared_memory
    ):
        half = SHARED_SIZE // 2
        os.pwrite(shared_memory, b"spam and eggs!!!", half - 8)

        def guest():
            with VfioUserClient(rig.socket) as client:
                client.map_dma(shared_memory, SHARED_AT, half)
                client.map_dma(
                    shared_memory, SHARED_AT + half, half, offset=half
                )
                carry_out(client, READ_GUEST, SHARED_AT + half - 8)
                return client.read(BAR0, BUFFER, BUFFER_SIZE)

        assert guest_of(rig, guest) == b"spam and eggs!!!"


class TestWhenTheFunctionWritesTheGuestsMemory:
    def test_the_guest_finds_it_there(self, rig, shared_memory):
        def guest():
            with VfioUserClient(rig.socket) as client:
                client.map_dma(shared_memory, SHARED_AT, SHARED_SIZE)
                client.write(BAR0, BUFFER, b"lovely spam!!!!!")
                carry_out(client, WRITE_GUEST, SHARED_AT + 0x200)

        guest_of(rig, guest)

        assert os.pread(shared_memory, BUFFER_SIZE, 0x200) == (
            b"lovely spam!!!!!"
        )


class TestWhenTheFunctionReachesMemoryTheGuestHasNotShared:
    def test_the_run_stops_with_a_bus_error(self, rig):
        def guest():
            with VfioUserClient(rig.socket) as client:
                client.write(BAR0, ADDRESS, SHARED_AT.to_bytes(8, "little"))
                client.write(BAR0, DOORBELL, READ_GUEST.to_bytes(4, "little"))

        with pytest.raises(sp.BusError):
            guest_of_then_run_on(rig, guest)


class TestWhenAnInterruptLineRises:
    def test_the_eventfd_of_its_vector_is_triggered_and_no_other(
        self, rig, eventfds
    ):
        def guest():
            with VfioUserClient(rig.socket) as client:
                client.set_irqs(MSIX, eventfds)
                carry_out(client, RAISE)

        guest_of(rig, guest)

        assert [triggered(each) for each in eventfds] == [
            vector == RAISED_VECTOR for vector in range(VECTORS)
        ]


class TestWhenAnInterruptLineRisesBeforeTheGuestSaysWhere:
    def test_nothing_is_sent_and_the_function_carries_on(self, rig):
        def guest():
            with VfioUserClient(rig.socket) as client:
                carry_out(client, RAISE)
                client.write(BAR0, BUFFER, b"spam")
                return client.read(BAR0, BUFFER, 4)

        assert guest_of(rig, guest) == b"spam"


class TestWhenAClientGoesAndAnotherComes:
    def test_the_second_is_served(self, rig):
        def guest():
            with VfioUserClient(rig.socket) as client:
                client.write(BAR0, BUFFER, b"spam")
            with VfioUserClient(rig.socket) as client:
                return client.read(BAR0, BUFFER, 4)

        assert guest_of(rig, guest) == b"spam"


def guest_of[Result](rig: Rig, guest: Callable[[], Result]) -> Result:
    """`guest`, run as the guest of `rig`'s function (`as_the_guest`)."""
    return as_the_guest(rig.platform, [rig.host], guest, patience=PATIENCE)


def guest_of_then_run_on(rig: Rig, guest: Callable[[], object]) -> None:
    """`guest` as the guest, then the platform on, for `PATIENCE`.

    For a guest that hangs up before the function has done what it asked:
    what the function does stops the run then, or as it runs on.
    """
    guest_of(rig, guest)
    started = time.monotonic()
    pump(
        rig.platform,
        far_ends=[rig.host],
        until=lambda: time.monotonic() - started > PATIENCE,
    )


def carry_out(client: VfioUserClient, command: int, address: int = 0) -> None:
    """Have the function carry out `command`, and wait until it has."""
    client.write(BAR0, ADDRESS, address.to_bytes(8, "little"))
    client.write(BAR0, DOORBELL, command.to_bytes(4, "little"))
    while client.read(BAR0, DOORBELL, 4) != bytes(4):
        pass


def msix(client: VfioUserClient) -> tuple[int, int, int]:
    """What the function's MSI-X capability says: how many vectors, and
    which BAR holds the table and which the pending bits."""
    at = capability(client, MSIX_CAPABILITY)
    assert at is not None, "The function has no MSI-X."
    control = client.config(at + MSIX_CONTROL, 2)
    table = client.config(at + MSIX_TABLE, 4)
    pending = client.config(at + MSIX_PENDING, 4)
    return (control & TABLE_SIZE) + 1, table & BIR, pending & BIR


def capability(client: VfioUserClient, wanted: int) -> int | None:
    """Where the capability `wanted` is in the configuration space."""
    at = client.config(CAPABILITIES, 1)
    while at:
        if client.config(at, 1) == wanted:
            return at
        at = client.config(at + 1, 1)
    return None


def triggered(eventfd: int) -> bool:
    """Whether `eventfd` has been written to since it was last read."""
    try:
        os.eventfd_read(eventfd)
    except BlockingIOError:
        return False
    return True
