"""🐧 The cards as a program in a Linux of their own reaches them: the driver.

In the QEMU guest that is the cards' host, Linux's driver for the card
(`drivers/accel/socpuppet`) has bound each card as a compute accelerator,
`/dev/accel/accel<n>`, and the scale-up switch's management function,
which has no driver, is reached through sysfs (docs/models/
card-linux-driver.md). Card n of the blade is the device numbered n. Two
parts reach them, one after the other, as on a real blade:

- **The operator**, before vLLM starts: `the_fabric_up` brings the fabric
  up and records it in a directory of its choosing
  (`socpuppet_vllm.fabric`).
- **Each of vLLM's workers**: `open_card` opens its rank's card alone,
  through its driver, and reads the IDs.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from socpuppet import accel
from socpuppet.accelerator_host import Card
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import FabricManager
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.user_space import UserSpaceHost
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import (
    FabricRecord,
    TheFabric,
    bring_up,
    recorded,
)

#: Where Linux puts a compute accelerator's device.
DEVICES = Path("/dev/accel")


def devices() -> list[Path]:
    """Every card's device, card 0's first: in the order of their numbers.

    🐧 Linux numbers the devices as their driver binds the cards, in the
    order of the cards on the PCI bus.
    """
    return sorted(
        DEVICES.glob("accel*"),
        key=lambda device: int(device.name.removeprefix("accel")),
    )


@contextlib.contextmanager
def the_fabric_up(
    directory: str | os.PathLike[str], ids: Sequence[int]
) -> Iterator[TheFabric]:
    """🧵 The operator's part: the fabric of every card the driver bound, up.

    The cards' IDs are `ids`, in the cards' order, and are recorded in
    `directory` for the workers. The cards are let go of, so that each
    worker can open its own; the switch is kept until the end, for its
    counters and to mend links with. Raises RuntimeError if Linux has not
    found the switch, or if a card's link did not come up.
    """
    host = UserSpaceHost()
    switches = functions(device=SWITCH_DEVICE_ID)
    if len(switches) != 1:
        raise RuntimeError(
            f"Linux found {len(switches)} of the scale-up switch's management "
            "functions on its PCI bus, and the fabric needs one. Is the "
            "simulation serving the switch too (scale_up=True)?"
        )
    with SysfsFunction(switches[0]) as switch:
        cards: list[Card] = []
        try:
            for device in devices():
                cards.append(accel.open_card(device))
            driver = host.open_switch(switch)
            manager = FabricManager(driver, cards)
            bring_up(host, manager, ids)
        finally:
            for card in cards:
                host.carry_out(card.close())
        with recorded(directory, ids) as record:
            yield TheFabric(host, driver, manager, record)


@contextlib.contextmanager
def open_card(
    directory: str | os.PathLike[str], rank: int
) -> Iterator[OpenCard]:
    """🧵 Card `rank`, opened through its driver, until the end.

    The operator recorded the fabric in `directory`. Raises
    FileNotFoundError if it has not brought the fabric up.
    """
    record = FabricRecord(directory)
    ids = record.standing().ids
    host = UserSpaceHost()
    card = accel.open_card(devices()[rank])
    card.fabric = record
    try:
        yield OpenCard(host, card, ids, record)
    finally:
        host.carry_out(card.close())
