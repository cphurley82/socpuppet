"""🐧 The cards as a program in a Linux of their own reaches them: the driver.

In the QEMU guest that is the cards' host, Linux's driver for the card
(`drivers/accel/socpuppet`) has bound each card as a compute accelerator,
`/dev/accel/accel<n>`, and the scale-up switch's management function,
which has no driver, is reached through sysfs (docs/models/
card-linux-driver.md). Card n of the blade is the device numbered n. Two
parts reach them, one after the other, as on a real blade:

- **The operator**, before vLLM starts: `the_fabric_up` brings a blade's
  fabric up, or `the_grid_up` a grid's, and records it in a directory of
  its choosing (`socpuppet_vllm.fabric`).
- **Each of vLLM's workers**: `open_card` opens its rank's card alone,
  through its driver, and reads the IDs.

A grid has no switch: each card's forwarder is in the card's own BAR0,
which the driver has and has no use for, so it too is reached through
sysfs, beside the driver and whichever program has the card open
(docs/grid.md). 💡 So a grid's operator keeps every forwarder while the
workers have the cards, which over vfio-user it cannot.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from socpuppet import accel
from socpuppet.accelerator_host import Card
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import (
    FabricManager,
    LinkWentDown,
    MappedFabricRegisters,
)
from socpuppet.grid_fabric_manager import (
    GridFabricManager,
    NeighbourTraffic,
    forwarder_of,
)
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.user_space import UserSpaceHost
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import (
    FabricRecord,
    OnAGrid,
    TheFabric,
    bring_up,
    recorded,
)

#: Where Linux puts a compute accelerator's device.
DEVICES = Path("/dev/accel")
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


class TheGridUp:
    """🧵 A grid's fabric, up, as its operator keeps it: by the forwarders.

    The workers have the cards by now. The operator keeps each card's
    forwarder, which `manager` has: its counters, and what to go round a
    link with. ⚠️ The manager's cards are closed, so what is asked of it is
    what the forwarders' registers alone do: `traffic`, and a mend of the
    links. A card that was reset is not mended here: the manager would
    give it its ID through a card it no longer has.
    """

    def __init__(self, host: UserSpaceHost, manager: GridFabricManager) -> None:
        self._host = host
        self._manager = manager

    def traffic(self) -> list[NeighbourTraffic]:
        """What each card has sent each of its neighbours, link by link."""
        return self._host.carry_out(self._manager.traffic())

    def go_round_what_went_down(self) -> list[str]:
        """Look at the links, and have all go round each that went down.

        The manager mends, which resets a link it finds down, and the link
        trains again. Then it holds each link that went down itself, as one
        to be looked at, and mends again: what went by it goes by a card
        between, until somebody lets the link up. Returns what the manager
        saw and did, a line each: nothing, if no link went down.

        💡 Nothing is said to the workers: no card has lost its ID or its
        program, and each takes the fabric as ready by its own card's
        mark, which the manager sets again once the tables are written.
        ⚠️ So look between two requests: a run that is crossing the link
        is not stopped here.
        """
        events = self._host.carry_out(self._manager.mend())
        went_down = [
            (event.card, event.neighbour)
            for event in events
            if isinstance(event, LinkWentDown) and event.neighbour is not None
        ]
        for card, neighbour in went_down:
            self._host.carry_out(self._manager.hold_down(card, neighbour))
        if went_down:
            events += self._host.carry_out(self._manager.mend())
        return [str(event) for event in events]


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
    forwarder ready, and the cards are let go of, so that each worker can
    open its own; the forwarders are kept until the end. Raises
    TimeoutError, naming them, if links did not come up.
    """
    host = UserSpaceHost()
    with contextlib.ExitStack() as opened:
        found = devices()
        forwarders = [
            opened.enter_context(_forwarder_through_sysfs(host, device))
            for device in found
        ]
        cards: list[Card] = []
        try:
            for device in found:
                cards.append(accel.open_card(device))
            manager = GridFabricManager(forwarders, cards, columns=columns)
            # 💡 No card is left out: a link that is down raises.
            host.carry_out(manager.bring_up(ids))
        finally:
            for card in cards:
                host.carry_out(card.close())
        with recorded(directory, ids, columns=columns):
            yield TheGridUp(host, manager)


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
