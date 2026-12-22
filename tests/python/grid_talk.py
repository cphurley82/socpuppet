"""What a grid's head node says on its console, read for the tests.

The board, `socpuppet.boards.grid`, has it say what crossed each link and
then `done`, whatever its script was. Unless it was given another, the
script has every chip read a word of every other's memory and write one
there, and says how many pairs that reached.

🎓 From those counters alone a test can tell which way everything went. An
access from one chip to another crosses a link of its own row first, and
then, if the other is in another row, a link of a column. So of a grid of
R rows and C columns:

- a **row's link** carries, one way, what its chip has for the far chip
  and for the R - 1 others of the far chip's column: R pairs' accesses,
  none of them forwarded, since a row's link is always the first;
- a **column's link** carries what its chip has for the far chip, and what
  the C - 1 others of its chip's row have for it, which its chip only
  forwards: C pairs' accesses, C - 1 of them forwarded.

Were any access to go another way, or by three links, some link would have
carried more than that and another less.
"""

import re
from typing import NamedTuple

from socpuppet.boards.accelerator_card import card_name

#: What a chip does to another: it reads a word of its memory, and writes one.
ACCESSES_A_PAIR = 2
BYTES_AN_ACCESS = 4
_SENT = re.compile(
    r"sent (?P<chip>\w+) to (?P<neighbour>\w+): (?P<accesses>\d+) accesses, "
    r"(?P<bytes>\d+) bytes, of which forwarded (?P<forwarded>\d+) accesses, "
    r"(?P<forwarded_bytes>\d+) bytes"
)


class Sent(NamedTuple):
    """What one chip sent one neighbour, as the head node says it."""

    accesses: int
    bytes: int
    forwarded: int
    forwarded_bytes: int


def the_head_node_said(transcript):
    """What the head node's console has said, line by line."""
    return [line.text for line in transcript.lines if line.who == "head"]


def the_head_node_is_done(transcript):
    """Whether the head node has said its last line."""
    return "done" in the_head_node_said(transcript)


def what_was_sent(said):
    """What each chip sent each neighbour, by the two's names."""
    found = [_SENT.fullmatch(line) for line in said if line.startswith("sent")]
    return {
        (each["chip"], each["neighbour"]): Sent(
            *(int(each[field]) for field in Sent._fields)
        )
        for each in found
    }


def what_was_reached(said):
    """How many pairs were, and any that was not, as the head node says it."""
    return [line for line in said if line.startswith(("reached", "wrong"))]


def every_pair(rows, columns):
    """What it says if each chip read and wrote every other's word right."""
    chips = rows * columns
    pairs = chips * (chips - 1)
    return [f"reached {pairs} of {pairs} pairs"]


def by_the_rule(rows, columns):
    """What every chip sends each neighbour, once each has reached every
    other, if everything goes along the row first and then the column."""

    def sent(pairs, forwarded):
        accesses, passed_on = (
            each * ACCESSES_A_PAIR for each in (pairs, forwarded)
        )
        return Sent(
            accesses,
            accesses * BYTES_AN_ACCESS,
            passed_on,
            passed_on * BYTES_AN_ACCESS,
        )

    on_a_row, on_a_column = sent(rows, 0), sent(columns, columns - 1)
    chips = range(rows * columns)
    return {
        (card_name(one), card_name(other)): on_a_row
        if one // columns == other // columns
        else on_a_column
        for one in chips
        for other in chips
        if one != other
        and (
            one // columns == other // columns
            or one % columns == other % columns
        )
    }
