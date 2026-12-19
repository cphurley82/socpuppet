"""The scale-up link's blocks: a card's port, and 🎭 the switch."""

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
from socpuppet.regs import scale_up_port, scale_up_switch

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


class ScaleUpSwitch(Component):
    """🎭 A stand-in for the switch where the cards' scale-up links meet.

    It has `port_count` ports and a table from accelerator ID to port, and
    passes each access on to the port of the card it is for. `host` is its
    management registers, which the host reaches through a PCIe function of
    the switch's own: the ports' links, the route table, and the bit that
    says the fabric is ready. Each port `n` is two sockets: `from_port<n>`,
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
        """`host`, then each port's two sockets, which may be left alone."""
        return (
            # A switch nobody manages trains its links, and routes nothing.
            target("host", required=False),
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
