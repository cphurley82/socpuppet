"""🐧 A client of vfio-user: a PCI function served by another process.

🎓 vfio-user is a protocol over a UNIX socket by which a process serves a
PCI function, and another, its client, uses it: QEMU's `vfio-user-pci`
device is the client a guest has, and `sp.VfioUserHost` serves the
simulation's functions (docs/models/vfio-user-host.md). This process can
be a client as QEMU is, and then a program here reaches a simulated card's
registers, its DMA and its interrupts through the same socket a guest's
would, with no guest to boot.

A `VfioUserFunction` is a card's function (`InterruptingFunction`), and
`SharedMemory` memory its DMA reaches (`DmaMemory`), and they are all a
program needs to drive the cards with the runtime's `Card` and the fabric
manager, as a script in the simulation does, the steps carried out by
`socpuppet.user_space.UserSpaceHost`. `connect_to_the_blade` connects to
each socket, shares memory with each function, and opens the cards and
the switch among them (`open_the_blade`):

    with connect_to_the_blade(sockets, memory_per_card=size) as blade:
        fabric = sp.FabricManager(
            blade.switch, blade.cards, interrupt=blade.host.interrupt
        )
        blade.host.carry_out(fabric.bring_up(ids))

`VfioUserClient` under them speaks the messages a client sends that a
function's host answers, one at a time, waiting for each reply: VERSION,
DEVICE_GET_INFO, DEVICE_GET_REGION_INFO, DEVICE_GET_IRQ_INFO,
DEVICE_SET_IRQS (eventfds for MSI-X), DMA_MAP (memory shared by a
descriptor), REGION_READ and REGION_WRITE. 🎓 The messages are those of
QEMU's vfio-user protocol (docs/devel/vfio-user.rst in QEMU's tree), each a
16-byte header and a body whose layout is Linux's VFIO ioctl's for the same
thing.
"""

from __future__ import annotations

import array
import contextlib
import dataclasses
import errno
import json
import mmap
import os
import select
import socket
import struct
from collections.abc import Iterator, Sequence
from types import TracebackType
from typing import Self

from socpuppet.accelerator_boot import ImageSource
from socpuppet.user_space import (
    Blade,
    Grid,
    UserSpaceHost,
    open_the_blade,
    open_the_grid,
)

#: The commands, as the protocol numbers them.
VERSION = 1
DMA_MAP = 2
DEVICE_GET_INFO = 4
DEVICE_GET_REGION_INFO = 5
DEVICE_GET_IRQ_INFO = 7
DEVICE_SET_IRQS = 8
REGION_READ = 9
REGION_WRITE = 10

#: The header every message starts with: its id, its command, its size
#: with the header, its flags, and an error's number.
HEADER = struct.Struct("<HHIII")
#: The flags: what kind of message it is, and whether a reply is an error.
REPLY = 0x1
KIND = 0xF
ERROR = 0x20

#: The regions of a PCI function, as VFIO numbers them: BAR0 to BAR5, the
#: expansion ROM, and the configuration space.
BAR0 = 0
BAR2 = 2
CONFIG = 7
#: The interrupts, likewise: the legacy line, MSI, and MSI-X.
MSIX = 2
#: Where PCI's configuration space says who a function is.
VENDOR = 0x00
DEVICE = 0x02
REVISION_AND_CLASS = 0x08

#: A region's flags: it can be read, and written.
REGION_READABLE = 1 << 0
REGION_WRITABLE = 1 << 1
#: A DMA region's: the function may read it, and write it.
DMA_READ = 1 << 0
DMA_WRITE = 1 << 1
#: DEVICE_SET_IRQS's: the data is eventfds, which interrupts trigger.
IRQ_DATA_EVENTFD = 1 << 2
IRQ_ACTION_TRIGGER = 1 << 5

#: What this client says it can take, in the version it sends.
CAPABILITIES = {"capabilities": {"max_msg_fds": 8}}
#: Where `SharedMemory` is, as the functions reach it, unless it is told:
#: the address a QEMU guest's memory above 4 GiB starts at, which no
#: register window of a card's is ever near.
SHARED_AT = 0x1_0000_0000
#: How many seconds a wait for an interrupt lasts before it gives up: far
#: longer than a card takes to answer, which is well under a second.
PATIENCE = 60.0


class VfioUserError(OSError):
    """The host answered a message with an error, which says its errno."""


@dataclasses.dataclass(frozen=True)
class DeviceInfo:
    """What DEVICE_GET_INFO says: how many regions and interrupts."""

    regions: int
    irqs: int


@dataclasses.dataclass(frozen=True)
class RegionInfo:
    """What DEVICE_GET_REGION_INFO says of one region."""

    flags: int
    size: int


class VfioUserClient:
    """A connection to a function's host, as a client of vfio-user.

    It connects and agrees the protocol's version on being made, and is
    closed by `close`, or at the end of a `with`.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._socket.connect(os.fspath(path))
        self._next_id = 0
        major, minor = self._version()
        self.version = (major, minor)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Hang up, as a client that goes does."""
        self._socket.close()

    def device_info(self) -> DeviceInfo:
        """How many regions and interrupts the function has."""
        reply = self._call(DEVICE_GET_INFO, struct.pack("<IIII", 16, 0, 0, 0))
        _, _, regions, irqs = struct.unpack_from("<IIII", reply)
        return DeviceInfo(regions=regions, irqs=irqs)

    def region_info(self, region: int) -> RegionInfo:
        """What region `region` is: its flags and its size."""
        reply = self._call(
            DEVICE_GET_REGION_INFO,
            struct.pack("<IIIIQQ", 32, 0, region, 0, 0, 0),
        )
        _, flags, _, _, size, _ = struct.unpack_from("<IIIIQQ", reply)
        return RegionInfo(flags=flags, size=size)

    def irq_count(self, index: int) -> int:
        """How many interrupts of kind `index` the function has."""
        reply = self._call(
            DEVICE_GET_IRQ_INFO, struct.pack("<IIII", 16, 0, index, 0)
        )
        _, _, _, count = struct.unpack_from("<IIII", reply)
        return int(count)

    def read(self, region: int, offset: int, count: int) -> bytes:
        """Read `count` bytes at `offset` in `region`."""
        reply = self._call(
            REGION_READ, struct.pack("<QII", offset, region, count)
        )
        return reply[16 : 16 + count]

    def write(self, region: int, offset: int, data: bytes) -> None:
        """Write `data` at `offset` in `region`."""
        self._call(
            REGION_WRITE,
            struct.pack("<QII", offset, region, len(data)) + data,
        )

    def identity(self) -> tuple[int, int, int]:
        """Who the function says it is: its vendor, device and class."""
        return (
            self.config(VENDOR, 2),
            self.config(DEVICE, 2),
            self.config(REVISION_AND_CLASS, 4) >> 8,
        )

    def config(self, offset: int, size: int) -> int:
        """The number at `offset` in the configuration space, `size` long."""
        return int.from_bytes(self.read(CONFIG, offset, size), "little")

    def map_dma(
        self, memory: int, address: int, size: int, *, offset: int = 0
    ) -> None:
        """Share `size` bytes of the descriptor `memory`, at `address`.

        They are `memory`'s from `offset`. `address` is the address the
        guest's memory has there, which the function's DMA is given, and
        the function may read and write it.
        """
        self._call(
            DMA_MAP,
            struct.pack(
                "<IIQQQ", 32, DMA_READ | DMA_WRITE, offset, address, size
            ),
            fds=[memory],
        )

    def set_irqs(self, index: int, eventfds: Sequence[int]) -> None:
        """Have interrupts of kind `index`, from 0 up, trigger `eventfds`."""
        self._call(
            DEVICE_SET_IRQS,
            struct.pack(
                "<IIIII",
                20,
                IRQ_DATA_EVENTFD | IRQ_ACTION_TRIGGER,
                index,
                0,
                len(eventfds),
            ),
            fds=eventfds,
        )

    def _version(self) -> tuple[int, int]:
        offered = json.dumps(CAPABILITIES).encode() + b"\0"
        reply = self._call(VERSION, struct.pack("<HH", 0, 1) + offered)
        major, minor = struct.unpack_from("<HH", reply)
        return major, minor

    def _call(
        self, command: int, body: bytes, fds: Sequence[int] = ()
    ) -> bytes:
        message_id = self._next_id
        self._next_id = (self._next_id + 1) & 0xFFFF
        header = HEADER.pack(message_id, command, HEADER.size + len(body), 0, 0)
        ancillary = (
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
            if fds
            else []
        )
        self._socket.sendmsg([header + body], ancillary)
        replied_id, replied_to, size, flags, error = HEADER.unpack(
            self._receive(HEADER.size)
        )
        reply = self._receive(size - HEADER.size)
        if (flags & KIND) != REPLY or (replied_id, replied_to) != (
            message_id,
            command,
        ):
            raise VfioUserError(
                errno.EPROTO,
                f"message {message_id} (command {command}) was answered by "
                f"{replied_id} (command {replied_to}, flags {flags:#x})",
            )
        if flags & ERROR:
            raise VfioUserError(error, os.strerror(error))
        return reply

    def _receive(self, size: int) -> bytes:
        received = b""
        while len(received) < size:
            more = self._socket.recv(size - len(received))
            if not more:
                raise VfioUserError(errno.ECONNRESET, "the host hung up")
            received += more
        return received


class SharedMemory:
    """🧵 Memory this process shares with functions, by a descriptor.

    `size` bytes of a memfd, mapped here, which a function's DMA reaches at
    `address` once it is shared with it (`VfioUserFunction.share`), as a
    QEMU guest shares its RAM. 💡 It is ordinary memory, so it is as big
    as is asked: M51's guest had to hand a card one huge page, physical
    and in one piece, and a client of vfio-user does not.
    """

    def __init__(self, size: int, *, address: int = SHARED_AT) -> None:
        self.address = address
        self._descriptor = os.memfd_create("socpuppet-dma", 0)
        try:
            os.ftruncate(self._descriptor, size)
            self._map = mmap.mmap(self._descriptor, size)
        except BaseException:
            os.close(self._descriptor)
            raise
        self.view = memoryview(self._map)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def fileno(self) -> int:
        """The memfd, which a function is handed to reach the memory by."""
        return self._descriptor

    def close(self) -> None:
        """Let go of the memory here: a function may still hold it."""
        self.view.release()
        self._map.close()
        os.close(self._descriptor)


class VfioUserFunction:
    """🧵 A PCI function served at the UNIX socket `path`, as a client.

    It connects, and says who it is (`identity`: its vendor, device and
    class). Its BAR0's registers are read and written through the
    socket, and every MSI-X vector it has comes on one eventfd of this
    process's: a card's response ring's, and its forwarder's if it has one, or
    the switch's. 💡 One for them all is enough: whoever waits looks at what
    it waits for, once anything has come.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._client = VfioUserClient(path)
        self._interrupts = 0
        self._eventfd = -1
        try:
            self.identity = self._client.identity()
            self._eventfd = os.eventfd(0, os.EFD_NONBLOCK)
            vectors = self._client.irq_count(MSIX)
            self._client.set_irqs(MSIX, [self._eventfd] * vectors)
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def share(self, memory: SharedMemory) -> None:
        """Let the function's DMA reach `memory`, at its address."""
        self._client.map_dma(memory.fileno(), memory.address, len(memory.view))

    def read32(self, offset: int) -> int:
        """Read the register at `offset` in BAR0."""
        return int.from_bytes(self._client.read(BAR0, offset, 4), "little")

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0."""
        self._client.write(BAR0, offset, value.to_bytes(4, "little"))

    def fileno(self) -> int:
        """The eventfd the function's interrupts trigger: for select()."""
        return self._eventfd

    def wait_for_interrupt(self) -> None:
        """Wait for any of the function's MSI-X vectors."""
        ready, _, _ = select.select([self._eventfd], [], [], PATIENCE)
        if not ready:
            raise TimeoutError(
                f"No interrupt came from the function in {PATIENCE} s. Is "
                "the simulation running, with its host pumped?"
            )
        self._interrupts += os.eventfd_read(self._eventfd)

    def interrupts(self) -> int:
        """How many times any of the function's MSI-X vectors has come."""
        with contextlib.suppress(BlockingIOError):
            self._interrupts += os.eventfd_read(self._eventfd)
        return self._interrupts

    def close(self) -> None:
        """Hang up, and let go of the eventfd."""
        self._client.close()
        if self._eventfd >= 0:
            os.close(self._eventfd)
            self._eventfd = -1


@contextlib.contextmanager
def connect_to_the_blade(
    sockets: Sequence[str | os.PathLike[str]],
    *,
    memory_per_card: int,
    images: ImageSource | None = None,
) -> Iterator[Blade]:
    """🧵 Connect to the function at each of `sockets`, and open the blade.

    Memory is shared with every function, `memory_per_card` bytes for each,
    and the cards and the switch among them are opened by who each says it
    is (`socpuppet.user_space.open_the_blade`). `images` is what this
    process boots each card with, for cards with no flash. Everything is let
    go of at the end of the `with`.
    """
    with contextlib.ExitStack() as stack:
        functions = [
            stack.enter_context(VfioUserFunction(socket)) for socket in sockets
        ]
        memory = stack.enter_context(
            SharedMemory(len(functions) * memory_per_card)
        )
        for function in functions:
            function.share(memory)
        yield open_the_blade(
            UserSpaceHost(memory),
            functions,
            memory_per_card=memory_per_card,
            images=images,
        )


@contextlib.contextmanager
def connect_to_the_grid(
    sockets: Sequence[str | os.PathLike[str]],
    *,
    memory_per_card: int,
    images: ImageSource | None = None,
) -> Iterator[Grid]:
    """🧵 Connect to the card at each of `sockets`, and open the grid.

    The cards are a grid's, row by row (`socpuppet.boards.guest_accelerator`).
    Memory is shared with every card, `memory_per_card` bytes for each, and
    each is opened and its forwarder found
    (`socpuppet.user_space.open_the_grid`). `images` is what this process
    boots each card with, for cards with no flash. Everything is let go of
    at the end of the `with`.
    """
    with contextlib.ExitStack() as stack:
        functions = [
            stack.enter_context(VfioUserFunction(socket)) for socket in sockets
        ]
        memory = stack.enter_context(
            SharedMemory(len(functions) * memory_per_card)
        )
        for function in functions:
            function.share(memory)
        yield open_the_grid(
            UserSpaceHost(memory),
            functions,
            memory_per_card=memory_per_card,
            images=images,
        )
