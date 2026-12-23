"""🧵 vLLM's own operations in a model's graph, in terms the cards can run.

vLLM's layers call operations of vLLM's own where a GPU would run a
kernel of its own: its collectives (`vllm.all_reduce`, `vllm.all_gather`),
its attention, which reads and writes its key-value cache
(`vllm.unified_kv_cache_update`, `vllm.unified_attention_with_output`),
and its RMSNorm (`vllm_ir.rms_norm`). `in_socpuppets_terms` rewrites a
graph from torch.compile, before the cards' backend lowers it, so that
each calls instead a function of plain PyTorch and socpuppet's own
collectives, which the lowering takes (`socpuppet.lowering`):

    vllm.all_reduce(x)             ─▶  socpuppet.all_reduce(x)
    vllm.all_gather(x)             ─▶  x in its place among 0s, all-reduced
    vllm_ir.rms_norm(x, w, eps)    ─▶  x / √(mean(x²) + eps) · w
    vllm.unified_kv_cache_update   ─▶  nothing: there is no cache
    vllm.unified_attention_...     ─▶  causal attention of the context

⚠️ There is no key-value cache: each run reads the whole context afresh,
as `socpuppet.llama.answer` does, so attention is of the queries, keys and
values of this run alone, masked so that each position sees itself and
the ones before it. 🎓 A GPU's attention reads the keys and values of the
earlier positions from the cache instead, and works out only the new
ones'.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import torch
from torch.fx import GraphModule, Node
from vllm.utils.torch_utils import _resolve_layer_name

from socpuppet.lowering import all_reduce


def in_socpuppets_terms(
    graph: GraphModule, *, rank: int, layers: dict[str, Any]
) -> GraphModule:
    """`graph` with vLLM's operations put in terms the cards can run.

    `rank` is this card's place in the tensor-parallel group, and `layers`
    vLLM's attention layers by name, for their heads and scale. Raises
    ValueError for an operation of vLLM's that has no such terms here.
    """
    for node in graph.graph.nodes:
        if node.op != "call_function":
            continue
        name = _name_of(node.target)
        if name is None or not name.startswith(("vllm::", "vllm_ir::")):
            continue
        rewrite = _REWRITES.get(name)
        if rewrite is None:
            raise ValueError(
                f"The model calls vLLM's {name}, which socpuppet's plugin "
                "has no terms for: give socpuppet_vllm.operations a rewrite "
                "of it, in PyTorch's operations and socpuppet's collectives."
            )
        rewrite(graph, node, rank=rank, layers=layers)
    graph.recompile()
    return graph


def causal_attention(
    query: torch.Tensor,
    key: torch.Tensor,
    value: torch.Tensor,
    *,
    scale: float,
) -> torch.Tensor:
    """Each position's mix of the values of itself and the ones before it.

    `query` is (positions, heads, head size), and `key` and `value`
    (positions, their heads, head size), each of their heads shared by as
    many of the queries' (grouped-query attention). Returns the mix as the
    queries are shaped.
    """
    positions, heads, _ = query.shape
    queries = query.transpose(0, 1)
    scores = torch.bmm(queries, _by_head(key, heads).transpose(1, 2)) * scale
    mask = torch.full((positions, positions), float("-inf")).triu(1)
    weights = torch.softmax(scores + mask, dim=-1)
    return torch.bmm(weights, _by_head(value, heads)).transpose(0, 1)


def attention_from_a_cache(
    query: torch.Tensor,
    key: torch.Tensor,
    value: torch.Tensor,
    keys: torch.Tensor,
    values: torch.Tensor,
    position: torch.Tensor,
    *,
    scale: float,
) -> torch.Tensor:
    """One position's mix of the values kept up to it, its own among them.

    `query` is the position's, (1, heads, head size), and `key` and
    `value` its keys and values, (1, their heads, head size). They are
    written into the row `position` of `keys` and `values`, the cache,
    each (context, their heads, head size), and the mix is of the rows up
    to that one: what `causal_attention` of every position so far gives
    the last. 💡 The rows after it are never read, so a request starts at
    position 0 with nothing cleared.
    """
    keys.index_copy_(0, position, key)
    values.index_copy_(0, position, value)
    heads = query.shape[1]
    queries = query.transpose(0, 1)
    scores = torch.bmm(queries, _by_head(keys, heads).transpose(1, 2)) * scale
    seen = torch.arange(keys.shape[0]) <= position
    weights = torch.softmax(torch.where(seen, scores, float("-inf")), dim=-1)
    return torch.bmm(weights, _by_head(values, heads)).transpose(0, 1)


def _by_head(x: torch.Tensor, heads: int) -> torch.Tensor:
    """Keys or values, with a row for each of the queries' `heads`.

    `x` is (positions, their heads, head size), and each of their heads
    is shared by as many of the queries' as it takes to make `heads`:
    (heads, positions, head size).
    """
    positions, kv_heads, size = x.shape
    shared = heads // kv_heads
    x = x.transpose(0, 1)
    if shared > 1:
        x = (
            x.unsqueeze(1)
            .expand(kv_heads, shared, positions, size)
            .reshape(heads, positions, size)
        )
    return x


def rms_norm(
    x: torch.Tensor, weight: torch.Tensor, epsilon: float
) -> torch.Tensor:
    """Each row over its root mean square, times `weight`: RMSNorm."""
    return x * torch.rsqrt(x.pow(2).mean(-1, keepdim=True) + epsilon) * weight


# ---- The rewrites, one for each of vLLM's operations.


def _all_reduce(graph: GraphModule, node: Node, **_: Any) -> None:
    node.target = all_reduce
    node.args = node.args[:1]
    node.kwargs = {}


def _all_gather(graph: GraphModule, node: Node, *, rank: int, **_: Any) -> None:
    x, dim, size = node.args[:3]
    if dim != -1:
        raise ValueError(
            f"vLLM gathers along dimension {dim}, and socpuppet's plugin "
            "gathers along the last alone."
        )
    node.target = _gathered
    node.args = (x, rank, size)
    node.kwargs = {}


def _gathered(x: torch.Tensor, rank: int, size: int) -> torch.Tensor:
    """Every rank's `x` side by side: each in its place, among 0s, summed."""
    parts = [torch.zeros(x.shape)] * size
    parts[rank] = x
    return all_reduce(torch.cat(parts, dim=-1))


def _rms_norm(graph: GraphModule, node: Node, **_: Any) -> None:
    x, weight, epsilon = node.args[:3]
    node.target = rms_norm
    node.args = (x, weight, epsilon)
    node.kwargs = {}


def _no_cache(graph: GraphModule, node: Node, **_: Any) -> None:
    node.target = _nothing_cached
    node.args = node.args[:2]
    node.kwargs = {}


def _nothing_cached(key: torch.Tensor, value: torch.Tensor) -> torch.Tensor:
    """What vLLM's cache update hands its attention, to keep their order."""
    return torch.empty(0)


def _attention(
    graph: GraphModule, node: Node, *, layers: dict[str, Any], **_: Any
) -> None:
    query, key, value, output, name = node.args[:5]
    layer = layers[_layer_name(name)]
    node.target = _attend_into
    node.args = (query, key, value, output, float(layer.impl.scale))
    node.kwargs = {}


def _attend_into(
    query: torch.Tensor,
    key: torch.Tensor,
    value: torch.Tensor,
    output: torch.Tensor,
    scale: float,
) -> None:
    """VLLM's attention writes into `output`: so does this."""
    output.copy_(causal_attention(query, key, value, scale=scale))


_REWRITES: dict[str, Callable[..., None]] = {
    "vllm::all_reduce": _all_reduce,
    "vllm::all_gather": _all_gather,
    "vllm_ir::rms_norm": _rms_norm,
    "vllm::unified_kv_cache_update": _no_cache,
    "vllm::unified_attention_with_output": _attention,
}


def _name_of(target: Any) -> str | None:
    """An operation's qualified name, `library::name`, whatever its form."""
    if isinstance(target, torch._ops.OpOverload):
        return str(target.name())
    if isinstance(target, torch._ops.OpOverloadPacket):
        return str(target._qualified_op_name)
    return None


def _layer_name(node: Any) -> str:
    """The name of the attention layer an operation of vLLM's is handed.

    🎓 vLLM hands it as an object of its own (`LayerName`), which Dynamo
    makes an input of the graph, its value kept beside it, rather than a
    constant, so that one graph serves every layer.
    """
    if isinstance(node, Node):
        node = node.meta["example_value"].real_obj
    return str(_resolve_layer_name(node))
