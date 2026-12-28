"""🧵 The grid's fabric manager mends its fabric, against 🎭 a fake grid.

        column 0    1    2
    row 0   card 0  1    2       each joined to all of its row and column
    row 1   card 3  4    5
    row 2   card 6  7    8

When a link is down the manager has everything go another way, and tries
the link again; when it is back, everything goes the plain way again: along
the row, then the column. The fakes (`fake_grid`) have each fault happen
when the test says, so no test depends on the moment.
"""

import itertools

import pytest

import socpuppet as sp
from fake_grid import Grid
from socpuppet.fabric_manager import (
    CardBooted,
    CardDidNotBoot,
    CardTakenOut,
    FabricMarked,
    IdGiven,
    LinkCameUp,
    LinkStayedDown,
    LinkWentDown,
)
from socpuppet.grid_fabric_manager import (
    CardCutOff,
    CpuStartedAgain,
    IdLeft,
    LinkKeptDown,
    LinkReset,
    TableChanged,
    TableLost,
    hold_link_down,
)

#: Less time than the manager waits for a link in a `mend`.
A_LITTLE = sp.us(500)
#: A moment that a manager looking every so often would be late for.
BETWEEN_TWO_LOOKS = sp.us(30)
#: The links of the card in the middle of a 3 by 3 grid.
LINKS_OF_4 = [(1, 4), (3, 4), (4, 5), (4, 7)]


@pytest.fixture
def three_by_three():
    """A grid of 3 by 3 whose fabric is up."""
    return brought_up(3, 3)


@pytest.fixture
def interrupting():
    """A grid of 3 by 3 whose fabric is up, and whose manager waits for the
    forwarders' interrupts."""
    return brought_up(3, 3, interrupts=True)


@pytest.fixture
def booted_by_its_host():
    """A grid of 3 by 3 whose fabric is up, and whose cards have no flash."""
    grid = brought_up(3, 3)
    for card in grid.cards:
        card.boots_from_host = True
    return grid


@pytest.fixture
def without_card_4():
    """A grid of 3 by 3 brought up while card 4's links were not in."""
    grid = Grid(3, 3, unplugged=LINKS_OF_4)
    grid.play(grid.fabric.bring_up(grid.ids, degraded=True))
    return grid


class TestWithALinkOfARowOut:
    def test_the_two_cards_reach_each_other_through_the_first_other_card(
        self, three_by_three
    ):
        grid = three_by_three
        grid.unplug(0, 1)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.way(0, 1) == [2, 1]
        assert grid.way(1, 0) == [2, 0]

    def test_what_went_along_it_and_then_down_a_column_goes_down_first(
        self, three_by_three
    ):
        grid = three_by_three
        grid.unplug(0, 1)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        # Along the row first it would be through card 1, which card 0's
        # link leads to.
        assert grid.way(0, 4) == [3, 4]
        assert grid.way(0, 7) == [6, 7]

    def test_nothing_else_goes_another_way_and_no_other_table_is_written(
        self, three_by_three
    ):
        grid = three_by_three
        before = grid.ways()
        written = [forwarder.written for forwarder in grid.forwarders]
        grid.unplug(0, 1)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        after = grid.ways()
        assert {pair for pair in before if after[pair] != before[pair]} == {
            (0, 1),
            (0, 4),
            (0, 7),
            (1, 0),
            (1, 3),
            (1, 6),
        }
        assert [
            forwarder.written - then
            for forwarder, then in zip(grid.forwarders, written, strict=True)
        ] == [3, 3, 0, 0, 0, 0, 0, 0, 0]

    def test_the_fabric_is_ready_with_the_detour_in_place(self, three_by_three):
        grid = three_by_three
        grid.unplug(0, 1)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.play(grid.fabric.ready())

    def test_it_says_what_it_saw_and_did_in_order(self, three_by_three):
        grid = three_by_three
        grid.unplug(0, 1)
        port = grid.port(0, 1)

        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert said == [
            LinkWentDown(0, port, came_up_again=False, neighbour=1),
            FabricMarked(ready=False),
            TableChanged(0, ((1, 2), (4, 3), (7, 6))),
            TableChanged(1, ((0, 2), (3, 4), (6, 7))),
            LinkReset(0, 1, trained_again=False),
            LinkStayedDown(0, port, neighbour=1),
            FabricMarked(ready=True),
        ]

    def test_once_it_is_back_the_next_mend_has_everything_go_the_plain_way(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.unplug(0, 1)
        grid.play(grid.fabric.mend(timeout=A_LITTLE))
        grid.plug_in(0, 1)

        said = grid.play(grid.fabric.mend())

        assert LinkCameUp(0, grid.port(0, 1), neighbour=1) in said
        assert grid.ways() == plain

    def test_the_detour_is_there_while_the_link_is_waited_for(
        self, three_by_three
    ):
        grid = three_by_three
        grid.unplug(0, 1)
        seen = []
        grid.at(A_LITTLE, lambda: seen.append(grid.way(0, 1)))

        grid.play(grid.fabric.mend(timeout=2 * A_LITTLE))

        assert seen == [[2, 1]]


class TestWithALinkOfAColumnOut:
    def test_what_came_along_a_row_to_it_goes_down_the_column_first(
        self, three_by_three
    ):
        grid = three_by_three
        grid.unplug(1, 4)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.way(0, 4) == [3, 4]
        assert grid.way(1, 4) == [7, 4]


class TestWithALinkOutOfARowOfOnlyTwoCards:
    def test_the_two_are_three_links_apart_round_the_other_row(self):
        grid = brought_up(2, 2)
        grid.unplug(0, 1)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.way(0, 1) == [2, 3, 1]
        assert grid.way(0, 3) == [2, 3]


class TestWithOneLinkOutWhicheverItIs:
    @pytest.mark.parametrize(
        ("rows", "columns", "most_links"),
        [(2, 2, 3), (2, 3, 3), (3, 3, 2), (4, 4, 2)],
    )
    def test_every_card_still_reaches_every_other(
        self, rows, columns, most_links
    ):
        grid = brought_up(rows, columns)
        plain = grid.ways()
        longest = []
        for link in grid.links:
            grid.unplug(*link)
            grid.play(grid.fabric.mend(timeout=0))

            ways = grid.ways()
            assert None not in ways.values(), f"with {link} out"
            longest.append(max(map(len, ways.values())))

            grid.plug_in(*link)
            grid.play(grid.fabric.mend())
            assert grid.ways() == plain
        # Three where a row or a column has only two cards.
        assert max(longest) == most_links


class TestWhenALinkIsBackAndTheTablesAreBeingWritten:
    # The fabric stays ready meanwhile, and the cards may be at work.
    @pytest.mark.parametrize(("rows", "columns"), [(2, 3), (3, 3)])
    def test_every_card_reaches_every_other_after_each_entry_written(
        self, rows, columns
    ):
        for link in Grid(rows, columns).links:
            grid = brought_up(rows, columns)
            grid.unplug(*link)
            grid.play(grid.fabric.mend(timeout=0))
            grid.plug_in(*link)
            unreached = []
            grid.when_written = lambda grid=grid, unreached=unreached: (
                unreached.append(grid.unreached())
            )

            grid.play(grid.fabric.mend())

            assert unreached, f"with {link} back, no entry was written"
            assert not any(unreached), f"with {link} back"


class TestWithTwoLinksOutThatLeaveTheGridInOnePiece:
    # A 3 by 3 grid's cards have four links each, so no two take one away.
    def test_every_card_still_reaches_every_other_whichever_they_are(self):
        for one, other in itertools.combinations(Grid(3, 3).links, 2):
            grid = brought_up(3, 3)
            grid.unplug(*one)
            grid.unplug(*other)

            grid.play(grid.fabric.mend(timeout=0))

            assert None not in grid.ways().values(), f"with {one}, {other} out"
            assert grid.play(grid.fabric.ready())


class TestALinkHeldDownBehindTheManagersBack:
    @pytest.mark.parametrize(("end", "far"), [(0, 1), (1, 0)])
    def test_is_let_up_again_whichever_end_holds_it(
        self, three_by_three, end, far
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.play(hold_link_down(grid.forwarders[end], grid.port(end, far)))

        said = grid.play(grid.fabric.mend())

        assert LinkReset(0, 1, trained_again=True) in said
        assert grid.ways() == plain


class TestALinkThatWentDownAndCameUpBetweenTwoLooks:
    def test_is_said_and_nothing_goes_another_way(self, three_by_three):
        grid = three_by_three
        plain = grid.ways()
        grid.unplug(0, 1)
        grid.plug_in(0, 1)

        said = grid.play(grid.fabric.mend())

        assert said == [
            LinkWentDown(0, grid.port(0, 1), came_up_again=True, neighbour=1)
        ]
        assert grid.ways() == plain


class TestALinkTheManagerHoldsDownItself:
    def test_is_left_down_with_everything_going_round_it(self, three_by_three):
        grid = three_by_three
        grid.play(grid.fabric.hold_down(1, 0))

        said = grid.play(grid.fabric.mend())

        assert LinkKeptDown(0, 1) in said
        assert grid.way(0, 1) == [2, 1]
        assert grid.play(grid.fabric.ready())
        # It is not coming back, so nothing waited for it.
        assert grid.now == 0

    def test_is_not_used_when_both_its_ends_are_reset_at_once(
        self, three_by_three
    ):
        grid = three_by_three
        grid.play(grid.fabric.hold_down(0, 1))
        grid.play(grid.fabric.mend())
        for card in (0, 1):
            grid.reset(card)
        for card in (0, 1):
            grid.start(card)

        grid.play(grid.fabric.mend())

        assert grid.way(0, 1) == [2, 1]
        assert grid.unreached() == set()

    def test_once_let_up_is_used_again(self, three_by_three):
        grid = three_by_three
        grid.play(grid.fabric.hold_down(0, 1))
        grid.play(grid.fabric.mend())

        grid.play(grid.fabric.let_up(0, 1))
        grid.play(grid.fabric.mend())

        assert grid.way(0, 1) == [1]

    def test_that_joins_no_neighbours_is_refused(self, three_by_three):
        grid = three_by_three

        with pytest.raises(ValueError, match="cards 0 and 4"):
            grid.play(grid.fabric.hold_down(0, 4))


class TestALinkThatGoesDownWhenTheManagerKeepsSuchLinksDown:
    @pytest.fixture
    def grid(self, three_by_three):
        """A grid whose manager keeps down what goes down, and card 0's
        forwarder holding its link to card 1 down behind its back."""
        grid = three_by_three
        grid.fabric.keep_down_what_goes_down()
        grid.play(hold_link_down(grid.forwarders[0], grid.port(0, 1)))
        return grid

    def test_is_held_at_its_other_end_too_with_everything_going_round_it(
        self, grid
    ):
        grid.play(grid.fabric.mend())

        assert grid.port(1, 0) in grid.forwarders[1].held
        assert grid.way(0, 1) == [2, 1]
        assert grid.play(grid.fabric.ready())

    def test_is_said_to_be_kept_down_and_is_neither_reset_nor_waited_for(
        self, grid
    ):
        said = grid.play(grid.fabric.mend())

        assert LinkKeptDown(0, 1) in said
        assert not any(isinstance(event, LinkReset) for event in said)
        assert grid.now == 0

    def test_is_left_so_by_the_next_mend_which_has_nothing_to_say(self, grid):
        grid.play(grid.fabric.mend())

        assert grid.play(grid.fabric.mend()) == []
        assert grid.way(0, 1) == [2, 1]

    def test_once_let_up_is_used_again(self, grid):
        grid.play(grid.fabric.mend())

        grid.play(grid.fabric.let_up(0, 1))
        grid.play(grid.fabric.mend())

        assert grid.way(0, 1) == [1]


class TestACardResetWhenTheManagerKeepsDownWhatGoesDown:
    def test_its_links_are_left_to_come_up_with_it(self, three_by_three):
        grid = three_by_three
        plain = grid.ways()
        grid.fabric.keep_down_what_goes_down()
        grid.reset(4)
        grid.at(A_LITTLE, lambda: grid.start(4))

        grid.play(grid.fabric.mend())

        assert grid.ways() == plain

    def test_a_link_that_was_out_as_it_was_reset_is_not_kept_down_either(
        self, three_by_three
    ):
        # 💡 Card 1 is reset after the manager has looked at it and before
        # it would hold the link: as the first entry of a detour is written.
        grid = three_by_three
        grid.fabric.keep_down_what_goes_down()
        grid.unplug(0, 1)
        resets = iter([lambda: grid.reset(1)])
        grid.when_written = lambda: next(resets, lambda: None)()
        grid.play(grid.fabric.mend(timeout=A_LITTLE))
        grid.plug_in(0, 1)
        grid.start(1)

        grid.play(grid.fabric.mend())

        assert grid.way(0, 1) == [1]


class TestWhenNoLinkHasChanged:
    def test_a_mend_says_and_does_nothing(self, three_by_three):
        grid = three_by_three

        assert grid.play(grid.fabric.mend()) == []

    def test_a_watch_says_so_once_its_time_is_up(self, three_by_three):
        grid = three_by_three

        assert not grid.play(grid.fabric.watch(timeout=A_LITTLE))
        assert grid.now >= A_LITTLE


class TestWatchingForAChange:
    def test_a_link_going_down_while_it_watches_ends_the_watch(
        self, three_by_three
    ):
        grid = three_by_three
        grid.at(A_LITTLE, lambda: grid.unplug(4, 5))

        assert grid.play(grid.fabric.watch())
        assert grid.now < 2 * A_LITTLE


class TestWatchingWithTheForwardersInterrupts:
    # 💡 Each card's link to its own forwarder has changed as the card
    # started, and nobody clears that: it must not wake the manager.
    def test_links_that_do_not_change_are_not_read_at_all(self, interrupting):
        grid = interrupting
        before, started = grid.reads(), grid.now

        assert not grid.play(grid.fabric.watch(timeout=A_LITTLE))
        assert grid.reads() == before
        assert grid.now == started + A_LITTLE

    def test_a_link_that_changed_before_it_watched_is_seen_at_once(
        self, interrupting
    ):
        grid = interrupting
        grid.unplug(4, 5)
        started = grid.now

        assert grid.play(grid.fabric.watch())
        assert grid.now == started

    def test_two_links_that_go_down_at_once_are_both_mended_after_one_watch(
        self, interrupting
    ):
        grid = interrupting
        went_down = grid.now + BETWEEN_TWO_LOOKS
        grid.at(went_down, lambda: grid.unplug(0, 1))
        grid.at(went_down, lambda: grid.unplug(4, 5))
        assert grid.play(grid.fabric.watch())
        assert grid.now == went_down

        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert {
            (event.card, event.neighbour)
            for event in said
            if isinstance(event, LinkStayedDown)
        } == {(0, 1), (4, 5)}

    def test_a_card_that_was_reset_is_seen_as_soon_as_it_is_back(
        self, interrupting
    ):
        grid = interrupting
        grid.reset(4)
        grid.play(grid.fabric.mend(timeout=A_LITTLE))
        back = grid.now + sp.ms(5) + BETWEEN_TWO_LOOKS
        grid.at(back, lambda: grid.start(4))

        assert grid.play(grid.fabric.watch())
        assert grid.now == back
        assert IdGiven(4, grid.ids[4]) in grid.play(grid.fabric.mend())

    def test_between_watches_no_forwarder_interrupts_anybody(
        self, interrupting
    ):
        grid = interrupting
        grid.play(grid.fabric.watch(timeout=A_LITTLE))

        grid.unplug(4, 5)

        assert grid.messages == 0


class TestACardWithAllItsLinksOut:
    def test_is_said_to_be_cut_off_and_the_fabric_is_not_ready(
        self, three_by_three
    ):
        grid = three_by_three
        unplug_all_of(grid, 4)

        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert CardCutOff(4) in said
        assert not grid.play(grid.fabric.ready())

    def test_the_others_reach_each_other_and_have_no_route_to_it(
        self, three_by_three
    ):
        grid = three_by_three
        unplug_all_of(grid, 4)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.unreached() == pairs_with(4, 9)
        assert all(
            grid.ids[4] not in forwarder.table
            for card, forwarder in enumerate(grid.forwarders)
            if card != 4
        )

    def test_mending_until_the_fabric_is_whole_gives_up_and_names_it(
        self, three_by_three
    ):
        grid = three_by_three
        unplug_all_of(grid, 4)

        with pytest.raises(TimeoutError, match=r"cards \[4\]"):
            grid.play(grid.fabric.mend_until_whole(looks=3, timeout=A_LITTLE))

    def test_that_is_plugged_in_while_it_watches_is_back_with_its_ways(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        unplug_all_of(grid, 4)
        for link in grid.links_of(4):
            grid.at(sp.ms(2), lambda link=link: grid.plug_in(*link))

        said = grid.play(grid.fabric.mend_until_whole(timeout=A_LITTLE))

        assert FabricMarked(ready=True) in said
        assert grid.ways() == plain
        assert grid.play(grid.fabric.ready())

    def test_that_takes_five_seconds_to_be_plugged_in_is_waited_for(
        self, three_by_three
    ):
        grid = three_by_three
        unplug_all_of(grid, 4)
        for link in grid.links_of(4):
            grid.at(sp.ms(5000), lambda link=link: grid.plug_in(*link))

        said = grid.play(grid.fabric.mend_until_whole())

        assert FabricMarked(ready=True) in said

    def test_that_the_manager_holds_out_is_not_missed(self, three_by_three):
        grid = three_by_three
        for link in grid.links_of(4):
            grid.play(grid.fabric.hold_down(*link))

        said = grid.play(grid.fabric.mend())

        assert CardCutOff(4) not in said
        assert grid.play(grid.fabric.ready())

    def test_that_the_manager_lets_up_and_that_stays_down_is_missed(
        self, three_by_three
    ):
        grid = three_by_three
        for link in LINKS_OF_4:
            grid.play(grid.fabric.hold_down(*link))
        grid.play(grid.fabric.mend())
        grid.unplug(1, 4)

        grid.play(grid.fabric.let_up(1, 4))
        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert CardCutOff(4) in said
        assert not grid.play(grid.fabric.ready())


class TestWhileACardThatWasResetIsAway:
    def test_everything_between_the_others_goes_round_it(self, three_by_three):
        grid = three_by_three
        grid.reset(4)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        # Along the row first it is card 4 between them.
        assert grid.way(3, 1) == [0, 1]
        assert grid.unreached() == pairs_with(4, 9)

    def test_no_table_has_a_route_to_it(self, three_by_three):
        grid = three_by_three
        grid.reset(4)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert not [
            card
            for card, forwarder in enumerate(grid.forwarders)
            if grid.ids[4] in forwarder.table
        ]

    def test_it_is_said_to_have_been_reset_and_to_be_missing(
        self, three_by_three
    ):
        grid = three_by_three
        grid.reset(4)

        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert {TableLost(4), CardTakenOut(4), CardCutOff(4)} <= set(said)
        assert not grid.play(grid.fabric.ready())

    def test_the_fabric_is_not_ready_even_before_a_mend_has_looked(
        self, three_by_three
    ):
        grid = three_by_three
        grid.reset(4)

        assert not grid.play(grid.fabric.ready())

    @pytest.mark.parametrize(("rows", "columns"), [(2, 2), (2, 3), (4, 4)])
    def test_the_others_still_reach_each_other_whichever_it_is(
        self, rows, columns
    ):
        for card in range(rows * columns):
            grid = brought_up(rows, columns)
            grid.reset(card)

            grid.play(grid.fabric.mend(timeout=0))

            assert grid.unreached() == pairs_with(card, rows * columns)

    def test_and_a_second_with_it_the_others_still_reach_each_other(self):
        for one, other in itertools.combinations(range(9), 2):
            grid = brought_up(3, 3)
            grid.reset(one)
            grid.reset(other)

            grid.play(grid.fabric.mend(timeout=0))

            away = pairs_with(one, 9) | pairs_with(other, 9)
            assert grid.unreached() == away

    def test_and_a_link_is_out_too_the_others_still_reach_each_other(
        self, three_by_three
    ):
        grid = three_by_three
        grid.reset(4)
        grid.unplug(0, 1)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.unreached() == pairs_with(4, 9)


class TestWhenACardThatWasResetIsBack:
    def test_it_has_its_id_and_everything_goes_the_plain_way_again(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.reset(4)
        grid.at(A_LITTLE, lambda: grid.start(4))

        said = grid.play(grid.fabric.mend())

        assert IdGiven(4, grid.ids[4]) in said
        assert grid.cards[4].accelerator_id == grid.ids[4]
        assert grid.ways() == plain
        assert grid.play(grid.fabric.ready())

    def test_after_one_mend_gave_up_on_it_the_next_brings_it_in(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.reset(4)
        grid.play(grid.fabric.mend(timeout=A_LITTLE))
        grid.start(4)

        grid.play(grid.fabric.mend())

        assert grid.ways() == plain
        assert grid.play(grid.fabric.ready())

    def test_before_a_mend_has_looked_no_other_cards_table_is_written(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        written = [forwarder.written for forwarder in grid.forwarders]
        grid.reset(4)
        grid.start(4)

        grid.play(grid.fabric.mend())

        assert grid.ways() == plain
        assert [
            card
            for card, forwarder in enumerate(grid.forwarders)
            if forwarder.written != written[card]
        ] == [4]

    def test_a_link_the_manager_holds_down_is_still_down_after_both_its_ends(
        self, three_by_three
    ):
        grid = three_by_three
        grid.play(grid.fabric.hold_down(0, 1))
        for card in (0, 1):
            grid.reset(card)
            grid.start(card)
            grid.play(grid.fabric.mend())

        assert grid.way(0, 1) == [2, 1]


class TestACardWhoseLinksAreNotAllUpWhenItIsBack:
    def test_the_rest_are_waited_for_and_not_taken_down_again(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.reset(4)
        for link in LINKS_OF_4[1:]:
            grid.unplug(*link)
            grid.at(A_LITTLE, lambda link=link: grid.plug_in(*link))
        grid.start(4)

        said = grid.play(grid.fabric.mend())

        assert not [event for event in said if isinstance(event, LinkReset)]
        assert grid.ways() == plain


class TestWhenACardThatWasResetIsBackAndOtherProgramsHaveTheCards:
    def test_it_has_its_table_again_and_its_id_is_left_to_its_program(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.fabric.let_the_cards_go()
        grid.reset(4)
        grid.at(A_LITTLE, lambda: grid.start(4))

        said = grid.play(grid.fabric.mend())

        assert IdLeft(4, grid.ids[4]) in said
        assert grid.cards[4].accelerator_id is None
        assert grid.ways() == plain

    def test_the_fabric_is_ready_before_it_has_its_id(self, three_by_three):
        grid = three_by_three
        grid.fabric.let_the_cards_go()
        grid.reset(4)
        grid.at(A_LITTLE, lambda: grid.start(4))

        grid.play(grid.fabric.mend())

        assert grid.play(grid.fabric.ready())


class TestACardResetAgainAsItIsGivenItsId:
    def test_the_next_mend_gives_it_both_again(self, three_by_three):
        grid = three_by_three
        plain = grid.ways()

        def reset_again(card):
            grid.when_given = lambda card: None
            grid.reset(card)
            grid.start(card)

        grid.when_given = reset_again
        grid.reset(4)
        grid.start(4)
        grid.play(grid.fabric.mend())
        between = grid.play(grid.fabric.ready())
        grid.play(grid.fabric.mend())

        assert not between
        assert grid.cards[4].accelerator_id == grid.ids[4]
        assert grid.ways() == plain


class TestACardResetAsTheManagerAsksWhoItsNeighboursAre:
    def test_is_waited_for_as_any_that_has_not_started(self):
        grid = Grid(2, 2)

        def reset_it(card):
            grid.when_asked_who = lambda card: None
            grid.reset(card)
            grid.at(grid.now + A_LITTLE, lambda: grid.start(card))

        grid.when_asked_who = reset_it

        grid.play(grid.fabric.bring_up(grid.ids))

        assert grid.ways() == brought_up(2, 2).ways()


class TestWithNoLinkUpAtAll:
    @pytest.mark.parametrize("away", [(0, 3), (0, 1, 2, 3)])
    def test_no_card_that_is_away_is_asked_anything(self, away):
        # Of a 2 by 2 grid, cards 0 and 3 are at both ends of every link.
        grid = brought_up(2, 2)
        for card in away:
            grid.reset(card)

        # A fake card that is asked while it is away says so by an error.
        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert {CardCutOff(card) for card in away} <= set(said)


class TestAResetTheNeighboursHaveNotHeardOf:
    def test_the_card_is_left_out_until_they_have_and_its_links_are_up(
        self, three_by_three
    ):
        grid = three_by_three
        plain = grid.ways()
        grid.reset_unheard(4)
        given_at = []
        grid.when_given = lambda card: given_at.append(grid.now)
        grid.at(sp.ms(1), lambda: grid.hear(4))
        grid.at(sp.ms(2), lambda: grid.start(4))

        grid.play(grid.fabric.mend())

        assert given_at == [sp.ms(2)]
        assert grid.ways() == plain


class TestBringingUpAGridWithoutACardWhoseLinksAreNotIn:
    def test_it_is_left_out_and_said_to_be_and_has_no_id(self):
        grid = Grid(3, 3, unplugged=LINKS_OF_4)

        left_out = grid.play(grid.fabric.bring_up(grid.ids, degraded=True))

        assert left_out == [4]
        assert grid.cards[4].accelerator_id is None

    def test_the_others_reach_each_other_and_the_fabric_is_ready(self):
        grid = Grid(3, 3, unplugged=LINKS_OF_4)

        grid.play(grid.fabric.bring_up(grid.ids, degraded=True))

        assert grid.unreached() == pairs_with(4, 9)
        assert grid.play(grid.fabric.ready())

    def test_it_is_not_missed_by_a_mend_nor_waited_for(self, without_card_4):
        grid = without_card_4
        brought_up_at = grid.now

        assert grid.play(grid.fabric.mend_until_whole()) == []
        assert grid.now == brought_up_at

    def test_with_every_link_in_no_card_is_left_out(self):
        grid = Grid(3, 3)

        assert grid.play(grid.fabric.bring_up(grid.ids, degraded=True)) == []


class TestWhatTheForwardersSayToAProgramThatDidNotMakeTheFabric:
    """Which cards are marked as in a fabric that is ready."""

    def test_no_card_is_marked_while_one_is_away(self, three_by_three):
        grid = three_by_three
        grid.reset(4)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.marked() == set()

    def test_every_card_is_once_the_one_that_was_reset_is_back(
        self, three_by_three
    ):
        grid = three_by_three
        grid.reset(4)
        grid.at(A_LITTLE, lambda: grid.start(4))

        grid.play(grid.fabric.mend())

        assert grid.marked() == set(range(9))

    def test_no_card_is_marked_while_a_detour_is_written(self, three_by_three):
        grid = three_by_three
        grid.unplug(3, 4)
        marked_meanwhile = set()
        grid.when_written = lambda: marked_meanwhile.update(grid.marked())

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert marked_meanwhile == set()
        assert grid.marked() == set(range(9))

    def test_a_late_card_is_not_and_the_others_are(self, without_card_4):
        assert without_card_4.marked() == set(range(9)) - {4}

    def test_a_late_card_is_once_it_is_in_and_has_its_table(
        self, without_card_4
    ):
        grid = without_card_4
        marked_meanwhile = set()
        grid.when_written = lambda: marked_meanwhile.update(grid.marked())
        for link in grid.links_of(4):
            grid.plug_in(*link)

        grid.play(grid.fabric.mend())

        # The fabric is ready all the while, for the cards that are in it.
        assert marked_meanwhile == set(range(9)) - {4}
        assert grid.marked() == set(range(9))

    def test_a_card_the_manager_holds_out_is_not_until_it_is_let_in(
        self, three_by_three
    ):
        grid = three_by_three
        for link in LINKS_OF_4:
            grid.play(grid.fabric.hold_down(*link))
        grid.play(grid.fabric.mend())
        held_out = grid.marked()

        for link in LINKS_OF_4:
            grid.play(grid.fabric.let_up(*link))
        grid.play(grid.fabric.mend())

        assert held_out == set(range(9)) - {4}
        assert grid.marked() == set(range(9))

    def test_a_card_reset_again_as_it_is_brought_in_is_not(
        self, three_by_three
    ):
        grid = three_by_three

        def reset_again(card):
            grid.when_given = lambda card: None
            grid.reset(card)
            grid.start(card)

        grid.when_given = reset_again
        grid.reset(4)
        grid.start(4)

        grid.play(grid.fabric.mend())

        assert 4 not in grid.marked()


class TestWhenACardThatWasLeftOutIsPluggedIn:
    def test_a_watch_sees_it_and_a_mend_gives_it_its_id_and_its_ways(
        self, without_card_4
    ):
        grid = without_card_4
        for link in grid.links_of(4):
            grid.plug_in(*link)

        assert grid.play(grid.fabric.watch())
        said = grid.play(grid.fabric.mend())

        assert IdGiven(4, grid.ids[4]) in said
        assert grid.ways() == brought_up(3, 3).ways()

    def test_a_link_at_a_time_one_mend_waits_for_them_all(self, without_card_4):
        grid = without_card_4
        first, *rest = grid.links_of(4)
        grid.plug_in(*first)
        for link in rest:
            grid.at(grid.now + A_LITTLE, lambda link=link: grid.plug_in(*link))

        grid.play(grid.fabric.mend())

        assert grid.ways() == brought_up(3, 3).ways()

    def test_the_others_are_never_kept_from_each_other_meanwhile(
        self, without_card_4
    ):
        grid = without_card_4
        for link in grid.links_of(4):
            grid.plug_in(*link)
        unreached = set()
        grid.when_written = lambda: unreached.update(grid.unreached())

        said = grid.play(grid.fabric.mend())

        assert unreached == pairs_with(4, 9)
        assert FabricMarked(ready=False) not in said


class TestBringingUpAGridWithOneLinkNotIn:
    def test_no_card_is_left_out_and_everything_goes_round_the_link(self):
        grid = Grid(3, 3, unplugged=[(0, 1)])

        left_out = grid.play(grid.fabric.bring_up(grid.ids, degraded=True))

        assert left_out == []
        assert grid.unreached() == set()

    def test_once_it_is_in_a_mend_has_everything_go_the_plain_way(self):
        grid = Grid(3, 3, unplugged=[(0, 1)])
        grid.play(grid.fabric.bring_up(grid.ids, degraded=True))
        grid.plug_in(0, 1)

        grid.play(grid.fabric.mend())

        assert grid.ways() == brought_up(3, 3).ways()


class TestAGridInTwoPieces:
    def test_each_piece_works_and_the_smaller_one_is_said_to_be_cut_off(self):
        grid = brought_up(3, 2)
        # Cards 4 and 5 are the last row.
        for link in [(0, 4), (2, 4), (1, 5), (3, 5)]:
            grid.unplug(*link)

        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert [event for event in said if isinstance(event, CardCutOff)] == [
            CardCutOff(4),
            CardCutOff(5),
        ]
        assert grid.way(4, 5) == [5]
        assert grid.way(0, 3) == [1, 3]
        assert grid.way(0, 4) is None


class TestWhatTheGridsFabricManagerSaysItSawAndDid:
    @pytest.mark.parametrize(
        ("event", "line"),
        [
            (
                LinkWentDown(2, 3, came_up_again=False, neighbour=5),
                "saw card 2's link to card 5 go down, on port 3",
            ),
            (
                LinkCameUp(2, 3, neighbour=5),
                "saw card 2's link to card 5 come up, on port 3",
            ),
            (
                LinkStayedDown(2, 3, neighbour=5),
                "saw card 2's link to card 5 stay down, on port 3",
            ),
            (
                LinkReset(2, 5, trained_again=True),
                "did reset the link between cards 2 and 5, and it trained "
                "again",
            ),
            (
                LinkReset(2, 5, trained_again=False),
                "did reset the link between cards 2 and 5, and it did not "
                "train again",
            ),
            (
                LinkKeptDown(2, 5),
                "did keep the link between cards 2 and 5 down, as the fabric "
                "manager holds it",
            ),
            (
                TableChanged(0, ((1, 2), (3, 3), (4, None))),
                "did write card 0's table: to card 1 through card 2, to card "
                "3 straight, no way to card 4",
            ),
            (
                TableChanged(0, tuple((to, to) for to in range(1, 12))),
                "did write card 0's table: to card 1 straight, to card 2 "
                "straight, to card 3 straight, to card 4 straight, to card 5 "
                "straight, to card 6 straight, to card 7 straight, to card 8 "
                "straight, and 3 more",
            ),
            (
                TableLost(4),
                "saw card 4 with an empty table: it was reset, and has lost "
                "its ID too",
            ),
            (CardCutOff(4), "saw card 4 cut off: no way leads to it"),
            (
                IdLeft(4, 0x4E),
                "did leave card 4's ID 0x4e to the program that has the card",
            ),
        ],
    )
    def test_each_event_says_itself_in_a_line(self, event, line):
        assert str(event) == line


class TestWithACardThatRefusesToBootAfterItsReset:
    def test_the_fabric_is_ready_for_the_others_going_round_it(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        grid.cards[4].is_refusing = True
        grid.reset(4)

        said = grid.play(grid.fabric.mend())

        assert said[-1] == FabricMarked(ready=True)
        assert [
            each.card for each in said if isinstance(each, CardDidNotBoot)
        ] == [4]
        assert grid.unreached() == pairs_with(4, 9)

    def test_whoever_wants_the_whole_grid_is_told_which_card_and_why(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        grid.cards[4].is_refusing = True
        grid.reset(4)

        with pytest.raises(sp.CardsDidNotBoot) as failure:
            grid.play(grid.fabric.mend_until_whole())

        assert list(failure.value.errors) == [4]
        assert failure.value.errors[4].boot_log == "loader: bad CRC"

    def test_the_others_do_not_wait_for_its_links(self, booted_by_its_host):
        grid = booted_by_its_host
        grid.cards[4].is_refusing = True
        grid.reset(4)
        before = grid.now

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert grid.now - before < A_LITTLE

    def test_the_fabric_is_ready_with_another_that_was_reset_and_booted(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        grid.cards[4].is_refusing = True
        grid.reset(4)
        grid.reset(0)

        said = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert CardBooted(0) in said
        assert CardCutOff(4) not in said
        assert said[-1] == FabricMarked(ready=True)

    def test_booted_since_by_a_program_it_is_waited_for_until_its_links_are_up(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        grid.cards[4].is_refusing = True
        grid.reset(4)
        grid.play(grid.fabric.mend())

        grid.cards[4].is_booted_by_another()
        grid.at(grid.now + sp.ms(1), lambda: grid.start(4))
        grid.play(grid.fabric.mend_until_whole())

        assert not grid.unreached()

    def test_once_its_image_is_mended_the_next_mend_brings_it_in(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        before = grid.ways()
        grid.cards[4].is_refusing = True
        grid.reset(4)
        grid.play(grid.fabric.mend())
        grid.cards[4].is_refusing = False

        grid.play(grid.fabric.mend_until_whole())

        assert grid.ways() == before


class TestWithACardThatIsNotTheManagersToBoot:
    def test_one_another_program_has_is_left_for_that_program_to_boot(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        grid.fabric.let_the_cards_go()
        grid.reset(4)

        grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert not grid.cards[4].is_running

    def test_one_it_holds_out_is_booted_only_once_it_is_let_in(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        for link in LINKS_OF_4:
            grid.play(grid.fabric.hold_down(*link))
        grid.play(grid.fabric.mend(timeout=A_LITTLE))
        grid.reset(4)

        held = grid.play(grid.fabric.mend(timeout=A_LITTLE))
        for link in LINKS_OF_4:
            grid.play(grid.fabric.let_up(*link))
        let_in = grid.play(grid.fabric.mend(timeout=A_LITTLE))

        assert CardBooted(4) not in held
        assert CardBooted(4) in let_in
        assert not grid.unreached()


class TestWithACardWhoseCpuStartsAgainByItself:
    def test_it_is_gone_round_and_booted_and_everything_goes_the_plain_way(
        self, booted_by_its_host
    ):
        grid = booted_by_its_host
        before = grid.ways()
        grid.bite(4)

        said = grid.play(grid.fabric.mend_until_whole())

        # It is reached no more before it is booted, which resets it.
        assert (
            said.index(CpuStartedAgain(4))
            < said.index(CardTakenOut(4))
            < said.index(CardBooted(4))
            < said.index(IdGiven(4, grid.ids[4]))
        )
        assert grid.ways() == before
        assert grid.play(grid.fabric.ready())

    def test_one_mend_brings_it_back(self, booted_by_its_host):
        grid = booted_by_its_host
        before = grid.ways()
        grid.bite(4)

        grid.play(grid.fabric.mend())

        assert grid.ways() == before


def brought_up(rows, columns, *, interrupts=False):
    """A grid of that size whose fabric is up."""
    grid = Grid(rows, columns, interrupts=interrupts)
    grid.play(grid.fabric.bring_up(grid.ids))
    return grid


def unplug_all_of(grid, card):
    """Every link of `card` is out."""
    for link in grid.links_of(card):
        grid.unplug(*link)


def pairs_with(card, cards):
    """Every pair of `cards` cards that `card` is one of, either way."""
    others = [other for other in range(cards) if other != card]
    return {(card, other) for other in others} | {
        (other, card) for other in others
    }
