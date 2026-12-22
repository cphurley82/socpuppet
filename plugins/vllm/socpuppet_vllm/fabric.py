"""🧵 The operator's part: the fabric up before vLLM starts, and its record.

🎓 On a real blade the fabric manager is a daemon of the machine's: it
brings the switch and the links up at boot, before any program runs, and
NVIDIA's drivers ask it whether the fabric is ready. Here the operator
does the same with `sp.FabricManager`, giving the cards their accelerator
IDs and the switch its routes, then writes the IDs down in a record,
`fabric.json`, in a directory the workers are told of, lets the cards go
so that each worker can open its own, and keeps the switch, for its
counters and to mend a link that goes down between two requests. A worker
takes the fabric as ready while the record is there.

How the operator opens the cards and the switch, and lets them go, is
the way's (`socpuppet_vllm.vfio_user`, `socpuppet_vllm.accel`); bringing
the fabric up and recording it is here.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from socpuppet.fabric_manager import FabricEvent, FabricManager, LinkTraffic
from socpuppet.ops import Steps
from socpuppet.user_space import UserSpaceHost

#: What the operator writes once the fabric is up.
FABRIC = "fabric.json"


class TheFabric:
    """🧵 The fabric, up, as its operator keeps it: by the switch alone.

    The cards are the workers' by now.
    """

    def __init__(self, host: UserSpaceHost, manager: FabricManager) -> None:
        manager.let_the_cards_go()
        self._host = host
        self._manager = manager

    def traffic(self) -> list[LinkTraffic]:
        """What each card has sent across the link, by rank."""
        return self._host.carry_out(self._manager.traffic())

    def mend(self) -> list[FabricEvent]:
        """Mend each link that went down: what was seen and done.

        ⚠️ Between requests: a run that was crossing the link has failed,
        and vLLM with it. And for a link alone: a card that was reset has
        lost its ID and its worker's program too, which this cannot see.
        """
        return self._host.carry_out(self._manager.mend_until_whole())


def bring_up(
    host: UserSpaceHost, manager: FabricManager, ids: Sequence[int]
) -> None:
    """🧵 Have `manager` bring its fabric up, its cards' IDs `ids`, in order.

    Raises RuntimeError if a card's link did not come up.
    """
    left_out = host.carry_out(manager.bring_up(ids))
    if left_out:
        raise RuntimeError(
            f"The links of the cards {left_out} (by their order) did not "
            "come up, and the fabric was not made. Is the simulation "
            "serving the switch too (--scale-up)?"
        )


@contextlib.contextmanager
def recorded(
    directory: str | os.PathLike[str], ids: Sequence[int]
) -> Iterator[None]:
    """🧵 The fabric recorded in `directory`, its cards' IDs `ids`.

    The record is taken away at the end. Record it once the operator has
    let the cards go: a worker takes the fabric as ready, and opens its
    card, while the record is there.
    """
    written = Path(directory) / FABRIC
    written.write_text(json.dumps({"ids": list(ids)}))
    try:
        yield
    finally:
        written.unlink(missing_ok=True)


def recorded_ids(directory: str | os.PathLike[str]) -> tuple[int, ...]:
    """The accelerator IDs the operator recorded in `directory`, by rank.

    Raises FileNotFoundError if the operator has not brought the fabric up.
    """
    recorded = Path(directory) / FABRIC
    try:
        return tuple(json.loads(recorded.read_text())["ids"])
    except FileNotFoundError:
        raise FileNotFoundError(
            f"There is no {recorded}: the fabric is not up. Bring it up "
            "before vLLM starts (the_fabric_up, in socpuppet_vllm.vfio_user "
            "or socpuppet_vllm.accel)."
        ) from None


class Recorded:
    """The fabric as its operator wrote it down: ready while it is there.

    A card's `fabric`, in a worker: the runtime asks it whether the fabric
    is ready before a run that crosses the link.
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._recorded = Path(directory) / FABRIC

    def ready(self) -> Steps[bool]:
        """Whether the record is there."""
        yield from ()
        return self._recorded.exists()
