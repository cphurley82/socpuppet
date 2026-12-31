"""🧵 Where the cards are: how a worker reaches the card of its rank.

vLLM's worker for a rank needs its card, the host that carries out the
card's steps, and the accelerator IDs the fabric manager gave the group.
How they are reached is the machine's: SOCPUPPET_CARDS says, as
`<how>:<where>`:

- `vfio-user:<directory>`: the cards served at sockets in `directory`
  (`socpuppet.boards.guest_accelerator`), this machine's Python their
  client (`socpuppet_vllm.vfio_user`).
- `accel:<directory>`: the cards bound by their Linux driver, as in the
  QEMU guest, the operator's record of the fabric in `directory`
  (`socpuppet_vllm.accel`).

The rest of the plugin knows only `OpenCard`.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from typing import NamedTuple

from socpuppet.accelerator_boot import images_in
from socpuppet.accelerator_host import Card
from socpuppet.user_space import UserSpaceHost
from socpuppet_vllm.fabric import FabricRecord

#: Where the plugin is told how the cards are reached.
WHERE = "SOCPUPPET_CARDS"
#: Over vfio-user, how many bytes of memory the card's DMA reaches each
#: worker gives it: room for the card's rings, and its program whole, as a
#: load copies it. Through the driver, the driver has the memory.
SHARED_MEMORY = "SOCPUPPET_CARD_SHARED_MEMORY"
DEFAULT_SHARED_MEMORY = 64 * 1024 * 1024
#: Over vfio-user, the directory of the images a worker boots its card with,
#: if the cards have no flash (`socpuppet.accelerator_boot.images_in`). They
#: are read at each boot. Through the driver, the driver has its own.
IMAGES = "SOCPUPPET_CARD_IMAGES"
#: How many seconds a worker gives a step, a token, before its request
#: fails: the time a fault takes to mend is in it. A request the card is
#: slow to answer, a load for one, is waited for past it. ⚠️ Less than vLLM's own
#: patience with a step (VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS, 300), after
#: which it ends its engine.
PATIENCE = "SOCPUPPET_PATIENCE"
DEFAULT_PATIENCE = 120.0
#: Set to 1, a worker keeps no key-value cache on its card: each token's
#: run reads the whole context afresh (`socpuppet_vllm.step.WholeContext`).
WHOLE_CONTEXT = "SOCPUPPET_WHOLE_CONTEXT"
#: How many tokens a run may be of, the numbers with commas between: the
#: buckets of the worker's step (`socpuppet_vllm.step.FromPages`). `1`
#: alone is a run for each token.
#: Told nothing, a worker has a bucket of 8 and the bucket of 1.
PREFILL = "SOCPUPPET_PREFILL"
DEFAULT_BUCKETS = (1, 8)
#: How many requests the cards run at a time, each with blocks of its own
#: in every card's memory: 4, told nothing. vLLM's scheduler is given no
#: more, and fewer if vLLM itself is asked for fewer (`max_num_seqs`).
REQUESTS = "SOCPUPPET_REQUESTS"
DEFAULT_REQUESTS = 4

#: How many positions a block of the cards' key-value cache has. 🎓 vLLM
#: keeps a cache in blocks, and gives a request blocks as it grows; its
#: own default is 64. With 8, a request of a card's context of 32 has
#: four, and which four is the scheduler's to say.
BLOCK_SIZE = 8


class OpenCard(NamedTuple):
    """🧵 A rank's card, opened: all the worker needs of it."""

    #: What carries out the card's steps.
    host: UserSpaceHost
    #: The card.
    card: Card
    #: The accelerator IDs of the fabric's cards. A group is the first of
    #: them, one a rank, and may be fewer.
    ids: tuple[int, ...]
    #: Where the fabric's operator and the workers tell each other.
    record: FabricRecord
    #: For a fabric that is a grid, row by row: how many cards are in a row.
    columns: int | None = None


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
    if how == "vfio-user":
        from socpuppet_vllm import vfio_user

        shared = int(os.environ.get(SHARED_MEMORY, DEFAULT_SHARED_MEMORY))
        where_images = os.environ.get(IMAGES)
        images = images_in(where_images) if where_images else None
        with vfio_user.open_card(
            place, rank, shared=shared, images=images
        ) as opened:
            yield opened
        return
    if how == "accel":
        from socpuppet_vllm import accel

        with accel.open_card(place, rank) as opened:
            yield opened
        return
    raise ValueError(
        f"{WHERE} is {where!r}, and the cards are reached as "
        "`vfio-user:<directory>`, the directory where they are served "
        "(python -m socpuppet.boards.guest_accelerator), or, in a Linux "
        "where their driver has bound them, as `accel:<directory>`, the "
        "directory where the fabric's operator records it."
    )


def requests_told(told: str | None) -> int:
    """How many requests the cards are told to run at a time.

    `REQUESTS`'s value, or None for `DEFAULT_REQUESTS`. Raises ValueError
    for what is no number of requests.
    """
    if told is None:
        return DEFAULT_REQUESTS
    if not told.isdecimal() or int(told) < 1:
        raise ValueError(
            f"{REQUESTS} is {told!r}, and should be how many requests the "
            f"cards run at a time, 1 or more, as in {REQUESTS}=8."
        )
    return int(told)
