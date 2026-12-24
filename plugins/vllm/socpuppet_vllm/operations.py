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
    vllm.all_gather(x)             ─▶  socpuppet.all_gather(x), side by side
    vllm_ir.rms_norm(x, w, eps)    ─▶  x / √(mean(x²) + eps) · w
    vllm.unified_kv_cache_update   ─▶  nothing: the attention writes it
    vllm.unified_attention_...     ─▶  attention from a key-value cache,
                                       or causal attention of the context

🎓 A **key-value cache** keeps each position's keys and values once they
are worked out, so that the next token's run works out its own alone and
reads the rest. vLLM's attention finds its cache outside the graph, by its
layer's name, in pages a GPU's kernel knows how to read. The cards' cache
is plainer: two tensors a layer, a row a position, which the program
keeps in the card's memory from run to run (`attention_from_a_cache`). A
step says where each layer's are with `attention_cache`, and a run is
then of one token and its position, or of several of a prompt's.

A graph that names no cache reads the whole context afresh at each run,
as `socpuppet.llama.answer` does: attention is of the queries, keys and
values of that run alone, masked so that each position sees itself and
the ones before it (`causal_attention`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import torch
from torch.fx import GraphModule, Node
from vllm.utils.torch_utils import _resolve_layer_name

from socpuppet.lowering import all_gather, all_reduce


@torch.library.custom_op("socpuppet::attention_cache", mutates_args=())
def attention_cache(
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    layer: str,
) -> None:
    """Say where an attention layer keeps its keys and values, in a graph.

    The layer of vLLM's named `layer` keeps them in `keys` and `values`,
    each (context, its heads of keys and values, head size), and this run
    is of the positions `positions`. 🎓 It computes nothing. A model's
    step calls it so that the two tensors are in the graph torch.compile
    makes of the step, where `in_socpuppets_terms` finds them and hands
    them to the layer's attention: vLLM's own attention is handed its
    layer's name alone, and finds its cache outside the graph.
    """


@attention_cache.register_fake
def _(
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    layer: str,
) -> None:
    return None


@torch.library.custom_op("socpuppet::attention_pages", mutates_args=())
def attention_pages(
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    slot_mapping: torch.Tensor,
    rows: torch.Tensor,
    layer: str,
) -> None:
    """Say where an attention layer keeps several requests' keys and values.

    As `attention_cache` does for one request's: the layer of vLLM's named
    `layer` keeps them in `keys` and `values`, a pool the requests share,
    and this run's slots are at `positions` of their requests, write the
    rows `slot_mapping` and read the rows `rows` (`attention_from_pages`).
    """


@attention_pages.register_fake
def _(
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    slot_mapping: torch.Tensor,
    rows: torch.Tensor,
    layer: str,
) -> None:
    return None


def in_socpuppets_terms(
    graph: GraphModule, *, layers: dict[str, Any]
) -> GraphModule:
    """`graph` with vLLM's operations put in terms the cards can run.

    `layers` is vLLM's attention layers by name, for their heads and
    scale. A call of `attention_cache` is taken out, and the layer it
    names attends from the keys and values it says. Raises ValueError for
    an operation of vLLM's that has no such terms here.
    """
    kept = _caches_said(graph)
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
        rewrite(graph, node, layers=layers, kept=kept)
    graph.recompile()
    return graph


#: The operations a step says its layers' caches with, and what attends
#: from what each says.
_CACHES: dict[str, Callable[..., None]] = {}


def _caches_said(
    graph: GraphModule,
) -> dict[str, tuple[Callable[..., None], tuple[Node, ...]]]:
    """Where `graph` says its attention layers keep their keys and values.

    By the layer's name: what attends from such a cache, and what the
    cache's operation was called with before the layer's name
    (`attention_cache`, or `attention_pages`). The calls are taken out of
    the graph: they have said what they had to.
    """
    kept = {}
    for node in list(graph.graph.nodes):
        if node.op != "call_function":
            continue
        attend = _CACHES.get(_name_of(node.target) or "")
        if attend is not None:
            *said, layer = node.args
            kept[layer] = (attend, tuple(said))
            graph.graph.erase_node(node)
    return kept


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
    positions: torch.Tensor,
    *,
    scale: float,
) -> torch.Tensor:
    """Each position's mix of the values kept up to it, its own among them.

    `query` is the positions', (positions, heads, head size), and `key`
    and `value` their keys and values, (positions, their heads, head
    size): one position's, or several that follow one another. They are
    written into the rows `positions` of `keys` and `values`, the cache,
    each (context, their heads, head size), and each position's mix is of
    the rows up to its own: what `causal_attention` of every position so
    far gives it. 💡 The rows after a position are never read, so a
    request starts at position 0 with nothing cleared. ⚠️ A position
    given twice must come with the same key and value each time: which of
    two that differ its row keeps is not said.
    """
    keys.index_copy_(0, positions, key)
    values.index_copy_(0, positions, value)
    heads = query.shape[1]
    queries = query.transpose(0, 1)
    scores = torch.bmm(queries, _by_head(keys, heads).transpose(1, 2)) * scale
    # A row of truths for each position: the rows of the cache up to it.
    seen = torch.arange(keys.shape[0]) <= positions.unsqueeze(1)
    weights = torch.softmax(torch.where(seen, scores, float("-inf")), dim=-1)
    return torch.bmm(weights, _by_head(values, heads)).transpose(0, 1)


def rows_of(block_table: torch.Tensor, block_size: int) -> torch.Tensor:
    """The pool's row of each position of each slot's request.

    `block_table` is (slots, blocks a request): the blocks of each slot's
    request, in the order of its positions, each `block_size` rows of the
    pool, block 0 from row 0. Returns (slots, the positions of a
    request's blocks): the row of the request's position 0, of its
    position 1, and so on, to the end of its last block.
    """
    slots = block_table.shape[0]
    first = block_table.unsqueeze(2) * block_size
    return (first + torch.arange(block_size)).reshape(slots, -1)


def attention_from_pages(
    query: torch.Tensor,
    key: torch.Tensor,
    value: torch.Tensor,
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    slot_mapping: torch.Tensor,
    rows: torch.Tensor,
    *,
    scale: float,
) -> torch.Tensor:
    """Each slot's mix of the values its own request keeps, up to its own.

    🎓 A run's **slots** are tokens of any requests: `query` is theirs,
    (slots, heads, head size), `key` and `value` their keys and values,
    (slots, their heads, head size), and `positions` each one's position
    in its own request. `keys` and `values` are a pool that the requests
    share, (rows, their heads, head size). Each slot's key and value are
    written to the pool's row `slot_mapping` says, and its mix is of the
    rows `rows` gives its request, (slots, context), up to its position:
    what `causal_attention` of its request's tokens alone gives it. The
    names are vLLM's, whose scheduler says which rows are whose
    (`rows_of` its block table).

    💡 A slot reads nothing past its own position, so what a request's
    rows held before it, and the rows of a block it has not been given,
    are no part of an answer. ⚠️ A row given twice in a run must come
    with the same key and value each time.
    """
    keys.index_copy_(0, slot_mapping, key)
    values.index_copy_(0, slot_mapping, value)
    slots, heads, size = query.shape
    context = rows.shape[1]
    scores = torch.bmm(
        query.reshape(slots * heads, 1, size),
        _of_each_slot(keys, rows, heads).transpose(1, 2),
    )
    # A row of truths for each slot: its request's positions up to its own,
    # and the same for each of its heads.
    seen = (torch.arange(context) <= positions.unsqueeze(1)).unsqueeze(1)
    seen = seen.expand(slots, heads, context).reshape(slots * heads, 1, context)
    weights = torch.softmax(
        torch.where(seen, scores * scale, float("-inf")), dim=-1
    )
    mixed = torch.bmm(weights, _of_each_slot(values, rows, heads))
    return mixed.reshape(slots, heads, size)


def _of_each_slot(
    pool: torch.Tensor, rows: torch.Tensor, heads: int
) -> torch.Tensor:
    """A pool's keys or values at each slot's `rows`, for each query head.

    `pool` is (rows, their heads, head size) and `rows` (slots, context).
    Each of their heads is shared by as many of the queries' as it takes
    to make `heads`: (slots times heads, context, head size).
    """
    slots, context = rows.shape
    _, kv_heads, size = pool.shape
    # 💡 A lookup of rows by their numbers, as a table of embeddings is
    # read: the card's GATHER.
    its = torch.nn.functional.embedding(
        rows.reshape(-1), pool.reshape(pool.shape[0], kv_heads * size)
    )
    its = its.reshape(slots, context, kv_heads, size).permute(0, 2, 1, 3)
    shared = heads // kv_heads
    if shared > 1:
        its = its.unsqueeze(2).expand(slots, kv_heads, shared, context, size)
    return its.reshape(slots * heads, context, size)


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


def _all_gather(graph: GraphModule, node: Node, **_: Any) -> None:
    x, dim, size = node.args[:3]
    if dim != -1:
        raise ValueError(
            f"vLLM gathers along dimension {dim}, and socpuppet's plugin "
            "gathers along the last alone."
        )
    node.target = _gathered
    node.args = (x, size)
    node.kwargs = {}


def _gathered(x: torch.Tensor, size: int) -> torch.Tensor:
    """Every rank's `x` side by side along the last dimension, by rank.

    `size` is how many ranks there are. 🎓 The collective gathers along
    the first dimension, as PyTorch's does, and this moves each rank's
    share to its place in each row, as vLLM does around PyTorch's.
    """
    by_rank = all_gather(x, size).reshape(size, *x.shape)
    # The ranks go just before the last dimension, and the two are made one.
    return by_rank.movedim(0, -2).reshape(*x.shape[:-1], -1)


def _rms_norm(graph: GraphModule, node: Node, **_: Any) -> None:
    x, weight, epsilon = node.args[:3]
    node.target = rms_norm
    node.args = (x, weight, epsilon)
    node.kwargs = {}


def _no_cache_update(graph: GraphModule, node: Node, **_: Any) -> None:
    node.target = _nothing_cached
    node.args = node.args[:2]
    node.kwargs = {}


def _nothing_cached(key: torch.Tensor, value: torch.Tensor) -> torch.Tensor:
    """What vLLM's cache update hands its attention, to keep their order."""
    return torch.empty(0)


def _attention(
    graph: GraphModule,
    node: Node,
    *,
    layers: dict[str, Any],
    kept: dict[str, tuple[Callable[..., None], tuple[Node, ...]]],
    **_: Any,
) -> None:
    query, key, value, output, name = node.args[:5]
    layer = _layer_name(name)
    scale = float(layers[layer].impl.scale)
    if layer in kept:
        node.target, said = kept[layer]
        node.args = (query, key, value, output, *said, scale)
    else:
        node.target = _attend_into
        node.args = (query, key, value, output, scale)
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


def _attend_from_a_cache_into(
    query: torch.Tensor,
    key: torch.Tensor,
    value: torch.Tensor,
    output: torch.Tensor,
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    scale: float,
) -> None:
    """The same, of the run's positions, from the keys and values kept."""
    output.copy_(
        attention_from_a_cache(
            query, key, value, keys, values, positions, scale=scale
        )
    )


def _attend_from_pages_into(
    query: torch.Tensor,
    key: torch.Tensor,
    value: torch.Tensor,
    output: torch.Tensor,
    keys: torch.Tensor,
    values: torch.Tensor,
    positions: torch.Tensor,
    slot_mapping: torch.Tensor,
    rows: torch.Tensor,
    scale: float,
) -> None:
    """The same, of a run's slots, from the pool their requests share."""
    output.copy_(
        attention_from_pages(
            query,
            key,
            value,
            keys,
            values,
            positions,
            slot_mapping,
            rows,
            scale=scale,
        )
    )


_CACHES["socpuppet::attention_cache"] = _attend_from_a_cache_into
_CACHES["socpuppet::attention_pages"] = _attend_from_pages_into

_REWRITES: dict[str, Callable[..., None]] = {
    "vllm::all_reduce": _all_reduce,
    "vllm::all_gather": _all_gather,
    "vllm_ir::rms_norm": _rms_norm,
    "vllm::unified_kv_cache_update": _no_cache_update,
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
