"""🐧 A program in the vLLM guest: the plugin's operator brings a grid up.

    python3 /program --columns 4

The guest's init (tools/vllm_guest/init) runs it once the card's driver
has bound each card. The cards are a grid's, joined in rows and columns
with no switch (docs/grid.md), and come row by row, `--columns` to a row.
It plays the operator's part and then each worker's, as vLLM's plugin has
them (`socpuppet_vllm.accel`), without vLLM:

- **the operator** brings the fabric up with the grid's fabric manager,
  each card through its driver and each card's forwarder through sysfs,
  and records it (`the_grid_up`);
- **a worker**, for each rank in turn, opens its card through the driver
  (`open_card`), and asks whether the fabric is ready: the record and the
  card's own forwarder's mark must both say so.

Before either, it writes a record about a fabric nobody has made, which a
worker's card must not take for one:

    guest: grid: a record alone: 0 of 16 workers' cards find the fabric ready
    guest: grid: the record: 16 cards, 4 to a row, ready
    guest: grid: brought up: 16 of 16 workers' cards find the fabric ready
    guest: grid: each worker's card is told: 4 to a row
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from socpuppet_vllm.accel import devices, open_card, the_grid_up
from socpuppet_vllm.fabric import FabricRecord, recorded

#: Where the operator records the fabric, for the workers.
RECORD = Path("/run/socpuppet")
#: The first accelerator ID the operator gives: the cards' are this and
#: the next, in their order.
FIRST_ID = 0x10


def say(line: str) -> None:
    """Say a line of the program's on the guest's console."""
    print(f"guest: grid: {line}", flush=True)


def what_the_workers_find(ranks: int) -> tuple[int, set[int | None]]:
    """What each rank's worker finds, its card opened as vLLM's does.

    Returns how many find the fabric ready, and how many cards to a row
    they are told.
    """
    ready = 0
    told = set()
    for rank in range(ranks):
        with open_card(RECORD, rank) as opened:
            fabric = opened.card.fabric
            assert fabric is not None, "open_card gives the card its fabric"
            ready += opened.host.carry_out(fabric.ready())
            told.add(opened.columns)
    return ready, told


def main(arguments: Sequence[str]) -> None:
    """Bring the grid up as the operator, and ask as each worker."""
    parser = argparse.ArgumentParser(prog="bring_up_a_grid_by_the_plugin.py")
    parser.add_argument("--columns", type=int, required=True)
    given = parser.parse_args(arguments)
    RECORD.mkdir(parents=True, exist_ok=True)
    cards = len(devices())
    ids = [FIRST_ID + rank for rank in range(cards)]
    with recorded(RECORD, ids, columns=given.columns):
        ready, _ = what_the_workers_find(cards)
        say(
            f"a record alone: {ready} of {cards} workers' cards find the "
            "fabric ready"
        )
    with the_grid_up(RECORD, ids, columns=given.columns):
        standing = FabricRecord(RECORD).standing()
        say(
            f"the record: {len(standing.ids)} cards, {standing.columns} to a "
            "row, " + ("ready" if standing.ready else "not ready")
        )
        ready, told = what_the_workers_find(cards)
        say(
            f"brought up: {ready} of {cards} workers' cards find the fabric "
            "ready"
        )
        say(
            "each worker's card is told: "
            + ", ".join(f"{columns} to a row" for columns in told)
        )


if __name__ == "__main__":
    main(sys.argv[1:])
