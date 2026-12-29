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

import dataclasses
import itertools
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import NamedTuple, Protocol

from socpuppet.accelerator_host import Card, InterruptWait
from socpuppet.accelerator_messages import WORD
from socpuppet.errors import CardBootError, CardsDidNotBoot
from socpuppet.ops import Steps, read32, wait, write32
from socpuppet.regs import scale_up_switch
from socpuppet.time import ms, us

#: How long the manager waits between looks at the links: training takes
#: a microsecond or so, and booting the cards' firmware milliseconds.
_A_MOMENT = us(100)

#: How many times `mend_until_whole` looks before it gives a card up: ten
#: seconds' worth, at its `timeout`. Whoever watches for a late card looks
#: as often. 🎓 A card that was reset boots and
#: trains its link again, and placed in a process of its own on a busy
#: machine it may be seconds about it, while this one's clock runs on.
LOOKS = 50


class LinkTraffic(NamedTuple):
    """What one card has sent across the scale-up link, as the switch counts.

    Each access the switch routed to another card's port: how many
    reads, writes and atomics, and how many bytes of data they carried,
    either way. Each count wraps at 32 bits.
    """

    reads: int
    writes: int
    atomics: int
    bytes: int


# ---- What the manager saw and did, as `mend` says it: an event each.
#
# 💡 Each is a small frozen record, so a program that keeps the fabric, a
# daemon say, can act on it, and its `str()` is a line for a person. A
# grid's manager says the same of its links, and which neighbour a link of
# a card's is to (`socpuppet.grid_fabric_manager` has what it says beside).


def _link_of(card: int, neighbour: int | None) -> str:
    """Card `card`'s link, in words: to the switch, or to `neighbour`."""
    to = "" if neighbour is None else f" to card {neighbour}"
    return f"card {card}'s link{to}"


@dataclasses.dataclass(frozen=True)
class LinkWentDown:
    """Card `card`'s link, on port `port`, went down since the last look.

    `came_up_again` if it is up again already, as a reset card's link is.
    On a grid the link is to card `neighbour`, and the port `card`'s own.
    """

    card: int
    port: int
    came_up_again: bool
    neighbour: int | None = None

    def __str__(self) -> str:
        again = " and come up again" if self.came_up_again else ""
        link = _link_of(self.card, self.neighbour)
        return f"saw {link} go down{again}, on port {self.port}"


@dataclasses.dataclass(frozen=True)
class LinkCameUp:
    """The link of card `card`, which was out of the fabric, came up."""

    card: int
    port: int
    neighbour: int | None = None

    def __str__(self) -> str:
        link = _link_of(self.card, self.neighbour)
        return f"saw {link} come up, on port {self.port}"


@dataclasses.dataclass(frozen=True)
class LinkStayedDown:
    """Card `card`'s link, taken out, did not come back in the time given."""

    card: int
    port: int
    neighbour: int | None = None

    def __str__(self) -> str:
        link = _link_of(self.card, self.neighbour)
        return f"saw {link} stay down, on port {self.port}"


@dataclasses.dataclass(frozen=True)
class IdLost:
    """Card `card`, on port `port`, has lost its ID: it was reset.

    The card says so before the switch may have heard its link go down.
    """

    card: int
    port: int

    def __str__(self) -> str:
        return f"saw card {self.card} lose its ID, on port {self.port}"


@dataclasses.dataclass(frozen=True)
class BackInItsRom:
    """Card `card`, which boots from its host, waits in its ROM to be booted.

    It was reset, and the switch may not have heard its link go down yet, or
    its CPU has started again by itself, which leaves the link up.
    """

    card: int

    def __str__(self) -> str:
        return f"saw card {self.card} back in its ROM"


@dataclasses.dataclass(frozen=True)
class ResetNotHeard:
    """Port `port` has not said card `card`'s link went down, in time.

    The card has lost its ID, so its link must go down: it is left out of
    the fabric until the switch says it has.
    """

    card: int
    port: int

    def __str__(self) -> str:
        return (
            f"saw no word from port {self.port} that card {self.card}'s link "
            "went down"
        )


@dataclasses.dataclass(frozen=True)
class FabricMarked:
    """The manager marked the fabric ready, or not ready."""

    ready: bool

    def __str__(self) -> str:
        return f"did mark the fabric {'ready' if self.ready else 'not ready'}"


@dataclasses.dataclass(frozen=True)
class CardTakenOut:
    """Card `card` was taken out of the fabric: nothing is routed to it."""

    card: int

    def __str__(self) -> str:
        return f"did take card {self.card} out of the fabric"


@dataclasses.dataclass(frozen=True)
class CardBooted:
    """Card `card`, which boots from its host, was booted again."""

    card: int

    def __str__(self) -> str:
        return f"did boot card {self.card} again, from its host"


@dataclasses.dataclass(frozen=True)
class CardDidNotBoot:
    """Card `card` was reset, and did not boot again: `error` says why.

    It is left out of the fabric, which is ready without it, and is booted
    again at each `mend`.
    """

    card: int
    error: CardBootError

    def __str__(self) -> str:
        why = " / ".join(str(self.error).splitlines())
        return f"saw card {self.card} not boot, and left it out: {why}"


@dataclasses.dataclass(frozen=True)
class PortReset:
    """Port `port`'s link was taken down and let up, so it trains again.

    `trained_again` if it did, in the time given.
    """

    port: int
    trained_again: bool

    def __str__(self) -> str:
        how = "trained again" if self.trained_again else "did not train again"
        return f"did reset port {self.port}, and its link {how}"


@dataclasses.dataclass(frozen=True)
class PortKeptDown:
    """Port `port` is held down by the manager itself, and was left so."""

    port: int

    def __str__(self) -> str:
        return f"did keep port {self.port} down, as the fabric manager holds it"


@dataclasses.dataclass(frozen=True)
class IdGiven:
    """Card `card` was given its accelerator ID, `id`."""

    card: int
    id: int

    def __str__(self) -> str:
        return f"did give card {self.card} its ID {self.id:#04x}"


@dataclasses.dataclass(frozen=True)
class Routed:
    """The switch was told to send what is for `id` out of `port`."""

    id: int
    port: int

    def __str__(self) -> str:
        return f"did route ID {self.id:#04x} to port {self.port}"


#: What `mend` says it saw and did.
type FabricEvent = (
    LinkWentDown
    | LinkCameUp
    | LinkStayedDown
    | IdLost
    | BackInItsRom
    | ResetNotHeard
    | FabricMarked
    | CardTakenOut
    | CardBooted
    | CardDidNotBoot
    | PortReset
    | PortKeptDown
    | IdGiven
    | Routed
)


class FabricRegisters(Protocol):
    """A piece of the scale-up fabric, as its manager reaches it.

    The piece is 🎭 the scale-up switch, or a card's forwarder, and what the
    manager needs of it is its registers. A host that has them in its address
    map has `MappedFabricRegisters`; a Linux driver's would be another, behind
    the same few calls.
    """

    def read(self, register: int) -> Steps[int]:
        """The 32-bit register at offset `register` of the piece's map."""
        ...

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to the register at offset `register`."""
        ...


def hold_port_down(switch: FabricRegisters, port: int) -> Steps[None]:
    """Have the switch hold `port`'s link down, through its register."""
    yield from switch.write(
        scale_up_switch.PORT_CONTROL + port * WORD.size,
        scale_up_switch.PORT_CONTROL_DOWN,
    )


def let_port_up(switch: FabricRegisters, port: int) -> Steps[None]:
    """Have the switch let `port`'s link up, through its register."""
    yield from switch.write(scale_up_switch.PORT_CONTROL + port * WORD.size, 0)


class MappedFabricRegisters:
    """The registers of the scale-up switch, or of a forwarder, in a host's map.

    `registers` is where the host finds the first of them, having placed the
    PCIe function they are in: the switch's are the whole of its management
    function's BAR0 (regs/scale_up_switch.rdl), and a forwarder's are part of
    its card's (regs/scale_up_forwarder.rdl).
    """

    def __init__(self, *, registers: int) -> None:
        self._registers = registers

    def read(self, register: int) -> Steps[int]:
        """The 32-bit register at offset `register` of the piece's map."""
        value: int = yield read32(self._registers + register)
        return value

    def write(self, register: int, value: int) -> Steps[None]:
        """Write `value` to the register at offset `register`."""
        yield write32(self._registers + register, value)


def refuse_unless_one_id_each(
    ids: Sequence[int], cards: Sequence[Card]
) -> None:
    """Raise ValueError unless `ids` has an ID for each card, none twice."""
    if len(ids) != len(cards):
        raise ValueError(
            f"The fabric manager was given {len(ids)} IDs for "
            f"{len(cards)} cards. Give it one for each card."
        )
    for number, id_ in enumerate(ids):
        first = ids.index(id_)
        if first != number:
            raise ValueError(
                f"The fabric manager was given the ID {id_:#04x} for "
                f"cards {first} and {number}. Give each card an ID of "
                "its own."
            )


def waits_to_be_booted(card: Card) -> Steps[bool]:
    """Whether `card` has no flash, and was reset by someone else.

    Or its CPU has started again by itself. Either way it is in its ROM,
    and there it stays until its host boots it.
    """
    return card.boots_from_host and (yield from card.was_reset())


def boot_those_that_wait(
    cards: Mapping[int, Card],
) -> Steps[list[CardBooted | CardDidNotBoot]]:
    """Boot each of `cards` that waits for it, and say what came of each.

    They are cards out of a fabric, by number. One that does not boot is an
    event as well, so that its fabric's manager goes on to the others.
    """
    tried: list[CardBooted | CardDidNotBoot] = []
    for number, card in cards.items():
        if not (yield from waits_to_be_booted(card)):
            continue
        try:
            yield from card.recover()
        except CardBootError as error:
            tried.append(CardDidNotBoot(number, error))
        else:
            tried.append(CardBooted(number))
    return tried


def refusals(
    tried: Iterable[CardBooted | CardDidNotBoot],
) -> dict[int, CardBootError]:
    """Why each card of `tried` that did not boot did not, by number."""
    return {
        each.card: each.error
        for each in tried
        if isinstance(each, CardDidNotBoot)
    }


def look_until(seen: Callable[[], Steps[bool]], *, timeout: int) -> Steps[bool]:
    """Look every so often until `seen` says yes: whether it did in time.

    It looks once at least, and for no longer than `timeout` of simulated
    time.
    """
    waited = 0
    while not (yield from seen()):
        if waited >= timeout:
            return False
        yield wait(_A_MOMENT)
        waited += _A_MOMENT
    return True


def watch_for_a_change(
    changed: Callable[[], Steps[bool]],
    *,
    interrupt: InterruptWait | None,
    enable: Callable[[bool], Steps[None]],
    timeout: int,
) -> Steps[bool]:
    """Wait until `changed` says a link has: whether it did in time.

    Every fabric manager's `watch`, whatever its fabric is made of. With
    `interrupt`, the host waits for the fabric's interrupt, which `enable`
    turns on and off. A link that changed before then interrupts as soon as
    it is on, so none is missed. `changed` reads the links' registers, and is
    called only after an interrupt: if none comes, nothing is read.

    Without `interrupt` it looks every so often, and with a `timeout` of 0 it
    only looks, once.

    💡 An interrupt may be another device's, or an old one. Then `changed`
    says no, and the wait starts over with all of its `timeout`.
    """
    if interrupt is None or timeout == 0:
        return (yield from look_until(changed, timeout=timeout))
    yield from enable(True)
    seen = False
    while not seen and (yield from interrupt(timeout=timeout)):
        seen = yield from changed()
    yield from enable(False)
    return seen


def mend_until_none_is_missing[Event](
    mend: Callable[[], Steps[list[Event]]],
    watch: Callable[[], Steps[bool]],
    missing: Callable[[], Collection[int]],
    did_not_boot: Callable[[], Mapping[int, CardBootError]],
    *,
    looks: int,
) -> Steps[list[Event]]:
    """Mend, and watch and mend again, until no card is `missing`.

    Every fabric manager's `mend_until_whole`, whatever its fabric is made
    of. Returns what every `mend` said. ⚠️ Raises TimeoutError, naming the
    cards still missing, after `looks` of them; and CardsDidNotBoot, once
    none is, if the fabric is without a card that `did_not_boot`.
    """
    events: list[Event] = []
    for _ in range(looks):
        events.extend((yield from mend()))
        if not missing():
            if did_not_boot():
                raise CardsDidNotBoot(did_not_boot(), events=events)
            return events
        yield from watch()
    raise TimeoutError(
        f"The fabric manager looked {looks} times, and cards "
        f"{sorted(missing())} are still not back in the fabric. Is each "
        "card's firmware running, and its port let up? What it saw and did: "
        + "; ".join(_each_said_once(events))
        + "."
    )


def _each_said_once(events: Sequence[object]) -> list[str]:
    """What each event says, one that comes several times running said once."""
    said = []
    for event, run in itertools.groupby(str(event) for event in events):
        times = len(list(run))
        said.append(event if times == 1 else f"{event}, {times} times")
    return said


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

    💡 The manager remembers which ports it holds down itself
    (`hold_down`): those are down on purpose, and `mend` leaves them down
    and their cards out until `let_up`. A port held down by anything else
    is a fault to mend, as a link that went down of its own accord is.

    `interrupt` is steps that wait for the host's interrupt, for a host that
    has the switch's sent to it: `watch` then waits for one, and reads
    nothing while no link changes. Without it, `watch` looks at every port
    every so often.
    """

    def __init__(
        self,
        switch: FabricRegisters,
        cards: Sequence[Card],
        *,
        interrupt: InterruptWait | None = None,
    ) -> None:
        self._switch = switch
        self._interrupt = interrupt
        self._cards = tuple(cards)
        #: Each card's accelerator ID and serial number, in the cards'
        #: order, once the fabric is brought up.
        self._ids: tuple[int, ...] = ()
        self._serials: tuple[int, ...] = ()
        #: Which of the switch's ports each card in the fabric is on, by
        #: the card's place in `cards`, and which it was last on.
        self._ports: dict[int, int] = {}
        self._last_port: dict[int, int] = {}
        #: The ports the manager holds down itself, on purpose.
        self._held: set[int] = set()
        #: The cards taken out of the fabric that it is not ready without:
        #: once each is back, it is marked ready again.
        self._missing: set[int] = set()
        #: The cards that lost their IDs before the switch said their links
        #: went down, by number, with their ports: each is left out until
        #: it has, so that a route made to it is not met by a link going
        #: down afterwards.
        self._unheard: dict[int, int] = {}
        #: The ports whose links have changed since a `mend` last dealt with
        #: them. 💡 Looking clears the switch's word that one did, and a card
        #: that does not answer can end a `mend` before it has.
        self._changed: set[int] = set()
        #: The cards that did not boot when they were last tried, and why.
        self._did_not_boot: dict[int, CardBootError] = {}
        #: Whether other programs have the cards now (`let_the_cards_go`).
        self._let_go = False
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

        ⚠️ Raises ValueError unless `ids` has one ID for each card and no
        ID twice, since the switch routes an ID to one port only. Raises
        TimeoutError, naming the cards by serial number, if a link is not
        up within `timeout` of simulated time. 🎓 Or, with `degraded`,
        makes the fabric of the cards whose links are up, as NVIDIA's
        Fabric Manager can run degraded, and `mend` brings the others in
        once their links come up. Returns the cards left out, by their
        place in `cards`.
        """
        refuse_unless_one_id_each(ids, self._cards)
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

    def let_the_cards_go(self) -> None:
        """Ask the cards nothing from now on: other programs have them.

        One program at a time has a card with no data channels open, so a
        manager that has made the fabric lets such cards go for the programs
        that use them, and keeps the switch. `mend` then goes by the switch
        alone: a card whose link went down is taken to have kept its ID, and
        routed to again once its link is back. ⚠️ A card that was reset has
        lost its ID, which the manager can neither see nor give again: a
        program that has it open must.
        """
        self._let_go = True

    def mend(self, *, timeout: int = ms(100)) -> Steps[list[FabricEvent]]:
        """Look at every link again, and mend the fabric where one changed.

        A card whose link went down since the last look, or went down and
        came up again, as a card's does when it is reset, is taken out of
        the fabric, which is not ready meanwhile. If its link is still
        down, its port is reset, which trains the link again, unless the
        manager holds that port down itself. Once its link is up, it is
        given its ID again if it lost it, and routed to again. A card left
        out of the fabric whose link has come up is brought in. A card that
        boots from its host is booted first if it was reset, and one that
        will not boot is `CardDidNotBoot`: the fabric is ready without it,
        and each `mend` tries it again.

        A card not back within `timeout` of simulated time is
        `LinkStayedDown`, and stays missing: the fabric is ready again once
        every card taken out is back, but those the manager holds out,
        whether in this `mend` or a later one.

        ⚠️ A card that does not answer ends the `mend` with what the card's
        driver raised, and one behind another user's long run is such a card.
        What the switch had said is kept, and the next `mend` goes on from
        there.

        Returns what the manager saw and did, an event each: nothing, if
        every link is as it was.
        """
        events: list[FabricEvent] = []
        was_missing = bool(self._missing)
        is_up = yield from self._look()
        for number, port in list(self._unheard.items()):
            if port in self._changed:
                del self._unheard[number]
        out = {}
        for number, port in sorted(self._ports.items()):
            up = is_up[port]
            if up and port not in self._changed:
                continue
            events.append(LinkWentDown(number, port, came_up_again=up))
            out[number] = port
        # 💡 A card says it was reset (it has lost its ID) by one road, and
        # its port tells the switch by another: either may come first.
        for number, port in sorted(self._ports.items()):
            if number in out:
                continue
            if (yield from self._waits(number)):
                events.append(BackInItsRom(number))
            elif not (yield from self._has_its_id(number)):
                events.append(IdLost(number, port))
            else:
                continue
            out[number] = self._unheard[number] = port
        self._changed.clear()
        if out:
            yield from self._mark_ready(False)
            events.append(FabricMarked(ready=False))
        reset = []
        for number, port in out.items():
            del self._ports[number]
            yield from self._route(self._ids[number], None)
            events.append(CardTakenOut(number))
            if port in self._held:
                events.append(PortKeptDown(port))
            elif not is_up[port]:
                yield from self._reset(port)
                reset.append(port)
        self._missing |= {
            number for number, port in out.items() if port not in self._held
        }
        events.extend((yield from self._boot_the_reset()))
        yield from self._hear(timeout)
        port_of = yield from self._wait_for_links(
            [
                self._serials[number]
                for number in sorted(self._missing - set(self._unheard))
            ],
            timeout,
            degraded=True,
        )
        events.extend(
            PortReset(port, trained_again=port in port_of.values())
            for port in reset
        )
        for number, serial in enumerate(self._serials):
            if (
                number in self._ports
                or number in self._unheard
                # Its link may be up all the same, with only its ROM there.
                or number in self._did_not_boot
                or serial not in port_of
            ):
                continue
            port = port_of[serial]
            if number not in out:
                events.append(LinkCameUp(number, port))
            events.extend((yield from self._bring_in(number, port)))
            self._missing.discard(number)
        events.extend(
            ResetNotHeard(number, self._unheard[number])
            if number in self._unheard
            else LinkStayedDown(number, self._last_port[number])
            for number in sorted(self._missing)
        )
        if (out or was_missing) and not self._missing:
            yield from self._mark_ready(True)
            events.append(FabricMarked(ready=True))
        return events

    def mend_until_whole(
        self, *, looks: int = LOOKS, timeout: int = ms(100)
    ) -> Steps[list[FabricEvent]]:
        """Mend, and watch and mend again, until no card is missing.

        💡 A card not back within one `mend`'s `timeout`, as a reset card
        in another process may not be while the clocks run free, is waited
        for, as a fabric manager's daemon keeps watching: its link coming
        up is a change, which the next `mend` brings in. Returns what every
        `mend` saw and did. ⚠️ Raises TimeoutError, naming the cards still
        missing and what was seen and done, after `looks` of them. Raises
        CardsDidNotBoot, naming them and with their boot logs, if a card
        that boots from its host would not: the others have been mended by
        then, and the fabric is ready for them.
        """
        return (
            yield from mend_until_none_is_missing(
                lambda: self.mend(timeout=timeout),
                lambda: self.watch(timeout=timeout),
                lambda: self._missing,
                lambda: self._did_not_boot,
                looks=looks,
            )
        )

    def watch(self, *, timeout: int = ms(100)) -> Steps[bool]:
        """Wait for a link to change: whether one did within `timeout`.

        A link has changed if the switch says a port's has since the last
        `mend` looked, which is what to call next. 🎓 On a host that takes
        the switch's interrupt, the manager waits for it, as a real switch's
        does. ⚠️ Another device's interrupt starts the `timeout` again.

        ⚠️ What a `mend` that a card cut short had seen is no change after it:
        call `mend` again, whatever this says.
        """
        return (
            yield from watch_for_a_change(
                self._any_has_changed,
                interrupt=self._interrupt,
                enable=self.let_changes_interrupt,
                timeout=timeout,
            )
        )

    def let_changes_interrupt(self, enabled: bool) -> Steps[None]:
        """Have every port's link interrupt the host, or none.

        For whoever waits for the interrupt itself: `watch` does this too,
        and leaves it off.
        """
        yield from self._switch.write(
            scale_up_switch.INTERRUPT_ENABLE,
            scale_up_switch.INTERRUPT_ENABLE_PORTS_MASK if enabled else 0,
        )

    def hold_down(self, port: int) -> Steps[None]:
        """Have the switch hold one of its ports' links down, on purpose.

        `mend` leaves it down, and its card out, until `let_up`.
        """
        self._held.add(port)
        yield from hold_port_down(self._switch, port)

    def let_up(self, port: int) -> Steps[None]:
        """Let one of the switch's ports up again: its link trains again."""
        self._held.discard(port)
        yield from let_port_up(self._switch, port)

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

    def _any_has_changed(self) -> Steps[bool]:
        """Whether the switch says any port's link has changed."""
        ports = yield from self._switch.read(scale_up_switch.PORTS)
        for port in range(ports):
            status = yield from self._switch.read(
                scale_up_switch.PORT_STATUS + port * WORD.size
            )
            if status & scale_up_switch.PORT_STATUS_CHANGED:
                return True
        return False

    def _look(self) -> Steps[dict[int, bool]]:
        """Whether each port's link is up, by port.

        Those that have changed since the last look are in `_changed` too, and
        the switch is told that they were seen.
        """
        ports = yield from self._switch.read(scale_up_switch.PORTS)
        is_up = {}
        for port in range(ports):
            register = scale_up_switch.PORT_STATUS + port * WORD.size
            status = yield from self._switch.read(register)
            if status & scale_up_switch.PORT_STATUS_CHANGED:
                self._changed.add(port)
                yield from self._switch.write(
                    register, scale_up_switch.PORT_STATUS_CHANGED
                )
            is_up[port] = bool(status & scale_up_switch.PORT_STATUS_UP)
        return is_up

    def _hear(self, timeout: int) -> Steps[None]:
        """Wait for each port in `_unheard` to say its link changed.

        Each that does is cleared of it, and its card no longer unheard.
        No longer than `timeout`.
        """
        waited = 0
        while self._unheard:
            for number, port in list(self._unheard.items()):
                register = scale_up_switch.PORT_STATUS + port * WORD.size
                status = yield from self._switch.read(register)
                if status & scale_up_switch.PORT_STATUS_CHANGED:
                    yield from self._switch.write(
                        register, scale_up_switch.PORT_STATUS_CHANGED
                    )
                    del self._unheard[number]
            if not self._unheard or waited >= timeout:
                return
            yield wait(_A_MOMENT)
            waited += _A_MOMENT

    def _boot_the_reset(self) -> Steps[list[CardBooted | CardDidNotBoot]]:
        """Boot each card out of the fabric that waits for its host to.

        But for one whose port the manager holds down. One that boots is
        missing until its link is up, and one that does not is not missed:
        the others have the fabric meanwhile, and the next `mend` tries it
        again.
        """
        if self._let_go:
            return []
        out = {
            number: card
            for number, card in enumerate(self._cards)
            if number not in self._ports
            and self._last_port.get(number) not in self._held
        }
        tried = yield from boot_those_that_wait(out)
        # A card that did not boot before and does not wait now was booted
        # by a program that uses it.
        came_back = {each.card for each in tried} | (
            self._did_not_boot.keys() & out.keys()
        )
        self._did_not_boot = refusals(tried)
        self._missing |= came_back
        self._missing -= self._did_not_boot.keys()
        for number in self._did_not_boot:
            self._unheard.pop(number, None)
        return tried

    def _bring_in(self, number: int, port: int) -> Steps[list[FabricEvent]]:
        """Bring card `number`, on `port`, into the fabric.

        It is given its ID, if it has not got it, and routed to. Returns
        what was done.
        """
        done: list[FabricEvent] = []
        # The link coming up is why it is brought in: from here on, a
        # change is news.
        yield from self._switch.write(
            scale_up_switch.PORT_STATUS + port * WORD.size,
            scale_up_switch.PORT_STATUS_CHANGED,
        )
        id_ = self._ids[number]
        if not (yield from self._has_its_id(number)):
            yield from self._cards[number].assign_id(id_)
            done.append(IdGiven(number, id_))
        yield from self._route(id_, port)
        done.append(Routed(id_, port))
        self._ports[number] = self._last_port[number] = port
        return done

    def _waits(self, number: int) -> Steps[bool]:
        """Whether card `number` waits for its host to boot it.

        As far as is known: with the cards let go it is for the programs that
        have them to see.
        """
        if self._let_go:
            return False
        return (yield from waits_to_be_booted(self._cards[number]))

    def _has_its_id(self, number: int) -> Steps[bool]:
        """Whether card `number` has its ID, as far as the manager can tell."""
        if self._let_go:
            return True
        identity = yield from self._cards[number].identify()
        return identity.accelerator_id == self._ids[number]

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

        Whoever else held it down, it is let up: the manager does not hold
        it.
        """
        yield from hold_port_down(self._switch, port)
        yield from let_port_up(self._switch, port)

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
