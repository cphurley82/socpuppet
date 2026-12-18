"""🎭 A vfio-user client, in QEMU's place, for the tests of sp.VfioUserHost.

QEMU's `vfio-user-pci` device is the client a real run has: it connects to
the host's socket, asks what the function is, and passes the guest's
accesses on. This plays as much of that part as the tests need, so that
they run without QEMU, and with nothing hidden between the test and the
protocol. It speaks the messages a client sends that a function's host
answers: VERSION, DEVICE_GET_INFO, DEVICE_GET_REGION_INFO,
DEVICE_SET_IRQS (eventfds for MSI-X), DMA_MAP (memory shared by a
descriptor), REGION_READ and REGION_WRITE. It sends one message at a time
and waits for the reply.

🎓 The messages are those of QEMU's vfio-user protocol
(docs/devel/vfio-user.rst in QEMU's tree), each a 16-byte header and a body
whose layout is Linux's VFIO ioctl's for the same thing.
"""

from __future__ import annotations

import array
import dataclasses
import errno
import json
import os
import socket
import struct
import threading
import time
from collections.abc import Callable, Sequence
from types import TracebackType

import pytest

from socpuppet.platform import Platform
from socpuppet.pump import PumpedFarEnd, pump

#: The commands, as the protocol numbers them.
VERSION = 1
DMA_MAP = 2
DEVICE_GET_INFO = 4
DEVICE_GET_REGION_INFO = 5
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
        major, minor, _ = self._version()
        self.version = (major, minor)

    def __enter__(self) -> VfioUserClient:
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

    def _version(self) -> tuple[int, int, dict[str, object]]:
        offered = json.dumps(CAPABILITIES).encode() + b"\0"
        reply = self._call(VERSION, struct.pack("<HH", 0, 1) + offered)
        major, minor = struct.unpack_from("<HH", reply)
        said = reply[4:].rstrip(b"\0")
        return major, minor, json.loads(said) if said else {}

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


def as_the_guest[Result](
    platform: Platform,
    far_ends: Sequence[PumpedFarEnd],
    guest: Callable[[], Result],
    *,
    patience: float,
) -> Result:
    """Run `guest` in a thread, as the guest, while `platform` is pumped.

    Returns what it returns, or raises what it raised. A guest that has
    not finished after `patience` seconds on the wall fails the test.
    """
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            outcome["result"] = guest()
        except BaseException as error:  # noqa: BLE001: raised again below
            outcome["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    started = time.monotonic()
    pump(
        platform,
        far_ends=far_ends,
        until=lambda: (
            not thread.is_alive() or time.monotonic() - started > patience
        ),
    )
    if thread.is_alive():
        pytest.fail(f"The guest was still waiting after {patience} s.")
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome["result"]  # type: ignore[return-value]


def memory_to_share(size: int) -> int:
    """A descriptor of `size` bytes of memory, to share as a guest's."""
    memory = os.memfd_create("guest", 0)
    os.ftruncate(memory, size)
    return memory
