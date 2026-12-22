"""🧵 Which way everything goes on a grid of cards, whatever is down.

A grid's cards are in rows and columns, each linked to every other of its
row and of its column, and each has a table: which of its neighbours what
is for each other card goes to next (docs/grid.md). This is how the tables
are worked out, with nothing of how they are written.

One rule makes them all. **Take the shortest way there is. Of ways as short
as each other, go along the row before the column, and then by the card
that comes first.** With every link up that is *dimension-order routing*,
along the row and then the column. With one down it is the detour:

- to a card of another row and column, down the column first and then along
  the row, if the row's link or the one after it is down;
- to a card of the same row or column whose own link is down, by two links
  through the first other card of that row or column;
- to that card in a row or a column of only two, by three links, round
  through the row or column beside it.

💡 Each card's next is one link nearer to where the access is going, so
tables made by the rule never send anything round in a ring.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import NamedTuple

#: A link of the grid: the two cards it joins, the lower first.
type Link = tuple[int, int]
#: A card's table: the neighbour that what is for each other card goes to
#: next. A card no way leads to is not in it.
type Table = dict[int, int]


def link_between(one: int, other: int) -> Link:
    """The link that joins two cards, whichever of them is named first."""
    return (min(one, other), max(one, other))


class GridShape(NamedTuple):
    """How many cards a grid has, and how many of them are in a row.

    A card is known by its place, from 0, row by row.
    """

    cards: int
    columns: int

    def row(self, card: int) -> int:
        """Which row `card` is in."""
        return card // self.columns

    def column(self, card: int) -> int:
        """Which column `card` is in."""
        return card % self.columns

    def row_of(self, card: int) -> range:
        """The cards of `card`'s row, itself among them, left to right."""
        first = self.row(card) * self.columns
        return range(first, first + self.columns)

    def column_of(self, card: int) -> range:
        """The cards of `card`'s column, itself among them, from the top."""
        return range(self.column(card), self.cards, self.columns)

    def neighbours(self, card: int) -> list[int]:
        """The cards `card` is linked to: its row's, and then its column's."""
        return [
            other
            for other in (*self.row_of(card), *self.column_of(card))
            if other != card
        ]

    def links(self) -> list[Link]:
        """Every link of the grid."""
        return [
            (card, neighbour)
            for card in range(self.cards)
            for neighbour in self.neighbours(card)
            if card < neighbour
        ]


def tables(shape: GridShape, up: Collection[Link]) -> list[Table]:
    """Each card's table, by the rule, over the links that are `up`."""
    # In the order the rule prefers them: the row's cards first.
    linked = [
        [
            neighbour
            for neighbour in shape.neighbours(card)
            if link_between(card, neighbour) in up
        ]
        for card in range(shape.cards)
    ]
    made: list[Table] = [{} for _ in range(shape.cards)]
    for to in range(shape.cards):
        away = _distances(to, linked)
        for card, links in away.items():
            if card != to:
                made[card][to] = next(
                    neighbour
                    for neighbour in linked[card]
                    if away.get(neighbour) == links - 1
                )
    return made


def main_piece(made: Sequence[Table], cards: Collection[int]) -> frozenset[int]:
    """The biggest piece the grid is in, of the pieces `cards` are in.

    `made` is every card's table. A grid is in one piece until so many links
    are down that some card cannot reach another. Of pieces as big, it is
    the one with the first card.
    """
    # A card's table has every card it can reach but itself.
    pieces = [frozenset({card, *made[card]}) for card in cards]
    return max(
        pieces,
        key=lambda piece: (len(piece), -min(piece)),
        default=frozenset(),
    )


def links_away(made: Sequence[Table], card: int, to: int) -> int:
    """How many links `card` is from `to`, by every card's table.

    Of a card no way leads to, 0: there is none to cross.
    """
    crossed = 0
    while (neighbour := made[card].get(to)) is not None:
        card = neighbour
        crossed += 1
    return crossed


def _distances(to: int, linked: list[list[int]]) -> dict[int, int]:
    """How many links each card that can reach `to` is from it, at best."""
    away = {to: 0}
    reached = [to]
    for card in reached:
        for neighbour in linked[card]:
            if neighbour not in away:
                away[neighbour] = away[card] + 1
                reached.append(neighbour)
    return away
