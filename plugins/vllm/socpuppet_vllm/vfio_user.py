"""🐧 The cards as this machine's Python reaches them: a vfio-user client.

The simulation serves the blade's cards and its switch at sockets in a
directory (`socpuppet.boards.guest_accelerator`), card n at `card<n>.sock`.
Two parts reach them, one after the other, as on a real blade:

- **The operator**, before vLLM starts: `the_fabric_up` brings the
  fabric up with `sp.FabricManager`, giving the cards their accelerator
  IDs and the switch its routes, writes the IDs down beside the sockets
  (`fabric.json`), and lets the cards go, keeping the switch to read its
  counters. 🎓 A real blade's fabric manager is a daemon that does so at
  boot, before any program runs, and NVIDIA's drivers ask it whether the
  fabric is ready.
- **Each of vLLM's workers**: `open_card` connects to its rank's card
  alone, with memory of its own for the card's DMA, and reads the IDs.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import FabricManager, LinkTraffic
from socpuppet.ops import Steps
from socpuppet.user_space import UserSpaceHost, open_the_blade
from socpuppet.vfio_user import SharedMemory, VfioUserFunction
from socpuppet_vllm.cards import OpenCard

#: What the operator writes beside the sockets once the fabric is up.
FABRIC = "fabric.json"
#: How much memory the operator's host gives each card while it brings the
#: fabric up: room for the rings, and what the fabric manager asks.
_OPERATORS_SHARE = 1024 * 1024


class TheFabric:
    """🧵 The fabric, up, as its operator keeps it: the switch, to read."""

    def __init__(self, host: UserSpaceHost, manager: FabricManager) -> None:
        self._host = host
        self._manager = manager

    def traffic(self) -> list[LinkTraffic]:
        """What each card has sent across the link, by rank."""
        return self._host.carry_out(self._manager.traffic())


@contextlib.contextmanager
def the_fabric_up(
    sockets: Sequence[str | os.PathLike[str]], ids: Sequence[int]
) -> Iterator[TheFabric]:
    """🧵 The operator's part: the fabric of the cards at `sockets`, up.

    The cards' IDs are `ids`, in the cards' order, and are written down in
    `fabric.json` beside the sockets for the workers. The cards are closed
    and let go of, so that each worker can connect to its own; the switch
    is kept until the end, for its counters. Raises RuntimeError if a
    card's link did not come up.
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
        left_out = blade.host.carry_out(manager.bring_up(ids))
        if left_out:
            raise RuntimeError(
                f"The links of the cards {left_out} (by their order) did not "
                "come up, and the fabric was not made. Is the simulation "
                "serving the switch too (--scale-up)?"
            )
        for card in blade.cards:
            blade.host.carry_out(card.close())
        for function in functions:
            if function.identity[1] != SWITCH_DEVICE_ID:
                function.close()
        written = Path(sockets[0]).parent / FABRIC
        written.write_text(json.dumps({"ids": list(ids)}))
        try:
            yield TheFabric(blade.host, manager)
        finally:
            written.unlink(missing_ok=True)


@contextlib.contextmanager
def open_card(
    directory: str | os.PathLike[str], rank: int, *, shared: int
) -> Iterator[OpenCard]:
    """🧵 Card `rank` of those served in `directory`, opened, until the end.

    Its DMA reaches `shared` bytes of this process's memory. Raises
    FileNotFoundError if the operator has not brought the fabric up.
    """
    recorded = Path(directory) / FABRIC
    if not recorded.exists():
        raise FileNotFoundError(
            f"There is no {recorded}: the fabric is not up. Bring it up "
            "before vLLM starts (socpuppet_vllm.vfio_user.the_fabric_up)."
        )
    ids = tuple(json.loads(recorded.read_text())["ids"])
    with (
        VfioUserFunction(Path(directory) / f"card{rank}.sock") as function,
        SharedMemory(shared) as memory,
    ):
        function.share(memory)
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=shared)
        card.fabric = _Recorded(recorded)
        try:
            yield OpenCard(host, card, ids)
        finally:
            host.carry_out(card.close())


class _Recorded:
    """The fabric as its operator wrote it down: ready while it is there."""

    def __init__(self, recorded: Path) -> None:
        self._recorded = recorded

    def ready(self) -> Steps[bool]:
        yield from ()
        return self._recorded.exists()
