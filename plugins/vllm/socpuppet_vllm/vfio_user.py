"""🐧 The cards as this machine's Python reaches them: a vfio-user client.

The simulation serves the blade's cards and its switch at sockets in a
directory (`socpuppet.boards.guest_accelerator`), card n at `card<n>.sock`.
Two parts reach them, one after the other, as on a real blade:

- **The operator**, before vLLM starts: `the_fabric_up` brings the
  fabric up and records it beside the sockets (`socpuppet_vllm.fabric`).
- **Each of vLLM's workers**: `open_card` connects to its rank's card
  alone, with memory of its own for the card's DMA, and reads the IDs.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import FabricManager
from socpuppet.user_space import UserSpaceHost, open_the_blade
from socpuppet.vfio_user import SharedMemory, VfioUserFunction
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import (
    FabricRecord,
    TheFabric,
    bring_up,
    recorded,
)

#: How much memory the operator's host gives each card while it brings the
#: fabric up: room for the rings, and what the fabric manager asks.
_OPERATORS_SHARE = 1024 * 1024


@contextlib.contextmanager
def the_fabric_up(
    sockets: Sequence[str | os.PathLike[str]], ids: Sequence[int]
) -> Iterator[TheFabric]:
    """🧵 The operator's part: the fabric of the cards at `sockets`, up.

    The cards' IDs are `ids`, in the cards' order, and are recorded beside
    the sockets for the workers. The cards are let go of, so that each
    worker can connect to its own; the switch is kept until the end, for
    its counters and to mend links with. Raises RuntimeError if a card's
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
            UserSpaceHost(memory), functions, memory_per_card=_OPERATORS_SHARE
        )
        manager = FabricManager(blade.switch, blade.cards)
        bring_up(blade.host, manager, ids)
        for card in blade.cards:
            blade.host.carry_out(card.close())
        for function in functions:
            if function.identity[1] != SWITCH_DEVICE_ID:
                function.close()
        with recorded(Path(sockets[0]).parent, ids) as record:
            yield TheFabric(blade.host, blade.switch, manager, record)


@contextlib.contextmanager
def open_card(
    directory: str | os.PathLike[str], rank: int, *, shared: int
) -> Iterator[OpenCard]:
    """🧵 Card `rank` of those served in `directory`, opened, until the end.

    Its DMA reaches `shared` bytes of this process's memory. Raises
    FileNotFoundError if the operator has not brought the fabric up.
    """
    record = FabricRecord(directory)
    ids = record.standing().ids
    with (
        VfioUserFunction(Path(directory) / f"card{rank}.sock") as function,
        SharedMemory(shared) as memory,
    ):
        function.share(memory)
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=shared)
        card.fabric = record
        try:
            yield OpenCard(host, card, ids, record)
        finally:
            host.carry_out(card.close())
