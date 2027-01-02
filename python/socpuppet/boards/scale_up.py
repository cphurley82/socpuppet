"""🎭 The scale-up switch, and the PCIe function the host manages it by.

    card 0's port ═══╗
    card 1's port ═══╬══ 🎭 switch ◀── host ── endpoint ══ root port
    card n's port ═══╝

The cards' ports meet at the switch, which routes each access to the card
whose accelerator ID it is for (docs/models/scale-up-link.md). The host
reaches the switch's management registers through a PCIe function of the
switch's own, beneath a root port as a card is: that is how its fabric
manager finds the switch, sees each card's link, and writes the routes.

Or there is no switch, and each card's forwarder is joined to its
neighbours' (docs/models/scale-up-forwarder.md): `connect_neighbours` joins
two in one platform, and `neighbours_link` two on a board of several SoCs.
`add_card_soc` is a card as one of those, for either kind of link.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from socpuppet.boards.accelerator_card import (
    VENDOR_ID,
    AcceleratorCard,
    CardPrograms,
    add_accelerator_behind_an_endpoint,
    card_group,
    card_name,
)
from socpuppet.boards.drive import connect_the_link, endpoint_ports
from socpuppet.components import (
    PcieEndpoint,
    ScaleUpForwarder,
    ScaleUpPort,
    ScaleUpSwitch,
)
from socpuppet.placed import Placed, Port
from socpuppet.placement import Board, Soc
from socpuppet.platform import Group, Platform
from socpuppet.regs import scale_up_switch

#: What the host sees of the switch's management function: socpuppet's
#: vendor ID, the switch's own device ID, and a bridge of no standard kind
#: (class 0x06, subclass 0x80), which is what a fabric switch's management
#: function says it is.
SWITCH_DEVICE_ID = 0x5CA1
SWITCH_CLASS = 0x06_80_00


class PlacedCards(dict[int, AcceleratorCard]):
    """🧵 The cards of a board of several SoCs, each by its number.

    `cards[1].sensors.engines.celsius = 82.0`: it is what whoever holds the
    board in their hands can do to a card, and its host cannot. ⚠️ A card is
    here once it is placed, which is before the board runs, and only in the
    process that it is placed in: on one core, all of them are.
    """

    def __missing__(self, number: int) -> AcceleratorCard:
        here = ", ".join(card_name(each) for each in self) or "none"
        raise LookupError(
            f"Card {number} is not here. Of the board's cards this process "
            f"has {here}. They are here once the board is placed, just before "
            "it runs, and only those that are placed in this process: with "
            "cores=1 that is every one."
        )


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
            # For the switch's `irq0`: a port's link has changed.
            vectors=1,
        ),
    )
    platform.connect(endpoint.bar0, switch.host)
    platform.connect(switch.irq0, endpoint.irq0)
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


def add_card_soc(
    platform: Platform,
    *,
    number: int,
    programs: CardPrograms,
    placed: PlacedCards,
    neighbours: int = 0,
    channels: int = 0,
    errors: bool = False,
    telemetry: bool = False,
    engines: int = 1,
) -> Soc:
    """🧵 Accelerator card `number` as a SoC of a board of its own.

    What it offers the board's links is its PCIe endpoint's ports and its
    scale-up link's: its scale-up port's, for a link to a switch, or with
    `neighbours` its forwarder's, for a link to each of so many. It runs
    `programs`, and has `channels` data channels and `engines` tensor
    engines. With `errors` it reports them, and with `telemetry` too it has
    sensors. `placed` has it from then on.
    """
    card = add_accelerator_behind_an_endpoint(
        platform,
        group=card_group(platform, number),
        firmware=programs.script,
        # 🎓 A real card's serial number is its own. A stand-in's is its
        # number, as the one-kernel board's are.
        serial_number=number,
        boot=programs.boot,
        neighbours=neighbours,
        channels=channels,
        errors=errors,
        telemetry=telemetry,
        engines=engines,
    )
    placed[number] = card
    # It has one: the card was described behind it.
    assert card.endpoint is not None
    return Soc(
        ports={
            **endpoint_ports(card.endpoint),
            **(
                scale_up_ports(card)
                if card.forwarder is None
                else forwarder_ports(card.forwarder)
            ),
        },
        load=lambda: programs.load(platform, card),
    )


def scale_up_ports(card: AcceleratorCard) -> dict[str, Port]:
    """🧵 A card's scale-up port's own ports, for a link to a switch.

    They are what a SoC with the card offers a board's links
    (`sp.Soc.ports`), by the names `ScaleUpPort.link_ports` has.
    """
    return {name: getattr(card.port, name) for name in ScaleUpPort.link_ports()}


def switch_ports(switch: Placed) -> dict[str, Port]:
    """🧵 A switch's ports for its cards' links, by their own names.

    They are what a SoC with the switch offers a board's links
    (`sp.Soc.ports`): `ScaleUpSwitch.link_ports` names each link's two.
    """
    return {
        name: getattr(switch, name)
        for port in range(switch.component.parameters["port_count"])
        for name in ScaleUpSwitch.link_ports(port)
    }


def switch_link(
    board: Board, name: str, card: str, switch: str, *, port: int
) -> None:
    """🧵 Describe the scale-up link `name` between two SoCs of `board`.

    It joins the scale-up port of the card on SoC `card` to port `port` of
    the switch on SoC `switch` (`switch_ports`).
    """
    to_switch, from_switch = ScaleUpPort.link_ports()
    down, up = ScaleUpSwitch.link_ports(port)
    board.link(
        name,
        card,
        switch,
        to_b=(to_switch, up),
        to_a=(down, from_switch),
        extensions="scale_up",
    )


def forwarder_ports(forwarder: Placed) -> dict[str, Port]:
    """🧵 A forwarder's ports for its neighbours' links, by their own names.

    They are what a SoC with the forwarder offers a board's links
    (`sp.Soc.ports`): `ScaleUpForwarder.link_ports` names each link's two.
    """
    neighbours = forwarder.component.parameters["neighbours"]
    return {
        name: getattr(forwarder, name)
        for port in range(1, neighbours + 1)
        for name in ScaleUpForwarder.link_ports(port)
    }


def neighbours_link(
    board: Board, name: str, one: tuple[str, int], other: tuple[str, int]
) -> None:
    """🧵 Describe the scale-up link `name` between two SoCs of `board`.

    It is `connect_neighbours` for cards that are SoCs of their own: each
    end is the SoC's name and which of its forwarder's ports
    (`forwarder_ports`) the link is on. Across processes it is a process
    bridge that carries what the link's accesses carry.
    """
    (near, near_port), (far, far_port) = one, other
    near_out, near_in = ScaleUpForwarder.link_ports(near_port)
    far_out, far_in = ScaleUpForwarder.link_ports(far_port)
    board.link(
        name,
        near,
        far,
        to_b=(near_out, far_in),
        to_a=(far_out, near_in),
        extensions="scale_up",
    )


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
