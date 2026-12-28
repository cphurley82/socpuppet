"""🐧 A program in the QEMU guest that loses a card with no flash, and goes on.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. The cards have no flash, so
the driver boots them, from two files in /lib/firmware/socpuppet. They are
the blade's, with their switch, or, if Linux was booted with
`GRID_COLUMNS`, a grid's, as bring_up_the_grid.py has them.

First it plays the scenario Linux was booted with, as mend_the_blade.py or
mend_the_grid.py does. Then it opens the cards again, brings their fabric
up, damages the firmware's file, and resets a card behind the driver's
back. The driver cannot boot the card, the fabric manager leaves it out,
and it is named, with what it said. Every other card reads and writes every
other's memory; and once the file is mended, so does every card:

    guest: no flash: card 2 left out: CardBootRefused: firmware BAD_CRC
    guest: no flash: card 2's last words: loader: ... bad CRC: ...
    guest: no flash: without it: 0 of 6 pairs do not reach
    guest: no flash: with its file mended: 0 of 12 pairs do not reach
"""

import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import mend_the_blade
import mend_the_grid
from boot_a_card import FIRMWARE, damaged, what_failed
from bring_up_the_blade import FIRST_ID, the_blade_opened
from bring_up_the_grid import the_forwarders_opened
from drive_the_cards_by_their_driver import (
    the_cards_opened,
    the_cards_registers,
    the_links_interrupts_taken,
)

from socpuppet.accelerator_host import Card, reset_through_its_register
from socpuppet.boards.grid import load_every_pair, pairs_that_do_not_reach
from socpuppet.errors import CardsDidNotBoot
from socpuppet.fabric_manager import FabricManager
from socpuppet.grid_fabric_manager import GridFabricManager
from socpuppet.user_space import UserSpaceHost

#: How many of the cards are in a row, if they are a grid's, or 0.
COLUMNS = int(os.environ.get("GRID_COLUMNS", "0"))
#: The card reset with its firmware's file damaged. ⚠️ On a grid it is not
#: the one the scenario resets, which is card 1.
LOST = 2


def say(what: str) -> None:
    """Say on the guest's console what was seen."""
    print(f"guest: no flash: {what}", flush=True)


@contextmanager
def the_fabric_opened(
    host: UserSpaceHost,
) -> Iterator[tuple[list[Card], FabricManager | GridFabricManager, list[int]]]:
    """The cards, opened, their fabric's manager, and an ID for each card.

    The fabric is not yet up.
    """
    if not COLUMNS:
        with the_blade_opened(host) as (cards, switch, ids):
            manager = FabricManager(switch, cards, interrupt=host.interrupt)
            yield cards, manager, ids
        return
    with (
        the_cards_opened(host) as cards,
        the_forwarders_opened(host) as forwarders,
        the_links_interrupts_taken(host),
    ):
        grid = GridFabricManager(
            forwarders, cards, columns=COLUMNS, interrupt=host.interrupt
        )
        yield cards, grid, [FIRST_ID + rank for rank in range(len(cards))]


def say_how_the_pairs_did(
    host: UserSpaceHost, cards: Sequence[Card], ids: Sequence[int], when: str
) -> None:
    """Have each of `cards` reach every other, and say how many do not.

    The programs are unloaded after: this is done twice, and a card has no
    room for a second round's beside the first's.
    """
    loaded = host.carry_out(load_every_pair(cards, ids))
    wrong = host.carry_out(pairs_that_do_not_reach(cards, ids, loaded))
    for handles in loaded:
        for card, handle in zip(cards, handles, strict=True):
            host.carry_out(card.unload(handle))
    pairs = len(cards) * (len(cards) - 1)
    say(f"{when}: {len(wrong)} of {pairs} pairs do not reach")


def lose_a_cards_firmware() -> None:
    """Have a card reset with its firmware's file damaged, and then mended."""
    host = UserSpaceHost()
    with (
        the_fabric_opened(host) as (cards, fabric, ids),
        the_cards_registers(host) as registers,
    ):
        host.carry_out(fabric.bring_up(ids))
        with damaged(FIRMWARE):
            host.carry_out(reset_through_its_register(registers[LOST]))
            try:
                host.carry_out(fabric.mend_until_whole())
            except CardsDidNotBoot as failure:
                say_who_was_left_out(failure)
            others = [number for number in range(len(cards)) if number != LOST]
            say_how_the_pairs_did(
                host,
                [cards[number] for number in others],
                [ids[number] for number in others],
                "without it",
            )
        host.carry_out(fabric.mend_until_whole())
        say_how_the_pairs_did(host, cards, ids, "with its file mended")


def say_who_was_left_out(failure: CardsDidNotBoot) -> None:
    """Say of each card that did not boot why, and what it said last."""
    for number, error in failure.errors.items():
        say(f"card {number} left out: {what_failed(error)}")
        last_words = error.boot_log.splitlines()[-1]
        say(f"card {number}'s last words: {last_words}")


def main() -> None:
    """Play the scenario, and then lose a card for a while."""
    (mend_the_grid if COLUMNS else mend_the_blade).main()
    lose_a_cards_firmware()


if __name__ == "__main__":
    main()
