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
from collections.abc import Mapping, Sequence
from typing import NamedTuple

from socpuppet.accelerator_boot import ImageSource
from socpuppet.accelerator_host import Card, PcieCardDriver, saying_which_card
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    DMA_BASE,
    DMA_SOURCE,
    ENGINE_BASE,
    ENGINE_SOURCE,
    FRONTEND_BASE,
    FRONTEND_SOURCE,
    MEMORY_BASE,
    MEMORY_ERRORS_BASE,
    MEMORY_ERRORS_SOURCE,
    MEMORY_SIZE,
    MOST_ENGINES,
    MOST_MEMORY,
    PORT_BASE,
    PORT_SOURCE,
    VENDOR_ID,
    AcceleratorCard,
    add_accelerator,
    add_accelerator_behind_an_endpoint,
    add_accelerator_function,
    add_scripted_accelerator,
    card_group,
    real_images,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import Boot
from socpuppet.boards.scale_up import (
    SWITCH_DEVICE_ID,
    ScaleUpFabric,
    add_scale_up_switch,
)
from socpuppet.boards.scripted_host import (
    MSI_BASE,
    PCIE_WINDOW_BASE,
    RAM_BASE,
    RAM_SIZE,
    ROOT_PORT_WINDOW_SIZE,
    ROOT_PORTS_ECAM_BASE,
    ROOT_PORTS_MOST_LINKS,
    ScriptedHost,
    add_scripted_host,
    idle_host,
)
from socpuppet.components import MsiReceiver, Script, TensorOperation
from socpuppet.errors import PcieError
from socpuppet.fabric_manager import MappedFabricRegisters
from socpuppet.msi_host import MsiHost
from socpuppet.ops import Steps
from socpuppet.pcie_host import PcieFunction, PcieHost
from socpuppet.platform import Platform
from socpuppet.tensor_operations import OPERATIONS
from socpuppet.time import ms

#: What the card's own module has, which this one passes on, so that a
#: script finds the card and its board in one place.
__all__ = [
    "ACCELERATOR_CLASS",
    "DEVICE_ID",
    "DMA_BASE",
    "DMA_SOURCE",
    "ENGINE_BASE",
    "ENGINE_SOURCE",
    "FRONTEND_BASE",
    "FRONTEND_SOURCE",
    "MEMORY_BASE",
    "MEMORY_ERRORS_BASE",
    "MEMORY_ERRORS_SOURCE",
    "MEMORY_SIZE",
    "MOST_CARDS",
    "MOST_ENGINES",
    "MOST_MEMORY",
    "PORT_BASE",
    "PORT_SOURCE",
    "VENDOR_ID",
    "AcceleratorBoard",
    "AcceleratorCard",
    "accelerator",
    "add_accelerator",
    "add_accelerator_behind_an_endpoint",
    "add_accelerator_function",
    "add_scripted_accelerator",
    "bring_up_the_card",
    "bring_up_the_cards",
    "bring_up_the_switch",
    "real_images",
    "scripted_firmware",
    "scripted_images",
    "wait_for_an_interrupt",
]

#: How many cards the scripted host has room for: a root port's window
#: each.
MOST_CARDS = ROOT_PORTS_MOST_LINKS


#: The scale-up switch's number at the host's MSI receiver: the last, as the
#: cards' are given out from the first. It says who interrupted, and nothing
#: depends on its being the switch's alone.
_SWITCHS_INTERRUPT = MsiReceiver.NUMBERS - 1


class AcceleratorBoard(NamedTuple):
    """The cards with a 🎭 scripted host in front of them, and their parts."""

    platform: Platform
    #: The first card: the only one, unless the board was given more.
    card: AcceleratorCard
    host: ScriptedHost
    #: Every card, in the order of the root ports they are beneath.
    cards: tuple[AcceleratorCard, ...]
    #: 🎭 The switch the cards' scale-up ports meet at, and its management
    #: function, if the board was asked for one (`scale_up`).
    fabric: ScaleUpFabric | None = None


def accelerator(
    *,
    host: Script,
    cards: int = 1,
    firmware: Script | Sequence[Script] | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
    memory_size: int = MEMORY_SIZE,
    trace: bool = False,
    scale_up: bool = False,
    channels: int = 0,
    errors: bool = False,
    engines: int = 1,
    engines_are_dsps: bool = False,
    telemetry: bool = False,
) -> AcceleratorBoard:
    """Describe the cards and a 🎭 scripted host in front of them.

    Nothing is simulated until `platform.build()`. `host` is the script
    that plays the host: it starts with `bring_up_the_card()`, or
    `bring_up_the_cards()` for several. Each card is beneath a root port
    of the host's own, as a card in a server is: card n is device n of the
    root complex, and its parts are in the group `card`, then `card1`,
    `card2` and on.

    Each card has its own CPU, and firmware is loaded into each with
    `platform.load_elf(file, via=card.cpu.socket)` for each of
    `board.cards`. 🎭 Or `firmware` is a script that stands in for it: one
    for each card, since each keeps what it knows of its own card. `boot`
    is what the CPUs start in, `from_host` for cards with no flash, which
    the host boots, `memory_size` how much memory each card has, and
    `channels` how many data channels, with `errors` they report their
    errors, `engines` is how many tensor engines each has, with
    `engines_are_dsps` those are processors with firmware of their own, and
    with `telemetry` they have sensors, `card.sensors` (see
    `add_accelerator_function`). With `trace`, everything the
    cards send up to the host is recorded in `platform.trace`.

    With `scale_up`, the cards' scale-up ports meet at 🎭 a switch, card n
    on its port n, and the host manages the switch through a PCIe function
    of its own beneath the root port after the cards'
    (`bring_up_the_switch`): it takes one of the host's root ports.
    """
    if scale_up and cards >= MOST_CARDS:
        raise ValueError(
            f"The board was asked for {cards} cards on a scale-up link, and "
            f"the host has room for {MOST_CARDS - 1} cards beside the "
            "switch: the switch's management function takes a root port of "
            f"its own. Give it 1 to {MOST_CARDS - 1} cards."
        )
    if not 1 <= cards <= MOST_CARDS:
        raise ValueError(
            f"The board was asked for {cards} cards, and the host has room "
            f"for 1 to {MOST_CARDS}: each card is beneath a root port whose "
            "window is a MiB, and the host's window is "
            f"{MOST_CARDS} MiB. Give it 1 to {MOST_CARDS}."
        )
    scripts: Sequence[Script | None]
    if firmware is None:
        scripts = [None] * cards
    elif callable(firmware):
        if cards != 1:
            raise ValueError(
                f"The board was given one script for the firmware of {cards} "
                "cards. Each card's firmware keeps what it knows of its own "
                "card, so give each a script of its own: firmware="
                f"[scripted_firmware().script for _ in range({cards})]."
            )
        scripts = [firmware]
    else:
        scripts = firmware
        if len(scripts) != cards:
            raise ValueError(
                f"The board was given {len(scripts)} scripts for the firmware "
                f"of {cards} cards. Give it one for each card."
            )
    if gdb_port and cards != 1:
        raise ValueError(
            f"gdb_port={gdb_port} was asked for, and one port is for one "
            f"CPU. The board has {cards} cards, each with a CPU of its own. "
            "Leave out `gdb_port`, or give the board one card."
        )
    platform = Platform()
    scripted_host = add_scripted_host(
        platform,
        host,
        group=platform.group("host"),
        trace=trace,
        root_ports=True,
        devices=cards + 1 if scale_up else cards,
    )
    placed = tuple(
        add_accelerator(
            platform,
            scripted_host.root_complex,
            group=card_group(platform, device),
            firmware=script,
            operations=operations,
            gdb_port=gdb_port,
            boot=boot,
            memory_size=memory_size,
            device=device,
            channels=channels,
            errors=errors,
            engines=engines,
            engines_are_dsps=engines_are_dsps,
            telemetry=telemetry,
        )
        for device, script in enumerate(scripts)
    )
    fabric = (
        add_scale_up_switch(
            platform,
            scripted_host.root_complex,
            placed,
            group=platform.group("fabric"),
            device=cards,
        )
        if scale_up
        else None
    )
    return AcceleratorBoard(platform, placed[0], scripted_host, placed, fabric)


def bring_up_the_card(
    *,
    ecam: int = ROOT_PORTS_ECAM_BASE,
    window: int = PCIE_WINDOW_BASE,
    memory: int = RAM_BASE,
    memory_size: int = RAM_SIZE,
    images: ImageSource | None = None,
) -> Steps[Card]:
    """What the scripted host does before it uses the card: find it, open it.

    A piece of a host script, to hand over to with `yield from`. It scans
    the PCIe bus for the card by its vendor and device ID, opens the
    window of each bridge above it (its root port, and a PCIe switch's
    ports if it is beneath one), places the card's registers there, has its
    interrupts sent to the host's MSI receiver, gives the driver
    `memory_size` bytes of the host's memory from `memory` for its rings
    and buffers, and enables the card. What comes back is the 🧵 runtime's
    `Card`, ready to load programs.

    A card that boots from its host is booted first, with `images`, its
    loader and its firmware: `real_images()`, or 🎭 `scripted_images()` for
    a card with the stand-in for its firmware. A card that boots itself
    needs none.

    On a host with several cards it opens the first it finds, and
    `bring_up_the_cards` opens them all.
    """
    pci = PcieHost(ecam=ecam)
    found = yield from pci.scan()
    card = _cards_in(found)[0]
    yield from _open_the_way_to(pci, found, {card: window})
    return (
        yield from _open(
            pci,
            card,
            window=window,
            msi=MsiHost(receiver=MSI_BASE),
            memory=memory,
            memory_size=memory_size,
            images=images,
        )
    )


def card_registers(number: int, *, window: int = PCIE_WINDOW_BASE) -> int:
    """Where `bring_up_the_cards` places card `number`'s registers.

    Card `number` is the one the scan found `number`th, counting from 0;
    `window` is as `bring_up_the_cards` is given it.
    """
    return window + number * ROOT_PORT_WINDOW_SIZE


def bring_up_the_cards(
    *,
    ecam: int = ROOT_PORTS_ECAM_BASE,
    window: int = PCIE_WINDOW_BASE,
    memory: int = RAM_BASE,
    memory_size: int = RAM_SIZE,
    images: ImageSource | None = None,
) -> Steps[list[Card]]:
    """`bring_up_the_card` for every card on the host's bus.

    Each has a MiB of the host's window of its own, from `window`, for its
    registers, and a number at the host's MSI receiver for each interrupt
    vector it has, however many that is: its own, until the receiver's 32
    have gone round, and then shared. The host's memory from `memory` is
    shared out between their drivers, `memory_size` bytes in all. Every
    card that boots from its host is booted with the same `images`. The
    `Card`s come back in the order the scan found them. ⚠️ Raises the
    CardBootError of the first that does not boot, whose `card` is its
    place in that order.

    💡 A script can have jobs on every card at once. A card's interrupt
    may wake the host while it waits for another's, and is taken then;
    that does no harm, because a `Card` looks at its card's ring before it
    waits, and a card interrupts only once its answer is in the ring. That
    is why two cards may share a number. 🎓 A real host with more devices
    than interrupt vectors has them share too.
    """
    pci = PcieHost(ecam=ecam)
    found = yield from pci.scan()
    cards = _cards_in(found)
    share = memory_size // len(cards)
    yield from _open_the_way_to(
        pci,
        found,
        {
            card: card_registers(number, window=window)
            for number, card in enumerate(cards)
        },
    )
    opened = []
    interrupts = 0
    for number, card in enumerate(cards):
        msi = MsiHost(receiver=MSI_BASE, first=interrupts)
        interrupts += yield from pci.interrupt_vectors(card)
        with saying_which_card(number):
            opened.append(
                (
                    yield from _open(
                        pci,
                        card,
                        window=card_registers(number, window=window),
                        msi=msi,
                        memory=memory + number * share,
                        memory_size=share,
                        images=images,
                    )
                )
            )
    return opened


def bring_up_the_switch(
    *,
    ecam: int = ROOT_PORTS_ECAM_BASE,
    window: int = PCIE_WINDOW_BASE,
) -> Steps[MappedFabricRegisters]:
    """What the scripted host does to reach 🎭 the scale-up switch.

    A piece of a host script, as `bring_up_the_card` is. It scans the bus
    for the switch's management function, opens the window of the root
    port above it, and places the function's registers there: the window
    of root port n is a MiB of the host's from `window`, as each card's is.
    What comes back is the driver the 🧵 fabric manager reaches the switch
    through. The switch's interrupt is sent to the host's MSI receiver, for
    a manager that is given `wait_for_an_interrupt` to wait with.
    """
    pci = PcieHost(ecam=ecam)
    found = yield from pci.scan()
    switches = [
        function
        for function in found
        if (function.vendor_id, function.device_id)
        == (VENDOR_ID, SWITCH_DEVICE_ID)
    ]
    if not switches:
        raise PcieError(
            f"No scale-up switch ({VENDOR_ID:04x}:{SWITCH_DEVICE_ID:04x}) "
            "was found on the host's PCIe bus. Was the board asked for one, "
            "with scale_up=True?"
        )
    (switch,) = switches
    # The bus beneath root port n is n + 1.
    registers = window + (switch.bus - 1) * ROOT_PORT_WINDOW_SIZE
    yield from _open_the_way_to(pci, found, {switch: registers})
    yield from pci.place(switch, registers)
    yield from pci.route_interrupts(
        switch, to=MsiHost(receiver=MSI_BASE, first=_SWITCHS_INTERRUPT)
    )
    return MappedFabricRegisters(registers=registers)


def wait_for_an_interrupt(*, timeout: int | None = None) -> Steps[int]:
    """Wait for any device's interrupt to the scripted host, and take it.

    What a fabric manager on that host is given to wait with
    (`interrupt=wait_for_an_interrupt`). With `timeout`, it waits no longer
    than that much simulated time. Returns the numbers that came, a bit
    each: 0 if none did.

    💡 It takes the cards' interrupts too, which does no harm: a `Card` looks
    at its ring before it waits, and the manager at the links after.
    """
    return (yield from MsiHost(receiver=MSI_BASE).wait(timeout=timeout))


def _cards_in(found: Sequence[PcieFunction]) -> list[PcieFunction]:
    """The accelerator cards among the functions a scan `found`."""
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
    return cards


def _open_the_way_to(
    pci: PcieHost,
    found: Sequence[PcieFunction],
    functions: Mapping[PcieFunction, int],
) -> Steps[None]:
    """Open the window of every bridge above each of `functions`.

    `functions` says where each one's registers are to go, a MiB for each,
    and `found` is what the scan found. The bridges are the root port and, if
    there is a PCIe switch, its ports. 🎓 A bridge passes on one range of
    addresses, so one with several cards beneath gets a window from the first
    card's to the end of the last's.
    """
    beneath: dict[PcieFunction, list[int]] = {}
    for function, window in functions.items():
        below = function
        while below.bus != 0:
            (below,) = (
                each for each in found if each.secondary_bus == below.bus
            )
            beneath.setdefault(below, []).append(window)
    for bridge, windows in beneath.items():
        yield from pci.open_window(
            bridge,
            base=min(windows),
            size=max(windows) - min(windows) + ROOT_PORT_WINDOW_SIZE,
        )


def _open(
    pci: PcieHost,
    card: PcieFunction,
    *,
    window: int,
    msi: MsiHost,
    memory: int,
    memory_size: int,
    images: ImageSource | None,
) -> Steps[Card]:
    """Open `card`, and return its `Card`.

    Its registers go at `window`, its interrupts to `msi`, and its driver
    has `memory_size` bytes of the host's memory from `memory`, and
    `images` to boot it with if it asks. The way to it is open
    (`_open_the_way_to`).
    """
    yield from pci.place(card, window)
    yield from pci.route_interrupts(card, to=msi)
    driver = PcieCardDriver(
        registers=window,
        memory=memory,
        memory_size=memory_size,
        interrupt=msi.wait,
        images=images,
    )
    yield from driver.enable()
    return Card(driver)


#: What `socpuppet devicetree` looks for in a description file. The card's
#: firmware is built against the view from its own CPU:
#: `socpuppet devicetree boards/accelerator.py --via card.cpu.socket`. It is
#: a card with every device that one may have, and as many engines, so that one
#: firmware image runs on them all: what a card has not got, the frontend tells
#: the firmware.
platform = accelerator(
    host=idle_host, errors=True, engines=MOST_ENGINES, telemetry=True
).platform

if __name__ == "__main__":
    board = accelerator(host=idle_host)
    assert board.card.cpu_kit is not None
    board.platform.build()
    board.platform.load_elf(sys.argv[1], via=board.card.cpu.socket)
    board.platform.run(ms(100))
    print(board.card.cpu_kit.uart.output, end="")
