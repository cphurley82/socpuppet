"""🧵 A rank's program on its card: the backend that makes it, and what it is.

🎓 A card may have several tensor engines, for several programs at once
(docs/models/card-engines.md), and a server's card has other work than
vLLM's. A program that borrows an engine for each run waits when another
has them all. So a worker whose card has more than one has its program
**activated**: an engine is set aside for it from vLLM's start to its end. On
a card with one engine it borrows it, as it always did: to take the only one
would shut every other program out.

If the card has no idle engine, vLLM's start fails with the card's refusal,
NoEngine. Nothing here waits for one.
"""

from __future__ import annotations

from typing import Any

from socpuppet.accelerator_host import Activation
from socpuppet.torch_backend import CardBackend
from socpuppet_vllm.cards import OpenCard


def backend_for(opened: OpenCard, *, rank: int, ranks: int) -> CardBackend:
    """What compiles rank `rank`'s part, of `ranks`, for its card and loads it.

    The group is the first `ranks` cards of the fabric, which may have more.
    The cards of a whole grid add up along each row and then down each
    column; those of a part of one, each with every other.
    """
    engines = opened.host.carry_out(opened.card.identify()).engines
    return CardBackend(
        opened.host,
        opened.card,
        rank=rank,
        ids=opened.ids[:ranks],
        columns=opened.columns if ranks == len(opened.ids) else None,
        activates=engines > 1,
    )


def described(backend: CardBackend) -> dict[str, Any]:
    """What the program `backend` compiled is, by name.

    `entries` is how many it has, and `loaded` whether the card has it: it has
    not after a load that was refused, until the next. `engines` are the
    numbers of the engines the card set aside for it, none if it borrows one.
    `exports` is whether other cards may reach some of its memory, and
    `capacity` how many bytes of room its graphs' collectives want for any one
    peer: 0 if they call none.
    """
    handle, lowered = backend.handle, backend.lowered
    assert lowered is not None, "The backend has compiled nothing yet."
    return {
        "entries": lowered.program.entries,
        "loaded": handle is not None,
        "engines": (
            list(handle.engines) if isinstance(handle, Activation) else []
        ),
        "exports": lowered.program.exports,
        "capacity": max(entry.capacity for entry in backend.entries),
    }
