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

What is the whole card's to be told, its accelerator ID, no user of a card with
data channels sends. The driver has a file for it in sysfs, which `assign_id`
writes, and with it `Card.assign_id` and so a fabric manager.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import mmap
import os
import select
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from socpuppet.accelerator_boot import name_of
from socpuppet.accelerator_errors import (
    CardDeath,
    CardErrors,
    ErrorCounts,
    SourceCounts,
)
from socpuppet.accelerator_host import Card, refusal_of
from socpuppet.accelerator_hwmon import set_warning_of, telemetry_of
from socpuppet.accelerator_messages import HostBuffer, Request, Response
from socpuppet.accelerator_telemetry import CardTelemetry, Sensor
from socpuppet.errors import (
    AcceleratorError,
    CardBootError,
    CardBootRefused,
    CardBootStalled,
    CardKeepsDying,
    CardWasReset,
    NoChannel,
    NoErrorReports,
)
from socpuppet.ops import Steps
from socpuppet.regs import accelerator_request, accelerator_response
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
_STATE = struct.Struct("=IIIIIIIII")
_SEND = struct.Struct("=QII")
_RECEIVE = struct.Struct("=QII")
_ABORT = struct.Struct("=II")
#: DRM's struct drm_gem_close: a handle, and padding.
_GEM_CLOSE = struct.Struct("=II")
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

#: The flags in what DRM_IOCTL_SOCPUPPET_STATE returns: that the card is
#: enabled, and that it has no flash, and the driver boots it.
DRM_SOCPUPPET_STATE_ENABLED = 0x1
DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST = 0x2

#: Where Linux says which device each device file is, by its number.
_CHARACTER_DEVICES = Path("/sys/dev/char")
#: The driver's file for a card's accelerator ID, among its PCI function's.
_ID_FILE = "accelerator_id"
#: Where the driver has how many errors a card has had, among its PCI
#: function's: since it was last reset, and for as long as the driver has had
#: it. Each is a folder with a file for each source and severity. The first has
#: one more: how many of them have no record.
_ERRORS = "errors"
_ERRORS_TOTAL = "errors_total"
_WITHOUT_RECORD = "without_record"
#: Where the driver keeps each card's boot log, by its PCI address.
_DEBUGFS = Path("/sys/kernel/debug/accel")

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


class CardState(NamedTuple):
    """The driver's struct drm_socpuppet_state, field by field."""

    flags: int = 0
    pad: int = 0
    boot_error: int = 0
    boot_image: int = 0
    boot_result: int = 0
    boot_stage: int = 0
    #: How many data channels the card has.
    channels: int = 0
    #: What the card died of, if that is why the file's channel is not enabled,
    #: and where: the card's own `FATAL` and `FATAL_WHERE`.
    fatal: int = 0
    fatal_where: int = 0


class _CardFile:
    """🐧 A file opened on the card's device: a user of the card's own.

    The kernel's driver gives each a channel, which is disabled until the
    file is enabled (`DRM_IOCTL_SOCPUPPET_ENABLE`), and takes it back once
    the file is closed.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = path
        self._device = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        #: Whether `close` has closed it.
        self.is_closed = False
        #: Each buffer's BO, by the address the program names it by: its
        #: handle, and its mapping.
        self._buffers: dict[int, tuple[int, mmap.mmap]] = {}

    @property
    def boot_log(self) -> str:
        """What the card said as it last booted: this file cannot tell."""
        return ""

    @property
    def death(self) -> CardDeath | None:
        """What the card died of, if this file lost its channel by that.

        None once it is enabled again.
        """
        if self.is_closed:
            return None
        state = self._state()
        return (
            CardDeath(state.fatal, state.fatal_where) if state.fatal else None
        )

    def enabled(self) -> Steps[bool]:
        """Whether the file's channel is enabled.

        A reset of the card disables it, whoever did it, and so does closing
        the file.
        """
        yield from ()
        if self.is_closed:
            return False
        return bool(self._state().flags & DRM_SOCPUPPET_STATE_ENABLED)

    def send(self, request: bytes) -> Steps[None]:
        """Have the driver put a request in the ring, and ring the doorbell.

        A handle that this file was not given, or has given back, the driver
        refuses in the card's place, and it is the AcceleratorError that the
        card's own refusal is. An activation that the driver could not find out
        whether the card knows of is an OSError, and may be asked for again.
        """
        yield from ()
        sent = ctypes.create_string_buffer(request, len(request))
        try:
            fcntl.ioctl(
                self._device,
                DRM_IOCTL_SOCPUPPET_SEND,
                _SEND.pack(ctypes.addressof(sent), len(request), 0),
            )
        except FileNotFoundError as error:
            refused = Request.from_bytes(request)
            raise refusal_of(
                refused.opcode,
                Response(refused.id, accelerator_response.STATUS_BAD_HANDLE),
            ) from error
        except PermissionError as error:
            # EACCES, a buffer that is not this file's, is one too.
            if error.errno != errno.EPERM:
                raise
            raise PermissionError(
                error.errno,
                "This is for the whole card to be asked, as giving it its "
                "accelerator ID is, and a program has one of its data channels",
            ) from error
        except OSError as error:
            if error.errno == errno.EREMOTEIO:
                raise OSError(
                    error.errno,
                    "The card would not say which version of the host "
                    "interface its firmware speaks, so its Linux driver cannot "
                    "tell whether it knows of activations, and has not sent "
                    "it this request. Ask for it again: the driver asks the "
                    "card again too. If it goes on, reset the card, which "
                    "needs root. Until then a run can name the program "
                    "itself, by the handle that load() gave",
                ) from error
            opcode = Request.from_bytes(request).opcode
            if (
                error.errno != errno.EINVAL
                or opcode != accelerator_request.OPCODE_ACTIVATE
            ):
                raise
            raise AcceleratorError(
                "The card's Linux driver knows of no activations on this "
                "card. Either the card's firmware is from before there were "
                "any, or the driver itself is. A run can still name the "
                "program itself, by the handle that load() gave. Or give the "
                "card newer firmware, or Linux a newer driver.",
                status=accelerator_response.STATUS_UNKNOWN_OPCODE,
                detail=0,
            ) from error

    def poll(self) -> Steps[bytes | None]:
        """Take the next response, or None if the card has written none.

        💡 Nor has a card that was reset since the file was enabled, and it
        never will: `enabled` says so.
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
        none. Nor does a closed file have any to give, and a request on one
        fails.
        """
        if self.is_closed or not length:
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
        if data and not self.is_closed:
            self._buffers[buffer.address][1][: len(data)] = data

    def contents(self, buffer: HostBuffer) -> Steps[bytes]:
        """What is in `buffer`."""
        yield from ()
        if not buffer.length:
            return b""
        return self._buffers[buffer.address][1][: buffer.length]

    def free(self, buffer: HostBuffer) -> None:
        """Give `buffer` back: unmapped, and its handle closed.

        Nothing is left to give once the file is closed.
        """
        if self.is_closed or not buffer.length:
            return
        handle, mapped = self._buffers.pop(buffer.address)
        mapped.close()
        fcntl.ioctl(
            self._device, DRM_IOCTL_GEM_CLOSE, _GEM_CLOSE.pack(handle, 0)
        )

    def abort(self, last: int) -> Steps[None]:
        """Have the card stop this file's runs, of request `last` and before."""
        yield from ()
        fcntl.ioctl(
            self._device, DRM_IOCTL_SOCPUPPET_ABORT, _ABORT.pack(last, 0)
        )

    def close(self) -> Steps[None]:
        """Close the file, and give its channel back.

        The card stops the file's runs and unloads its programs. 💡 It never
        raises TimeoutError: a card that takes too long to let go of the
        file's memory is the kernel's to wait for, and it keeps the memory
        until then. Closing it again does nothing.
        """
        yield from ()
        if self.is_closed:
            return
        self.is_closed = True
        # The kernel closes the file once nothing of it is mapped.
        for _, mapped in self._buffers.values():
            mapped.close()
        self._buffers.clear()
        os.close(self._device)
        # The number may be another file's from now on.
        self._device = -1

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

    def _have_enabled(self, request: int) -> None:
        """Have the driver enable the file's channel, by its ioctl `request`.

        If the card dies meanwhile it is enabled again, until the driver gives
        the card up: then this raises CardKeepsDying.
        """
        while True:
            try:
                fcntl.ioctl(self._device, request)
                return
            except OSError as error:
                death = self.death
                if death is not None and error.errno == errno.ENOTRECOVERABLE:
                    raise CardKeepsDying(
                        "The accelerator card has died time and again without "
                        "answering a request in between, the last time of an "
                        f"error of its {death}. The kernel's driver has reset "
                        "it each time, and will not try again by itself. The "
                        "kernel's log has each error (dmesg), the card's "
                        "errors() the counts, and its reset() tries again.",
                        death=death,
                        boot_log=self.boot_log,
                    ) from error
                if death is None or error.errno != errno.EIO:
                    raise
            request = DRM_IOCTL_SOCPUPPET_ENABLE

    def _state(self) -> CardState:
        """What the driver says of the card, and of the file's channel."""
        state = bytearray(_STATE.size)
        fcntl.ioctl(self._device, DRM_IOCTL_SOCPUPPET_STATE, state)
        return CardState(*_STATE.unpack(state))


class AccelChannelDriver(_CardFile):
    """🐧 A user's channel of the card: one more file opened on its device.

    `AccelCardDriver.open_channel` gives one, to be enabled. It is the runtime's
    `ChannelDriver`.
    """

    def enable(self) -> Steps[None]:
        """Enable the file's channel, and wait for the card to take to it.

        Raises TimeoutError if the card does not look at it in time. If it
        cannot be enabled the file is closed, and its channel with it. One whose
        card died too often to be tried again raises CardKeepsDying.
        """
        try:
            self._have_enabled(DRM_IOCTL_SOCPUPPET_ENABLE)
        except CardKeepsDying:
            yield from self.close()
            raise
        except OSError as error:
            yield from self.close()
            if error.errno != errno.ETIMEDOUT:
                raise
            raise TimeoutError(
                errno.ETIMEDOUT,
                "The card did not open the channel in time. It does so "
                "whatever another user runs, so its firmware is at something "
                "else that takes long, or has hung. Wait and ask again, and "
                "if that does not help, reset the card",
            ) from error


class AccelCardDriver(_CardFile):
    """🐧 The card, from user space through its Linux driver.

    `path` is the card's device, such as `/dev/accel/accel0`. Call `enable`
    before anything else. A card made with data channels has as many programs
    at a time as it has channels, and this is one of them. A card with none
    has one.

    A card that boots from its host the kernel's driver boots, with files of
    this machine's, so there are no images to give it here.

    A card that dies of an error (docs/models/card-errors.md) the kernel's
    driver resets, and boots again if it is one that it boots: `death` is what
    it died of, and `enable` has the use of it again.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        super().__init__(path)
        #: The channels it has opened, which close with it.
        self._channels: list[AccelChannelDriver] = []

    @property
    def boots_from_host(self) -> bool:
        """Whether the card has no flash, and the kernel's driver boots it.

        The kernel is not told when someone else resets the card, so such a
        card waits in its ROM until `enable` has the driver boot it again.
        """
        return bool(self._state().flags & DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST)

    @property
    def data_channels(self) -> int:
        """How many data channels the card was made with.

        So many programs can have the card at a time, this one among them. A
        card with none is one program's.
        """
        return self._state().channels

    @property
    def boot_log(self) -> str:
        """What the card's ROM and loader said as the driver last booted it.

        Nothing, for a card that boots itself or that the driver found
        running. The driver keeps it in debugfs, which root alone may read:
        for anyone else, or with no debugfs mounted, it is empty too, and
        the kernel's log has the lines.
        """
        address = _function_of(os.fstat(self._device)).name
        try:
            return (_DEBUGFS / address / "boot_log").read_text()
        except OSError:
            return ""

    def enable(self) -> Steps[None]:
        """Enable the card, and wait for its firmware to say it is ready.

        A card that boots from its host is waited for while the driver boots
        it. Raises CardBootError, or one of its kinds, if the boot fails, and
        CardKeepsDying if the card has died too often for the driver to try it
        again.
        """
        yield from ()
        # The driver does not try a boot that failed again until a reset,
        # and a program that asks for the card wants it tried. It may not
        # be one that may reset a card with data channels: then enabling it
        # says why the boot failed.
        try:
            self._bring_up(
                DRM_IOCTL_SOCPUPPET_RESET
                if self.last_boot().error
                else DRM_IOCTL_SOCPUPPET_ENABLE
            )
        except PermissionError:
            self._bring_up(DRM_IOCTL_SOCPUPPET_ENABLE)
        yield from self._close_the_lost_channels()

    def last_boot(self) -> CardBootEnd:
        """How the card last booted, for one that boots from its host."""
        state = self._state()
        image = state.boot_image
        return CardBootEnd(
            state.boot_error,
            _IMAGES[image] if image < len(_IMAGES) else f"image {image}",
            state.boot_result,
            state.boot_stage,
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

    def assign_id(self, accelerator_id: int) -> Steps[int | None]:
        """Have the kernel's driver give the card its ID, as `assign_id` does.

        On a card with no data channels it is None: this file has the card's
        own rings, and sends the request itself.
        """
        yield from ()
        if not self.data_channels:
            return None
        try:
            assign_id(self._path, accelerator_id)
        except OSError as error:
            if error.errno != errno.EINVAL:
                raise
            return accelerator_response.STATUS_BAD_ID
        return accelerator_response.STATUS_OK

    def open_channel(self) -> Steps[AccelChannelDriver]:
        """Open the card's device again: a user of its own, to be enabled.

        Raises NoChannel if the card was made with no data channels, or if
        each is in use, by this program or another. ⚠️ This program's own file
        has one of them too.
        """
        yield from ()
        if not self.data_channels:
            raise NoChannel(
                "The card was made with no data channels, so one program at a "
                "time has it. Give it some where its board is made, with "
                "channels=2 say, or load and run on the card itself."
            )
        with _told_if_it_is_full(self._path):
            channel = AccelChannelDriver(self._path)
        # One that its user has closed since is not kept, as a program may
        # open any number, one after another.
        self._channels = [
            *(each for each in self._channels if not each.is_closed),
            channel,
        ]
        return channel

    def _close_the_lost_channels(self) -> Steps[None]:
        """Close each channel opened by this that a reset of the card took.

        The kernel has a channel for a file for as long as the file is open,
        and its user, who has lost it for good, may never close it.
        """
        kept = []
        for channel in self._channels:
            if (yield from channel.enabled()):
                kept.append(channel)
            else:
                yield from channel.close()
        self._channels = kept

    def errors(self) -> Steps[CardErrors]:
        """The counts that the kernel's driver has of the card's errors.

        ⚠️ There are no `records` among them: the driver reads those, whoever
        has the card open, and each is a line in the kernel's log. The totals
        are for as long as the driver has had the card, which may be longer
        than this program has.
        """
        yield from ()
        function = _function_of(os.fstat(self._device))
        try:
            return CardErrors(
                counts=_counts_in(function / _ERRORS),
                totals=_counts_in(function / _ERRORS_TOTAL),
                events_lost=_count_in(function / _ERRORS / _WITHOUT_RECORD),
                records=(),
            )
        except FileNotFoundError as error:
            raise NoErrorReports(
                "The card's Linux driver has no counts of its errors: this "
                "card does not report them. Describe it so that it does, with "
                "errors=True where its board is made. "
                "docs/models/card-errors.md says what it will tell you."
            ) from error

    def telemetry(self) -> Steps[CardTelemetry]:
        """What hwmon's files say of the card, which any user may read.

        ⚠️ They do not say all: `looks`, each `highest_warning` and the power's
        `hysteresis` are None. Raises NoTelemetry if hwmon has nothing of the
        card, and says why.
        """
        yield from ()
        return telemetry_of(_function_of(os.fstat(self._device)))

    def set_warning(self, sensor: Sensor, limit: float) -> Steps[float]:
        """Have the card warn at `limit`, and return what it made of that.

        It needs root, or the right to write the sensor's file of hwmon's:
        without, it raises PermissionError. ⚠️ The limit is the driver's from
        then on, which sets it again after each reset for as long as it has the
        card, though this program be gone.
        """
        yield from ()
        return set_warning_of(
            _function_of(os.fstat(self._device)), sensor, limit
        )

    @property
    def crash_dumps(self) -> tuple[bytes, ...]:
        """Empty: the kernel's driver reads them, and Linux keeps them.

        The last one is a file that root may read, beneath
        /sys/class/devcoredump (docs/models/card-linux-driver.md).
        """
        return ()

    def close(self) -> Steps[None]:
        """Let go of the card, and of every channel opened by this.

        The programs of others go on with theirs.
        """
        for channel in self._channels:
            yield from channel.close()
        self._channels.clear()
        yield from super().close()

    def reset(self) -> Steps[None]:
        """Reset the card, and enable it again once it has started.

        A card that boots from its host is booted again on the way, and
        fails as it does for `enable`. ⚠️ Every user of the card loses their
        channel, so on a card with data channels only root may: for anyone
        else it raises PermissionError.
        """
        yield from ()
        self._bring_up(DRM_IOCTL_SOCPUPPET_RESET)
        yield from self._close_the_lost_channels()

    def _bring_up(self, request: int) -> None:
        """Have the driver enable or reset the card, by its ioctl `request`.

        Raises CardBootError, or one of its kinds, if what failed is a boot,
        and CardKeepsDying as `_have_enabled` does.
        """
        try:
            self._have_enabled(request)
        except OSError as error:
            end = self.last_boot()
            if error.errno != end.error:
                raise
            raise _boot_error(end, self.boot_log) from error


def _boot_error(end: CardBootEnd, boot_log: str) -> CardBootError:
    """The runtime's error for a boot that ended as `end`."""
    look = "The kernel's log says more: dmesg."
    if end.error == errno.ENOEXEC:
        return CardBootRefused(
            f"The accelerator card refused its {end.image}: "
            f"{name_of(end.result, 'IMAGE_RESULT_')}. Mend its file in "
            f"/lib/firmware/socpuppet, and open the card again. {look}",
            image=end.image,
            reason=end.result,
            boot_log=boot_log,
        )
    if end.error == errno.ETIME:
        return CardBootStalled(
            "The accelerator card said nothing for too long in the middle of "
            f"its boot, at the stage {name_of(end.stage, 'BOOT_STAGE_')}. "
            f"{look}",
            stage=end.stage,
            boot_log=boot_log,
        )
    if end.error == errno.ECONNRESET:
        return CardBootError(
            "The accelerator card started again from its ROM in the middle "
            f"of its boot. {look}",
            boot_log=boot_log,
        )
    if end.error == errno.ENOENT:
        return CardBootError(
            f"The accelerator card has no {end.image} to boot with: its file "
            "is missing from /lib/firmware/socpuppet. Put it there, and open "
            f"the card again. {look}",
            boot_log=boot_log,
        )
    return CardBootError(
        "The kernel's driver could not boot the accelerator card: "
        f"{os.strerror(end.error)}. {look}",
        boot_log=boot_log,
    )


def assign_id(path: str | os.PathLike[str], accelerator_id: int) -> None:
    """🐧 Give the card whose device is `path` its accelerator ID.

    For a card with data channels, whose users go on undisturbed. The device
    is not opened, so it takes none of the channels, and works with each in
    use. The card forgets its ID in a reset, and is to be given it again.

    It needs root, or the right to write the card's `accelerator_id` in sysfs:
    without, it raises PermissionError. Raises TimeoutError if the card does
    not answer in time, CardWasReset if it is reset meanwhile, and OSError
    for an ID that is not one: with EINVAL if it does not fit in ten bits, and
    ERANGE if not in 32.
    """
    file = _function_of(os.stat(path)) / _ID_FILE
    try:
        opened = os.open(file, os.O_WRONLY)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            error.errno,
            "The card's driver has no file for its accelerator ID. A card "
            "with no data channels has none: there the program that has the "
            "card open gives it, with card.assign_id()",
            str(file),
        ) from error
    except PermissionError as error:
        raise PermissionError(
            error.errno,
            "Giving a card its accelerator ID is for whoever looks after the "
            "whole card. Run the fabric manager as root, or as root give its "
            "user the right to write this file",
            str(file),
        ) from error
    try:
        os.write(opened, f"{accelerator_id:#x}\n".encode())
    except TimeoutError as error:
        raise TimeoutError(
            error.errno,
            "The card did not take its accelerator ID in time. It does so "
            "whatever its users run, so its firmware is at something else "
            "that takes long, or has hung. It may take the ID yet. Wait and "
            "give it again, and if that does not help, reset the card",
        ) from error
    except OSError as error:
        if error.errno != errno.EIO:
            raise
        raise CardWasReset(
            "The card was reset before it took its accelerator ID, or has "
            "forgotten it since. Once it is up, give it its ID again."
        ) from error
    finally:
        os.close(opened)


def _function_of(device: os.stat_result) -> Path:
    """Where sysfs has the PCI function whose device file has the status."""
    number = f"{os.major(device.st_rdev)}:{os.minor(device.st_rdev)}"
    return (_CHARACTER_DEVICES / number / "device").resolve()


def _counts_in(folder: Path) -> ErrorCounts:
    """The counts the driver has in `folder`, a file for each.

    Those of the sensors are 0 if it has no files for them, as it has none for
    a card with no telemetry.
    """
    sources = [
        source
        for source in ErrorCounts._fields
        if source != "sensor" or (folder / "sensor_corrected").exists()
    ]
    return ErrorCounts(
        **{
            source: SourceCounts(
                *(
                    _count_in(folder / f"{source}_{severity}")
                    for severity in SourceCounts._fields
                )
            )
            for source in sources
        }
    )


def _count_in(file: Path) -> int:
    """The number that is all there is in `file`."""
    return int(file.read_text())


def open_card(path: str | os.PathLike[str]) -> Card:
    """🧵 The card whose device is `path`, enabled: the runtime's `Card`.

    Raises NoChannel if each of its channels is in use.
    """
    with _told_if_it_is_full(path):
        driver = AccelCardDriver(path)
    try:
        _carry_out(driver.enable())
    except BaseException:
        _carry_out(driver.close())
        raise
    return Card(driver)


@contextmanager
def _told_if_it_is_full(path: str | os.PathLike[str]) -> Iterator[None]:
    """Has an open of the card's device at `path` raise NoChannel if it is."""
    try:
        yield
    except OSError as error:
        if error.errno != errno.EBUSY:
            raise
        raise NoChannel(
            f"Every channel of the card at {path} is in use: whoever opens its "
            "device has one until they close it, and a card made with no data "
            "channels can be open only once. Close one first, or make the card "
            "with more data channels (channels=, where its board is made). One "
            "that was closed just now is free once the card has let go of it."
        ) from error


def _carry_out(steps: Steps[None]) -> None:
    """Carry out steps that yield nothing, as the driver's do."""
    for operation in steps:
        raise ValueError(f"The card's driver yielded {operation}.")
