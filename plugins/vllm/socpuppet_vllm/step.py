"""🧵 A step of vLLM's model, as a worker compiles it for its card.

A **step** is what a worker does for one token of an answer: the model,
run on its card for the request's tokens so far, gives the logits of the
token that comes next. Here a step is a module that `warmed_up` hands
torch.compile, with the cards' backend, and that says which runs a
request's tokens take (`runs`):

    WholeContext   one run a token, of every token so far, padded to
                   the context: the card keeps nothing between two
    FromACache     one run a token, of that token and its position: the
                   card keeps every earlier token's keys and values. A
                   prompt's tokens may go several to a run (prefill)

The model is vLLM's own, loaded by vLLM for the worker's rank, and its
graph has vLLM's operations in it, which `warmed_up` puts in the cards'
terms (`socpuppet_vllm.operations`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, NamedTuple, Protocol

import torch
from torch.fx import GraphModule

from socpuppet.llama import RotaryTable
from socpuppet.regs import accelerator_program
from socpuppet.torch_backend import CardBackend, keeping_as_many_shapes_as
from socpuppet_vllm.cards import DEFAULT_BUCKETS, PREFILL
from socpuppet_vllm.operations import (
    attention_cache,
    attention_pages,
    in_socpuppets_terms,
    rows_of,
)


class Step(Protocol):
    """What a worker asks of a step, besides the module torch.compile takes."""

    @property
    def keeps(self) -> bool:
        """Whether a card keeps what a run leaves it.

        If so, a request's next step rests on the runs before it, which
        are not done again while the card has what they left.
        """
        ...

    def a_run_of_each_shape(self) -> list[tuple[torch.Tensor, ...]]:
        """What a run of each shape its runs come in could be given.

        For compiling each before a request. The shape that the cards
        pass the most for comes first: a program's first entry cuts each
        card's window on the link (`socpuppet.lowering`).
        """
        ...

    def runs(
        self, tokens: Sequence[int], kept: int
    ) -> list[tuple[torch.Tensor, ...]]:
        """What each run is given that the token after `tokens` waits for.

        In the order they are run in. The cards have kept what the runs
        of the first `kept` of `tokens` left them, if the step keeps
        anything.
        """
        ...


class WholeContext(torch.nn.Module):
    """🧵 A step that reads the whole context afresh.

    `model` is vLLM's, and `context` how many tokens a run is of. A run
    is given the request's tokens so far, padded, and which is the last,
    and answers with the logits after it. Every earlier token's keys and
    values are worked out again at each run.
    """

    keeps = False

    def __init__(self, model: torch.nn.Module, *, context: int) -> None:
        super().__init__()
        self.model = model
        self._context = context

    def forward(self, tokens: torch.Tensor, last: torch.Tensor) -> torch.Tensor:
        """The logits after the token at `last` of `tokens`."""
        # 💡 The positions are made within, so that the compiler knows
        # them, and works out the rotary embedding's angles for them
        # then rather than on the card at every step.
        hidden = self.model(tokens, torch.arange(self._context))
        # 💡 The last token's row of the hidden states, by an embedding
        # of them rather than by indexing: the card's GATHER is it.
        logits: torch.Tensor = self.model.compute_logits(
            torch.nn.functional.embedding(last, hidden)
        )
        return logits

    def a_run_of_each_shape(self) -> list[tuple[torch.Tensor, ...]]:
        """One shape: the context's."""
        return self.runs([0], 0)

    def runs(
        self, tokens: Sequence[int], kept: int
    ) -> list[tuple[torch.Tensor, ...]]:
        """One run: of every token so far, whatever the cards ran before."""
        padded = [*tokens, *[0] * (self._context - len(tokens))]
        return [(torch.tensor(padded), torch.tensor([len(tokens) - 1]))]


class FromACache(torch.nn.Module):
    """🧵 A step of tokens and their positions, from a key-value cache.

    `model` is vLLM's, `layers` its attention layers by name, and
    `context` how many positions the cache has. A run is given tokens
    and their positions, and answers with the logits after the last:
    each attention layer writes each token's keys and values into its
    row of the layer's cache, and attends to the rows up to it
    (`socpuppet_vllm.operations.attention_from_a_cache`). Compiled for a
    card, the cache is in the card's memory, and stays there from run to
    run. So a request's tokens are run in order from position 0, each
    once. Nothing is cleared for the next request: the rows after a
    position are never read.

    🎓 A card's program is of fixed shapes, so a run is of a number of
    positions fixed when it was compiled: a **bucket**. `buckets` are
    the ones there are, 1 among them, each an entry of the card's
    program. A token of the answer is a run of the bucket of 1. A
    prompt's tokens go as many to a run as fit (**prefill**): in runs of
    the largest bucket while more are left than it holds, and then the
    rest in the smallest bucket that holds them. A run of fewer tokens
    than its bucket is filled with its last token, at that token's
    position, again: the same row is written with the same keys and
    values, and the last slot's logits are the last token's.

    ⚠️ It changes `model`: its rotary positions become a table
    (`socpuppet.llama.RotaryTable`), since a run's position is not known
    until the run, and the card has no cosine.
    """

    keeps = True

    def __init__(
        self,
        model: torch.nn.Module,
        *,
        layers: dict[str, Any],
        context: int,
        buckets: Sequence[int],
    ) -> None:
        super().__init__()
        self.model = model
        self._buckets = sorted(buckets)
        # 🎓 vLLM's model for a Llama is transformers' own, its attention
        # and its linear layers replaced by vLLM's: the rotary positions
        # are still transformers' to work out.
        model.model.rotary_emb = RotaryTable(model.model.rotary_emb, context)
        self._layers = list(layers)
        self.caches = torch.nn.ModuleList(
            _Cache(layer, context) for layer in layers.values()
        )

    def forward(
        self, tokens: torch.Tensor, positions: torch.Tensor
    ) -> torch.Tensor:
        """The logits after the last of `tokens`, which are at `positions`."""
        for name, cache in zip(self._layers, self.caches, strict=True):
            attention_cache(cache.keys, cache.values, positions, name)
        hidden = self.model(tokens, positions)
        logits: torch.Tensor = self.model.compute_logits(hidden[-1:])
        return logits

    def a_run_of_each_shape(self) -> list[tuple[torch.Tensor, ...]]:
        """A run of each bucket, of position 0 alone.

        The largest first, which passes the most.
        """
        # ⚠️ Two tensors: given one twice, torch.compile would compile for
        # tokens that are their own positions, and again at the first run.
        return [
            (
                torch.zeros(bucket, dtype=torch.int64),
                torch.zeros(bucket, dtype=torch.int64),
            )
            for bucket in reversed(self._buckets)
        ]

    def runs(
        self, tokens: Sequence[int], kept: int
    ) -> list[tuple[torch.Tensor, ...]]:
        """The runs of the tokens after the first `kept`, in order.

        Each is given a bucket of tokens and their positions.
        """
        runs = []
        first = kept
        while first < len(tokens):
            left = len(tokens) - first
            bucket = next(
                (each for each in self._buckets if each >= left),
                self._buckets[-1],
            )
            last = min(len(tokens), first + bucket) - 1
            # Past the last token, that token and its position again.
            positions = [min(first + slot, last) for slot in range(bucket)]
            runs.append(
                (
                    torch.tensor([tokens[at] for at in positions]),
                    torch.tensor(positions),
                )
            )
            first = last + 1
        return runs


class Asked(NamedTuple):
    """What a step asks of one request."""

    #: The request's tokens so far, its prompt and what it was answered.
    tokens: Sequence[int]
    #: How many of them the cards have run, from the first.
    done: int
    #: How many more this step runs. The request is answered if they are
    #: all the rest: with the token that follows its last.
    scheduled: int
    #: The request's blocks of the pool, in the order of its positions:
    #: as many as its tokens so far need, or more.
    blocks: Sequence[int]


class Laid(NamedTuple):
    """A run laid out: what it is given, and whom it answers."""

    given: tuple[torch.Tensor, ...]
    #: Which of the step's requests each row of the run's output is for,
    #: in the output's order: its number among the `Asked`.
    answers: list[int]


class Shape(NamedTuple):
    """A shape a run from pages comes in: an entry of the card's program."""

    #: How many tokens it is of, of any requests.
    slots: int
    #: How many of them it gives the logits after.
    answers: int


class FromPages(torch.nn.Module):
    """🧵 A step of several requests' tokens, from a key-value cache in pages.

    🎓 vLLM keeps its key-value cache in **blocks** (pages) of
    `block_size` positions each, and its scheduler gives each request
    blocks as it grows, whichever are free. So several requests share
    one **pool**, and a step can run tokens of all of them together, a
    **batch**. `model` is vLLM's, `layers` its attention layers by name,
    `context` how many positions a request may have, and `blocks` how
    many the pool has, block 0, which is nobody's, among them.

    A run is of **slots**, each a token of some request, and is given
    for each, by vLLM's names for them:

        tokens          the token
        positions       its position in its own request
        slot_mapping    the pool's row its keys and values are written to
        block_table     its request's blocks, in order, 0 for none yet

    and `logits_indices`, the slots it is to give the logits after: the
    last token so far of each request the step answers. Each attention
    layer writes each slot's keys and values into its row of the layer's
    pool and attends to its request's rows up to it
    (`socpuppet_vllm.operations.attention_from_pages`). Compiled for a
    card, the pool is in the card's memory, and stays there from run to
    run. Nothing is cleared: a slot reads no row past its own position.

    🎓 A card's program is of fixed shapes, and `shapes` are the ones a
    run comes in, each an entry of the card's program. A step's tokens
    go as many to a run as the largest holds, each run in the smallest
    shape that holds it, and a run of fewer slots or answers than its
    shape is filled with its last again: the same row is written with
    the same keys and values, and the same logits are given twice.

    ⚠️ It changes `model`: its rotary positions become a table
    (`socpuppet.llama.RotaryTable`), since a run's positions are not
    known until the run, and the card has no cosine.
    """

    keeps = True

    def __init__(
        self,
        model: torch.nn.Module,
        *,
        layers: dict[str, Any],
        context: int,
        block_size: int,
        blocks: int,
        shapes: Sequence[Shape],
    ) -> None:
        super().__init__()
        self.model = model
        self._block_size = block_size
        #: How many blocks a request of the whole context has.
        self._blocks_a_request = -(-context // block_size)
        self._shapes = sorted(shapes)
        model.model.rotary_emb = RotaryTable(model.model.rotary_emb, context)
        self._layers = list(layers)
        self.pools = torch.nn.ModuleList(
            _Cache(layer, blocks * block_size) for layer in layers.values()
        )

    def forward(
        self,
        tokens: torch.Tensor,
        positions: torch.Tensor,
        slot_mapping: torch.Tensor,
        block_table: torch.Tensor,
        logits_indices: torch.Tensor,
    ) -> torch.Tensor:
        """The logits after each of the slots `logits_indices` names."""
        # The same rows for every layer: worked out once a run.
        rows = rows_of(block_table, self._block_size)
        for name, pool in zip(self._layers, self.pools, strict=True):
            attention_pages(
                pool.keys, pool.values, positions, slot_mapping, rows, name
            )
        hidden = self.model(tokens, positions)
        # 💡 The wanted slots' rows of the hidden states, by an embedding
        # of them rather than by indexing: the card's GATHER is it.
        logits: torch.Tensor = self.model.compute_logits(
            torch.nn.functional.embedding(logits_indices, hidden)
        )
        return logits

    def a_run_of_each_shape(self) -> list[tuple[torch.Tensor, ...]]:
        """A run of each shape, every slot token 0 at position 0.

        The shape of the most slots first, which passes the most. 💡 The
        warm-up compiles for each and runs none, the backend held back
        (`warmed_up`): nothing is written to the pool.
        """
        # ⚠️ A tensor of its own for each input: given one twice,
        # torch.compile would compile for inputs that are one another,
        # and again at the first run.
        return [
            (
                torch.zeros(shape.slots, dtype=torch.int64),
                torch.zeros(shape.slots, dtype=torch.int64),
                torch.zeros(shape.slots, dtype=torch.int64),
                torch.zeros(
                    (shape.slots, self._blocks_a_request), dtype=torch.int64
                ),
                torch.zeros(shape.answers, dtype=torch.int64),
            )
            for shape in reversed(self._shapes)
        ]

    def runs(self, asked: Sequence[Asked]) -> list[Laid]:
        """The runs of a step that asks `asked` of its requests, in order."""
        return laid_out(
            asked,
            shapes=self._shapes,
            block_size=self._block_size,
            blocks_a_request=self._blocks_a_request,
        )


def laid_out(
    asked: Sequence[Asked],
    *,
    shapes: Sequence[Shape],
    block_size: int,
    blocks_a_request: int,
) -> list[Laid]:
    """The runs from pages of a step that asks `asked` of its requests.

    The requests' scheduled tokens are the slots, in the requests' order,
    cut into runs of no more slots and answers than the largest of
    `shapes` has, which are in order. Each run is in the smallest shape
    that holds it, given what `FromPages.forward` takes. A pool's blocks
    are of `block_size` positions, and a request of the whole context
    has `blocks_a_request`. Raises ValueError for a request with no block
    for a token it is to run.
    """
    slots = [
        (which, at)
        for which, each in enumerate(asked)
        for at in range(each.done, each.done + each.scheduled)
    ]
    for which, at in slots:
        blocks = asked[which].blocks
        if at // block_size >= len(blocks):
            raise ValueError(
                f"A request has no block for position {at}: it has "
                f"{len(blocks)} blocks of {block_size} positions. vLLM's "
                "scheduler gives a request its blocks as it schedules its "
                "tokens (block_ids, and new_block_ids after): were they "
                "all passed on?"
            )
    most = shapes[-1]
    runs = []
    while slots:
        run: list[tuple[int, int]] = []
        answers: list[int] = []
        while slots and len(run) < most.slots:
            which, at = slots[0]
            answered = at == len(asked[which].tokens) - 1
            if answered and len(answers) == most.answers:
                break
            run.append(slots.pop(0))
            if answered:
                answers.append(len(run) - 1)
        shape = next(
            each
            for each in shapes
            if each.slots >= len(run) and each.answers >= len(answers)
        )
        # Past the last slot, that slot again, whole.
        filled = [*run, *[run[-1]] * (shape.slots - len(run))]
        # 💡 A run that answers nobody still gives logits, of its first
        # slot, which nobody reads.
        wanted = answers or [0]
        wanted = [*wanted, *[wanted[-1]] * (shape.answers - len(wanted))]
        runs.append(
            Laid(
                (
                    torch.tensor(
                        [asked[which].tokens[at] for which, at in filled]
                    ),
                    torch.tensor([at for _, at in filled]),
                    torch.tensor(
                        [
                            asked[which].blocks[at // block_size] * block_size
                            + at % block_size
                            for which, at in filled
                        ]
                    ),
                    torch.tensor(
                        [
                            [
                                *asked[which].blocks,
                                *[0]
                                * (blocks_a_request - len(asked[which].blocks)),
                            ]
                            for which, _ in filled
                        ]
                    ),
                    torch.tensor(wanted),
                ),
                [run[slot][0] for slot in answers],
            )
        )
    return runs


class _Cache(torch.nn.Module):
    """One attention layer's keys and values, a row a position."""

    keys: torch.Tensor
    values: torch.Tensor

    def __init__(self, layer: Any, context: int) -> None:
        super().__init__()
        shape = (context, layer.num_kv_heads, layer.head_size)
        self.register_buffer("keys", torch.zeros(shape))
        self.register_buffer("values", torch.zeros(shape))


def buckets_told(told: str | None, *, context: int) -> list[int]:
    """The buckets a worker is told to have, in order: `PREFILL`'s value.

    `told` is the numbers of tokens with commas between, or None for
    `DEFAULT_BUCKETS`, and `context` how many positions a request may
    have. The bucket of 1 is always among them. Raises ValueError for
    what is no number from 1 to the context, or for more buckets than a
    card's program has entries. ⚠️ A run of several requests' tokens
    could hold more than the context, and no bucket may: a longer run
    was not tried.
    """
    if told is None:
        return sorted({1, *(b for b in DEFAULT_BUCKETS if b <= context)})
    try:
        buckets = sorted({1, *(int(each) for each in told.split(","))})
    except ValueError:
        raise ValueError(
            f"{PREFILL} is {told!r}, and should be numbers of tokens "
            f"with commas between them, as in {PREFILL}=8,32."
        ) from None
    if buckets[0] < 1 or buckets[-1] > context:
        raise ValueError(
            f"{PREFILL} is {told!r}, and each of its numbers should be from "
            f"1 to {context}, the positions of the model's context here."
        )
    if len(buckets) > accelerator_program.ENTRIES_MOST:
        raise ValueError(
            f"{PREFILL} is {told!r}, {len(buckets)} buckets with the bucket "
            f"of 1, and a card's program has "
            f"{accelerator_program.ENTRIES_MOST} entries at most: name fewer."
        )
    return buckets


def warmed_up(
    step: Step,
    backend: CardBackend,
    *,
    layers: dict[str, Any],
) -> Callable[..., torch.Tensor]:
    """`step`, compiled for a card by `backend` for each shape of its runs.

    `layers` is vLLM's attention layers by name. The card has the program
    loaded, an entry for each shape, and has run nothing. Call it where
    vLLM's model can be called: within vLLM's configuration and forward
    context, and with no gradients.

    ⚠️ The backend is then sealed (`CardBackend.seal`): a call that
    torch.compile would compile again for, a run of another shape, say,
    is refused, since that would load the program again and lose what the
    card kept in the middle of a request. A step of 8 shapes or more is
    refused such a call by torch.compile itself, in its own words: it
    keeps no more of a model once the warm-up is over.
    """

    def compiler(graph: GraphModule, inputs: list[Any]) -> Any:
        return backend(in_socpuppets_terms(graph, layers=layers), inputs)

    made: Callable[..., torch.Tensor] = torch.compile(
        step, backend=compiler, fullgraph=True, dynamic=False
    )
    shapes = step.a_run_of_each_shape()
    with keeping_as_many_shapes_as(len(shapes)), backend.held_back():
        for inputs in shapes:
            made(*inputs)
    backend.seal()
    return made
