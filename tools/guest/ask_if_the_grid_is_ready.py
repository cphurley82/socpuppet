"""🐧 A program in the QEMU guest that asks whether the grid's fabric is up.

It did not bring the fabric up and has no card open, as one of a serving
program's workers has not. It reads the mark the fabric manager left in each
card's forwarder (docs/models/scale-up-forwarder.md), and says how many are
set. tools/guest/bring_up_the_grid.py runs it.
"""

from bring_up_the_grid import the_forwarders_opened

from socpuppet.grid_fabric_manager import cards_ready
from socpuppet.user_space import UserSpaceHost


def main() -> None:
    """Read every card's mark, and say how many say ready."""
    host = UserSpaceHost()
    with the_forwarders_opened(host) as forwarders:
        ready = host.carry_out(cards_ready(forwarders))
    print(f"another program finds ready: {sum(ready)} of {len(ready)} cards")


if __name__ == "__main__":
    main()
