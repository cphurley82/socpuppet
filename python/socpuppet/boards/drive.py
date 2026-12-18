"""🎭 A stand-in drive behind a PCIe endpoint.

    PCIe link ══ endpoint ─▶ nvme     (the endpoint's bar0 to the drive's)
                     ▲─────── nvme    (the drive's DMA and interrupt lines)

The drive is the behavioral NVMe, which answers the host itself. The
endpoint puts PCIe around it, so that a host finds it the way it finds a
real drive: by scanning its bus.
"""

from __future__ import annotations

from typing import NamedTuple

from socpuppet.components import (
    BehavioralNvme,
    PcieEndpoint,
    PcieRootComplex,
    ProcessBridgeEnd,
)
from socpuppet.placed import Placed
from socpuppet.platform import Group, Platform

#: Who the drive says made it, and which device it is. The vendor is "SP"
#: in ASCII, which no real vendor has.
VENDOR_ID = 0x5350
DEVICE_ID = 0xC0DE
#: What kind of device it is, as class, subclass and programming
#: interface: mass storage, non-volatile memory, NVMe.
NVME_CLASS = 0x01_08_02
#: How many interrupt vectors the drive has: one for the admin queue, and
#: one for an I/O queue.
VECTORS = 2


class BehavioralDrive(NamedTuple):
    """The drive at its place in a platform, and its PCIe endpoint."""

    nvme: Placed
    endpoint: Placed


def add_behavioral_drive(
    platform: Platform,
    root_complex: Placed,
    *,
    blocks: int,
    group: Group | None = None,
    device: int = 0,
) -> BehavioralDrive:
    """Describe a stand-in drive on a PCIe link of `root_complex`.

    `blocks` is how many 512-byte blocks it holds. Its two components go in
    `group`, or at the top of the platform if there is none. It is device
    `device` on the root complex's bus, on that device's link.
    """
    place = platform if group is None else group
    # 🎓 A real drive's serial number is its own. A stand-in's is its device
    # number, so no two on one root complex share one.
    nvme = place.add(
        "nvme",
        BehavioralNvme(blocks=blocks, vectors=VECTORS, serial_number=device),
    )
    endpoint = place.add(
        "endpoint",
        PcieEndpoint(
            vendor_id=VENDOR_ID,
            device_id=DEVICE_ID,
            class_code=NVME_CLASS,
            function_size=BehavioralNvme.mapped_size,
            vectors=VECTORS,
        ),
    )
    connect_the_link(platform, root_complex, endpoint, device=device)
    connect_the_function(platform, nvme, endpoint)
    return BehavioralDrive(nvme, endpoint)


class DriveAcrossAProcessBridge(NamedTuple):
    """A drive in another process, as its host sees it: a bridge's end."""

    #: This process's end of the process bridge in the PCIe link's place.
    bridge: Placed
    #: The drive's PCIe endpoint, which is in the other process.
    endpoint: Placed | None = None


def add_drive_across_a_process_bridge(
    platform: Platform,
    root_complex: Placed,
    *,
    socket: int,
    blocks: int,
    group: Group | None = None,
    device: int = 0,
) -> DriveAcrossAProcessBridge:
    """🧵 Describe a process bridge where a drive's PCIe link would be.

    The drive is in another process, at the far end of the bridge, behind
    a PCIe endpoint of its own (`socpuppet.boards.ssd`'s
    `add_ssd_across_a_process_bridge`, say). `socket` is this end's half of the
    two processes' socket (`sp.FarSide.socket`). The bridge carries the PCIe
    link's extensions, so the drive finds its configuration accesses and
    the host which function sent what. `blocks` is the far side's to know,
    and is here so that a host can take this as its `drive`:
    `host(drive_blocks=4096, drive=functools.partial(
    add_drive_across_a_process_bridge, socket=...))`.
    """
    del blocks
    place = platform if group is None else group
    bridge = place.add(
        "bridge", ProcessBridgeEnd(socket=socket, extensions="pcie")
    )
    down, up = PcieRootComplex.link_ports(device)
    platform.connect(getattr(root_complex, down), bridge.target)
    platform.connect(bridge.initiator, getattr(root_complex, up))
    return DriveAcrossAProcessBridge(bridge)


def connect_the_link(
    platform: Platform, root_complex: Placed, endpoint: Placed, *, device: int
) -> None:
    """Connect a PCIe endpoint to device `device`'s link of `root_complex`.

    One direction each: down to the endpoint, and up from it.
    """
    down, up = PcieRootComplex.link_ports(device)
    platform.connect(getattr(root_complex, down), endpoint.from_host)
    platform.connect(endpoint.to_host, getattr(root_complex, up))


def connect_the_function(
    platform: Platform, nvme: Placed, front: Placed
) -> None:
    """Connect the drive to what is in front of it.

    That is a PCIe endpoint, or this machine as its host
    (`socpuppet.boards.real_host`). The drive's registers, its DMA and one
    interrupt line per vector.
    """
    platform.connect(front.bar0, nvme.bar0)
    platform.connect(nvme.dma, front.dma)
    for vector in range(VECTORS):
        platform.connect(
            getattr(nvme, f"irq{vector}"), getattr(front, f"irq{vector}")
        )
