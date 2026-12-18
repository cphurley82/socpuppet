"""🎭 What a firmware stand-in does with a command device.

A command device is one of socpuppet's blocks that is given a command and
says busy until it has carried it out, then done or error
(docs/models/command-device.md): the DMA engine and the flash controller
of the SSD, and the accelerator card's DMA engine and tensor engine. These
are the steps a script in a CPU's place takes to use one, shared by the
SSD's and the card's firmware stand-ins, as Zephyr's drivers share
`drivers/command_device.h`.
"""

from __future__ import annotations

from socpuppet.ops import Steps, read32, write32
from socpuppet.regs import command_device, dma_engine

#: How many times a script asks a device whether it is done before it
#: gives up. Nothing takes simulated time yet, so a device is done by the
#: first or second time of asking.
PATIENCE = 100


def do(device: int, command: int) -> Steps[bool]:
    """Give the device at `device` a command, and wait for it.

    True if it was carried out. The device does its work a moment after
    the write returns, and says it is busy until then, so the script asks
    until it is not.
    """
    yield write32(device + command_device.COMMAND, command)
    for _ in range(PATIENCE):
        status = yield read32(device + command_device.STATUS)
        if not status & command_device.STATUS_BUSY:
            return not status & command_device.STATUS_ERROR
    raise RuntimeError(
        f"The device at {device:#x} is still busy after being asked "
        f"{PATIENCE} times whether it has finished command {command}."
    )


def copy(
    dma: int,
    direction: int,
    *,
    host_address: int,
    local_address: int,
    length: int,
) -> Steps[bool]:
    """Copy between the host's memory and the device's own, by DMA.

    It is `do` for the one command device both stand-ins copy with, the
    DMA engine, with its addresses and length written first. `dma` is
    where the DMA engine is, and `direction` is
    `dma_engine.COMMAND_FROM_HOST` or `COMMAND_TO_HOST`. True if it was
    done.
    """
    yield write32(dma + dma_engine.HOST_ADDRESS_LOW, host_address & 0xFFFF_FFFF)
    yield write32(dma + dma_engine.HOST_ADDRESS_HIGH, host_address >> 32)
    yield write32(dma + dma_engine.LOCAL_ADDRESS, local_address)
    yield write32(dma + dma_engine.LENGTH, length)
    return (yield from do(dma, direction))
