"""🎭 The scale-up switch, and the PCIe function the host manages it by.

    card 0's port ═══╗
    card 1's port ═══╬══ 🎭 switch ◀── host ── endpoint ══ root port
    card n's port ═══╝

The cards' ports meet at the switch, which routes each access to the card
whose accelerator ID it is for (docs/models/scale-up-link.md). The host
reaches the switch's management registers through a PCIe function of the
switch's own, beneath a root port as a card is: that is how its fabric
manager finds the switch, sees each card's link, and writes the routes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from socpuppet.boards.accelerator_card import VENDOR_ID, AcceleratorCard
from socpuppet.boards.drive import connect_the_link
from socpuppet.components import (
    PcieEndpoint,
    ScaleUpForwarder,
    ScaleUpPort,
    ScaleUpSwitch,
)
from socpuppet.placed import Placed, Port
from socpuppet.platform import Group, Platform
from socpuppet.regs import scale_up_switch

#: What the host sees of the switch's management function: socpuppet's
#: vendor ID, the switch's own device ID, and a bridge of no standard kind
#: (class 0x06, subclass 0x80), which is what a fabric switch's management
#: function says it is.
SWITCH_DEVICE_ID = 0x5CA1
SWITCH_CLASS = 0x06_80_00


class ScaleUpFabric(NamedTuple):
    """The switch at its place in a platform, and its management function."""

    switch: Placed
    #: The PCIe function the host manages the switch through.
    endpoint: Placed


def add_scale_up_switch_behind_an_endpoint(
    platform: Platform, *, ports: int, group: Group
) -> ScaleUpFabric:
    """🎭 A switch of `ports` ports, and its management function, on no link.

    🧵 It is the switch as a SoC of a board of its own (`sp.Board`): a
    board's links join its endpoint to a host's root complex
    (`socpuppet.boards.drive`'s `endpoint_ports` and `pcie_link`), and each
    of its ports to a card's (`ScaleUpSwitch.link_ports`), in one kernel or
    across a process bridge.
    """
    switch = group.add("switch", ScaleUpSwitch(port_count=ports))
    endpoint = group.add(
        "endpoint",
        PcieEndpoint(
            vendor_id=VENDOR_ID,
            device_id=SWITCH_DEVICE_ID,
            class_code=SWITCH_CLASS,
            function_size=scale_up_switch.SIZE,
            # The switch interrupts nobody: the manager asks.
            vectors=1,
        ),
    )
    platform.connect(endpoint.bar0, switch.host)
    return ScaleUpFabric(switch=switch, endpoint=endpoint)


def add_scale_up_switch(
    platform: Platform,
    root_complex: Placed,
    cards: Sequence[AcceleratorCard],
    *,
    group: Group,
    device: int,
) -> ScaleUpFabric:
    """Describe 🎭 a switch that joins `cards`, managed from `root_complex`.

    Card n's port is joined to the switch's port n. The switch's management
    function is device `device` on the root complex's bus, on that device's
    link, beside the cards'.
    """
    fabric = add_scale_up_switch_behind_an_endpoint(
        platform, ports=len(cards), group=group
    )
    connect_the_link(platform, root_complex, fabric.endpoint, device=device)
    connect_the_ports(platform, fabric.switch, cards)
    return fabric


def connect_the_ports(
    platform: Platform, switch: Placed, cards: Sequence[AcceleratorCard]
) -> None:
    """Join card n's scale-up port to `switch`'s port n, both ways."""
    to_switch, from_switch = ScaleUpPort.link_ports()
    for number, card in enumerate(cards):
        down, up = ScaleUpSwitch.link_ports(number)
        platform.connect(getattr(card.port, to_switch), getattr(switch, up))
        platform.connect(getattr(switch, down), getattr(card.port, from_switch))


def connect_neighbours(
    platform: Platform,
    one: tuple[AcceleratorCard, int],
    other: tuple[AcceleratorCard, int],
) -> None:
    """Join two cards' forwarders by a scale-up link, both ways.

    Each end is a card with neighbours (`add_accelerator(neighbours=...)`)
    and which of its forwarder's ports the link is on, 1 and up. No switch
    stands between them (docs/models/scale-up-forwarder.md).
    """
    for near, far in ((one, other), (other, one)):
        out, _ = _forwarders_ports(*near)
        _, into = _forwarders_ports(*far)
        platform.connect(out, into)


def _forwarders_ports(card: AcceleratorCard, port: int) -> tuple[Port, Port]:
    """Port `port`'s two sockets on `card`'s forwarder: out, then in."""
    if card.forwarder is None:
        raise ValueError(
            f"{card.port.path}'s card was to be joined to a neighbour, and "
            "has no forwarder to join by. Describe it with the number of "
            "neighbours it is to have: add_accelerator(..., neighbours=2)."
        )
    out, into = ScaleUpForwarder.link_ports(port)
    return getattr(card.forwarder, out), getattr(card.forwarder, into)
