"""🐧 A PCI function's registers, for a program in Linux, through sysfs.

🎓 Linux shows every PCI function it found in sysfs, at
/sys/bus/pci/devices/<address>, bound to a driver or not: who it is
(`vendor`, `device`, `class`), and each memory BAR as a file,
`resource0` for BAR0, that a program with the right to (root) maps to
reach the registers behind it. It is the plainest way to a function's
registers, with no driver in the kernel at all, and no interrupt and no
DMA: enough for a function a program only reads and writes, such as the
scale-up switch's management function, which the fabric manager drives
from user space (docs/models/card-linux-driver.md says why).

A `SysfsFunction` is such a function (`socpuppet.user_space`'s
`PciFunction`), so the runtime's fabric manager reaches the switch
through it:

    (address,) = functions(device=SWITCH_DEVICE_ID)
    with SysfsFunction(address) as function:
        switch = UserSpaceHost().open_switch(function)
"""

from __future__ import annotations

import mmap
import os
from pathlib import Path
from types import TracebackType
from typing import Self

from socpuppet.boards.accelerator_card import VENDOR_ID

#: Where Linux lists PCI functions.
DEVICES = Path("/sys/bus/pci/devices")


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
        self._registers = memoryview(self._bar0).cast("I")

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
        return int(self._registers[offset // 4])

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0: one 32-bit store."""
        self._registers[offset // 4] = value

    def close(self) -> None:
        """Unmap BAR0, and turn off the function if this turned it on."""
        self._registers.release()
        self._bar0.close()
        if self._enabled_here:
            (self._device / "enable").write_text("0")
            self._enabled_here = False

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
