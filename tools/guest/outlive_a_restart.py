"""🐧 A program in the QEMU guest whose card's CPU starts again unasked.

A watchdog that bites a card's CPU has it start again from its ROM, with
nobody on the host having asked. The card's driver
(drivers/accel/socpuppet) hears of it by the card's interrupt and boots the
card again, from its files (docs/models/card-linux-driver.md). The guest's
init (tools/guest/init) runs this once the driver has bound the card, as
accel0. It leaves a run waiting on the card, has the card's CPU start
again, and says how the run and the next job went, and what the kernel's
log says of it:

    guest: restart: the run lost; the next job right
    guest: restart: the kernel's log: the card started again by itself, ...

⚠️ It is the board that has the CPU start again, when a program aborts a
run of the ID `RESTARTS` (tests/python/test_qemu_guest_boots_cards.py).
"""

import subprocess

from drive_the_cards_by_their_driver import function_of
from stop_and_reset_a_card import DEVICE, HOST, the_next_job, waiting_for_nobody

from socpuppet.accel import open_card
from socpuppet.errors import CardWasReset

#: The ID of a run that nobody asked for. To abort it is to ask the board
#: to have the card's CPU start again. An abort is for the runs before it
#: too, and IDs wrap round: this one is half way round behind the first, so
#: the card has none to stop.
RESTARTS = 0x9EED_0001


def main() -> None:
    """Outlive the card's restart, and say how it went."""
    card = open_card(DEVICE)
    try:
        handle = HOST.carry_out(card.load(waiting_for_nobody()))
        job = HOST.carry_out(card.execute(handle, bytes(16), 16))
        HOST.carry_out(card.abort(job._replace(id=RESTARTS)))
        try:
            HOST.carry_out(card.wait(job))
            run = "the run finished"
        except CardWasReset:
            run = "the run lost"
        print(
            f"guest: restart: {run}; the next job {the_next_job(card)}",
            flush=True,
        )
    finally:
        HOST.carry_out(card.close())
    said = subprocess.run(["dmesg"], capture_output=True, text=True, check=True)
    of_the_card = f"socpuppet_accel {function_of('accel0')}: "
    for line in said.stdout.splitlines():
        if of_the_card in line:
            print(
                f"guest: restart: the kernel's log: "
                f"{line.partition(of_the_card)[2]}",
                flush=True,
            )


if __name__ == "__main__":
    main()
