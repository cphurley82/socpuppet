#!/usr/bin/env python3
"""🧪 What one token of a Llama asks of a card's tensor engine.

Usage:
  PYTHONPATH=python uv run --group pytorch --group spike \
    spikes/hexagon-engine/model_step.py [--cards 1] [--model 220M]

It writes one step of a Llama in plain PyTorch, with the vLLM plugin's own
attention from pages and its RMSNorm, lowers it with socpuppet's lowering to
the program a card is given, and carries out the program's steps here, in
numpy, as the card's 🎭 stand-in engine does. It prints how many steps of
each operation there are, their multiply-accumulates and numbers, and how
long numpy took. The weights are random: the shapes are the model's.

`--cards 16` is one card's share of a model split sixteen ways. ⚠️ Its
all-reduces and all-gather are left out: there is no card to talk to.
vLLM itself is not needed, nor run.
"""

import argparse
import json
import math
import sys
import time
import types
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import torch

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / "plugins" / "vllm"))
# The plugin's operations are PyTorch but for one name they take from vLLM,
# which finds a layer by its name and is not called here.
for name in ("vllm", "vllm.utils", "vllm.utils.torch_utils"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["vllm.utils.torch_utils"]._resolve_layer_name = None  # type: ignore[attr-defined]

from socpuppet_vllm.operations import (  # noqa: E402
    attention_from_pages,
    rms_norm,
)

from socpuppet import tensor_operations as ops  # noqa: E402
from socpuppet.lowering import Lowered  # noqa: E402
from socpuppet.torch_backend import _Backend  # noqa: E402

#: What each operation is called, by its number.
NAMES = {
    number: operation.__name__.upper()  # type: ignore[attr-defined]
    for number, operation in ops.OPERATIONS.items()
}
#: The slots, and the positions of a request, the plugin serves with.
CONTEXT = 32
REQUESTS = 4


class Shape(NamedTuple):
    """A Llama's shape."""

    layers: int
    hidden: int
    heads: int
    kv_heads: int
    feed_forward: int
    tokens: int


MODELS = {
    "220M": Shape(10, 1024, 32, 8, 4096, 32128),
    "stories42M": Shape(8, 512, 8, 8, 1376, 32000),
}


class Step(torch.nn.Module):
    """One card's share of a run of the model, from pages."""

    def __init__(self, shape: Shape, cards: int) -> None:
        super().__init__()
        self.shape = shape
        self.heads = shape.heads // cards
        self.kv_heads = max(shape.kv_heads // cards, 1)
        self.size = shape.hidden // shape.heads

        def linear(inputs: int, outputs: int) -> torch.nn.Linear:
            return torch.nn.Linear(inputs, outputs, bias=False)

        hidden, share = shape.hidden, shape.feed_forward // cards
        self.table = torch.nn.Parameter(
            torch.randn(shape.tokens // cards, hidden)
        )
        self.layers = torch.nn.ModuleList(
            torch.nn.ModuleDict(
                {
                    "q": linear(hidden, self.heads * self.size),
                    "k": linear(hidden, self.kv_heads * self.size),
                    "v": linear(hidden, self.kv_heads * self.size),
                    "o": linear(self.heads * self.size, hidden),
                    "gate": linear(hidden, share),
                    "up": linear(hidden, share),
                    "down": linear(share, hidden),
                }
            )
            for _ in range(shape.layers)
        )
        self.output = linear(hidden, shape.tokens // cards)
        self.ones = torch.nn.Parameter(torch.ones(hidden))
        for layer in range(shape.layers):
            for kind in ("keys", "values"):
                self.register_buffer(
                    f"{kind}{layer}",
                    torch.zeros(REQUESTS * CONTEXT, self.kv_heads, self.size),
                )
        angles = torch.outer(
            torch.arange(CONTEXT).float(),
            10000.0 ** -(torch.arange(0, self.size, 2).float() / self.size),
        ).repeat(1, 2)
        self.register_buffer("cosines", angles.cos())
        self.register_buffer("sines", angles.sin())

    def forward(
        self,
        tokens: torch.Tensor,
        positions: torch.Tensor,
        slot_mapping: torch.Tensor,
        rows: torch.Tensor,
    ) -> torch.Tensor:
        """Each slot's logits: this card's share of them."""
        slots = tokens.shape[0]
        embed = torch.nn.functional.embedding
        x = embed(tokens, self.table)
        cosine = embed(positions, self.cosines).unsqueeze(1)
        sine = embed(positions, self.sines).unsqueeze(1)

        def turned(each: torch.Tensor) -> torch.Tensor:
            half = self.size // 2
            swapped = torch.cat((-each[..., half:], each[..., :half]), dim=-1)
            return each * cosine + swapped * sine

        for number, layer in enumerate(self.layers):
            normal = rms_norm(x, self.ones, 1e-5)
            query, key, value = (
                layer[name](normal).reshape(slots, -1, self.size)
                for name in ("q", "k", "v")
            )
            mixed = attention_from_pages(
                turned(query),
                turned(key),
                value,
                getattr(self, f"keys{number}"),
                getattr(self, f"values{number}"),
                positions,
                slot_mapping,
                rows,
                scale=self.size**-0.5,
            )
            x = x + layer["o"](mixed.reshape(slots, -1))
            normal = rms_norm(x, self.ones, 1e-5)
            gate = torch.nn.functional.silu(layer["gate"](normal))
            x = x + layer["down"](gate * layer["up"](normal))
        logits: torch.Tensor = self.output(rms_norm(x, self.ones, 1e-5))
        return logits


class Engine:
    """Carries out a program's steps here, and counts what they are."""

    def __init__(self, lowered: Lowered) -> None:
        self.lowered = lowered
        self.program = lowered.program
        self.memory: dict[Any, bytearray] = {}
        for tensor in (*self.program._constants, *self.program._uncarried):
            self.memory[tensor] = bytearray(tensor.data or tensor.length)

    def _view(self, tensor: Any) -> memoryview:
        whole, offset = self.program._parts.get(tensor, (tensor, 0))
        return memoryview(self.memory[whole])[offset : offset + tensor.length]

    def run(self, given: bytes) -> tuple[bytes, dict[str, Any]]:
        """A run on the input `given`: its output, and what it was."""
        entry = self.program._entries[0]
        self._view(entry.input)[: len(given)] = given
        steps: Counter[str] = Counter()
        numbers: Counter[str] = Counter()
        macs: Counter[str] = Counter()
        took: Counter[str] = Counter()
        for step in self.program._steps:
            name = NAMES[step.operation]
            operands = [self._view(each).toreadonly() for each in step.operands]
            started = time.perf_counter()
            result = ops.OPERATIONS[step.operation](operands, step.parameters)
            self._view(step.result)[:] = memoryview(result).cast("B")
            took[name] += time.perf_counter() - started
            steps[name] += 1
            numbers[name] += step.result.length // 4
            if name in ("MATMUL", "LINEAR", "BATCH_MATMUL"):
                macs[name] += math.prod(step.parameters)
        return bytes(self._view(entry.output)), {
            "steps": dict(steps),
            "all_steps": steps.total(),
            "results_numbers": dict(numbers),
            "macs": dict(macs),
            "all_macs": macs.total(),
            "numpy_ms": {each: round(s * 1e3, 2) for each, s in took.items()},
            "all_numpy_ms": round(took.total() * 1e3, 1),
        }


def main() -> int:
    """Lower a step, and run it. Returns the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cards", type=int, default=1)
    parser.add_argument("--model", choices=MODELS, default="220M")
    parser.add_argument("--slots", type=int, default=1)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    torch.manual_seed(1975)
    model = Step(MODELS[args.model], args.cards).eval()
    engines: list[Engine] = []

    def load(lowered: Lowered) -> Callable[..., tuple[torch.Tensor]]:
        engines.append(Engine(lowered))

        def compiled(*inputs: torch.Tensor) -> tuple[torch.Tensor]:
            given = lowered.input_bytes([inputs[at] for at in lowered.given])
            output, said = engines[0].run(given)
            print(json.dumps(said))
            return (lowered.output_tensor(output),)

        return compiled

    slots = torch.arange(args.slots)
    inputs = (
        slots + 1,
        slots,
        slots,
        torch.arange(CONTEXT).expand(args.slots, CONTEXT).clone(),
    )
    with torch.no_grad():
        expected = model(*inputs)
        compiled = torch.compile(
            model, backend=_Backend(load, None, lambda: None), dynamic=False
        )
        for _ in range(args.runs):
            answer = compiled(*inputs)
    print(
        "largest difference from PyTorch:",
        float((answer - expected).abs().max()),
        "of",
        float(expected.abs().max()),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
