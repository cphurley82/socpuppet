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

With a model for its script (`socpuppet.boards.grid_model`), it says the
letters its chips answered the prompt with first, `tokens ...`; and by rows
and then columns each chip sent each neighbour the same, `EACH_WAY`.
"""

import re
from typing import NamedTuple

import socpuppet as sp
from socpuppet import transformer
from socpuppet.accelerator_messages import WORD
from socpuppet.boards.accelerator_card import card_name
from socpuppet.transformer import TOKENS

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


#: How long a grid's run may take, of the head node's simulated time, before
#: it is called stuck: its clock runs on while it waits for another process.
A_GRID_IS_STUCK = sp.ms(60_000)
#: Every block of every layer of the model ends in an all-reduce, for each
#: token.
ALL_REDUCES = TOKENS * transformer.LAYERS * 2
#: What a chip sends another in one: its part, and an atomic on a word.
PART = transformer.CONTEXT * transformer.WIDTH * 4 + WORD.size
ACCESSES_A_PART = 2
#: What a chip sends each neighbour for the model's whole answer, by rows
#: and then columns: each part, and nothing for another chip.
EACH_WAY = Sent(
    accesses=ALL_REDUCES * ACCESSES_A_PART,
    bytes=ALL_REDUCES * PART,
    forwarded=0,
    forwarded_bytes=0,
)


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


def the_answer(said):
    """The letters the chips answered with, as the head node says them."""
    return [
        line.removeprefix("tokens ")
        for line in said
        if line.startswith("tokens ")
    ]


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


# ---- What it says in the scenarios of socpuppet.grid_scenarios.

#: What the manager says it wrote in the first chip's table, of a grid of 2
#: rows of 3, once the link of the first two chips is down.
THE_DETOUR_OF_2_BY_3 = (
    "did write card 0's table: to card 1 through card 2, "
    "to card 4 through card 3"
)


def how_the_pairs_did(said):
    """What it says of every pair, each time the chips tried them."""
    return [line for line in said if " pairs, and card sent card1 " in line]


def how_they_do_with_a_link_down(rows, columns):
    """What that is, if every pair was reached every time, and the link was
    used as the rule has it but for when the manager held it down."""
    [reached] = every_pair(rows, columns)
    plain = by_the_rule(rows, columns)[card_name(0), card_name(1)].accesses
    return [
        f"{when}: {reached}, and card sent card1 {accesses} accesses"
        for when, accesses in (
            ("brought up", plain),
            ("mended", plain),
            ("held down", 0),
            ("let up", plain),
        )
    ]


#: What the manager says as it brings in the chip that was reset, or late.
GIVEN_ITS_ID = "did give card 1 its ID 0x101"
#: When the chips try each other in the scenario of a chip that is reset, and
#: in that of one that is late.
RESET = ("brought up", "without card1", "brought back")
LATE = ("without card1", "brought in")


def how_they_do_without_a_chip(rows, columns, whens):
    """What it says of every pair at each of `whens`, if every pair was
    reached, but for those of the second chip while it was away, and then
    nothing went by its link to the first."""
    [reached] = every_pair(rows, columns)
    plain = by_the_rule(rows, columns)[card_name(0), card_name(1)].accesses
    others = rows * columns - 1
    pairs = others * (others - 1)
    return [
        f"{when}: reached {pairs} of {pairs} pairs, and card sent card1 0 "
        "accesses"
        if when == "without card1"
        else f"{when}: {reached}, and card sent card1 {plain} accesses"
        for when in whens
    ]
