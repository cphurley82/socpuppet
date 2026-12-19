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
    """🧵 Makes the scale-up fabric of `cards`, through `switch`, and mends it.

    `bring_up` waits for each card's link, finds which of the switch's
    ports each card is on, gives each card its accelerator ID, writes the
    switch's routes, and marks the fabric ready, as NVIDIA's Fabric
    Manager does for NVLink. Until then each `Card` refuses a program that
    uses the link (`FabricNotReady`).

    `mend` looks again, as a fabric manager does when the switch tells it
    a link has changed: a card whose link went down is taken out, its port
    reset and the card brought back, with its ID given again if a reset
    took it, and a card whose link has come up since is brought in.
    """

    def __init__(self, switch: SwitchDriver, cards: Sequence[Card]) -> None:
        self._switch = switch
        self._cards = tuple(cards)
        #: Each card's accelerator ID and serial number, in the cards'
        #: order, once the fabric is brought up.
        self._ids: tuple[int, ...] = ()
        self._serials: tuple[int, ...] = ()
        #: Which of the switch's ports each card in the fabric is on, by
        #: the card's place in `cards`.
        self._ports: dict[int, int] = {}
        # From now on each card asks the switch whether the fabric is
        # ready before it loads a program that uses the link.
        for card in self._cards:
            card.fabric = self

    def bring_up(
        self,
        ids: Sequence[int],
        *,
        timeout: int = ms(100),
        degraded: bool = False,
    ) -> Steps[list[int]]:
        """Make the fabric: the cards' IDs are `ids`, in the cards' order.

        ⚠️ Raises TimeoutError, naming the cards by serial number, if a
        link is not up within `timeout` of simulated time. 🎓 Or, with
        `degraded`, makes the fabric of the cards whose links are up, as
        NVIDIA's Fabric Manager can run degraded, and `mend` brings the
        others in once their links come up. Returns the cards left out,
        by their place in `cards`.
        """
        if len(ids) != len(self._cards):
            raise ValueError(
                f"The fabric manager was given {len(ids)} IDs for "
                f"{len(self._cards)} cards. Give it one for each card."
            )
        self._ids = tuple(ids)
        serials = []
        for card in self._cards:
            serials.append((yield from card.identify()).serial_number)
        self._serials = tuple(serials)
        port_of = yield from self._wait_for_links(serials, timeout, degraded)
        for number, serial in enumerate(serials):
            if serial in port_of:
                yield from self._bring_in(number, port_of[serial])
        # The links coming up is what made the fabric: from here on, a
        # change is news.
        yield from self._look()
        yield from self._mark_ready(True)
        return [
            number
            for number, serial in enumerate(serials)
            if serial not in port_of
        ]

    def mend(self, *, timeout: int = ms(100)) -> Steps[list[str]]:
        """Look at every link again, and mend the fabric where one changed.

        A card whose link went down since the last look, or went down and
        came up again, as a card's does when it is reset, is taken out of
        the fabric, which is not ready meanwhile. If its link is still
        down, its port is reset, which trains the link again. Once its link
        is up, it is given its ID again if it lost it, and routed to again.
        A card left out of the fabric whose link has come up is brought in.
        The fabric is ready again once every card taken out is back, within
        `timeout` of simulated time.

        Returns what the manager saw and did, a line each: nothing, if
        every link is as it was.
        """
        said: list[str] = []
        changed = yield from self._look()
        out = []
        for number, port in sorted(self._ports.items()):
            up, went = changed[port]
            if up and not went:
                continue
            said.append(
                f"saw card {number}'s link go down"
                f"{' and come up again' if up else ''}, on port {port}"
            )
            out.append(number)
        if out:
            yield from self._mark_ready(False)
            said.append("did mark the fabric not ready")
        for number in out:
            port = self._ports.pop(number)
            yield from self._route(self._ids[number], None)
            said.append(f"did take card {number} out of the fabric")
            if not changed[port][0]:
                yield from self._reset(port)
                said.append(
                    f"did reset port {port}, and its link trained again"
                )
        port_of = yield from self._wait_for_links(
            [self._serials[number] for number in out], timeout, degraded=True
        )
        for number, serial in enumerate(self._serials):
            if number in self._ports or serial not in port_of:
                continue
            port = port_of[serial]
            if number not in out:
                said.append(f"saw card {number}'s link come up, on port {port}")
            said.extend((yield from self._bring_in(number, port)))
        if out and all(number in self._ports for number in out):
            yield from self._mark_ready(True)
            said.append("did mark the fabric ready")
        return said

    def watch(self, *, timeout: int = ms(100)) -> Steps[bool]:
        """Wait for a link to change: whether one did within `timeout`.

        A link has changed if the switch says a port's has since the last
        `mend` looked, which is what to call next. 🎓 A real switch would
        interrupt its manager; this one is looked at every so often.
        """
        ports = yield from self._switch.read(scale_up_switch.PORTS)
        waited = 0
        while True:
            for port in range(ports):
                status = yield from self._switch.read(
                    scale_up_switch.PORT_STATUS + port * WORD.size
                )
                if status & scale_up_switch.PORT_STATUS_CHANGED:
                    return True
            if waited >= timeout:
                return False
            yield wait(_A_MOMENT)
            waited += _A_MOMENT

    def hold_down(self, port: int) -> Steps[None]:
        """Have the switch hold one of its ports' links down."""
        yield from self._switch.write(
            scale_up_switch.PORT_CONTROL + port * WORD.size,
            scale_up_switch.PORT_CONTROL_DOWN,
        )

    def let_up(self, port: int) -> Steps[None]:
        """Let one of the switch's ports up again: its link trains again."""
        yield from self._switch.write(
            scale_up_switch.PORT_CONTROL + port * WORD.size, 0
        )

    def ready(self) -> Steps[bool]:
        """Whether the fabric is ready: the switch's mark that it is."""
        return bool(
            (yield from self._switch.read(scale_up_switch.READY))
            & scale_up_switch.READY_READY
        )

    def traffic(self) -> Steps[list[LinkTraffic]]:
        """What each card has sent across the link, in the cards' order.

        As the switch's counters have it, for each card in the fabric:
        nothing, for a card the fabric has not been brought up with.
        """
        counters = {
            "reads": scale_up_switch.PORT_READS,
            "writes": scale_up_switch.PORT_WRITES,
            "atomics": scale_up_switch.PORT_ATOMICS,
            "bytes": scale_up_switch.PORT_BYTES,
        }
        sent = []
        for number in range(len(self._cards)):
            counts = dict.fromkeys(counters, 0)
            if number in self._ports:
                for name, counter in counters.items():
                    counts[name] = yield from self._switch.read(
                        counter + self._ports[number] * WORD.size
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

    def _look(self) -> Steps[dict[int, tuple[bool, bool]]]:
        """Each port's link, by port: whether it is up, and has changed.

        Changed since the last look, which this clears.
        """
        ports = yield from self._switch.read(scale_up_switch.PORTS)
        seen = {}
        for port in range(ports):
            register = scale_up_switch.PORT_STATUS + port * WORD.size
            status = yield from self._switch.read(register)
            changed = bool(status & scale_up_switch.PORT_STATUS_CHANGED)
            if changed:
                yield from self._switch.write(
                    register, scale_up_switch.PORT_STATUS_CHANGED
                )
            seen[port] = (
                bool(status & scale_up_switch.PORT_STATUS_UP),
                changed,
            )
        return seen

    def _bring_in(self, number: int, port: int) -> Steps[list[str]]:
        """Bring card `number`, on `port`, into the fabric.

        It is given its ID, if it has not got it, and routed to. Returns
        what was done.
        """
        said = []
        id_ = self._ids[number]
        if (yield from self._cards[number].identify()).accelerator_id != id_:
            yield from self._cards[number].assign_id(id_)
            said.append(f"did give card {number} its ID {id_:#x}")
        yield from self._route(id_, port)
        said.append(f"did route ID {id_:#x} to port {port}")
        self._ports[number] = port
        return said

    def _route(self, id_: int, port: int | None) -> Steps[None]:
        """Have the switch send what is for `id_` out of `port`.

        With None, the switch refuses it.
        """
        yield from self._switch.write(scale_up_switch.ROUTE_ID, id_)
        yield from self._switch.write(
            scale_up_switch.ROUTE,
            0 if port is None else port | scale_up_switch.ROUTE_VALID,
        )

    def _reset(self, port: int) -> Steps[None]:
        """Take a port's link down and let it up again, so it trains again.

        Whoever held it down, it is let up.
        """
        yield from self.hold_down(port)
        yield from self.let_up(port)

    def _mark_ready(self, ready: bool) -> Steps[None]:
        yield from self._switch.write(
            scale_up_switch.READY, scale_up_switch.READY_READY if ready else 0
        )

    def _wait_for_links(
        self, serials: Sequence[int], timeout: int, degraded: bool
    ) -> Steps[dict[int, int]]:
        """Which port each card is on, by serial number, once all are up.

        All of `serials`' links: or, `degraded`, whichever are once
        `timeout` is up.
        """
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
                if degraded:
                    return port_of
                raise TimeoutError(
                    "The scale-up links of the cards with serial numbers "
                    f"{missing} did not come up within {timeout // ms(1)} "
                    "ms. Is each card's port joined to the switch, and its "
                    "firmware running?"
                )
            yield wait(_A_MOMENT)
            waited += _A_MOMENT
