"""🧵 The host's side of a scale-up link: the switch, and the fabric manager.

The cards on a scale-up link reach each other's memory through a switch,
by accelerator IDs (docs/models/scale-up-link.md). Before a program may
use the link, something on the host has to make the fabric: wait for each
card's link, give each card its ID, write the switch's routes, and say the
fabric is ready. That is the fabric manager, as NVIDIA's Fabric Manager is
for NVLink, and it reaches the switch through a driver for the switch's
management function.
"""

from __future__ import annotations

from typing import Protocol

from socpuppet.ops import Steps, read32, write32


class SwitchDriver(Protocol):
    """What the fabric manager needs of the switch: its registers.

    The scripted host's is `PcieSwitchDriver`; a Linux driver's would be
    another, behind the same few calls.
    """

    def read(self, register: int) -> Steps[int]:
        """The 32-bit register at offset `register` of the switch's map."""
        ...

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to the register at offset `register`."""
        ...


class PcieSwitchDriver:
    """🎭 The scripted host's driver for the switch's management function.

    `registers` is where the host placed the function's BAR0, which is the
    switch's register map (regs/scale_up_switch.rdl).
    """

    def __init__(self, *, registers: int) -> None:
        self._registers = registers

    def read(self, register: int) -> Steps[int]:
        """The 32-bit register at offset `register` of the switch's map."""
        value: int = yield read32(self._registers + register)
        return value

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to the register at offset `register`."""
        yield write32(self._registers + register, value)
