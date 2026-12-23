"""The scale-up link's blocks: a card's port, its forwarder, 🎭 the switch."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar, override

from socpuppet.components.base import (
    Component,
    DeviceNode,
    Dialect,
    PortSpec,
    initiator,
    target,
    wire_in,
    wire_out,
)
from socpuppet.regs import (
    scale_up_forwarder,
    scale_up_port,
    scale_up_switch,
)

if TYPE_CHECKING:
    from socpuppet.address_map import Reached


class ScaleUpPort(Component):
    """An accelerator card's end of its scale-up link.

    🎓 A scale-up link joins accelerators so that each can reach the others'
    memory directly, through a switch, by the accelerator ID each is given:
    this port is of UALink's kind, from its public material alone.

    `cpu` is its register block, where the card's firmware brings the link
    up, gives the port the card's ID and opens the window a peer may reach.
    `engine` is where the card's tensor engine sends an access for a peer,
    and `link` where the port sends it on, to the switch. `from_link` is
    where a peer's access arrives, and `local` how the port serves it from
    the card's memory, with no firmware in the way. `irq` is high while the
    link has changed, if the firmware asked to be told. As `reset` rises,
    the port is as at power-on, and a link that was up goes down.
    """

    implementation = "scale_up_port"
    port_specs = (
        target("cpu"),
        # A card's engine may never reach a peer.
        target("engine", required=False),
        # With no switch at the far end, training finds nobody there.
        initiator("link", required=False),
        target("from_link", required=False),
        initiator("local"),
        # Firmware may poll the status and leave the line alone.
        wire_out("irq", required=False),
        wire_in("reset"),
    )
    #: What the port's register map says it takes.
    mapped_size = scale_up_port.SIZE

    #: How long training takes, from the firmware's asking to the link's
    #: being up.
    training_ns: int = 1_000

    @staticmethod
    def link_ports() -> tuple[str, str]:
        """The ports of its link: up to the switch, then down from it.

        They are `link` and `from_link`, a switch's `link_ports` seen from
        the other end. 💡 Hand them to `board.link` with
        `extensions="scale_up"`, and a process bridge may stand in the
        link's place.
        """
        return "link", "from_link"

    @override
    def size_at(self, port: str) -> int | None:
        # Only the registers have a size of their own: what the engine
        # sends is for a peer's window, as big as the peer says.
        return self.mapped_size if port == "cpu" else None

    @override
    def device_node(
        self, reached: Mapping[str, Reached], *, dialect: Dialect
    ) -> DeviceNode:
        return DeviceNode(
            "scale-up-port",
            ((reached["cpu"].address, self.mapped_size),),
            ('compatible = "socpuppet,scale-up-port";',),
        )


class ScaleUpForwarder(Component):
    """An accelerator card's forwarder: its scale-up links to its neighbours.

    🎓 It stands for the small switch in a chip that is joined to others
    with no switch between them: what arrives for another chip goes out
    again by the port a table names, in hardware.

    It has `neighbours` links beside the card's own port, which is its
    port 0; the neighbours are on ports 1 and up. Each port `n` is two
    sockets, `from_port<n>` and `to_port<n>`, as the switch's are. `host`
    is its registers, which the host reaches through the card's PCIe
    function: the table, each port's link, and what each has sent. `irq0`
    is its interrupt to the host, which rises when a link has changed, if
    the host has enabled that port's. The
    card's firmware does not know of it: when the firmware has the card's
    port train, the forwarder trains every neighbour's link. As `reset`
    rises, it is as at power-on, and the links that were up go down.
    """

    implementation = "scale_up_forwarder"
    #: The most neighbours its registers have room for, beside port 0.
    MOST_NEIGHBOURS: ClassVar[int] = (
        scale_up_forwarder.PORT_STATUS_SIZE // 4 - 1
    )
    #: What the forwarder's register map says its registers take.
    mapped_size = scale_up_forwarder.SIZE

    #: How many neighbours it has a link to, from 1 to `MOST_NEIGHBOURS`.
    neighbours: int
    #: How long training a link takes, from the firmware's asking.
    training_ns: int = 1_000

    def __post_init__(self) -> None:
        if not 1 <= self.neighbours <= self.MOST_NEIGHBOURS:
            raise ValueError(
                f"A scale-up forwarder with {self.neighbours} neighbours was "
                "asked for, and its registers have room for 1 to "
                f"{self.MOST_NEIGHBOURS}."
            )

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """`host`, `irq0` and `reset`, then each port's two sockets."""
        return (
            # A forwarder no host reaches trains its links, and routes
            # nothing.
            target("host", required=False),
            # A host may look at the ports instead.
            wire_out("irq0", required=False),
            wire_in("reset"),
            *(
                spec
                for port in range(self.neighbours + 1)
                for spec in (
                    target(f"from_port{port}", required=False),
                    initiator(f"to_port{port}", required=False),
                )
            ),
        )

    @staticmethod
    def link_ports(port: int) -> tuple[str, str]:
        """The ports of port `port`'s link: out of this card, then into it.

        They are `to_port<n>` and `from_port<n>`: `to_port` of one card's
        forwarder goes to `from_port` of its neighbour's. 💡 With
        `board.link` and `extensions="scale_up"`, a process bridge may
        stand in the link's place.
        """
        return f"to_port{port}", f"from_port{port}"

    @override
    def size_at(self, port: str) -> int | None:
        return self.mapped_size if port == "host" else None


class ScaleUpSwitch(Component):
    """🎭 A stand-in for the switch where the cards' scale-up links meet.

    It has `port_count` ports and a table from accelerator ID to port, and
    routes each access to the port of the card it is for. `host` is its
    management registers, which the host reaches through a PCIe function of
    the switch's own: the ports' links, the route table, and the bit that
    says the fabric is ready. `irq0` is its interrupt to the host, which
    rises when a port's link has changed, if the host has enabled that
    port's. Each port `n` is two sockets: `from_port<n>`,
    where the card's port sends, and `to_port<n>`, where the switch sends to
    it.
    """

    implementation = "scale_up_switch"
    #: The most ports the switch's registers have room for: a word each.
    MOST_PORTS: ClassVar[int] = scale_up_switch.PORT_STATUS_SIZE // 4
    #: What the switch's register map says its management registers take.
    mapped_size = scale_up_switch.SIZE

    #: How many ports it has, from 1 to `MOST_PORTS`.
    port_count: int

    def __post_init__(self) -> None:
        if not 1 <= self.port_count <= self.MOST_PORTS:
            raise ValueError(
                f"A scale-up switch of {self.port_count} ports was asked "
                "for, and its registers have room for 1 to "
                f"{self.MOST_PORTS}."
            )

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """`host` and `irq0`, then each port's two, all optional."""
        return (
            # A switch nobody manages trains its links, and routes nothing.
            target("host", required=False),
            # Its manager may look at the ports instead.
            wire_out("irq0", required=False),
            *(
                spec
                for port in range(self.port_count)
                for spec in (
                    target(f"from_port{port}", required=False),
                    initiator(f"to_port{port}", required=False),
                )
            ),
        )

    @staticmethod
    def link_ports(port: int) -> tuple[str, str]:
        """The ports of port `port`'s link: down to the card, then up from it.

        They are `to_port<n>` and `from_port<n>`, a card's
        `ScaleUpPort.link_ports` seen from the other end.
        """
        return f"to_port{port}", f"from_port{port}"

    @override
    def size_at(self, port: str) -> int | None:
        return self.mapped_size if port == "host" else None
