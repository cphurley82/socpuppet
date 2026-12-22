"""🧵 The grid's fabric manager, against 🎭 fake forwarders and fake cards.

        column 0    1    2
    row 0   card 0  1    2       each joined to all of its row and column
    row 1   card 3  4    5

The manager is told only that the cards come row by row, three to a row.
Which port of a forwarder leads to which neighbour it has to find out, so
the fakes' ports are joined in no order a rule would give. The manager's
steps are played with no simulator (`scripts.play`), and a wait is a step
of the fakes' clock.
"""

import re
from types import SimpleNamespace

import pytest

import socpuppet as sp
from scripts import play
from socpuppet.regs import scale_up_forwarder

COLUMNS = 3
#: The IDs the manager gives the cards, in the cards' order.
IDS = (0x0A, 0x1B, 0x2C, 0x3D, 0x4E, 0x5F)
#: Which card is on each card's ports 1, 2 and 3.
WIRING = ((3, 2, 1), (0, 4, 2), (1, 0, 5), (5, 0, 4), (3, 1, 5), (2, 4, 3))


class TestBringingUpAGridOfTwoRowsOfThree:
    def test_each_card_has_the_id_it_was_to_be_given(self):
        grid = Grid()

        grid.play(grid.fabric.bring_up(IDS))

        assert [card.accelerator_id for card in grid.cards] == list(IDS)

    def test_a_card_of_the_same_row_or_column_is_one_link_away(self):
        grid = Grid()

        grid.play(grid.fabric.bring_up(IDS))

        assert grid.way(0, 2) == [2]
        assert grid.way(0, 3) == [3]

    def test_the_way_to_another_row_and_column_is_along_the_row_first(self):
        grid = Grid()

        grid.play(grid.fabric.bring_up(IDS))

        # Card 0 is in row 0 and card 5 in row 1, column 2: card 2 is in
        # card 0's row and card 5's column. Coming back, it is card 3.
        assert grid.way(0, 5) == [2, 5]
        assert grid.way(5, 0) == [3, 0]

    def test_it_waits_for_a_link_that_comes_up_late(self):
        grid = Grid()
        grid.take_down(0, 2)
        grid.at(sp.ms(1), lambda: grid.bring_back(0, 2))

        grid.play(grid.fabric.bring_up(IDS))

        assert grid.now >= sp.ms(1)
        assert grid.way(0, 2) == [2]


class TestWhenAGridsFabricIsReady:
    def test_it_is_once_it_has_been_brought_up_and_not_before(self):
        grid = Grid()

        before = grid.play(grid.fabric.ready())
        grid.play(grid.fabric.bring_up(IDS))

        assert not before
        assert grid.play(grid.fabric.ready())


class TestAGridThatCannotBeBroughtUp:
    def test_a_link_that_stays_down_is_named_by_the_cards_at_its_ends(self):
        grid = Grid()
        grid.take_down(0, 2)

        with pytest.raises(TimeoutError, match="card 0 to card 2"):
            grid.play(grid.fabric.bring_up(IDS))

    def test_of_more_links_down_than_a_person_would_read_it_says_how_many(self):
        grid = Grid()
        for card, neighbours in enumerate(WIRING):
            for neighbour in neighbours:
                grid.take_down(card, neighbour)

        with pytest.raises(TimeoutError) as failure:
            grid.play(grid.fabric.bring_up(IDS))

        said = str(failure.value)
        named = len(re.findall(r"card \d to card \d", said))
        [more] = re.findall(r"and (\d+) more", said)
        # A 2 by 3 grid has nine links.
        assert named + int(more) == 9

    def test_links_that_are_no_grid_s_are_refused_before_any_card_has_an_id(
        self,
    ):
        # Two to a row, card 1 would be beside card 0, card 2 beneath it,
        # and card 3 in neither its row nor its column.
        grid = Grid(columns=2)

        with pytest.raises(ValueError, match=r"card 0, .* linked to card 3"):
            grid.play(grid.fabric.bring_up(IDS))

        assert all(card.accelerator_id is None for card in grid.cards)

    def test_a_row_that_is_not_full_is_refused(self):
        with pytest.raises(ValueError, match=r"6 cards .* rows of 4"):
            Grid(columns=4)

    def test_the_same_id_for_two_cards_is_refused(self):
        grid = Grid()

        with pytest.raises(ValueError, match="cards 0 and 1"):
            grid.play(grid.fabric.bring_up([IDS[0], *IDS[:-1]]))


class Grid:
    """🎭 Six fake cards and their forwarders, a clock, and their manager."""

    def __init__(self, columns: int = COLUMNS) -> None:
        self.now = 0
        self._then: list[tuple[int, object]] = []
        self.cards = [FakeCard(serial) for serial in range(0x50, 0x56)]
        self.forwarders = [
            FakeForwarder([self.cards[far].serial for far in neighbours])
            for neighbours in WIRING
        ]
        self.fabric = sp.GridFabricManager(
            self.forwarders, self.cards, columns=columns
        )

    def way(self, start: int, end: int) -> list[int]:
        """The cards an access from `start` to `end` comes to, in order, by
        the tables."""
        passed = []
        at = start
        while (port := self.forwarders[at].table[IDS[end]]) != 0:
            at = WIRING[at][port - 1]
            passed.append(at)
            assert len(passed) < len(IDS), "The tables go round."
        assert at == end
        return passed

    def take_down(self, one: int, other: int) -> None:
        """The link between two cards is down, at both ends."""
        self._set(one, other, up=False)

    def bring_back(self, one: int, other: int) -> None:
        """The link between two cards is up again."""
        self._set(one, other, up=True)

    def _set(self, one: int, other: int, *, up: bool) -> None:
        for near, far in ((one, other), (other, one)):
            self.forwarders[near].up[WIRING[near].index(far) + 1] = up

    def at(self, time: int, news) -> None:
        """Have `news()` happen once the clock reaches `time`."""
        self._then.append((time, news))

    def play(self, steps):
        """Play the manager's steps: a wait moves the clock on."""
        return play(steps, self._carry_out)

    def _carry_out(self, operation):
        assert operation.kind == "wait", f"Only waits, not {operation}."
        self.now += operation.operands[0]
        for time, news in [each for each in self._then if each[0] <= self.now]:
            self._then.remove((time, news))
            news()


class FakeCard:
    """🎭 A card, as far as the manager asks: its serial number and ID."""

    def __init__(self, serial: int) -> None:
        self.serial = serial
        self.accelerator_id: int | None = None
        self.fabric = None

    def identify(self):
        yield from ()
        return SimpleNamespace(serial_number=self.serial)

    def assign_id(self, accelerator_id: int):
        yield from ()
        self.accelerator_id = accelerator_id


class FakeForwarder:
    """🎭 A forwarder's registers: its links, and its table, by ID."""

    def __init__(self, far_ends: list[int]) -> None:
        # Port 0 is the card's own.
        self.far_ends = [0, *far_ends]
        self.up = [True] * len(self.far_ends)
        self.table: dict[int, int] = {}
        self._route_id = 0

    def read(self, register: int):
        yield from ()
        if register == scale_up_forwarder.PORTS:
            return len(self.far_ends)
        port = register % scale_up_forwarder.PORT_STATUS_SIZE // 4
        if register - port * 4 == scale_up_forwarder.PORT_STATUS:
            return scale_up_forwarder.PORT_STATUS_UP if self.up[port] else 0
        if register - port * 4 == scale_up_forwarder.PORT_FAR_END:
            return self.far_ends[port]
        raise AssertionError(f"The fake has no register at {register:#x}.")

    def write(self, register: int, value: int):
        yield from ()
        if register == scale_up_forwarder.ROUTE_ID:
            self._route_id = value
        elif register == scale_up_forwarder.ROUTE:
            assert value & scale_up_forwarder.ROUTE_VALID
            self.table[self._route_id] = (
                value & scale_up_forwarder.ROUTE_PORT_MASK
            )
        else:
            raise AssertionError(f"The fake has no register at {register:#x}.")
