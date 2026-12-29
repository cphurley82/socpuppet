"""🐧 A program in the QEMU guest that brings a blade up beside a card's user.

The guest's init (tools/guest/init) runs it with two cards of two data
channels each, joined by a switch. A user of the second card, spam, has a run
under way before there is a fabric. The runtime's `sp.FabricManager` has the
rest of the channels, and brings the fabric up as bring_up_the_blade.py's does:
it asks each card who it is, and gives it its ID, which the card's driver
(drivers/accel/socpuppet) sends for it (docs/models/card-linux-driver.md).
Then the two cards add up a tensor together. It says how each went:

    guest: shared blade: beside spam's run: waits for it, then ready
"""

import threading
import time

from bring_up_the_blade import all_reduced, the_blade_opened
from drive_the_cards import X, Y, matrices
from drive_the_cards_by_their_driver import DEVICES
from share_a_card import SOON, UNDER_WAY, verdict
from stop_and_reset_a_card import waiting_for_nobody

from socpuppet.accel import open_card
from socpuppet.accelerator_host import status_name
from socpuppet.errors import AcceleratorError
from socpuppet.fabric_manager import FabricManager
from socpuppet.user_space import UserSpaceHost


def say(scene: str, what: str) -> None:
    """Say on the guest's console how a scene went."""
    print(f"guest: shared blade: {scene}: {what}", flush=True)


def main() -> None:
    """Bring the fabric up with spam's run in the way, and see to both."""
    host, spams_host = UserSpaceHost(), UserSpaceHost()
    with the_blade_opened(host) as (cards, switch, ids):
        spam = open_card(DEVICES / "accel1")
        waits = spams_host.carry_out(spam.load(waiting_for_nobody()))
        multiplies = spams_host.carry_out(spam.load(matrices().image()))
        run = spams_host.carry_out(spam.execute(waits, bytes(16), 16))
        job = spams_host.carry_out(spam.execute(multiplies, X, len(Y)))

        manager = FabricManager(switch, cards, interrupt=host.interrupt)
        up = threading.Thread(
            target=lambda: host.carry_out(manager.bring_up(ids))
        )
        up.start()
        time.sleep(UNDER_WAY)
        waited = up.is_alive()
        spams_host.carry_out(spam.abort(run))
        try:
            spams_host.carry_out(spam.wait(run))
            ended = "OK"
        except AcceleratorError as error:
            ended = status_name(error.status)
        answer = spams_host.carry_out(spam.wait(job))
        up.join(SOON)
        ready = not up.is_alive() and host.carry_out(manager.ready())
        say(
            "beside spam's run",
            f"{'waits for it' if waited else 'does not wait'}, "
            f"then {'ready' if ready else 'not ready'}",
        )
        again = spams_host.carry_out(spam.run(multiplies, X, len(Y)))
        say(
            "spam's",
            f"run ends {ended} as spam has it, the job behind it "
            f"{verdict(answer, Y)}, the same program again {verdict(again, Y)}",
        )
        known = [
            host.carry_out(card.identify()).accelerator_id for card in cards
        ]
        say("the cards", "IDs as given" if known == ids else f"IDs {known}")
        # A card has one window for what its programs export: spam's was that
        # of the program that waited.
        spams_host.carry_out(spam.unload(waits))
        right = all_reduced(host, cards, ids)
        say("their all-reduce", "right" if right else "wrong")
        spams_host.carry_out(spam.close())


if __name__ == "__main__":
    main()
    print("guest: shared blade: the end", flush=True)
