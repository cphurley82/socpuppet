"""🧵 A step of vLLM's model, as a worker compiles it for its card.

A **step** is what a worker does for one token of an answer: the model,
run on its card for the request's tokens so far, gives the logits of the
token that comes next. Here a step is a module that `compiled` hands
torch.compile, with the cards' backend, and that says which runs a
request's tokens take (`runs`):

    WholeContext   one run a token, of every token so far, padded to
                   the context: the card keeps nothing between two

The model is vLLM's own, loaded by vLLM for the worker's rank, and its
graph has vLLM's operations in it, which `compiled` puts in the cards'
terms (`socpuppet_vllm.operations`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol

import torch
from torch.fx import GraphModule

from socpuppet.torch_backend import CardBackend
from socpuppet_vllm.operations import in_socpuppets_terms


class Step(Protocol):
    """What a worker asks of a step, besides the module torch.compile takes."""

    @property
    def keeps(self) -> bool:
        """Whether a card keeps what a run leaves it.

        If so, a request's next step rests on the runs before it, which
        are not done again while the card has what they left.
        """
        ...

    def runs(self, tokens: Sequence[int]) -> list[tuple[torch.Tensor, ...]]:
        """What each run is given that the token after `tokens` rests on.

        In the order they are run in.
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

    def runs(self, tokens: Sequence[int]) -> list[tuple[torch.Tensor, ...]]:
        """One run: of every token so far."""
        padded = [*tokens, *[0] * (self._context - len(tokens))]
        return [(torch.tensor(padded), torch.tensor([len(tokens) - 1]))]


def compiled(
    step: torch.nn.Module,
    backend: CardBackend,
    *,
    rank: int,
    layers: dict[str, Any],
) -> Callable[..., torch.Tensor]:
    """`step`, compiled for a card by `backend` at its first call.

    `rank` is the card's place in the tensor-parallel group, and `layers`
    vLLM's attention layers by name.
    """

    def compiler(graph: GraphModule, inputs: list[Any]) -> Any:
        return backend(
            in_socpuppets_terms(graph, rank=rank, layers=layers), inputs
        )

    made: Callable[..., torch.Tensor] = torch.compile(
        step, backend=compiler, fullgraph=True, dynamic=False
    )
    return made
