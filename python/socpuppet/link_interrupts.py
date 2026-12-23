"""🐧 The interrupt that says a scale-up link has changed, under Linux.

The scale-up switch, and the forwarder of a card in a grid, interrupt their
host when a port's link changes. sysfs hands a program a function's
registers (`socpuppet.sysfs`) and not its interrupt, which only a driver in
the kernel can take. socpuppet's driver does (`drivers/accel/socpuppet`), and
hands it on through UIO, 🎓 Linux's framework for a device whose driver is a
program: each such function has a device, `/dev/uio<n>`, that is readable once
the function has interrupted (docs/models/card-linux-driver.md).

A `LinkInterrupts` is that device (`socpuppet.user_space`'s `Interrupting`),
so a fabric manager waits for the switch as on every other host:

    with SysfsFunction(address) as function, LinkInterrupts(address) as links:
        host = UserSpaceHost()
        host.take_interrupts_of(links)
        manager = FabricManager(
            host.open_switch(function), cards, interrupt=host.interrupt
        )
"""

from __future__ import annotations

import os
from pathlib import Path
from types import TracebackType
from typing import Self

from socpuppet.sysfs import DEVICES as FUNCTIONS

#: Where Linux puts devices.
DEVICES = Path("/dev")
#: How many bytes UIO hands over at a read, no more and no fewer: a count.
_COUNT = 4


class LinkInterrupts:
    """🐧 The link interrupts of the PCI function at `address`.

    `address` is as Linux names it (`0000:00:05.0`): the switch's, or a
    card's of a grid. Any number of programs may be woken by them, whichever
    has the card open. ⚠️ But which links interrupt is a register, and one
    fabric manager's to write: two that watch would turn it off for each
    other. It needs root. Raises FileNotFoundError if the driver has no
    device for the function.
    """

    def __init__(
        self,
        address: str,
        *,
        functions: Path = FUNCTIONS,
        devices: Path = DEVICES,
    ) -> None:
        self._address = address
        listed = next((functions / address / "uio").glob("uio*"), None)
        if listed is None:
            raise FileNotFoundError(
                f"Linux has no device for the links of {address}. Is the "
                "driver loaded (socpuppet_accel.ko), and is the function a "
                "scale-up switch, or a card with neighbours?"
            )
        self._device = os.open(
            devices / listed.name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
        )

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
        """The device, readable once a link has interrupted: -1 if closed."""
        return self._device

    def wait_for_interrupt(self) -> None:
        """Take the interrupts that have come, however many.

        Raises OSError once the driver has let go of the function.
        """
        try:
            os.read(self._device, _COUNT)
        except BlockingIOError:
            return  # Another took them first.
        except OSError as error:
            raise OSError(
                error.errno,
                f"The driver has let go of {self._address}, so nothing says "
                "any more that one of its links has changed",
            ) from error

    def close(self) -> None:
        """Let go of the device."""
        if self._device >= 0:
            os.close(self._device)
            self._device = -1
