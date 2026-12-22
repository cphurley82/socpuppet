"""🎭 A scripted host with a PCIe link: what a drive needs in front of it.

    host ─▶ bus ─┬─▶ ram
     ▲      ▲    ├─▶ msi receiver ─▶ host
     │      │    └─▶ root complex ══ (the drive goes here)
     │      └─────── root complex    (the drive's DMA and interrupts)
     └── msi receiver

It is the least a host can be and still use an NVMe drive over PCIe: a
script in the CPU's place, some memory, a root complex, and one register
to take the drive's interrupt messages. Its devices are where the real
host board has them (`socpuppet.boards.host`), so a script written for one
finds its way around the other.

    def my_host():
        nvme = yield from bring_up_the_drive()
        yield from nvme.write_blocks(first=0, data=bytes(512))

    platform = sp.Platform()
    host = add_scripted_host(platform, my_host)
    add_behavioral_drive(platform, host.root_complex, blocks=2048)
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

from socpuppet.boards import host as host_board
from socpuppet.components import (
    Memory,
    MsiReceiver,
    Ns16550,
    PcieRootComplex,
    Router,
    Script,
    ScriptedBusMaster,
)
from socpuppet.msi_host import MsiHost
from socpuppet.nvme_host import NvmeHost
from socpuppet.ops import Operation, Steps, write
from socpuppet.pcie_host import PcieHost
from socpuppet.placed import Placed, PlacedRouter, PlacedUart
from socpuppet.platform import Group, Platform

# ---- Where things are: where the host board has them, by that board's
# ---- own numbers, so that a script written for one host finds its way
# ---- around the other. This host has one bus where that one has two
# ---- dies, so what is in the host board's window onto its IO die is here
# ---- at the address the host board's CPU finds it at.
#: The host's memory: 1 MiB, which is room for an NVMe driver's queues and
#: a few hundred pages of data. The host board has more.
RAM_BASE = host_board.RAM_BASE
RAM_SIZE = 1024 * 1024
#: The register that takes the drive's interrupt messages. It is where
#: the host board has the page its interrupt controller takes them at.
MSI_BASE = host_board.IMSIC_BASE
#: Where the host has its console, if it has one: where the host board has
#: its UART.
UART_BASE = host_board.IO_BASE + host_board.UART_OFFSET
#: The root complex's two windows: configuration space, and the memory
#: window a device's registers are placed in.
ECAM_BASE = host_board.IO_BASE + host_board.ECAM_OFFSET
ECAM_SIZE = host_board.ECAM_SIZE
PCIE_WINDOW_BASE = host_board.IO_BASE + host_board.PCIE_WINDOW_OFFSET
PCIE_WINDOW_SIZE = host_board.PCIE_WINDOW_SIZE
#: With root ports, the two windows are where the host board has them with
#: root ports: the memory window starts where it always does and is a MiB
#: for each port, and the configuration window, after it, has room for
#: eight buses.
ROOT_PORTS_ECAM_BASE = host_board.IO_BASE + host_board.ROOT_PORTS_ECAM_OFFSET
ROOT_PORTS_ECAM_SIZE = host_board.ROOT_PORTS_ECAM_SIZE
ROOT_PORTS_WINDOW_SIZE = host_board.ROOT_PORTS_WINDOW_SIZE
ROOT_PORT_WINDOW_SIZE = host_board.ROOT_PORT_WINDOW_SIZE
ROOT_PORTS_MOST_LINKS = host_board.ROOT_PORTS_MOST_LINKS


class PcieWindows(NamedTuple):
    """Where a host has its root complex's two windows, and how big each is."""

    #: The configuration window: a MiB for each bus.
    ecam: int
    ecam_size: int
    #: The memory window, where the host places devices' registers.
    memory: int
    memory_size: int


#: The windows this host has with no root port, and with root ports.
_FLAT_WINDOWS = PcieWindows(
    ECAM_BASE, ECAM_SIZE, PCIE_WINDOW_BASE, PCIE_WINDOW_SIZE
)
_ROOT_PORTS_WINDOWS = PcieWindows(
    ROOT_PORTS_ECAM_BASE,
    ROOT_PORTS_ECAM_SIZE,
    PCIE_WINDOW_BASE,
    ROOT_PORTS_WINDOW_SIZE,
)
#: Room for as much as one root complex can have beneath it, for a host with
#: dozens of cards behind PCIe switches: a configuration window for all 256
#: buses, and a GiB for their registers. They are where QEMU's RISC-V `virt`
#: machine has its own two. The host board, whose devices are behind a
#: window onto its IO die, has no room for them.
WINDOWS_FOR_EVERY_BUS = PcieWindows(
    ecam=0x3000_0000,
    ecam_size=256 * 1024 * 1024,
    memory=0x4000_0000,
    memory_size=1024 * 1024 * 1024,
)


class ScriptedHost(NamedTuple):
    """The scripted host at its place in a platform, part by part."""

    #: The script, in the place of the host's CPU.
    cpu: Placed
    bus: PlacedRouter
    ram: Placed
    #: What turns the drive's interrupt messages into the script's wake-up.
    msi: Placed
    #: The host's end of the PCIe link: a drive is connected to this.
    root_complex: Placed


def add_scripted_host(
    platform: Platform,
    script: Script,
    *,
    group: Group | None = None,
    trace: bool = False,
    root_ports: bool = False,
    devices: int = 1,
    windows: PcieWindows | None = None,
    ram_size: int = RAM_SIZE,
) -> ScriptedHost:
    """Describe a scripted host with a PCIe link and nothing on it yet.

    `script` plays the host: it starts with `bring_up_the_drive()`. The
    host's parts go in `group`, or at the top of the platform if there is
    none. With `trace`, everything the drive sends up to the host is
    recorded in `platform.trace`: its DMA, and its interrupts, which are
    messages.

    With `root_ports=True`, the device is beneath a PCIe root port, as on
    a server, and the root complex's windows are where the host board has
    them with root ports: its configuration window at
    `ROOT_PORTS_ECAM_BASE`, and its memory window from `PCIE_WINDOW_BASE`,
    `ROOT_PORTS_WINDOW_SIZE` long. `devices` is how many links the root
    complex has, each beneath a port of its own: as many as there are
    MiBs in the window, since a port's window is a MiB at least.

    With `windows`, the root complex's windows are there instead:
    `WINDOWS_FOR_EVERY_BUS`, for a host with more beneath PCIe switches than
    those have room for. `ram_size` is how many bytes of memory the host
    has.
    """
    place = platform if group is None else group
    cpu = place.add("cpu", ScriptedBusMaster(script=script))
    bus = place.add("bus", Router())
    ram = place.add("ram", Memory(size=ram_size))
    msi = place.add("msi", MsiReceiver())
    root_complex = place.add(
        "rc", PcieRootComplex(devices=devices, root_ports=root_ports)
    )

    platform.connect(cpu.socket, bus.target)
    bus.map(ram.socket, base=RAM_BASE)
    bus.map(msi.socket, base=MSI_BASE)
    if windows is None:
        windows = _ROOT_PORTS_WINDOWS if root_ports else _FLAT_WINDOWS
    bus.map(root_complex.ecam, base=windows.ecam, size=windows.ecam_size)
    bus.map(root_complex.mmio, base=windows.memory, size=windows.memory_size)
    platform.connect(msi.irq, cpu.irq)
    # What the drive sends up (DMA, and interrupts as messages) comes onto
    # the host's bus.
    platform.connect(root_complex.dma, bus.add_input(), trace=trace)
    return ScriptedHost(
        cpu=cpu, bus=bus, ram=ram, msi=msi, root_complex=root_complex
    )


def add_console(host: ScriptedHost, group: Group) -> PlacedUart:
    """A console for a scripted host, in `group`: its script can `say` on it."""
    uart = group.add("uart", Ns16550())
    host.bus.map(uart.socket, base=UART_BASE)
    return uart


def say(line: str) -> Steps[None]:
    """Steps that print `line` on the host's console (`add_console`)."""
    for byte in f"{line}\n".encode():
        yield write(UART_BASE, bytes([byte]))


def idle_host() -> Iterator[Operation]:
    """A host script that does nothing: for when only the drive matters."""
    yield from ()


def bring_up_the_drive(
    *,
    ecam: int = ECAM_BASE,
    window: int = PCIE_WINDOW_BASE,
    memory: int = RAM_BASE,
    memory_size: int | None = None,
) -> Steps[NvmeHost]:
    """What the scripted host does before any I/O: find the drive, enable it.

    A piece of a host script, to hand over to with `yield from`. It scans
    the PCIe bus, gives the drive's registers a place, has its interrupts
    sent to the host's MSI receiver, and enables the controller. What
    comes back is the host's NVMe driver, 🎭 a stand-in too:
    `read_blocks`, `write_blocks` and `identify_namespace`.

    With nothing said, it is the drive on `add_scripted_host`'s own link.
    A host with a second root complex says where that one's two windows
    are, with `ecam` and `window`, and gives each drive's driver memory of
    its own to work in, with `memory` and `memory_size`.
    """
    pci = PcieHost(ecam=ecam)
    (drive,) = yield from pci.scan()
    yield from pci.place(drive, window)
    msi = MsiHost(receiver=MSI_BASE)
    yield from pci.route_interrupts(drive, to=msi)
    nvme = NvmeHost(
        registers=window,
        memory=memory,
        memory_size=memory_size,
        interrupt=msi.wait,
    )
    yield from nvme.enable()
    return nvme
