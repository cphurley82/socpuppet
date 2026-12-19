# Which graph the torch backend lowers: an experiment 🧪

A short experiment for milestone M53 in [roadmap.md](../../docs/roadmap.md): which of PyTorch's graphs `socpuppet.torch_backend` should turn into the accelerator card's steps. A spike: nothing outside `spikes/` depends on it, and none of it is built by CMake.

```sh
uv sync --group pytorch
uv run python spikes/torch-lowering/explore.py
uv run --with onnx --with onnxscript python spikes/torch-lowering/explore.py onnx
```

## What was tried

`explore.py` builds a tiny Llama with transformers (SmolLM2's shape: RMSNorm, rotary positions, a SiLU-gated feed-forward block, grouped-query attention with 9 heads and 3 for the keys and values, tied embeddings; 2 layers of 72 numbers, a vocabulary of 256, weights from a seed) and captures it for 16 tokens three ways:

1. **`torch.compile`**, with a backend of ours that hands Dynamo's graph to AOT Autograd with PyTorch's decompositions to core ATen, the small set of operations PyTorch keeps its others in terms of. This is what vLLM's model runner hands a backend, so M54 needs it whatever is chosen.
2. **`torch.export`**, decomposed the same way.
3. **ONNX**, by `torch.onnx.export`, with the operations borrowed from ONNX's own numpy reference implementation (`onnx.reference`).

## What it found

| Graph | Calls | Kinds of operation | Notes |
|---|---|---|---|
| `torch.compile` and AOT, core ATen | 270 | 38 | every input in the order Dynamo was handed it; the weights are inputs that Dynamo marks as static |
| `torch.export`, core ATen | 286 | 39 | the same operations, and a signature that names the weights |
| the first, once what does not depend on the tokens is worked out ahead of time | 201 | 25 | with transformers' `sdpa` attention: its decomposition guards against a row with nothing to attend to (`eq`, `any`, `logical_not`, `where`) |
| the same, with transformers' `eager` attention | 181 | 19 | matrix multiplies (`mm`, `bmm`), `add`, `mul`, `pow`, `rsqrt`, `mean`, `neg`, `sigmoid`, `_softmax`, `embedding`, `permute`, `slice`, `cat`, `expand`, and views |
| ONNX | 138 | 19 | its exporter folds the mask and the rotary tables itself; ONNX's numpy reference agrees with PyTorch within 3.6 × 10⁻⁷ |

- **Most of the graph does not depend on the tokens.** The positions, the causal mask and the rotary tables are worked out from shapes alone. With shapes fixed (shape B), they are worked out once, on this machine's CPU by PyTorch itself, and the card is handed the answers as constants.
- **The two PyTorch graphs are the same operations**, so one lowering takes either.
- **ONNX's graph is smaller only because its exporter folds**, which the first does too once folded, and needs a second capture beside the one vLLM hands a backend, and onnx and onnxscript besides.

## The choice

**`torch.compile`'s graph, after AOT Autograd's decomposition to core ATen, with what does not depend on the inputs worked out ahead of time by PyTorch, and the rest lowered to a few general operations of the tensor engine.** By *borrow before building*: PyTorch's own capture (Dynamo), decompositions (`core_aten_decompositions`) and arithmetic for everything a card need not do, and no second exporter; and because M54's vLLM hands a backend exactly this graph. Transformers' `eager` attention is asked for, whose graph is plain multiplies and a softmax, where `sdpa`'s decomposition adds five operations to guard a case a causal mask never has.
