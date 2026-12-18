"""The SSD: an NVMe drive with a controller of its own.

    link ══ endpoint ─▶ frontend ◀─ registers ─ cpu ─ registers ─▶ dma, flash
               ▲           │                                     │      │
               └──────── uplink ◀────────────────────────────────┘      ▼
                                  dma, flash ─▶ bus ─▶ buffer         nand

The host sees an NVMe drive behind a PCIe endpoint, as it does with the
🎭 stand-in drive (`socpuppet.boards.drive`). Behind the endpoint this
one is built the way a real one is:

- the **NVMe frontend** keeps the queues, fetches the host's commands and
  posts their completions,
- the **CPU** runs the firmware, which decides what each command means,
- the **DMA engine** copies a command's data between the host's memory
  and the SSD's buffer,
- the **flash controller** moves pages between the buffer and the
  **NAND**, which is where the data is kept.

The CPU is a 32-bit RISC-V core, with an SRAM to run from, a UART, a
timer, an interrupt controller and a system controller, and firmware is
loaded into it as an ELF file. 🎭 Or a script stands in for the firmware
(`sp.SsdFirmware`), in the CPU's place, and then there is no CPU at all.

To use an SSD from a Python host, with nothing else to build:

    from socpuppet.boards.scripted_host import bring_up_the_drive

    def my_host():
        nvme = yield from bring_up_the_drive()
        yield from nvme.write_blocks(first=0, data=bytes(512))

    board = ssd(host=my_host, firmware=scripted_firmware().script)
    board.platform.build()
    board.platform.run()
"""

from __future__ import annotations

import sys
from typing import NamedTuple, overload

from socpuppet import ftl
from socpuppet.boards.boot import Boot
from socpuppet.boards.cpu_kit import (
    CpuKit,
    add_boot_flash,
    add_cpu_kit,
)
from socpuppet.boards.drive import (
    DEVICE_ID,
    NVME_CLASS,
    VECTORS,
    VENDOR_ID,
    connect_the_link,
)
from socpuppet.boards.real_host import RealHost, add_real_host
from socpuppet.boards.scripted_host import (
    ScriptedHost,
    add_scripted_host,
    idle_host,
)
from socpuppet.components import (
    DmaEngine,
    FlashController,
    IdealNand,
    Memory,
    NvmeFrontend,
    PcieEndpoint,
    ProcessBridgeEnd,
    Router,
    Script,
    ScriptedBusMaster,
)
from socpuppet.placed import Placed, PlacedNand, PlacedPciemHost, PlacedRouter
from socpuppet.platform import Group, Platform
from socpuppet.ssd_firmware import SsdFirmware
from socpuppet.time import ms

# ---- The SSD's own address map: what its CPU sees. The host sees none of
# it, only the endpoint.
#: Which of the interrupt controller's sources each device's line goes
#: to. The rest of what the CPU has around it, and where it is, is the
#: same on every board with a CPU (`boards/cpu_kit.py`).
FRONTEND_SOURCE = 1
DMA_SOURCE = 2
FLASH_SOURCE = 3
#: The registers of the NVMe frontend, the DMA engine and the flash
#: controller.
FRONTEND_BASE = 0x1001_0000
DMA_BASE = 0x1002_0000
FLASH_BASE = 0x1003_0000
#: The buffer: 4 MiB of memory that data passes through on its way
#: between the host and the NAND.
BUFFER_BASE = 0x4000_0000
BUFFER_SIZE = 4 * 1024 * 1024

# ---- The NAND. A page is 4 KiB, which is eight of the drive's 512-byte
# blocks, and 64 pages make a NAND block.
NAND_PAGE_SIZE = 4096
NAND_PAGES_PER_BLOCK = 64
#: How many of the drive's blocks one NAND block holds. A drive is a whole
#: number of NAND blocks.
DRIVE_BLOCKS_PER_NAND_BLOCK = NAND_PAGES_PER_BLOCK * NAND_PAGE_SIZE // 512

#: How much of the host's address space the SSD can reach for its DMA,
#: from address 0 up: the lower half of what 64 bits can say, which is more
#: than any host has. It is how big a range to map onto an SSD's `uplink`.
UPLINK_REACH = 1 << 63


class Ssd(NamedTuple):
    """An SSD at its place in a platform, part by part."""

    #: The SSD's CPU, or 🎭 the script that stands in for it. Firmware is
    #: loaded through it: `platform.load_elf(file, via=ssd.cpu.socket)`,
    #: or the boot ROM's program if the CPU starts in one (`cpu_kit.rom`).
    cpu: Placed
    #: The bus the CPU reaches the three devices and the buffer through.
    bus: PlacedRouter
    frontend: Placed
    dma: Placed
    flash: Placed
    nand: PlacedNand
    buffer: Placed
    #: The one way up to the host's memory, which the frontend and the DMA
    #: engine share.
    uplink: PlacedRouter
    #: What a real CPU has around it. None when a script is in its place.
    cpu_kit: CpuKit | None = None
    #: The flash the SSD's CPU boots from, which is its own. None when a
    #: script is in the CPU's place.
    boot_flash: Placed | None = None
    #: Its PCIe endpoint, if it has one (see `add_ssd_function`).
    endpoint: Placed | None = None


def scripted_firmware() -> SsdFirmware:
    """🎭 The firmware stand-in, told where this board's devices are.

    Its `script` goes in the SSD's CPU slot:
    `add_ssd(..., firmware=scripted_firmware().script)`.
    """
    return SsdFirmware(
        frontend=FRONTEND_BASE,
        dma=DMA_BASE,
        flash=FLASH_BASE,
        buffer=BUFFER_BASE,
    )


def add_ssd_function(
    platform: Platform,
    *,
    blocks: int,
    group: Group | None = None,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
) -> Ssd:
    """Describe an SSD with no PCIe around it: an NVMe function.

    That is everything behind the endpoint, for a host that reaches a
    drive's registers straight from its bus. What is left to connect is
    what an endpoint would be connected to: `frontend.bar0` (the drive's
    registers), `uplink` (map the host's bus onto it, from address 0 and
    `UPLINK_REACH` long), and the frontend's interrupt lines,
    `frontend.irq0` and so on.

    `blocks` is how many 512-byte blocks the drive holds, which has to be
    a whole number of NAND blocks. The SSD's parts go in `group`, or at
    the top of the platform if there is none.

    With no `firmware`, the SSD has its own CPU, and real firmware is
    loaded into it: `platform.load_elf(file, via=ssd.cpu.socket)`. With a
    `gdb_port`, that CPU listens for a debugger on the TCP port and waits
    for one to attach before it executes anything. 🎭 Or `firmware` is a
    script that stands in for the firmware, in the CPU's place (see
    `scripted_firmware`).

    `boot` is what that CPU starts in: its SRAM with none, or with
    `socpuppet.boards.boot.from_rom` a boot ROM that loads the firmware
    from the SSD's own flash.
    """
    if blocks < DRIVE_BLOCKS_PER_NAND_BLOCK or (
        blocks % DRIVE_BLOCKS_PER_NAND_BLOCK
    ):
        raise ValueError(
            f"An SSD holds a whole number of NAND blocks, and at least one. "
            f"A NAND block is {DRIVE_BLOCKS_PER_NAND_BLOCK} of the drive's "
            f"512-byte blocks, and {blocks} blocks were asked for. Ask for "
            f"{DRIVE_BLOCKS_PER_NAND_BLOCK}, or a multiple of it."
        )
    if firmware is not None and boot is not None:
        raise ValueError(
            "A `boot` was asked for, which is what a CPU starts in. With a "
            "script standing in for its firmware the SSD has no CPU. Leave "
            "out `firmware` for an SSD with a CPU, or leave out `boot`."
        )
    if firmware is not None and gdb_port:
        raise ValueError(
            f"gdb_port={gdb_port} was asked for, and a debugger attaches to "
            "a CPU. With a script standing in for its firmware the SSD has "
            "none. Leave out `firmware` for an SSD with a CPU, or leave out "
            "`gdb_port`."
        )
    place = platform if group is None else group
    bus = place.add("bus", Router())
    frontend = place.add("frontend", NvmeFrontend(vectors=VECTORS))
    dma = place.add("dma", DmaEngine())
    flash = place.add("flash", FlashController())
    nand = place.add(
        "nand",
        # The drive, and the FTL's reserve before it, where the firmware
        # keeps its table (socpuppet.ftl).
        IdealNand(
            blocks=ftl.nand_blocks(
                blocks // DRIVE_BLOCKS_PER_NAND_BLOCK,
                pages_per_block=NAND_PAGES_PER_BLOCK,
                page_size=NAND_PAGE_SIZE,
            ),
            pages_per_block=NAND_PAGES_PER_BLOCK,
            page_size=NAND_PAGE_SIZE,
        ),
    )
    buffer = place.add("buffer", Memory(size=BUFFER_SIZE))
    uplink = place.add("uplink", Router())

    # Whatever is in the CPU's place, with the frontend's line to tell it
    # when there is work.
    cpu_kit = None
    boot_flash = None
    if firmware is None:
        boot_flash = add_boot_flash(place, bus)
        cpu, cpu_kit = add_cpu_kit(
            platform,
            place,
            bus,
            sources={
                FRONTEND_SOURCE: frontend.cpu_irq,
                DMA_SOURCE: dma.irq,
                FLASH_SOURCE: flash.irq,
            },
            gdb_port=gdb_port,
            boot=boot,
        )
    else:
        cpu = _add_scripted_cpu(platform, place, frontend, firmware)
    # What the CPU sees: the three devices' registers, and the buffer.
    platform.connect(cpu.socket, bus.target)
    bus.map(frontend.cpu, base=FRONTEND_BASE)
    bus.map(dma.cpu, base=DMA_BASE)
    bus.map(flash.cpu, base=FLASH_BASE)
    bus.map(buffer.socket, base=BUFFER_BASE)
    # The two devices that move data reach the buffer over the same bus,
    # and the flash controller has the NAND behind it.
    platform.connect(dma.local, bus.add_input())
    platform.connect(flash.local, bus.add_input())
    platform.connect(flash.nand, nand.socket)
    # The way up to the host's memory, for the frontend's commands and
    # completions and for the DMA engine's data.
    platform.connect(frontend.dma, uplink.target)
    platform.connect(dma.host, uplink.add_input())
    return Ssd(
        cpu=cpu,
        bus=bus,
        frontend=frontend,
        dma=dma,
        flash=flash,
        nand=nand,
        buffer=buffer,
        uplink=uplink,
        cpu_kit=cpu_kit,
        boot_flash=boot_flash,
    )


def _add_scripted_cpu(
    platform: Platform,
    place: Platform | Group,
    frontend: Placed,
    firmware: Script,
) -> Placed:
    """🎭 Put a script in the SSD's CPU slot, to stand in for its firmware.

    The frontend's line goes straight to the script, which has one
    interrupt input and no interrupt controller.
    """
    cpu = place.add("cpu", ScriptedBusMaster(script=firmware))
    platform.connect(frontend.cpu_irq, cpu.irq)
    return cpu


def add_ssd(
    platform: Platform,
    root_complex: Placed,
    *,
    blocks: int,
    group: Group | None = None,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
    device: int = 0,
) -> Ssd:
    """Describe an SSD on a PCIe link of `root_complex`.

    It is `add_ssd_function` with a PCIe endpoint around it, so that a
    host finds the drive the way it finds a real one: by scanning its
    bus. The endpoint says the same of itself as the 🎭 stand-in drive's
    does, so a host cannot tell the two apart by looking. It is device
    `device` on the root complex's bus, on that device's link.
    """
    ssd = _add_ssd_behind_an_endpoint(
        platform,
        blocks=blocks,
        group=group,
        firmware=firmware,
        gdb_port=gdb_port,
        boot=boot,
    )
    assert ssd.endpoint is not None
    connect_the_link(platform, root_complex, ssd.endpoint, device=device)
    return ssd


def add_ssd_across_a_process_bridge(
    platform: Platform,
    socket: int,
    *,
    blocks: int,
    group: Group | None = None,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
) -> tuple[Ssd, Placed]:
    """🧵 Describe an SSD whose host is in another process.

    It is `add_ssd` with a process bridge in the PCIe link's place: the
    host is at the far end (`socpuppet.boards.drive`'s
    `add_drive_across_a_process_bridge`). `socket` is this end's half of
    the two processes' socket: what a `sp.FarSide`'s build function is
    given. Returns the SSD and this process's end of the bridge, which is
    at the top of the platform.
    """
    ssd = _add_ssd_behind_an_endpoint(
        platform,
        blocks=blocks,
        group=group,
        firmware=firmware,
        gdb_port=gdb_port,
        boot=boot,
    )
    assert ssd.endpoint is not None
    bridge = platform.add(
        "bridge", ProcessBridgeEnd(socket=socket, extensions="pcie")
    )
    platform.connect(bridge.initiator, ssd.endpoint.from_host)
    platform.connect(ssd.endpoint.to_host, bridge.target)
    return ssd, bridge


def _add_ssd_behind_an_endpoint(
    platform: Platform,
    *,
    blocks: int,
    group: Group | None,
    firmware: Script | None,
    gdb_port: int,
    boot: Boot | None,
) -> Ssd:
    """`add_ssd_function` with a PCIe endpoint around it, on no link yet."""
    ssd = add_ssd_function(
        platform,
        blocks=blocks,
        group=group,
        firmware=firmware,
        gdb_port=gdb_port,
        boot=boot,
    )
    place = platform if group is None else group
    endpoint = place.add(
        "endpoint",
        PcieEndpoint(
            vendor_id=VENDOR_ID,
            device_id=DEVICE_ID,
            class_code=NVME_CLASS,
            function_size=NvmeFrontend.BAR0_SIZE,
            vectors=VECTORS,
        ),
    )
    _connect_the_function(platform, ssd, endpoint)
    return ssd._replace(endpoint=endpoint)


def add_ssd_on_this_machine(
    platform: Platform,
    real_host: RealHost,
    *,
    blocks: int,
    group: Group | None = None,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
) -> tuple[Ssd, PlacedPciemHost]:
    """🐧 Describe an SSD with this machine as its host.

    It is `add_ssd_function` with this machine's own Linux in front of it,
    through an `sp.PciemHost` at the top of the platform, `host`, where
    `add_ssd` puts a PCIe endpoint: the SSD is on this machine's own bus.
    Returns the SSD and its host.
    """
    ssd = add_ssd_function(
        platform,
        blocks=blocks,
        group=group,
        firmware=firmware,
        gdb_port=gdb_port,
        boot=boot,
    )
    host = add_real_host(
        platform, real_host, function_size=NvmeFrontend.BAR0_SIZE
    )
    _connect_the_function(platform, ssd, host)
    return ssd, host


def _connect_the_function(platform: Platform, ssd: Ssd, front: Placed) -> None:
    """Connect the SSD's function to what is in front of it.

    That is a PCIe endpoint, or this machine as its host. The function's
    registers, its way to the host's memory, and one interrupt line per
    vector.
    """
    platform.connect(front.bar0, ssd.frontend.bar0)
    ssd.uplink.map(front.dma, base=0, size=UPLINK_REACH)
    for vector in range(VECTORS):
        platform.connect(
            getattr(ssd.frontend, f"irq{vector}"),
            getattr(front, f"irq{vector}"),
        )


class SsdBoard(NamedTuple):
    """The SSD with a 🎭 scripted host in front of it, and their parts."""

    platform: Platform
    ssd: Ssd
    host: ScriptedHost


class RealHostSsdBoard(NamedTuple):
    """🐧 The SSD with this machine as its host, and their parts."""

    platform: Platform
    ssd: Ssd
    #: The `sp.PciemHost` that puts the SSD on this machine's own bus.
    host: PlacedPciemHost


@overload
def ssd(
    *,
    host: Script,
    blocks: int = 4096,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
    trace: bool = False,
) -> SsdBoard: ...
@overload
def ssd(
    *,
    host: RealHost,
    blocks: int = 4096,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
) -> RealHostSsdBoard: ...
def ssd(
    *,
    host: Script | RealHost,
    blocks: int = 4096,
    firmware: Script | None = None,
    gdb_port: int = 0,
    boot: Boot | None = None,
    trace: bool = False,
) -> SsdBoard | RealHostSsdBoard:
    """Describe the SSD and its host: 🎭 a scripted one, or 🐧 this machine.

    Nothing is simulated until `platform.build()`. `host` is the script
    that plays the host on the SSD's PCIe link: it starts with
    `bring_up_the_drive()` (see `socpuppet.boards.scripted_host`). Or it
    is this machine (`socpuppet.boards.real_host.this_machine`): its own
    Linux is the host, and the SSD is on its own bus, with no PCIe link or
    endpoint in the simulation. `blocks` is how many 512-byte blocks the
    drive holds.

    The SSD has its own CPU, and firmware is loaded into it with
    `platform.load_elf(file, via=board.ssd.cpu.socket)`. With a `gdb_port`
    the CPU waits for a debugger on that TCP port. 🎭 Or `firmware` is a
    script that stands in for the SSD's firmware. With `trace`, everything
    the drive sends up to a scripted host is recorded in `platform.trace`;
    with this machine as the host there is no scripted host to record, and
    `trace` is refused.
    """
    platform = Platform()
    if isinstance(host, RealHost):
        if trace:
            raise ValueError(
                "trace=True was asked for, which records what the drive "
                "sends up to a scripted host. With this machine as the host "
                "there is no scripted host, and its trace is not offered. "
                "Leave out `trace`, or give `host` a script."
            )
        drive, real_host = add_ssd_on_this_machine(
            platform,
            host,
            blocks=blocks,
            group=platform.group("ssd"),
            firmware=firmware,
            gdb_port=gdb_port,
            boot=boot,
        )
        return RealHostSsdBoard(platform, drive, real_host)
    scripted_host = add_scripted_host(
        platform, host, group=platform.group("host"), trace=trace
    )
    drive = add_ssd(
        platform,
        scripted_host.root_complex,
        blocks=blocks,
        group=platform.group("ssd"),
        firmware=firmware,
        gdb_port=gdb_port,
        boot=boot,
    )
    return SsdBoard(platform, drive, scripted_host)


#: What `socpuppet devicetree` looks for in a description file. The SSD's
#: firmware is built against the view from its own CPU:
#: `socpuppet devicetree boards/ssd.py --via ssd.cpu.socket`.
platform = ssd(host=idle_host).platform

if __name__ == "__main__":
    board = ssd(host=idle_host)
    assert board.ssd.cpu_kit is not None
    board.platform.build()
    board.platform.load_elf(sys.argv[1], via=board.ssd.cpu.socket)
    board.platform.run(ms(100))
    print(board.ssd.cpu_kit.uart.output, end="")
