"""🎭 A fake grid: cards, their forwarders and the links between them.

        column 0    1    2
    row 0   card 0  1    2       each joined to all of its row and column
    row 1   card 3  4    5

It is what a grid's fabric manager sees of one (`socpuppet.GridFabricManager`),
with no simulator: a link comes up or goes down when the test says so, and a
wait is a step of the grid's own clock.
"""

from collections.abc import Collection
from types import SimpleNamespace

import socpuppet as sp
from fake_host import FakeHost, FakeInterrupt
from socpuppet.grid_fabric_manager import cards_ready
from socpuppet.regs import accelerator_rings, scale_up_forwarder


class Grid(FakeHost):
    """🎭 Fake cards in rows and columns, a clock, and their manager.

    Which port of a card's forwarder leads to which neighbour follows no rule
    a manager could guess. `told` is how many columns the manager is told
    there are, if not the truth, and `unplugged` the links whose cables have
    never been in. With `interrupts`, the manager waits for the forwarders'.
    """

    def __init__(
        self,
        rows: int,
        columns: int,
        told: int | None = None,
        unplugged: Collection[tuple[int, int]] = (),
        *,
        interrupts: bool = False,
    ):
        super().__init__()
        count = rows * columns
        self.ids = [0x0A + 0x11 * card for card in range(count)]
        self.links = [
            (one, other)
            for one in range(count)
            for other in range(one + 1, count)
            if one // columns == other // columns
            or one % columns == other % columns
        ]
        self.cards = [FakeCard(self, card) for card in range(count)]
        self._wiring = []
        for card in range(count):
            joined = [
                one if other == card else other
                for one, other in self.links
                if card in (one, other)
            ]
            turned = card % len(joined)
            self._wiring.append(joined[turned:] + joined[:turned])
        self.forwarders = [
            FakeForwarder(
                self,
                card,
                [self.cards[far].serial for far in self._wiring[card]],
            )
            for card in range(count)
        ]
        #: What the test wants done after each write to any table, and
        #: after a card is given its ID.
        self.when_written = lambda: None
        self.when_given = lambda card: None
        #: And as a card's forwarder is asked who is on a port.
        self.when_asked_who = lambda card: None
        #: The links whose cable is out: nothing brings them up.
        self._unplugged = set(unplugged)
        for link in self.links:
            self.settle(link)
        self.fabric = sp.GridFabricManager(
            self.forwarders,
            self.cards,
            columns=told or columns,
            interrupt=self.interrupt if interrupts else None,
        )

    # ---- What the tables say.

    def way(self, start: int, end: int) -> list[int] | None:
        """The cards an access from `start` to `end` comes to, in order, by
        the tables. None if some table on the way has no route for it, or
        leads to a link that is down."""
        passed = []
        at = start
        while (port := self.forwarders[at].table.get(self.ids[end])) != 0:
            if port is None or not self.forwarders[at].up[port]:
                return None
            at = self._wiring[at][port - 1]
            passed.append(at)
            assert len(passed) < len(self.cards), "The tables go round."
        assert at == end
        return passed

    def ways(self) -> dict[tuple[int, int], list[int] | None]:
        """The way from every card to every other."""
        everyone = range(len(self.cards))
        return {
            (start, end): self.way(start, end)
            for start in everyone
            for end in everyone
            if start != end
        }

    def unreached(self) -> set[tuple[int, int]]:
        """The pairs of cards of which the first cannot reach the second."""
        return {pair for pair, way in self.ways().items() if way is None}

    def marked(self) -> set[int]:
        """The cards whose forwarders say the fabric is ready, as a program
        that did not make it asks them."""
        ready = self.play(cards_ready(self.forwarders))
        return {card for card, is_ready in enumerate(ready) if is_ready}

    # ---- What goes wrong, and right again.

    def unplug(self, one: int, other: int) -> None:
        """The cable between two cards is pulled out."""
        self._unplugged.add((one, other))
        self.settle((one, other))

    def plug_in(self, one: int, other: int) -> None:
        """The cable between two cards is back, and its link trains."""
        self._unplugged.discard((one, other))
        self.settle((one, other))

    def links_of(self, card: int) -> list[tuple[int, int]]:
        """The links between `card` and its neighbours."""
        return [link for link in self.links if card in link]

    def reset(self, card: int) -> None:
        """A card is reset, and its firmware has not started again yet."""
        self.reset_unheard(card)
        self.hear(card)

    def hear(self, card: int) -> None:
        """A card's neighbours hear what has become of their links to it."""
        for link in self.links_of(card):
            self.settle(link)

    def reset_unheard(self, card: int) -> None:
        """A card is reset, and its neighbours have not heard yet: each still
        says its link to it is up."""
        self.cards[card].reset()
        self.forwarders[card].reset()

    def bite(self, card: int) -> None:
        """A card's CPU starts again by itself, and is in its ROM. Nothing
        else of the card is reset: its links are up and its table is there."""
        self.cards[card].start_again()

    def start(self, card: int) -> None:
        """A reset card's firmware has started, and trains its links."""
        self.cards[card].is_running = True
        self.hear(card)

    def settle(self, link: tuple[int, int]) -> None:
        """The link is up if nothing keeps it down, and both ends know it."""
        ends = [
            (self.forwarders[near], self.port(near, far))
            for near, far in (link, link[::-1])
        ]
        up = (
            link not in self._unplugged
            and all(self.cards[card].is_running for card in link)
            and not any(port in forwarder.held for forwarder, port in ends)
        )
        for forwarder, port in ends:
            if forwarder.up[port] != up:
                forwarder.up[port] = up
                forwarder.changed[port] = True
                forwarder.interrupt.update()

    def reads(self) -> int:
        """How many registers of any forwarder's the manager has read."""
        return sum(forwarder.reads for forwarder in self.forwarders)

    def port(self, card: int, neighbour: int) -> int:
        """Which port of `card`'s forwarder `neighbour` is on."""
        return self._wiring[card].index(neighbour) + 1

    def settle_port(self, card: int, port: int) -> None:
        """Settle the link on `port` of `card`'s forwarder."""
        far = self._wiring[card][port - 1]
        self.settle((min(card, far), max(card, far)))


class FakeCard:
    """🎭 A card, as far as the manager asks: its serial number and ID.

    ⚠️ One whose firmware is not running answers nothing, so to ask it is to
    wait for ever: here it is an error. If it `boots_from_host` its firmware
    starts once its host has booted it, unless it `is_refusing`.
    """

    def __init__(self, grid: Grid, card: int) -> None:
        self._grid = grid
        self._card = card
        self.serial = 0x50 + card
        self.accelerator_id: int | None = None
        self.is_running = True
        self.fabric = None
        self.boots_from_host = False
        #: Whether what the host has to boot it with is bad.
        self.is_refusing = False
        self._waits_to_be_booted = False

    def identify(self):
        yield from ()
        assert self.is_running, "The card's firmware is not running."
        return SimpleNamespace(serial_number=self.serial)

    def assign_id(self, accelerator_id: int):
        yield from ()
        assert self.is_running, "The card's firmware is not running."
        self.accelerator_id = accelerator_id
        self._grid.when_given(self._card)

    def reset(self) -> None:
        """The card forgets its ID, and its firmware has to start again."""
        self.accelerator_id = None
        self.is_running = False
        self._waits_to_be_booted = self.boots_from_host

    def start_again(self) -> None:
        """Its CPU starts again by itself, and waits in its ROM."""
        self._waits_to_be_booted = True

    def is_booted_by_another(self) -> None:
        """A program that uses the card has booted it. Its links are down
        yet, until the grid is told it has started."""
        self._waits_to_be_booted = False

    def was_reset(self):
        yield from ()
        return self._waits_to_be_booted

    def recover(self):
        """The host boots the card: it is reset, and its firmware starts."""
        yield from ()
        self._grid.reset(self._card)
        if self.is_refusing:
            raise sp.CardBootRefused(
                "The card refused the firmware.",
                image="firmware",
                reason=accelerator_rings.IMAGE_RESULT_BAD_CRC,
                boot_log="loader: bad CRC",
            )
        self._waits_to_be_booted = False
        self._grid.start(self._card)


class FakeForwarder:
    """🎭 A forwarder's registers: its links, and its table, by ID.

    `written` counts the entries of its table the manager has written, and
    `reads` the registers it has read. `ready` is its mark that the fabric is.
    """

    def __init__(self, grid: Grid, card: int, far_ends: list[int]) -> None:
        self._grid = grid
        self._card = card
        # Port 0 is the card's own.
        self.far_ends = [0, *far_ends]
        self.written = 0
        self.reads = 0
        self.up = [False] * len(self.far_ends)
        self.reset()

    def reset(self) -> None:
        """The forwarder is as at power-on, and says no neighbour's link has
        changed."""
        self.up = [False] * len(self.far_ends)
        # But for the card's own link, on port 0, which has come up.
        self.changed = [True] + [False] * (len(self.far_ends) - 1)
        self.interrupt = FakeInterrupt(self._grid, self.changed)
        self.held: set[int] = set()
        self.table: dict[int, int] = {}
        self.ready = 0
        self._route_id = 0

    def read(self, register: int):
        yield from ()
        self.reads += 1
        if register == scale_up_forwarder.PORTS:
            return len(self.far_ends)
        if register == scale_up_forwarder.READY:
            return self.ready
        if register == scale_up_forwarder.ROUTE:
            port = self.table.get(self._route_id)
            return 0 if port is None else port | scale_up_forwarder.ROUTE_VALID
        first, port = _which(register)
        if first == scale_up_forwarder.PORT_STATUS:
            return (
                scale_up_forwarder.PORT_STATUS_UP if self.up[port] else 0
            ) | (
                scale_up_forwarder.PORT_STATUS_CHANGED
                if self.changed[port]
                else 0
            )
        if first == scale_up_forwarder.PORT_FAR_END:
            self._grid.when_asked_who(self._card)
            # As after a reset: nobody, until a link has come up.
            told = self.up[port] or self.changed[port]
            return self.far_ends[port] if told else 0
        raise AssertionError(f"The fake has no register at {register:#x}.")

    def write(self, register: int, value: int):
        yield from ()
        first, port = _which(register)
        if register == scale_up_forwarder.ROUTE_ID:
            self._route_id = value
        elif register == scale_up_forwarder.ROUTE:
            self.written += 1
            self.table.pop(self._route_id, None)
            if value & scale_up_forwarder.ROUTE_VALID:
                self.table[self._route_id] = (
                    value & scale_up_forwarder.ROUTE_PORT_MASK
                )
            self._grid.when_written()
        elif register == scale_up_forwarder.READY:
            self.ready = value
        elif register == scale_up_forwarder.INTERRUPT_ENABLE:
            self.interrupt.enabled = value
            self.interrupt.rearm()
        elif first == scale_up_forwarder.PORT_STATUS:
            if value & scale_up_forwarder.PORT_STATUS_CHANGED:
                self.changed[port] = False
                self.interrupt.rearm()
        elif first == scale_up_forwarder.PORT_CONTROL:
            if value & scale_up_forwarder.PORT_CONTROL_DOWN:
                self.held.add(port)
            else:
                self.held.discard(port)
            self._grid.settle_port(self._card, port)
        else:
            raise AssertionError(f"The fake has no register at {register:#x}.")


def _which(register: int) -> tuple[int, int]:
    """The first of the per-port registers `register` is among, and which
    port's it is."""
    port = register % scale_up_forwarder.PORT_STATUS_SIZE // 4
    return register - port * 4, port
