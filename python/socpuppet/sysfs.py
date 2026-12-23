"""🐧 A PCI function's registers, for a program in Linux, through sysfs.

🎓 Linux shows every PCI function it found in sysfs, at
/sys/bus/pci/devices/<address>, bound to a driver or not: who it is
(`vendor`, `device`, `class`), and each memory BAR as a file,
`resource0` for BAR0, that a program with the right to (root) maps to
reach the registers behind it. It is the plainest way to a function's
registers, whether or not a driver has it, and gives no interrupt and no
DMA: enough to read and write a function, such as the scale-up switch's
management function, which the fabric manager drives from user space
(docs/models/card-linux-driver.md says why). Its interrupt comes by the
kernel's driver (`socpuppet.link_interrupts`).

A `SysfsFunction` is such a function (`socpuppet.user_space`'s
`PciFunction`), so the runtime's fabric manager reaches the switch
through it:

    (address,) = functions(device=SWITCH_DEVICE_ID)
    with SysfsFunction(address) as function:
        switch = UserSpaceHost().open_switch(function)
"""

from __future__ import annotations

import ctypes
import mmap
import os
from pathlib import Path
from types import TracebackType
from typing import Self

from socpuppet.boards.accelerator_card import VENDOR_ID
from socpuppet.ops import fits_32_bits

#: Where Linux lists PCI functions.
DEVICES = Path("/sys/bus/pci/devices")


class _Member(ctypes.Structure):
    """CPython's `PyMemberDef`: a field of a C struct, by type and place."""

    _fields_ = (
        ("name", ctypes.c_char_p),
        ("type", ctypes.c_int),
        ("offset", ctypes.c_ssize_t),
        ("flags", ctypes.c_int),
        ("doc", ctypes.c_char_p),
    )


#: A field that is an `unsigned int`, at the address it is read at.
_REGISTER = _Member(name=b"register", type=11)  # Py_T_UINT

_get_member = ctypes.pythonapi.PyMember_GetOne
_get_member.argtypes = (ctypes.c_void_p, ctypes.POINTER(_Member))
_get_member.restype = ctypes.py_object
_set_member = ctypes.pythonapi.PyMember_SetOne
_set_member.argtypes = (*_get_member.argtypes, ctypes.py_object)
_set_member.restype = ctypes.c_int


def _load32(address: int) -> int:
    """Load the register at `address`: one 32-bit load.

    ⚠️ Little in Python does that. `memoryview`, `struct` and `ctypes` copy
    the bytes out with memcpy, which a compiler makes one load on x86, and
    four loads of a byte on RISC-V, which it is told may be slow at a load
    that is not aligned. A register block refuses those, and the program
    ends with a segmentation fault. CPython's own way to a C struct's
    field, `PyMember_GetOne`, loads an `unsigned int` as one, and
    `PyMember_SetOne` stores it as one. Only Linux on the RISC-V host shows
    the difference: tests/python/test_linux_card_driver.py.
    """
    return int(_get_member(address, _REGISTER))


def _store32(address: int, value: int) -> None:
    """Store `value` in the register at `address`: one 32-bit store."""
    _set_member(address, _REGISTER, value)


class SysfsFunction:
    """🐧 The PCI function at `address` (`0000:00:05.0`): its BAR0, mapped.

    It turns the function's memory decoding on first, through its
    `enable` file, if no driver has: a function answers at its BARs only
    once that is on. ⚠️ Mapping `resource0` needs root.
    """

    def __init__(self, address: str, *, devices: Path = DEVICES) -> None:
        self._device = devices / address
        #: Its vendor ID, device ID and class code.
        self.identity = (
            self._number("vendor"),
            self._number("device"),
            self._number("class"),
        )
        self._enabled_here = self._number("enable") == 0
        if self._enabled_here:
            (self._device / "enable").write_text("1")
        descriptor = os.open(self._device / "resource0", os.O_RDWR | os.O_SYNC)
        try:
            self._bar0 = mmap.mmap(descriptor, os.fstat(descriptor).st_size)
        finally:
            os.close(descriptor)
        self._size = len(self._bar0)
        self._base = ctypes.addressof(ctypes.c_char.from_buffer(self._bar0))

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def read32(self, offset: int) -> int:
        """Read the register at `offset` in BAR0: one 32-bit load."""
        return _load32(self._at(offset))

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0: one 32-bit store."""
        _store32(self._at(offset), fits_32_bits(value))

    def close(self) -> None:
        """Unmap BAR0, and turn off the function if this turned it on."""
        self._size = 0
        self._bar0.close()
        if self._enabled_here:
            (self._device / "enable").write_text("0")
            self._enabled_here = False

    def _at(self, offset: int) -> int:
        """Where the program has the register at `offset` in BAR0.

        Raises IndexError if it has none there, which nothing else would.
        """
        if offset not in range(0, self._size, 4):
            raise IndexError(
                f"There is no register at {offset:#x}: one is 32 bits, at a "
                f"multiple of 4, and the function has {self._size:#x} bytes "
                "of them mapped, none once it is closed."
            )
        return self._base + offset

    def _number(self, name: str) -> int:
        """The number in the function's sysfs file `name`."""
        return _number(self._device, name)


def functions(*, device: int, devices: Path = DEVICES) -> list[str]:
    """Where each of the puppet's functions `device` is, in order."""
    return [
        path.name
        for path in sorted(devices.iterdir())
        if (_number(path, "vendor"), _number(path, "device"))
        == (VENDOR_ID, device)
    ]


def _number(folder: Path, name: str) -> int:
    """The number in the sysfs file `name` of the function at `folder`."""
    return int((folder / name).read_text(), 0)
