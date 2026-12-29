"""🐧 The cards as a program in a Linux of their own reaches them: the driver.

In the QEMU guest that is the cards' host, Linux's driver for the card
(`drivers/accel/socpuppet`) has bound each card as a compute accelerator,
`/dev/accel/accel<n>`, and the registers of the scale-up switch's
management function are reached through sysfs (docs/models/
card-linux-driver.md). Its interrupt, and that of a grid's forwarders, says
that a link has changed: the driver takes it and wakes the operator
(`socpuppet.link_interrupts`). Card n of the blade is the device numbered n.
Two parts reach them, as on a real blade:

- **The operator**, before vLLM starts: `the_fabric_up` brings a blade's
  fabric up, or `the_grid_up` a grid's, and records it in a directory of
  its choosing (`socpuppet_vllm.fabric`). Cards with data channels to spare it
  keeps beside the workers, and any others it lets go for them.
- **Each of vLLM's workers**: `open_card` opens its rank's card alone,
  through its driver, and reads the IDs.

A grid has no switch: each card's forwarder is in the card's own BAR0,
which the driver has and has no use for, so it too is reached through
sysfs, beside the driver and whichever program has the card open
(docs/grid.md). 💡 So a grid's operator keeps every forwarder while the
workers have the cards, and tends the fabric with them
(`socpuppet_vllm.fabric.TheGridUp`), which over vfio-user it cannot.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from socpuppet import accel
from socpuppet.accelerator_host import Card
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import FabricManager, MappedFabricRegisters
from socpuppet.grid_fabric_manager import GridFabricManager, forwarder_of
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.user_space import UserSpaceHost
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import (
    FabricRecord,
    OnAGrid,
    TheFabric,
    TheGridUp,
    bring_up,
    recorded,
)

#: Where Linux puts a compute accelerator's device.
DEVICES = Path("/dev/accel")
#: How many data channels a card needs for the operator to keep it: one of its
#: own, and one for the card's worker.
_TO_SHARE = 2
#: Where sysfs says which PCI function each of those devices is.
ACCEL_CLASS = Path("/sys/class/accel")


def devices() -> list[Path]:
    """Every card's device, card 0's first: in the order of their numbers.

    🐧 Linux numbers the devices as their driver binds the cards, in the
    order of the cards on the PCI bus.
    """
    return sorted(
        DEVICES.glob("accel*"),
        key=lambda device: int(device.name.removeprefix("accel")),
    )


def function_of(device: Path) -> str:
    """The PCI function the card whose device is `device` is: its address."""
    return (ACCEL_CLASS / device.name / "device").resolve().name


@contextlib.contextmanager
def _forwarder_through_sysfs(
    host: UserSpaceHost, device: Path
) -> Iterator[MappedFabricRegisters]:
    """The forwarder of the card whose device is `device`, until the end.

    The card's BAR0 is mapped through sysfs for it. ⚠️ Linux lets root do
    so beside the card's driver only if it was built without
    CONFIG_IO_STRICT_DEVMEM. Raises LookupError for a card with no
    forwarder, which is no card of a grid.
    """
    with SysfsFunction(function_of(device)) as function:
        yield host.carry_out(forwarder_of(host.place(function)))


def _open_the_cards(
    host: UserSpaceHost, opened: contextlib.ExitStack
) -> tuple[list[Card], bool]:
    """Every card the driver bound, open until `opened` is closed.

    And whether each has a data channel to spare for its worker, so that the
    operator can keep them all.
    """
    drivers = []
    cards = []
    for device in devices():
        driver = accel.AccelCardDriver(device)
        card = Card(driver)
        opened.callback(host.carry_out, card.close())
        host.carry_out(driver.enable())
        drivers.append(driver)
        cards.append(card)
    return cards, all(driver.data_channels >= _TO_SHARE for driver in drivers)


@contextlib.contextmanager
def the_fabric_up(
    directory: str | os.PathLike[str], ids: Sequence[int]
) -> Iterator[TheFabric]:
    """🧵 The operator's part: the fabric of every card the driver bound, up.

    The cards' IDs are `ids`, in the cards' order, and are recorded in
    `directory` for the workers. The switch is kept until the end, for its
    counters and to mend links with. So are the cards, if each has a data
    channel for the operator and one more for its worker, and then the
    operator gives a card that was reset its ID again. Otherwise every card
    is let go of, so that each worker can open its own. Raises RuntimeError if
    Linux has not found the switch, or if a card's link did not come up.
    """
    host = UserSpaceHost()
    switches = functions(device=SWITCH_DEVICE_ID)
    if len(switches) != 1:
        raise RuntimeError(
            f"Linux found {len(switches)} of the scale-up switch's management "
            "functions on its PCI bus, and the fabric needs one. Is the "
            "simulation serving the switch too (scale_up=True)?"
        )
    with (
        SysfsFunction(switches[0]) as switch,
        LinkInterrupts(switches[0]) as links,
        contextlib.ExitStack() as opened,
    ):
        host.take_interrupts_of(links)
        cards, cards_are_kept = _open_the_cards(host, opened)
        registers = host.open_switch(switch)
        manager = FabricManager(registers, cards)
        bring_up(host, manager, ids)
        if not cards_are_kept:
            manager.let_the_cards_go()
            opened.close()
        with recorded(directory, ids, cards_are_kept=cards_are_kept) as record:
            yield TheFabric(host, registers, manager, record)


@contextlib.contextmanager
def the_grid_up(
    directory: str | os.PathLike[str],
    ids: Sequence[int],
    *,
    columns: int,
) -> Iterator[TheGridUp]:
    """🧵 The operator's part on a grid: every card the driver bound, up.

    The cards come row by row, `columns` to a row, and their IDs are `ids`,
    in the same order: both are recorded in `directory` for the workers.
    The fabric is made by `sp.GridFabricManager`, which marks each card's
    forwarder ready, and the forwarders are kept until the end, for their
    counters and to mend with. The cards are kept or let go of as
    `the_fabric_up`'s are. Raises TimeoutError, naming them, if links
    did not come up.
    """
    host = UserSpaceHost()
    with contextlib.ExitStack() as opened:
        found = devices()
        forwarders = [
            opened.enter_context(_forwarder_through_sysfs(host, device))
            for device in found
        ]
        for device in found:
            host.take_interrupts_of(
                opened.enter_context(LinkInterrupts(function_of(device)))
            )
        cards_open = opened.enter_context(contextlib.ExitStack())
        cards, cards_are_kept = _open_the_cards(host, cards_open)
        manager = GridFabricManager(forwarders, cards, columns=columns)
        # 💡 No card is left out: a link that is down raises.
        host.carry_out(manager.bring_up(ids))
        if not cards_are_kept:
            manager.let_the_cards_go()
            cards_open.close()
        with recorded(
            directory, ids, columns=columns, cards_are_kept=cards_are_kept
        ) as record:
            yield TheGridUp(host, manager, record)


@contextlib.contextmanager
def open_card(
    directory: str | os.PathLike[str], rank: int
) -> Iterator[OpenCard]:
    """🧵 Card `rank`, opened through its driver, until the end.

    The operator recorded the fabric in `directory`. Raises
    FileNotFoundError if it has not brought the fabric up. On a grid, the
    card's fabric is ready when the record and the card's own forwarder
    both say so (`OnAGrid`).
    """
    record = FabricRecord(directory)
    standing = record.standing()
    host = UserSpaceHost()
    device = devices()[rank]
    with contextlib.ExitStack() as opened:
        card = accel.open_card(device)
        opened.callback(lambda: host.carry_out(card.close()))
        card.fabric = (
            record
            if standing.columns is None
            else OnAGrid(
                record,
                opened.enter_context(_forwarder_through_sysfs(host, device)),
            )
        )
        yield OpenCard(host, card, standing.ids, record, standing.columns)
