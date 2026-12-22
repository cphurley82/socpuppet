"""🎭 A stand-in drive behind a PCIe endpoint, and the link a drive is on.

    PCIe link ══ endpoint ─▶ nvme     (the endpoint's bar0 to the drive's)
                     ▲─────── nvme    (the drive's DMA and interrupt lines)

The drive is the behavioral NVMe, which answers the host itself. The
endpoint puts PCIe around it, so that a host finds it the way it finds a
real drive: by scanning its bus.

🧵 A drive may be a SoC of its own on a board of several (`sp.Board`), the
SSD with its CPU say: `pcie_link` joins it to its host, in one kernel or
across a process bridge, and the host leaves the link free for it
(`add_drive_on_another_soc`).
"""

from __future__ import annotations

from typing import NamedTuple

from socpuppet.components import (
    BehavioralNvme,
    PcieEndpoint,
    PcieRootComplex,
)
from socpuppet.placed import Placed, Port
from socpuppet.placement import Board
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
    `device` on the root complex's bus, on that device's link. `root_complex`
    may be a `PcieSwitch` too, and the drive is then beneath its downstream
    port `device`.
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


class DriveOnAnotherSoc(NamedTuple):
    """A drive that is a SoC of its own on a board, as its host sees it."""

    #: Always None: its endpoint is on another SoC, which may not be in this
    #: platform.
    endpoint: Placed | None = None


def add_drive_on_another_soc(
    platform: Platform,
    root_complex: Placed,
    *,
    blocks: int,
    group: Group | None = None,
    device: int = 0,
) -> DriveOnAnotherSoc:
    """🧵 Leave device `device`'s link free, for a drive that is another SoC.

    Nothing is added: a board's link joins the root complex's ports for the
    device (`root_complex_ports`) to the drive's endpoint (`pcie_link`),
    directly in one kernel or by a process bridge between two. `blocks` and
    `group` are the drive's own to know, and are here so that a host can
    take this as its `drive`: `host(drive_blocks=4096,
    drive=add_drive_on_another_soc)` has a root complex and nothing on it.
    """
    del platform, root_complex, blocks, group, device
    return DriveOnAnotherSoc()


def root_complex_ports(root_complex: Placed) -> dict[str, Port]:
    """🧵 A root complex's ports for its devices' links, by their own names.

    They are what a SoC with the root complex offers a board's links
    (`sp.Soc.ports`): `to_device` and `from_device` for device 0, then
    `to_device1` and so on.
    """
    devices = root_complex.component.parameters["devices"]
    return {
        name: getattr(root_complex, name)
        for device in range(devices)
        for name in PcieRootComplex.link_ports(device)
    }


def endpoint_ports(endpoint: Placed) -> dict[str, Port]:
    """🧵 A PCIe endpoint's ports for its link: `from_host` and `to_host`.

    They are what a SoC with the endpoint offers a board's links.
    """
    return {name: getattr(endpoint, name) for name in PcieEndpoint.link_ports()}


def pcie_link(
    board: Board, name: str, host: str, drive: str, *, device: int = 0
) -> None:
    """🧵 Describe the PCIe link `name` between two SoCs of `board`.

    It joins device `device`'s ports of the root complex on SoC `host`
    (`root_complex_ports`) to the endpoint on SoC `drive`
    (`endpoint_ports`). Across processes it is a process bridge that
    carries the link's extensions, so the drive finds its configuration
    accesses and the host which function sent what.
    """
    down, up = PcieRootComplex.link_ports(device)
    from_host, to_host = PcieEndpoint.link_ports()
    board.link(
        name,
        host,
        drive,
        to_b=(down, from_host),
        to_a=(to_host, up),
        extensions="pcie",
    )


def connect_the_link(
    platform: Platform, root_complex: Placed, endpoint: Placed, *, device: int
) -> None:
    """Connect a PCIe endpoint to device `device`'s link of `root_complex`.

    One direction each: down to the endpoint, and up from it. Either end may
    be a `PcieSwitch`: in the root complex's place, `device` is which of its
    downstream ports, and in the endpoint's it is the switch's own link to
    the host.
    """
    down, up = PcieRootComplex.link_ports(device)
    from_host, to_host = PcieEndpoint.link_ports()
    platform.connect(getattr(root_complex, down), getattr(endpoint, from_host))
    platform.connect(getattr(endpoint, to_host), getattr(root_complex, up))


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
