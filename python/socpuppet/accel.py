"""🐧 The accelerator card through its Linux driver: /dev/accel/accelN.

🎓 A real card has a driver in its host's kernel, which owns what only a
kernel should: the card's registers, its interrupt, the memory its DMA
reaches, and the waits for its answers. Linux gives a compute accelerator
a device of its own, `/dev/accel/accelN`, and a program talks to the
driver through it. socpuppet's card has one, `socpuppet_accel`, in
`drivers/accel/socpuppet/` (docs/models/card-linux-driver.md).

`AccelCardDriver` is the runtime's `CardDriver` over that device, so the
runtime's `Card`, and everything above it, runs as it does on the scripted
host's driver and through VFIO:

    host = UserSpaceHost()
    card = open_card("/dev/accel/accel0")
    handle = host.carry_out(card.load(program.image()))
    output = host.carry_out(card.run(handle, input_bytes, output_length))

The messages are still the runtime's: `Card` writes each request as the
card has it, and the driver checks it, puts the DMA address of each buffer
in place of the address the program named it by, and rings the card. A
buffer is a buffer object (BO) the driver made, which this program maps,
and a request names it by where it is in the device's file. Each step is
the driver's work, done in the kernel, so the steps here yield nothing.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import mmap
import os
import select
import struct
from typing import NamedTuple

from socpuppet.accelerator_host import Card
from socpuppet.accelerator_messages import HostBuffer
from socpuppet.ops import Steps
from socpuppet.regs import accelerator_response
from socpuppet.time import s

# 🎓 The driver's ioctls, from drivers/accel/socpuppet's
# uapi/drm/socpuppet_accel.h, numbered as Linux's asm-generic/ioctl.h
# numbers them, which x86-64 and RISC-V share: a direction, the size of
# what is passed, DRM's letter 'd', and the request's number.
_WRITE = 1
_READ = 2
#: DRM's own ioctls start at 0, and a driver's at DRM_COMMAND_BASE.
_DRM_COMMAND_BASE = 0x40
#: The structs each passes, in the machine's own byte order.
_CREATE_BO = struct.Struct("=QIIQ")
_STATE = struct.Struct("=IIIIII")
_SEND = struct.Struct("=QII")
_RECEIVE = struct.Struct("=QII")
_ABORT = struct.Struct("=II")
#: DRM's struct drm_gem_close: a handle, and padding.
_GEM_CLOSE = struct.Struct("=II")
#: The card is enabled (DRM_SOCPUPPET_STATE_ENABLED).
_ENABLED = 0x1
#: The images a card boots from, by their numbers (DRM_SOCPUPPET_BOOT_*).
_IMAGES = ("loader", "firmware")


def _ioc(direction: int, number: int, size: int) -> int:
    """An ioctl's request, as Linux's _IOC makes one with DRM's letter."""
    return direction << 30 | size << 16 | ord("d") << 8 | number


DRM_IOCTL_GEM_CLOSE = _ioc(_WRITE, 0x09, _GEM_CLOSE.size)
DRM_IOCTL_SOCPUPPET_CREATE_BO = _ioc(
    _READ | _WRITE, _DRM_COMMAND_BASE + 0x00, _CREATE_BO.size
)
DRM_IOCTL_SOCPUPPET_ENABLE = _ioc(0, _DRM_COMMAND_BASE + 0x01, 0)
DRM_IOCTL_SOCPUPPET_STATE = _ioc(_READ, _DRM_COMMAND_BASE + 0x02, _STATE.size)
DRM_IOCTL_SOCPUPPET_SEND = _ioc(_WRITE, _DRM_COMMAND_BASE + 0x03, _SEND.size)
DRM_IOCTL_SOCPUPPET_RECEIVE = _ioc(
    _WRITE, _DRM_COMMAND_BASE + 0x04, _RECEIVE.size
)
DRM_IOCTL_SOCPUPPET_ABORT = _ioc(_WRITE, _DRM_COMMAND_BASE + 0x05, _ABORT.size)
DRM_IOCTL_SOCPUPPET_RESET = _ioc(0, _DRM_COMMAND_BASE + 0x06, 0)

#: How long a wait for the card's answer lasts before it gives up: far
#: longer than a card takes, which is well under a second.
_PATIENCE_MS = 60_000


class CardBootEnd(NamedTuple):
    """How the driver's last boot of a card with no flash ended."""

    #: The errno `enable` and `reset` fail with, or 0 if the card's firmware
    #: runs or is on its way.
    error: int
    #: Which image was the matter, "loader" or "firmware", if `error` is
    #: `ENOENT`, for a file that is missing, or `ENOEXEC`, for an image the
    #: card refused.
    image: str
    #: Why the card refused it, if it did: one of
    #: `socpuppet.regs.accelerator_rings`'s `IMAGE_RESULT_*`.
    result: int
    #: Where it stopped, if `error` is `ETIME`, for a card that said nothing
    #: for too long: one of the same module's `BOOT_STAGE_*`.
    stage: int


class AccelCardDriver:
    """🐧 The card, from user space through its Linux driver.

    `path` is the card's device, such as `/dev/accel/accel0`. One program
    at a time may have a card: the card has one pair of rings. Call
    `enable` before anything else.

    🚧 It has no way yet to boot a card that boots from its host: such a
    card needs `PcieCardDriver`.
    """

    #: What the card said as it booted: nothing, for a card that boots
    #: itself, and the kernel's driver boots no other kind.
    boot_log = ""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._device = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        #: Each buffer's BO, by the address the program names it by: its
        #: handle, and its mapping.
        self._buffers: dict[int, tuple[int, mmap.mmap]] = {}

    def enable(self) -> Steps[None]:
        """Enable the card, and wait for its firmware to say it is ready."""
        yield from ()
        fcntl.ioctl(self._device, DRM_IOCTL_SOCPUPPET_ENABLE)

    def enabled(self) -> Steps[bool]:
        """Whether the card is enabled: a reset of the card disables it."""
        yield from ()
        flags, *_ = self._state()
        return bool(flags & _ENABLED)

    def last_boot(self) -> CardBootEnd:
        """How the card last booted, for one that boots from its host."""
        _, _, error, image, result, stage = self._state()
        return CardBootEnd(
            error,
            _IMAGES[image] if image < len(_IMAGES) else f"image {image}",
            result,
            stage,
        )

    def send(self, request: bytes) -> Steps[None]:
        """Have the driver put a request in the ring, and ring the doorbell."""
        yield from ()
        sent = ctypes.create_string_buffer(request, len(request))
        fcntl.ioctl(
            self._device,
            DRM_IOCTL_SOCPUPPET_SEND,
            _SEND.pack(ctypes.addressof(sent), len(request), 0),
        )

    def receive(self) -> Steps[bytes]:
        """Take the next response, waiting for one.

        The driver sleeps until the card's interrupt. ⚠️ Raises
        TimeoutError if none comes within a minute.
        """
        yield from ()
        response = self._receive(_PATIENCE_MS)
        if response is None:
            raise TimeoutError(
                f"The card did not answer in {_PATIENCE_MS // 1000} s. Is "
                "the simulation running, with the card's host pumped?"
            )
        return response

    def poll(self) -> Steps[bytes | None]:
        """Take the next response, or None if the card has written none.

        💡 Nor has a card that was reset since it was enabled, and it never
        will: `enabled` says so.
        """
        yield from ()
        try:
            return self._receive(0)
        except OSError as error:
            if error.errno == errno.EIO:
                return None
            raise

    def interrupted(self, *, timeout: int) -> Steps[None]:
        """Wait until the card has a response, as its interrupt says.

        No longer than `timeout`, which is a time on the wall here: whoever
        waits looks at the card again, with `poll`, and waits again if
        need be.
        """
        yield from ()
        select.select([self._device], [], [], timeout / s(1))

    def allocate(self, length: int) -> HostBuffer:
        """A buffer of `length` bytes the card can reach: a BO, mapped.

        A buffer of no bytes is no buffer: a request that names it names
        none.
        """
        if not length:
            return HostBuffer()
        made = bytearray(_CREATE_BO.pack(length, 0, 0, 0))
        fcntl.ioctl(self._device, DRM_IOCTL_SOCPUPPET_CREATE_BO, made)
        _, handle, _, address = _CREATE_BO.unpack(made)
        mapped = mmap.mmap(
            self._device,
            -(-length // mmap.PAGESIZE) * mmap.PAGESIZE,
            offset=address,
        )
        self._buffers[address] = (handle, mapped)
        return HostBuffer(address, length)

    def fill(self, buffer: HostBuffer, data: bytes) -> Steps[None]:
        """Put `data` in `buffer`."""
        yield from ()
        if data:
            self._buffers[buffer.address][1][: len(data)] = data

    def contents(self, buffer: HostBuffer) -> Steps[bytes]:
        """What is in `buffer`."""
        yield from ()
        if not buffer.length:
            return b""
        return self._buffers[buffer.address][1][: buffer.length]

    def free(self, buffer: HostBuffer) -> None:
        """Give `buffer` back: unmapped, and its handle closed."""
        if not buffer.length:
            return
        handle, mapped = self._buffers.pop(buffer.address)
        mapped.close()
        fcntl.ioctl(
            self._device, DRM_IOCTL_GEM_CLOSE, _GEM_CLOSE.pack(handle, 0)
        )

    def close(self) -> Steps[None]:
        """Let go of the card, which its driver disables."""
        yield from ()
        for _, mapped in self._buffers.values():
            mapped.close()
        self._buffers.clear()
        os.close(self._device)

    def reset(self) -> Steps[None]:
        """Reset the card, and enable it again once it has started."""
        yield from ()
        fcntl.ioctl(self._device, DRM_IOCTL_SOCPUPPET_RESET)

    def abort(self, last: int) -> Steps[None]:
        """Have the card stop the runs of request `last` and before."""
        yield from ()
        fcntl.ioctl(
            self._device, DRM_IOCTL_SOCPUPPET_ABORT, _ABORT.pack(last, 0)
        )

    def _state(self) -> tuple[int, ...]:
        """What the driver says of the card, field by field."""
        state = bytearray(_STATE.size)
        fcntl.ioctl(self._device, DRM_IOCTL_SOCPUPPET_STATE, state)
        return _STATE.unpack(state)

    def _receive(self, timeout_ms: int) -> bytes | None:
        """The next response, waiting up to `timeout_ms`: None if none came."""
        room = ctypes.create_string_buffer(accelerator_response.SIZE)
        try:
            fcntl.ioctl(
                self._device,
                DRM_IOCTL_SOCPUPPET_RECEIVE,
                _RECEIVE.pack(ctypes.addressof(room), len(room), timeout_ms),
            )
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.ETIMEDOUT):
                return None
            raise
        return room.raw


def open_card(path: str | os.PathLike[str]) -> Card:
    """🧵 The card whose device is `path`, enabled: the runtime's `Card`."""
    driver = AccelCardDriver(path)
    try:
        _carry_out(driver.enable())
    except BaseException:
        _carry_out(driver.close())
        raise
    return Card(driver)


def _carry_out(steps: Steps[None]) -> None:
    """Carry out steps that yield nothing, as the driver's do."""
    for operation in steps:
        raise ValueError(f"The card's driver yielded {operation}.")
