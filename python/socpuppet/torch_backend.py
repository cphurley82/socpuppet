"""🧵 A backend for `torch.compile` that lowers a PyTorch model for the cards.

🎓 It stands for the compiler an inference card's vendor puts under
PyTorch: IBM's Spyre, say, whose vLLM plugin compiles a model once, at
warm-up, through a `torch.compile` backend, for fixed shapes, into a
program the card keeps. Here the program is `sp.Program`'s, for
socpuppet's accelerator card, and the backend's work is
`socpuppet.lowering`'s:

    lowered = capture(model, tokens)       # the card's program, and its shapes

⚠️ PyTorch is not one of socpuppet's own dependencies: `uv sync --group
pytorch`, or `pip install torch`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import torch
from torch._decomp import core_aten_decompositions
from torch._functorch.aot_autograd import aot_module_simplified
from torch._subclasses.fake_tensor import unset_fake_temporarily
from torch.fx import GraphModule

from socpuppet.lowering import Collectives, Lowered, LoweringError, lower

#: What a backend hands torch.compile: the compiled graph's function.
type _Compiled = Callable[..., Any]


def capture(
    model: torch.nn.Module,
    *inputs: torch.Tensor,
    collectives: Collectives = None,
) -> Lowered:
    """🧵 `model`, lowered for `inputs`' shapes, and run nowhere.

    It is what `CardBackend` loads on a card, for a test, or a look at the
    program. `collectives` makes the communicator of a model that calls
    the collectives.
    """
    made: list[Lowered] = []

    def keep(lowered: Lowered) -> _Compiled:
        made.append(lowered)
        return lambda *args: (torch.zeros(lowered.output_shape),)

    compiled = torch.compile(
        model,
        backend=_Backend(keep, collectives),
        dynamic=False,
        fullgraph=True,
    )
    with torch.no_grad():
        try:
            compiled(*inputs)
        except torch._dynamo.exc.BackendCompilerFailed as failed:
            # Dynamo wraps what a backend raises: the lowering's own says
            # what to do.
            if isinstance(failed.inner_exception, LoweringError):
                raise failed.inner_exception from None
            raise
    (lowered,) = made
    return lowered


class _Backend:
    """The backend proper: core ATen by AOT Autograd, then the lowering.

    `then` is handed what the lowering made, and makes the compiled
    graph's function.
    """

    def __init__(
        self,
        then: Callable[[Lowered], _Compiled],
        collectives: Collectives,
    ) -> None:
        self._then = then
        self._collectives = collectives

    def __call__(
        self, graph: GraphModule, example_inputs: list[torch.Tensor]
    ) -> _Compiled:
        # Dynamo marks the model's weights, its parameters and buffers, as
        # static inputs: those the program carries.
        weights = [
            getattr(each, "_dynamo_static_input_type", None) is not None
            for each in example_inputs
        ]

        def compile_forward(
            aten_graph: GraphModule, _: list[torch.Tensor]
        ) -> _Compiled:
            # AOT Autograd traces with tensors that have shapes and no
            # numbers; folding needs the weights' numbers.
            with unset_fake_temporarily():
                return self._then(
                    lower(
                        aten_graph,
                        example_inputs,
                        weights=weights,
                        collectives=self._collectives,
                    )
                )

        return aot_module_simplified(
            graph,
            example_inputs,
            fw_compiler=compile_forward,
            decompositions=core_aten_decompositions(),
        )
