"""🧵 The host's side of a scale-up link: the switch, and the fabric manager.

The cards on a scale-up link reach each other's memory through a switch,
by accelerator IDs (docs/models/scale-up-link.md). Before a program may
use the link, something on the host has to make the fabric: wait for each
card's link, give each card its ID, write the switch's routes, and say the
fabric is ready. That is the fabric manager, as NVIDIA's Fabric Manager is
for NVLink, and it reaches the switch through a driver for the switch's
management function.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, Protocol

from socpuppet.accelerator_host import Card
from socpuppet.accelerator_messages import WORD
from socpuppet.ops import Steps, read32, wait, write32
from socpuppet.regs import scale_up_switch
from socpuppet.time import ms, us

#: How long the manager waits between looks at the links: training takes
#: a microsecond or so, and booting the cards' firmware milliseconds.
_A_MOMENT = us(100)


class LinkTraffic(NamedTuple):
    """What one card has sent across the scale-up link, as the switch counts.

    Each access the switch passed on to another card's port: how many
    reads, writes and atomics, and how many bytes of data they carried,
    either way. Each count wraps at 32 bits.
    """

    reads: int
    writes: int
    atomics: int
    bytes: int


class SwitchDriver(Protocol):
    """What the fabric manager needs of the switch: its registers.

    The scripted host's is `PcieSwitchDriver`; a Linux driver's would be
    another, behind the same few calls.
    """

    def read(self, register: int) -> Steps[int]:
        """The 32-bit register at offset `register` of the switch's map."""
        ...

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to the register at offset `register`."""
        ...


class PcieSwitchDriver:
    """🎭 The scripted host's driver for the switch's management function.

    `registers` is where the host placed the function's BAR0, which is the
    switch's register map (regs/scale_up_switch.rdl).
    """

    def __init__(self, *, registers: int) -> None:
        self._registers = registers

    def read(self, register: int) -> Steps[int]:
        """The 32-bit register at offset `register` of the switch's map."""
        value: int = yield read32(self._registers + register)
        return value

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to the register at offset `register`."""
        yield write32(self._registers + register, value)


class FabricManager:
    """🧵 Makes the scale-up fabric of `cards`, through `switch`.

    `bring_up` waits for each card's link, finds which of the switch's
    ports each card is on, gives each card its accelerator ID, writes the
    switch's routes, and marks the fabric ready, as NVIDIA's Fabric
    Manager does for NVLink. Until then each `Card` refuses a program that
    uses the link (`FabricNotReady`).
    """

    def __init__(self, switch: SwitchDriver, cards: Sequence[Card]) -> None:
        self._switch = switch
        self._cards = tuple(cards)
        #: Which of the switch's ports each card is on, in the cards'
        #: order, once the fabric is brought up.
        self._ports: tuple[int, ...] = ()
        # From now on each card asks the switch whether the fabric is
        # ready before it loads a program that uses the link.
        for card in self._cards:
            card.fabric = self

    def bring_up(
        self, ids: Sequence[int], *, timeout: int = ms(100)
    ) -> Steps[None]:
        """Make the fabric: the cards' IDs are `ids`, in the cards' order.

        ⚠️ Raises TimeoutError, naming the cards by serial number, if a
        link is not up within `timeout` of simulated time.
        """
        if len(ids) != len(self._cards):
            raise ValueError(
                f"The fabric manager was given {len(ids)} IDs for "
                f"{len(self._cards)} cards. Give it one for each card."
            )
        serials = []
        for card in self._cards:
            serials.append((yield from card.identify()).serial_number)
        port_of = yield from self._wait_for_links(serials, timeout)
        self._ports = tuple(port_of[serial] for serial in serials)
        for card, id_, serial in zip(self._cards, ids, serials, strict=True):
            yield from card.assign_id(id_)
            yield from self._switch.write(scale_up_switch.ROUTE_ID, id_)
            yield from self._switch.write(
                scale_up_switch.ROUTE,
                port_of[serial] | scale_up_switch.ROUTE_VALID,
            )
        yield from self._switch.write(
            scale_up_switch.READY, scale_up_switch.READY_READY
        )

    def ready(self) -> Steps[bool]:
        """Whether the fabric is ready: the switch's mark that it is."""
        return bool(
            (yield from self._switch.read(scale_up_switch.READY))
            & scale_up_switch.READY_READY
        )

    def traffic(self) -> Steps[list[LinkTraffic]]:
        """What each card has sent across the link, in the cards' order.

        As the switch's counters have it, for each card the fabric has
        been brought up with: none before `bring_up`.
        """
        counters = {
            "reads": scale_up_switch.PORT_READS,
            "writes": scale_up_switch.PORT_WRITES,
            "atomics": scale_up_switch.PORT_ATOMICS,
            "bytes": scale_up_switch.PORT_BYTES,
        }
        sent = []
        for port in self._ports:
            counts = {}
            for name, counter in counters.items():
                counts[name] = yield from self._switch.read(
                    counter + port * WORD.size
                )
            sent.append(LinkTraffic(**counts))
        return sent

    def links(self) -> Steps[list[bool]]:
        """Whether each of the switch's ports' links is up."""
        ports = yield from self._switch.read(scale_up_switch.PORTS)
        up = []
        for port in range(ports):
            status = yield from self._switch.read(
                scale_up_switch.PORT_STATUS + port * WORD.size
            )
            up.append(bool(status & scale_up_switch.PORT_STATUS_UP))
        return up

    def _wait_for_links(
        self, serials: Sequence[int], timeout: int
    ) -> Steps[dict[int, int]]:
        """Which port each card is on, by serial number, once all are up."""
        waited = 0
        while True:
            links = yield from self.links()
            port_of = {}
            for port, up in enumerate(links):
                if up:
                    far_end = yield from self._switch.read(
                        scale_up_switch.PORT_FAR_END + port * WORD.size
                    )
                    port_of[far_end] = port
            missing = [serial for serial in serials if serial not in port_of]
            if not missing:
                return port_of
            if waited >= timeout:
                raise TimeoutError(
                    "The scale-up links of the cards with serial numbers "
                    f"{missing} did not come up within {timeout // ms(1)} "
                    "ms. Is each card's port joined to the switch, and its "
                    "firmware running?"
                )
            yield wait(_A_MOMENT)
            waited += _A_MOMENT
