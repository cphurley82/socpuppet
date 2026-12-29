"""How long the watchdog of a card's real firmware waits to be fed.

The firmware's own header says, and this reads it there, so that a test which
waits longer goes on doing so whatever the firmware is changed to.
"""

import pathlib
import re

import pytest

import socpuppet as sp

HEADER = pathlib.Path(__file__).parents[2] / "firmware/accelerator/src/card.h"


def watchdog_waits():
    """How long it waits, or skips the test if the header is not here."""
    if not HEADER.exists():
        pytest.skip(
            "The firmware's sources are not here: these tests are being run "
            "away from the source tree, against an installed socpuppet."
        )
    [milliseconds] = re.findall(
        r"^#define WATCHDOG_WAITS_MS (\d+)$", HEADER.read_text(), re.MULTILINE
    )
    return sp.ms(int(milliseconds))


def longer_than_the_watchdog_waits():
    """Long enough for a bite, and for the card to have started again."""
    return 3 * watchdog_waits()
