"""The guest's cards on cores, with one process serving them all to QEMU.

    qemu ══ sockets ══ host ══ bar0, dma, irq0 ══ card  ══ scale_up  ══╗
                        ║   ══ bar0, dma, irq0 ══ card1 ══ scale_up1 ══╬ switch
                        ╚════════ in one process with it ══════════════╝

It is the layout that was not built: every register access, every DMA and
every interrupt crosses a process bridge, where `guest_cards` has each card
served by its own process. An interrupt is a wire, which `sp.Board.link` does
not carry, so this module, imported in every process of the board, has the
placement's bridges carry one.
"""

import functools
from pathlib import Path

from socpuppet import placement
from socpuppet.boards import guest_accelerator as guest
from socpuppet.boards.accelerator_card import (
    add_accelerator_function,
    card_group,
    card_name,
    scripted_firmware,
)
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.scale_up import switch_link
from socpuppet.components import (
    AcceleratorFrontend,
    ProcessBridgeEnd,
    ScaleUpPort,
    VfioUserHost,
)
from socpuppet.placement import Soc

#: What the links that carry an interrupt are named.
WIRED = "pcie"

_carry_no_wires = placement._bridge


def _bridge(platform, link, pipe, added):
    if not link.name.startswith(WIRED):
        return _carry_no_wires(platform, link, pipe, added)
    at_the_host = link.a in added
    here = link.a if at_the_host else link.b
    end = platform.add(
        f"{link.name}.{here}", ProcessBridgeEnd(socket=pipe.socket, wires=1)
    )
    ports = added[here].ports
    if at_the_host:
        number = link.to_b[0].removeprefix("bar0_")
        platform.connect(ports[link.to_b[0]], end.target)
        platform.connect(end.initiator, ports[link.to_a[1]])
        platform.connect(end.wire_out0, ports[f"irq_{number}"])
    else:
        platform.connect(end.initiator, ports[link.to_b[1]])
        platform.connect(ports[link.to_a[0]], end.target)
        platform.connect(ports["irq"], end.wire_in0)
    return end


placement._bridge = _bridge


def one_server(board, *, directory, cards, card_image, memory_size):
    """The host of every card and the switch, then the cards."""
    sockets = guest.sockets_in(directory, cards=cards, scale_up=True)
    board.soc("host", functools.partial(_the_host, sockets=sockets[:-1]))
    board.soc(
        "switch",
        functools.partial(guest._the_switch, cards=cards, socket=sockets[-1]),
    )
    for number in range(cards):
        name = card_name(number)
        board.soc(
            name,
            functools.partial(
                _a_card, number=number, image=card_image, size=memory_size
            ),
        )
        board.link(
            f"{WIRED}{number}",
            "host",
            name,
            to_b=(f"bar0_{number}", "bar0"),
            to_a=("dma", f"dma_{number}"),
        )
        switch_link(board, f"scale_up{number}", name, "switch", port=number)


def _the_host(platform, *, sockets):
    hosts = [
        platform.group("host").add(
            f"card{number}",
            VfioUserHost(
                vendor_id=guest.VENDOR_ID,
                device_id=guest.DEVICE_ID,
                class_code=guest.ACCELERATOR_CLASS,
                function_size=AcceleratorFrontend.BAR0_SIZE,
                vectors=guest.VECTORS,
            ),
        )
        for number in range(len(sockets))
    ]

    def load():
        for host, socket in zip(hosts, sockets, strict=True):
            host.listen(Path(socket))

    ports = {}
    for number, host in enumerate(hosts):
        ports[f"bar0_{number}"] = host.bar0
        ports[f"dma_{number}"] = host.dma
        ports[f"irq_{number}"] = host.irq0
    return Soc(ports=ports, load=load, far_ends=hosts)


def _a_card(platform, *, number, image, size):
    card = add_accelerator_function(
        platform,
        group=card_group(platform, number),
        firmware=None if image else scripted_firmware().script,
        memory_size=size,
        serial_number=number,
    )

    def load():
        if image:
            load_firmware(platform, image, via=card.cpu.socket, rom=None)

    return Soc(
        ports={
            "bar0": card.bar0,
            "dma": card.dma.host,
            "irq": card.frontend.irq0,
            **{
                name: getattr(card.port, name)
                for name in ScaleUpPort.link_ports()
            },
        },
        load=load,
    )
