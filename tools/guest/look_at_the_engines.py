"""🐧 A program in the QEMU guest that shows two programs at once on one card.

The card has two engines, and three users, called spam, eggs and ham, each with
a file of its own on the card's device. The guest's init (tools/guest/init) runs
this as a session at Python's prompt, each line shown and then run, as typed.

`examples/card_engines_linux.py` boots the guest that runs it, and
docs/models/card-linux-driver.md has what it says.
"""

import struct

from console_session import Python
from look_at_the_users import adds_one
from stop_and_reset_a_card import DEVICE, waiting_for_nobody

from socpuppet.accel import open_card
from socpuppet.errors import NoEngine
from socpuppet.user_space import UserSpaceHost

#: Python's prompt, with what its lines start with.
python = Python(
    {
        "adds_one": adds_one().image(),
        "do": UserSpaceHost().carry_out,
        "half": struct.pack("<f", 0.5),
        "open_card": open_card,
        "struct": struct,
        "waits": waiting_for_nobody(),
    }
)


def main() -> None:
    """Give two users an engine each, and a third one that was given back."""
    python(f'card = open_card("{DEVICE}")')
    python("spam, eggs, ham = [do(card.open_channel()) for user in range(3)]")
    python("spams = do(spam.activate(do(spam.load(waits))))")
    python("eggss = do(eggs.activate(do(eggs.load(adds_one))))")
    python("spams.engines, eggss.engines")
    python("job = do(spam.execute(spams, bytes(16), 16))")
    python('struct.unpack("<f", do(eggs.run(eggss, half, 4)))')
    python("do(spam.finished(job))")
    python("hams = do(ham.load(adds_one))")
    python("do(ham.activate(hams))", raises=NoEngine)
    python("do(spam.close())")
    python("do(ham.activate(hams)).engines")


if __name__ == "__main__":
    main()
