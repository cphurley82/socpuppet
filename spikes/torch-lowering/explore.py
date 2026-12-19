"""Which graph a lowering to the tensor engine should take: an experiment.

Run: uv run --group pytorch python spikes/torch-lowering/explore.py
     uv run --group pytorch --with onnx --with onnxscript \
         python spikes/torch-lowering/explore.py onnx

It builds a tiny Llama (SmolLM2's shape, small sizes, seeded weights) and
captures it each way, printing the operations its graph has:

1. torch.compile with a backend of ours, after AOT Autograd's
   decomposition to core ATen operations (what vLLM will hand a backend);
2. torch.export, decomposed to core ATen operations the same way;
3. what is left of the first once everything that does not depend on the
   tokens is worked out ahead of time, with transformers' two attentions;
4. with `onnx`, ONNX by torch.onnx.export, run by ONNX's numpy reference
   and compared with PyTorch.
"""

import collections
import sys
import time

import torch
from torch._decomp import core_aten_decompositions
from torch._functorch.aot_autograd import aot_module_simplified
from transformers import LlamaConfig, LlamaForCausalLM

CONTEXT = 16


def tiny(attention="sdpa"):
    """A Llama of SmolLM2's shape, small, with weights from a seed."""
    torch.manual_seed(1975)
    config = LlamaConfig(
        vocab_size=256,
        hidden_size=72,
        intermediate_size=192,
        num_hidden_layers=2,
        num_attention_heads=9,
        num_key_value_heads=3,
        max_position_embeddings=64,
        rms_norm_eps=1e-5,
        rope_theta=100000.0,
        tie_word_embeddings=True,
        use_cache=False,
        attn_implementation=attention,
    )
    return LlamaForCausalLM(config).eval()


def tokens():
    """The tokens every capture is traced with: 0 to CONTEXT - 1."""
    return torch.arange(CONTEXT).reshape(1, CONTEXT)


def print_operations(name, nodes, *, seconds=None):
    """Print how many calls of each operation `nodes` make."""
    ops = collections.Counter(
        str(node.target) for node in nodes if node.op == "call_function"
    )
    took = "" if seconds is None else f", {seconds:.2f} s"
    print(f"== {name}: {sum(ops.values())} calls, {len(ops)} kinds{took}")
    for op, count in sorted(ops.items()):
        print(f"   {count:4} {op}")


def compiled_graph(model):
    """The core ATen graph a torch.compile backend is handed.

    And the inputs it is called with.
    """
    seen = {}

    def backend(gm, example_inputs):
        def inner(graph_module, inputs):
            seen["graph"] = graph_module.graph
            seen["inputs"] = inputs
            return graph_module.forward

        return aot_module_simplified(
            gm,
            example_inputs,
            fw_compiler=inner,
            decompositions=core_aten_decompositions(),
        )

    torch._dynamo.reset()
    compiled = torch.compile(model, backend=backend, dynamic=False)
    with torch.no_grad():
        compiled(tokens())
    return seen["graph"], seen["inputs"]


def by_compile(model):
    """Capture `model` with torch.compile, and print its operations."""
    start = time.perf_counter()
    graph, _ = compiled_graph(model)
    print_operations(
        "torch.compile + AOT, core ATen",
        graph.nodes,
        seconds=time.perf_counter() - start,
    )


def by_export(model):
    """Capture `model` with torch.export, and print its operations."""
    start = time.perf_counter()
    exported = torch.export.export(model, (tokens(),))
    exported = exported.run_decompositions(core_aten_decompositions())
    print_operations(
        "torch.export, core ATen",
        exported.graph.nodes,
        seconds=time.perf_counter() - start,
    )


def left_once_folded(model, attention):
    """The calls that depend on the tokens: all a card has to do."""
    graph, inputs = compiled_graph(model)
    placeholders = [n for n in graph.nodes if n.op == "placeholder"]
    live = {
        node
        for node, value in zip(placeholders, inputs, strict=True)
        if value.dtype == torch.int64
    }
    for node in graph.nodes:
        if node.op == "call_function" and live & set(node.all_input_nodes):
            live.add(node)
    print_operations(f"left once folded, {attention} attention", live)


def by_onnx(model):
    """Export `model` to ONNX, and run it with ONNX's reference."""
    import numpy as np
    import onnx
    from onnx.reference import ReferenceEvaluator

    start = time.perf_counter()
    proto = torch.onnx.export(model, (tokens(),), dynamo=True).model_proto
    ops = collections.Counter(node.op_type for node in proto.graph.node)
    seconds = time.perf_counter() - start
    print(
        f"== ONNX: {sum(ops.values())} nodes, {len(ops)} kinds, {seconds:.2f} s"
    )
    for op, count in sorted(ops.items()):
        print(f"   {count:4} {op}")
    onnx.checker.check_model(proto)
    feeds = {proto.graph.input[0].name: tokens().numpy()}
    (logits, *_) = ReferenceEvaluator(proto).run(None, feeds)
    with torch.no_grad():
        expected = model(tokens()).logits.numpy()
    difference = np.abs(logits - expected).max()
    print(f"   ONNX's reference against PyTorch, at most {difference:.3g}")


def main():
    """Every capture, in turn."""
    by_compile(tiny())
    by_export(tiny())
    for attention in ("sdpa", "eager"):
        left_once_folded(tiny(attention), attention)
    if "onnx" in sys.argv[1:]:
        by_onnx(tiny())


if __name__ == "__main__":
    main()
