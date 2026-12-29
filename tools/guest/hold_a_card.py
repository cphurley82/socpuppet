"""🐧 eggs, a program in the QEMU guest that takes a card and never lets go.

It opens the card's device as any program does, and starts a run on it that
never ends: the run waits for a word that nobody writes. Then it sleeps,
until somebody stops it. look_at_the_users.py is who does.
"""

import signal
from pathlib import Path

from console_session import say
from stop_and_reset_a_card import DEVICE, HOST, waiting_for_nobody

from socpuppet.accel import open_card

#: The file that is there once the run is under way.
HOLDS = Path("/eggs_has_a_run")


def main() -> None:
    """Take a channel of the card, and keep it."""
    card = open_card(DEVICE)
    handle = HOST.carry_out(card.load(waiting_for_nobody()))
    HOST.carry_out(card.execute(handle, bytes(16), 16))
    say("eggs: I have a run on the card, and it never ends.")
    HOLDS.touch()
    signal.pause()


if __name__ == "__main__":
    main()
