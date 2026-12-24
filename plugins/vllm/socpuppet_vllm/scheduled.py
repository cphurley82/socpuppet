"""🧵 What vLLM's scheduler hands a worker for a step, in the plugin's terms.

🎓 vLLM's scheduler decides, for each step, which requests' tokens are
run, and gives each request its blocks of the key-value cache. It tells
the workers in a `SchedulerOutput`, whose fields are vLLM's own and not a
public interface (docs/upstream.md). So they are read here and nowhere
else in the plugin:

    scheduled_new_reqs       the requests a worker has not been told of,
                             each with req_id, prefill_token_ids,
                             block_ids and num_computed_tokens
    scheduled_cached_reqs    the ones it has: req_ids and new_block_ids
    num_scheduled_tokens     how many tokens of each this step runs
    finished_req_ids         the ones that ended since the step before

- **A request vLLM preempted comes as a new one again.** Short of blocks,
  vLLM takes a running request's and later starts it over, from its first
  token, with other blocks and its answer so far among its tokens
  (`prefill_token_ids`). So a new request under a name the worker knows
  replaces what it had of that name.
- ⚠️ **A new request with tokens already computed is refused.** With
  prefix caching vLLM hands a new request the blocks an earlier one
  filled. The cards could read them, but after a fault nothing would
  write them again: the worker does again the runs of the requests it
  still serves, and the request that filled those blocks is gone.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class New(NamedTuple):
    """A request a worker is told of.

    For the first time, or from its first token again once vLLM has taken
    its blocks back.
    """

    name: str
    #: Its tokens so far: its prompt, and what it was answered before
    #: vLLM took its blocks, if it did.
    tokens: list[int]
    #: Its blocks of the key-value cache, in the order of its positions.
    blocks: list[int]


class Scheduled(NamedTuple):
    """A step, as vLLM's scheduler hands it out."""

    new: list[New]
    #: The blocks a request the worker knows is given besides, by its name.
    more_blocks: dict[str, list[int]]
    #: How many tokens of each request the step runs, by its name, in the
    #: scheduler's order.
    counts: dict[str, int]
    #: The requests that ended since the step before, by name.
    finished: set[str]


def scheduled(output: Any) -> Scheduled:
    """What `output` says, vLLM's `SchedulerOutput` for a step.

    Raises ValueError for a new request that vLLM counts tokens of as
    computed already, and for blocks of more than one group of layers.
    """
    new = []
    for request in output.scheduled_new_reqs:
        if request.num_computed_tokens:
            # 🎓 Prefix caching is the road here that the cards' platform
            # shuts. vLLM has others: a session of streamed input taken
            # up again, and a cache brought over from another engine.
            raise ValueError(
                f"vLLM handed the cards' worker a new request, "
                f"{request.req_id}, with {request.num_computed_tokens} "
                "tokens it counts as computed: its first blocks were "
                "filled by something other than this request's own runs. "
                "The cards do not serve from those: after a fault "
                "nothing would write them again. The likeliest cause is "
                "prefix caching: leave enable_prefix_caching off, as the "
                "cards' platform sets it."
            )
        new.append(
            New(
                request.req_id,
                list(request.prefill_token_ids),
                _of_the_one_group(request.req_id, request.block_ids),
            )
        )
    running = output.scheduled_cached_reqs
    return Scheduled(
        new,
        {
            name: _of_the_one_group(name, more)
            for name, more in zip(
                running.req_ids, running.new_block_ids, strict=True
            )
            if more is not None
        },
        dict(output.num_scheduled_tokens),
        set(output.finished_req_ids),
    )


def _of_the_one_group(name: str, blocks: tuple[list[int], ...]) -> list[int]:
    """The blocks of the request `name`.

    vLLM lists them for each group of layers that share a cache, and a
    model here has one group. Raises ValueError for any other number.
    """
    if len(blocks) != 1:
        raise ValueError(
            f"vLLM handed the cards' worker blocks of {len(blocks)} groups "
            f"of layers for the request {name}, and a card keeps one pool, "
            "which every layer's keys and values are in alike. A model "
            "whose layers keep caches of several kinds is not served."
        )
    return list(blocks[0])
