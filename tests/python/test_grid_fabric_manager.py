"""🧵 The grid's fabric manager, against 🎭 fake forwarders and fake cards.

        column 0    1    2
    row 0   card 0  1    2       each joined to all of its row and column
    row 1   card 3  4    5

The manager is told only that the cards come row by row, three to a row.
Which port of a forwarder leads to which neighbour it has to find out, so
the fakes' ports are joined in no order a rule would give (`fake_grid`).
The manager's steps are played with no simulator, and a wait is a step of
the fakes' clock.
"""

import re

import pytest

import socpuppet as sp
from fake_grid import Grid


class TestBringingUpAGridOfTwoRowsOfThree:
    def test_each_card_has_the_id_it_was_to_be_given(self):
        grid = Grid(2, 3)

        grid.play(grid.fabric.bring_up(grid.ids))

        assert [card.accelerator_id for card in grid.cards] == grid.ids

    def test_a_card_of_the_same_row_or_column_is_one_link_away(self):
        grid = Grid(2, 3)

        grid.play(grid.fabric.bring_up(grid.ids))

        assert grid.way(0, 2) == [2]
        assert grid.way(0, 3) == [3]

    def test_the_way_to_another_row_and_column_is_along_the_row_first(self):
        grid = Grid(2, 3)

        grid.play(grid.fabric.bring_up(grid.ids))

        # Card 0 is in row 0 and card 5 in row 1, column 2: card 2 is in
        # card 0's row and card 5's column. Coming back, it is card 3.
        assert grid.way(0, 5) == [2, 5]
        assert grid.way(5, 0) == [3, 0]

    def test_it_waits_for_a_link_that_comes_up_late(self):
        grid = Grid(2, 3)
        grid.unplug(0, 2)
        grid.at(sp.ms(1), lambda: grid.plug_in(0, 2))

        grid.play(grid.fabric.bring_up(grid.ids))

        assert grid.now >= sp.ms(1)
        assert grid.way(0, 2) == [2]


class TestWhenAGridsFabricIsReady:
    def test_it_is_once_it_has_been_brought_up_and_not_before(self):
        grid = Grid(2, 3)

        before = grid.play(grid.fabric.ready())
        grid.play(grid.fabric.bring_up(grid.ids))

        assert not before
        assert grid.play(grid.fabric.ready())

    def test_every_cards_forwarder_says_so_and_none_did_before(self):
        grid = Grid(2, 3)

        before = grid.marked()
        grid.play(grid.fabric.bring_up(grid.ids))

        assert before == set()
        assert grid.marked() == set(range(6))

    def test_no_forwarder_says_so_before_the_last_card_has_its_table(self):
        grid = Grid(2, 3)
        marked_meanwhile = set()
        grid.when_written = lambda: marked_meanwhile.update(grid.marked())

        grid.play(grid.fabric.bring_up(grid.ids))

        assert marked_meanwhile == set()

    def test_no_forwarder_says_so_while_another_manager_brings_it_up_again(
        self,
    ):
        grid = Grid(2, 3)
        grid.play(grid.fabric.bring_up(grid.ids))
        another = sp.GridFabricManager(grid.forwarders, grid.cards, columns=3)
        marked_meanwhile = set()
        grid.when_written = lambda: marked_meanwhile.update(grid.marked())

        grid.play(another.bring_up([id_ + 0x100 for id_ in grid.ids]))

        assert marked_meanwhile == set()
        assert grid.marked() == set(range(6))


class TestAGridThatCannotBeBroughtUp:
    def test_a_link_that_stays_down_is_named_by_the_cards_at_its_ends(self):
        grid = Grid(2, 3)
        grid.unplug(0, 2)

        with pytest.raises(TimeoutError, match="card 0 to card 2"):
            grid.play(grid.fabric.bring_up(grid.ids))

    def test_of_more_links_down_than_a_person_would_read_it_says_how_many(self):
        grid = Grid(2, 3)
        for link in grid.links:
            grid.unplug(*link)

        with pytest.raises(TimeoutError) as failure:
            grid.play(grid.fabric.bring_up(grid.ids))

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
        grid = Grid(2, 3, told=2)

        with pytest.raises(ValueError, match=r"card 0, .* linked to card 3"):
            grid.play(grid.fabric.bring_up(grid.ids))

        assert all(card.accelerator_id is None for card in grid.cards)

    def test_a_row_that_is_not_full_is_refused(self):
        with pytest.raises(ValueError, match=r"6 cards .* rows of 4"):
            Grid(2, 3, told=4)

    def test_the_same_id_for_two_cards_is_refused(self):
        grid = Grid(2, 3)

        with pytest.raises(ValueError, match="cards 0 and 1"):
            grid.play(grid.fabric.bring_up([grid.ids[0], *grid.ids[:-1]]))
