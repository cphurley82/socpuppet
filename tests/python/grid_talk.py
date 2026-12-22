"""What a grid's head node says on its console, read for the tests.

The board, `socpuppet.boards.grid`, has it say what crossed each link and
then `done`, whatever its script was.
"""

import re
from typing import NamedTuple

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
