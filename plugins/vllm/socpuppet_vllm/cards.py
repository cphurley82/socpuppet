"""🧵 Where the cards are: how a worker reaches the card of its rank.

vLLM's worker for a rank needs its card, the host that carries out the
card's steps, and the accelerator IDs the fabric manager gave the group.
How they are reached is the machine's: SOCPUPPET_CARDS says, as
`<how>:<where>`:

- `vfio-user:<directory>`: the cards served at sockets in `directory`
  (`socpuppet.boards.guest_accelerator`), this machine's Python their
  client (`socpuppet_vllm.vfio_user`).

🚧 In a QEMU guest, the cards are reached through the kernel's VFIO instead,
and a way of its own goes here. The rest of the plugin knows only
`OpenCard`.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from typing import NamedTuple

from socpuppet.accelerator_host import Card
from socpuppet.user_space import UserSpaceHost

#: Where the plugin is told how the cards are reached.
WHERE = "SOCPUPPET_CARDS"
#: How many bytes of memory the card's DMA reaches each worker gives it:
#: room for the card's rings, and its program whole, as a load copies it.
SHARED_MEMORY = "SOCPUPPET_CARD_SHARED_MEMORY"
DEFAULT_SHARED_MEMORY = 64 * 1024 * 1024


class OpenCard(NamedTuple):
    """🧵 A rank's card, opened: all the worker needs of it."""

    #: What carries out the card's steps.
    host: UserSpaceHost
    #: The card.
    card: Card
    #: The accelerator IDs of the group's cards, by rank.
    ids: tuple[int, ...]


def told() -> str | None:
    """How the cards are reached, as SOCPUPPET_CARDS says, or None."""
    return os.environ.get(WHERE) or None


@contextlib.contextmanager
def open_card(rank: int) -> Iterator[OpenCard]:
    """The card of `rank`, opened where SOCPUPPET_CARDS says, until the end.

    Raises ValueError for a way of reaching them there is not.
    """
    where = told()
    how, _, place = (where or "").partition(":")
    shared = int(os.environ.get(SHARED_MEMORY, DEFAULT_SHARED_MEMORY))
    if how == "vfio-user":
        from socpuppet_vllm import vfio_user

        with vfio_user.open_card(place, rank, shared=shared) as opened:
            yield opened
        return
    raise ValueError(
        f"{WHERE} is {where!r}, and the cards are reached as "
        "`vfio-user:<directory>`, the directory where they are served "
        "(python -m socpuppet.boards.guest_accelerator)."
    )
