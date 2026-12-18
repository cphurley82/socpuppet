"""The accelerator card: a PCIe card that runs a host's programs.

    link ══ endpoint ─▶ frontend ◀─ registers ─ cpu ─ registers ─▶ dma, engine
               ▲                                                   │     │
               └──────────────────────────────────── dma ◀─────────┘     │
                                        dma, engine ─▶ bus ─▶ memory ◀───┘

The host sees a PCIe function with one block of registers, where it says
where its two rings are: one of requests and one of responses, in its
own memory. Behind the endpoint the card is an SoC of its own:

- the **frontend** keeps the rings' heads and tails, tells the firmware
  when the host rings the doorbell, and interrupts the host when there
  are responses,
- the **CPU** runs the firmware, which reads each request and answers it,
- the **DMA engine** copies requests, responses, programs and their data
  between the host's memory and the card's,
- the **tensor engine** carries out a program's steps on tensors in the
  card's **memory**: 🧵 its arithmetic is Python's
  (`socpuppet.tensor_operations`).

The CPU is the 32-bit RISC-V core the SSD has, with an SRAM to run from, a
UART, a timer, an interrupt controller and a system controller, and
firmware is loaded into it as an ELF file. 🎭 Or a script stands in for
the firmware (`scripted_firmware`), in the CPU's place.

To use the card from a Python host, with nothing else to build:

    def my_host():
        card = yield from bring_up_the_card()
        handle = yield from card.load(program.image())
        output = yield from card.run(handle, input_bytes, output_length)

    board = accelerator(host=my_host, firmware=scripted_firmware().script)
    board.platform.build()
    board.platform.run()

🎓 It is shaped like Qualcomm's Cloud AI 100 as Linux's `qaic` driver
talks to it, and like NVMe: rings in the host's memory, a doorbell, and
messages with an ID the answer carries back. It claims to be neither.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import NamedTuple

from socpuppet.accelerator_firmware import AcceleratorFirmware
from socpuppet.accelerator_host import Card, PcieCardDriver
from socpuppet.boards.boot import Boot
from socpuppet.boards.cpu_kit import CpuKit, add_boot_flash, add_cpu_kit
from socpuppet.boards.drive import connect_the_link
from socpuppet.boards.scripted_host import (
    MSI_BASE,
    PCIE_WINDOW_BASE,
    RAM_BASE,
    RAM_SIZE,
    ROOT_PORTS_ECAM_BASE,
    ScriptedHost,
    add_scripted_host,
    idle_host,
)
from socpuppet.components import (
    AcceleratorFrontend,
    DmaEngine,
    Memory,
    PcieEndpoint,
    Router,
    Script,
    ScriptedBusMaster,
    TensorEngine,
    TensorOperation,
)
from socpuppet.errors import PcieError
from socpuppet.msi_host import MsiHost
from socpuppet.ops import Steps
from socpuppet.pcie_host import PcieHost
from socpuppet.placed import Placed, PlacedRouter
from socpuppet.platform import Group, Platform
from socpuppet.tensor_operations import OPERATIONS
from socpuppet.time import ms

# ---- What the host sees: who made the card, what it is, and its one
# interrupt vector.
#: socpuppet's vendor ID, which the SSD has too, and this card's own.
VENDOR_ID = 0x5350
DEVICE_ID = 0xACC0
#: A processing accelerator: class 0x12, subclass 0x00, no programming
#: interface. It is the class Qualcomm's Cloud AI 100 says it is.
ACCELERATOR_CLASS = 0x12_00_00
VECTORS = 1

# ---- The card's own address map: what its CPU sees.
#: Which of the interrupt controller's sources each device's line goes to.
FRONTEND_SOURCE = 1
DMA_SOURCE = 2
ENGINE_SOURCE = 3
#: The registers of the frontend, the DMA engine and the tensor engine.
FRONTEND_BASE = 0x1001_0000
DMA_BASE = 0x1002_0000
ENGINE_BASE = 0x1003_0000
#: The card's memory, for its programs, their weights and their tensors.
MEMORY_BASE = 0x4000_0000
MEMORY_SIZE = 16 * 1024 * 1024


class AcceleratorCard(NamedTuple):
    """An accelerator card at its place in a platform, part by part."""

    #: The card's CPU, or 🎭 the script that stands in for it. Firmware is
    #: loaded through it: `platform.load_elf(file, via=card.cpu.socket)`.
    cpu: Placed
    #: The bus the CPU reaches the three devices and the memory through.
    bus: PlacedRouter
    frontend: Placed
    dma: Placed
    engine: Placed
    memory: Placed
    #: What a real CPU has around it. None when a script is in its place.
    cpu_kit: CpuKit | None = None
    #: The flash the card's CPU boots from, which is its own. None when a
    #: script is in the CPU's place.
    boot_flash: Placed | None = None
    #: Its PCIe endpoint, if it has one (see `add_accelerator`).
    endpoint: Placed | None = None


def scripted_firmware() -> AcceleratorFirmware:
    """🎭 The firmware stand-in, told where this board's devices are.

    Its `script` goes in the card's CPU slot:
    `add_accelerator(..., firmware=scripted_firmware().script)`.
    """
    return AcceleratorFirmware(
        frontend=FRONTEND_BASE,
        dma=DMA_BASE,
        engine=ENGINE_BASE,
        memory=MEMORY_BASE,
        memory_size=MEMORY_SIZE,
    )


def add_accelerator_function(
    platform: Platform,
    *,
    group: Group | None = None,
    firmware: Script | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
) -> AcceleratorCard:
    """Describe an accelerator card with no PCIe around it: a function.

    What is left to connect is what an endpoint would be connected to:
    `frontend.bar0` (the card's registers), `dma.host` (its way to the
    host's memory), and `frontend.irq0`.

    The card's parts go in `group`, or at the top of the platform if there
    is none. `operations` is its tensor engine's table: numpy's standard
    ones unless it says otherwise.

    With no `firmware`, the card has its own CPU, and real firmware is
    loaded into it: `platform.load_elf(file, via=card.cpu.socket)`. With a
    `gdb_port`, that CPU waits for a debugger on the TCP port. 🎭 Or
    `firmware` is a script that stands in for the firmware, in the CPU's
    place (see `scripted_firmware`).

    `boot` is what that CPU starts in: its SRAM with none, or with
    `socpuppet.boards.boot.from_rom` a boot ROM that loads the firmware
    from the card's own flash.
    """
    if firmware is not None and boot is not None:
        raise ValueError(
            "A `boot` was asked for, which is what a CPU starts in. With a "
            "script standing in for its firmware the card has no CPU. Leave "
            "out `firmware` for a card with a CPU, or leave out `boot`."
        )
    if firmware is not None and gdb_port:
        raise ValueError(
            f"gdb_port={gdb_port} was asked for, and a debugger attaches to "
            "a CPU. With a script standing in for its firmware the card has "
            "none. Leave out `firmware` for a card with a CPU, or leave out "
            "`gdb_port`."
        )
    place = platform if group is None else group
    bus = place.add("bus", Router())
    frontend = place.add("frontend", AcceleratorFrontend())
    dma = place.add("dma", DmaEngine())
    engine = place.add("engine", TensorEngine(operations=operations))
    memory = place.add("memory", Memory(size=MEMORY_SIZE))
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
                ENGINE_SOURCE: engine.irq,
            },
            gdb_port=gdb_port,
            boot=boot,
        )
    else:
        # The frontend's line goes straight to the script, which has one
        # interrupt input and no interrupt controller.
        cpu = place.add("cpu", ScriptedBusMaster(script=firmware))
        platform.connect(frontend.cpu_irq, cpu.irq)
    # What the CPU sees: the three devices' registers, and the memory.
    platform.connect(cpu.socket, bus.target)
    bus.map(frontend.cpu, base=FRONTEND_BASE)
    bus.map(dma.cpu, base=DMA_BASE)
    bus.map(engine.cpu, base=ENGINE_BASE)
    bus.map(memory.socket, base=MEMORY_BASE)
    # The two devices that move data reach the memory over the same bus.
    platform.connect(dma.local, bus.add_input())
    platform.connect(engine.local, bus.add_input())
    return AcceleratorCard(
        cpu=cpu,
        bus=bus,
        frontend=frontend,
        dma=dma,
        engine=engine,
        memory=memory,
        cpu_kit=cpu_kit,
        boot_flash=boot_flash,
    )


def add_accelerator(
    platform: Platform,
    root_complex: Placed,
    *,
    group: Group | None = None,
    firmware: Script | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
    device: int = 0,
) -> AcceleratorCard:
    """Describe an accelerator card on a PCIe link of `root_complex`.

    It is `add_accelerator_function` with a PCIe endpoint around it, so
    that a host finds the card by scanning its bus. It is device `device`
    on the root complex's bus, on that device's link.
    """
    card = add_accelerator_function(
        platform,
        group=group,
        firmware=firmware,
        operations=operations,
        gdb_port=gdb_port,
        boot=boot,
    )
    place = platform if group is None else group
    endpoint = place.add(
        "endpoint",
        PcieEndpoint(
            vendor_id=VENDOR_ID,
            device_id=DEVICE_ID,
            class_code=ACCELERATOR_CLASS,
            function_size=AcceleratorFrontend.BAR0_SIZE,
            vectors=VECTORS,
        ),
    )
    connect_the_link(platform, root_complex, endpoint, device=device)
    platform.connect(endpoint.bar0, card.frontend.bar0)
    platform.connect(card.dma.host, endpoint.dma)
    platform.connect(card.frontend.irq0, endpoint.irq0)
    return card._replace(endpoint=endpoint)


class AcceleratorBoard(NamedTuple):
    """The card with a 🎭 scripted host in front of it, and their parts."""

    platform: Platform
    card: AcceleratorCard
    host: ScriptedHost


def accelerator(
    *,
    host: Script,
    firmware: Script | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
    trace: bool = False,
) -> AcceleratorBoard:
    """Describe the card and a 🎭 scripted host in front of it.

    Nothing is simulated until `platform.build()`. `host` is the script
    that plays the host: it starts with `bring_up_the_card()`. The card is
    beneath a root port of the host's, as a card in a server is.

    The card has its own CPU, and firmware is loaded into it with
    `platform.load_elf(file, via=board.card.cpu.socket)`. 🎭 Or `firmware`
    is a script that stands in for it. `boot` is what its CPU starts in
    (see `add_accelerator_function`). With `trace`, everything the card
    sends up to the host is recorded in `platform.trace`.
    """
    platform = Platform()
    scripted_host = add_scripted_host(
        platform,
        host,
        group=platform.group("host"),
        trace=trace,
        root_ports=True,
    )
    card = add_accelerator(
        platform,
        scripted_host.root_complex,
        group=platform.group("card"),
        firmware=firmware,
        operations=operations,
        gdb_port=gdb_port,
        boot=boot,
    )
    return AcceleratorBoard(platform, card, scripted_host)


def bring_up_the_card(
    *,
    ecam: int = ROOT_PORTS_ECAM_BASE,
    window: int = PCIE_WINDOW_BASE,
    memory: int = RAM_BASE,
    memory_size: int = RAM_SIZE,
) -> Steps[Card]:
    """What the scripted host does before it uses the card: find it, open it.

    A piece of a host script, to hand over to with `yield from`. It scans
    the PCIe bus for the card by its vendor and device ID, opens the
    window of the root port above it, places the card's registers there,
    has its interrupts sent to the host's MSI receiver, gives the driver
    `memory_size` bytes of the host's memory from `memory` for its rings
    and buffers, and enables the card. What comes back is the 🧵 runtime's
    `Card`, ready to load programs.
    """
    pci = PcieHost(ecam=ecam)
    found = yield from pci.scan()
    cards = [
        function
        for function in found
        if (function.vendor_id, function.device_id) == (VENDOR_ID, DEVICE_ID)
    ]
    if not cards:
        raise PcieError(
            f"No accelerator card ({VENDOR_ID:04x}:{DEVICE_ID:04x}) was "
            "found on the host's PCIe bus. Is one connected to the root "
            "complex?"
        )
    card = cards[0]
    # A root port's window is whole MiBs.
    port_window = 1 << 20
    for port in found:
        if port.secondary_bus == card.bus:
            yield from pci.open_window(port, base=window, size=port_window)
    yield from pci.place(card, window)
    msi = MsiHost(receiver=MSI_BASE)
    yield from pci.route_interrupts(card, to=msi)
    driver = PcieCardDriver(
        registers=window,
        memory=memory,
        memory_size=memory_size,
        interrupt=msi.wait,
    )
    yield from driver.enable()
    return Card(driver)


#: What `socpuppet devicetree` looks for in a description file. The card's
#: firmware is built against the view from its own CPU:
#: `socpuppet devicetree boards/accelerator.py --via card.cpu.socket`.
platform = accelerator(host=idle_host).platform

if __name__ == "__main__":
    board = accelerator(host=idle_host)
    assert board.card.cpu_kit is not None
    board.platform.build()
    board.platform.load_elf(sys.argv[1], via=board.card.cpu.socket)
    board.platform.run(ms(100))
    print(board.card.cpu_kit.uart.output, end="")
