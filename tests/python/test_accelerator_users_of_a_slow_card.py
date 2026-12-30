"""🧵 Users of a card that is slow to hear them.

The card is slow_card.py's: while one user's run goes on, its firmware opens
no other's channel and lets go of none. The runtime waits for it, but not for
ever. What users can count on with a card that hears them is
test_accelerator_users.py's.
"""

import pytest

import socpuppet as sp
from card_programs import waiting_for_nobody
from slow_card import slow_firmware
from socpuppet.boards.accelerator import accelerator, bring_up_the_card

pytestmark = pytest.mark.platform

#: Longer than the card takes to start a run it is sent.
LONG_ENOUGH = sp.ms(1)


def test_opening_and_closing_a_channel_time_out_and_can_be_tried_again():
    returned = []

    def host():
        card = yield from bring_up_the_card()
        spam = yield from card.open_channel()
        waits = yield from card.load(waiting_for_nobody())
        job = yield from card.execute(waits, bytes(16), 16)
        yield sp.wait(LONG_ENOUGH)
        with pytest.raises(TimeoutError, match="ask again"):
            yield from card.open_channel()
        with pytest.raises(TimeoutError, match="close the channel again"):
            yield from spam.close()
        yield from card.abort(job)
        with pytest.raises(sp.AcceleratorError):
            yield from card.wait(job)
        yield from spam.close()
        # Neither has cost the card a channel: it has two to give.
        yield from card.open_channel()
        yield from card.open_channel()
        returned.append("the end")

    board = accelerator(host=host, firmware=slow_firmware().script, channels=2)
    board.platform.build()
    # The runtime waits a second for each of the two.
    board.platform.run_until(lambda: bool(returned), timeout=sp.s(5))

    assert returned == ["the end"]
