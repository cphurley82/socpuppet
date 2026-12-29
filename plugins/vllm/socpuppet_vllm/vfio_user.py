"""🐧 The cards as this machine's Python reaches them: a vfio-user client.

The simulation serves the blade's cards and its switch at sockets in a
directory (`socpuppet.boards.guest_accelerator`), card n at `card<n>.sock`,
or a grid's cards, with no switch (`socpuppet.boards.guest_accelerator`). Two
parts reach them, one after the other, as on a real machine:

- **The operator**, before vLLM starts: `the_fabric_up` brings a blade's
  fabric up, or `the_grid_up` a grid's, and records it beside the sockets
  (`socpuppet_vllm.fabric`).
- **Each of vLLM's workers**: `open_card` connects to its rank's card
  alone, with memory of its own for the card's DMA, and reads the IDs.

⚠️ One client at a time has a card's socket, and a grid's forwarders are
in its cards. So a blade's operator keeps the switch while vLLM serves,
and mends with it; a grid's keeps nothing, and comes back for the
forwarders' counters when no worker has the cards
(`TheGridLeftUp.traffic`). So nobody tends a grid here, and its operator
says so when asked (`TheGridLeftUp.tended`): a fault fails its request.
🐧 In a Linux of its own a forwarder is reached beside the card's driver,
which this way of reaching the cards has not, and there a grid is tended
(`socpuppet_vllm.accel`).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import NoReturn

from socpuppet.accelerator_boot import ImageSource
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import FabricManager
from socpuppet.grid_fabric_manager import (
    GridFabricManager,
    NeighbourTraffic,
    forwarder_of,
)
from socpuppet.user_space import UserSpaceHost, open_the_blade, open_the_grid
from socpuppet.vfio_user import SharedMemory, VfioUserFunction
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import (
    FabricRecord,
    OnAGrid,
    TheFabric,
    bring_up,
    recorded,
)

#: How much memory the operator's host gives each card while it brings the
#: fabric up: room for the rings, and what the fabric manager asks.
_OPERATORS_SHARE = 1024 * 1024


@contextlib.contextmanager
def the_fabric_up(
    sockets: Sequence[str | os.PathLike[str]],
    ids: Sequence[int],
    *,
    images: ImageSource | None = None,
) -> Iterator[TheFabric]:
    """🧵 The operator's part: the fabric of the cards at `sockets`, up.

    The cards' IDs are `ids`, in the cards' order, and are recorded beside
    the sockets for the workers. The cards are let go of, so that each
    worker can connect to its own; the switch is kept until the end, for
    its counters and to mend links with. `images` is what the operator boots
    the cards with, for cards with no flash. Raises RuntimeError if a card's
    link did not come up.
    """
    with contextlib.ExitStack() as stack:
        functions = [
            stack.enter_context(VfioUserFunction(socket)) for socket in sockets
        ]
        memory = stack.enter_context(
            SharedMemory(len(functions) * _OPERATORS_SHARE)
        )
        for function in functions:
            function.share(memory)
        blade = open_the_blade(
            UserSpaceHost(memory),
            functions,
            memory_per_card=_OPERATORS_SHARE,
            images=images,
        )
        manager = FabricManager(blade.switch, blade.cards)
        bring_up(blade.host, manager, ids)
        manager.let_the_cards_go()
        for card in blade.cards:
            blade.host.carry_out(card.close())
        for function in functions:
            if function.identity[1] != SWITCH_DEVICE_ID:
                function.close()
        with recorded(Path(sockets[0]).parent, ids) as record:
            yield TheFabric(blade.host, blade.switch, manager, record)


class _CardAt:
    """A card's function at a socket, hung up and connected to again.

    It is the same function to whoever was handed it, each time.
    """

    def __init__(self, socket: str | os.PathLike[str]) -> None:
        self._socket = socket
        self._function: VfioUserFunction | None = None

    def connect(self) -> VfioUserFunction:
        """Connect to the card. ⚠️ It waits while another client has it."""
        self.hang_up()
        self._function = VfioUserFunction(self._socket)
        return self._function

    def hang_up(self) -> None:
        if self._function is not None:
            self._function.close()
            self._function = None

    def read32(self, offset: int) -> int:
        return self._connected().read32(offset)

    def write32(self, offset: int, value: int) -> None:
        self._connected().write32(offset, value)

    def fileno(self) -> int:
        return -1 if self._function is None else self._function.fileno()

    def wait_for_interrupt(self) -> None:
        self._connected().wait_for_interrupt()

    def _connected(self) -> VfioUserFunction:
        assert self._function is not None, "The card's socket is hung up."
        return self._function


class TheGridLeftUp:
    """🧵 A grid's fabric, up, as its operator leaves it: no card in hand.

    The workers have the cards, and each card's forwarder with it, so
    there is nothing here to tend the fabric with. What the operator keeps
    is where the cards are, and its fabric manager for what it found out
    of them: which neighbour is on which port. ⚠️ The manager's cards are
    closed, so of all it can do only `traffic` is asked of it, which reads
    the forwarders' registers alone.
    """

    def __init__(
        self,
        cards: Sequence[_CardAt],
        host: UserSpaceHost,
        manager: GridFabricManager,
    ) -> None:
        self._cards = cards
        self._host = host
        self._manager = manager

    def traffic(self) -> list[NeighbourTraffic]:
        """What each card has sent each of its neighbours, link by link.

        The operator connects to every card for it, and hangs up again.
        ⚠️ So ask before vLLM starts or once it has ended: while a worker
        has a card, this waits for it.
        """
        try:
            for card in self._cards:
                card.connect()
            return self._host.carry_out(self._manager.traffic())
        finally:
            for card in self._cards:
                card.hang_up()

    def tended(
        self, say: Callable[[str], None] = lambda line: None
    ) -> NoReturn:
        """Refuse to tend the fabric: there is nothing here to tend it with.

        Asked as a blade's operator is (`socpuppet_vllm.fabric.Tended`).
        Raises RuntimeError, always, saying why and what does tend a grid.
        """
        raise RuntimeError(
            "Nobody can tend a grid's fabric over vfio-user: each card's "
            "forwarder is in the card, and a card's socket takes one client "
            "at a time, the worker that has the card. So a link that goes "
            "down or a card that is reset while vLLM serves fails its "
            "request, and those after it. Linux reaches a forwarder beside "
            "the card's driver: serve the grid to a guest, where "
            "socpuppet_vllm.accel.the_grid_up tends it (docs/"
            "vllm-in-the-guest.md)."
        )


@contextlib.contextmanager
def the_grid_up(
    sockets: Sequence[str | os.PathLike[str]],
    ids: Sequence[int],
    *,
    columns: int,
    images: ImageSource | None = None,
) -> Iterator[TheGridLeftUp]:
    """🧵 The operator's part on a grid: the cards at `sockets`' fabric, up.

    The cards come row by row, `columns` to a row, and their IDs are `ids`,
    in the same order: both are recorded beside the sockets for the workers.
    The fabric is made by `sp.GridFabricManager`, which marks each card's
    forwarder ready, and the cards are let go of, so that each worker can
    connect to its own. `images` is what the operator boots the cards with,
    for cards with no flash. Raises TimeoutError, naming them, if links did
    not come up.
    """
    with contextlib.ExitStack() as stack:
        cards = [_CardAt(socket) for socket in sockets]
        memory = stack.enter_context(
            SharedMemory(len(cards) * _OPERATORS_SHARE)
        )
        for card in cards:
            stack.callback(card.hang_up)
            card.connect().share(memory)
        grid = open_the_grid(
            UserSpaceHost(memory),
            cards,
            memory_per_card=_OPERATORS_SHARE,
            images=images,
        )
        manager = GridFabricManager(
            grid.forwarders, grid.cards, columns=columns
        )
        grid.host.carry_out(manager.bring_up(ids))
        for opened, card in zip(grid.cards, cards, strict=True):
            grid.host.carry_out(opened.close())
            card.hang_up()
        with recorded(Path(sockets[0]).parent, ids, columns=columns):
            yield TheGridLeftUp(cards, grid.host, manager)


@contextlib.contextmanager
def open_card(
    directory: str | os.PathLike[str],
    rank: int,
    *,
    shared: int,
    images: ImageSource | None = None,
) -> Iterator[OpenCard]:
    """🧵 Card `rank` of those served in `directory`, opened, until the end.

    Its DMA reaches `shared` bytes of this process's memory. `images` is
    what this process boots the card with, if it has no flash: once if the
    operator has not, and again after each reset. Raises
    FileNotFoundError if the operator has not brought the fabric up. On a
    grid, the card's fabric is ready when the record and the card's own
    forwarder both say so (`OnAGrid`).
    """
    record = FabricRecord(directory)
    standing = record.standing()
    with (
        VfioUserFunction(Path(directory) / f"card{rank}.sock") as function,
        SharedMemory(shared) as memory,
    ):
        function.share(memory)
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=shared, images=images)
        card.fabric = (
            record
            if standing.columns is None
            else OnAGrid(
                record,
                host.carry_out(forwarder_of(host.registers_of(function))),
            )
        )
        try:
            yield OpenCard(host, card, standing.ids, record, standing.columns)
        finally:
            host.carry_out(card.close())
