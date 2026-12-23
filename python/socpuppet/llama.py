"""🧵 Language models of Llama's shape, for the cards: a tiny one, and splits.

🎓 Llama is Meta's family of language models, and its shape is most open
models' now: a table of embeddings, then layers of attention and a
feed-forward block, each with a root mean square normalization (RMSNorm)
before it, positions given by rotating the queries and keys (rotary
positions), a feed-forward block gated by SiLU, and fewer heads for the
keys and values than for the queries (grouped-query attention).
Hugging Face's SmolLM2 is one, as small as an honest language model
comes: 135 million weights.

- `tiny` is a model of that shape, with SmolLM2's oddities (9 heads, 3 for
  the keys and values, the embeddings tied to the output) and small
  sizes, its weights from a seed: what the quick tests compile, with no
  download. Its tokens are bytes.
- `tensor_parallel` and `pipeline_stage` split a model across cards, a
  part for each, calling the collectives where the parts meet
  (`socpuppet.lowering.all_reduce`, `send` and `receive`), as vLLM's
  tensor-parallel layers and pipeline stages do.
- `answer` is the host's side: greedy tokens, a run a token, on a context
  of fixed length.
- `WithACache` is a model, or a card's part of one, that keeps a
  key-value cache, transformers' own, and is called a token at a time;
  `answer_from_a_cache` is the host's side of that.
- `fetch_smollm2` and `smollm2` are the real one, from the Hugging Face
  Hub, at a revision pinned here; its tokenizer runs on the host.
- `fetch_smol_llama_220m` fetches a Llama whose 32 heads split sixteen
  ways, as SmolLM2's 9 do not: what vLLM serves from a grid of sixteen
  cards (docs/vllm-plugin.md).

⚠️ PyTorch and transformers are not socpuppet's own dependencies: `uv sync
--group pytorch`.
"""

from __future__ import annotations

import copy
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import torch
from huggingface_hub import snapshot_download
from transformers import LlamaConfig, LlamaForCausalLM, StaticCache
from transformers.masking_utils import create_causal_mask

from socpuppet.lowering import all_reduce, receive, send

#: What the tiny model is asked, how many tokens it answers with, and how
#: many tokens a run reads at once: its prompt and its answer together.
PROMPT = "the puppet show begins"
TOKENS = 8
CONTEXT = 32
#: The seed its weights come from, unless it is given another.
SEED = 1975

#: SmolLM2-135M, Hugging Face's, under the Apache License 2.0, at the
#: revision of its repository the tests were written against.
SMOLLM2 = "HuggingFaceTB/SmolLM2-135M"
SMOLLM2_REVISION = "93efa2f097d58c2a74874c7e644dbc9b0cee75a2"
#: Its files that a run needs: its config, its weights (269 MB of bf16
#: floats) and its tokenizer.
SMOLLM2_FILES = (
    "config.json",
    "generation_config.json",
    "model.safetensors",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
)

#: smol_llama-220M-GQA, BEE-spoke-data's (Peter Szemraj's), under the Apache
#: License 2.0, at the revision of its repository the tests were written
#: against: a Llama of 218 million weights, 10 layers, 32 heads of 32 with
#: 8 heads for the keys and values, a feed-forward block of 4096 units and
#: 32,128 tokens, every one of which divides by 16.
SMOL_LLAMA_220M = "BEE-spoke-data/smol_llama-220M-GQA"
SMOL_LLAMA_220M_REVISION = "7737e7088bb09ade1f3a4ea4e466205156961b53"
#: Its files that a run needs: its config, its weights (436 MB of bf16
#: floats) and its tokenizer, which is SentencePiece's.
SMOL_LLAMA_220M_FILES = (
    "config.json",
    "generation_config.json",
    "model.safetensors",
    "special_tokens_map.json",
    "tokenizer.model",
    "tokenizer_config.json",
)


def tiny(*, seed: int = SEED, layers: int = 4) -> LlamaForCausalLM:
    """🧵 A Llama of SmolLM2's shape, small, its weights from `seed`.

    SmolLM2-135M's oddities, kept: 9 heads, 3 of them for the keys and
    values, a head of 64 numbers (here 8), and the embeddings tied to the
    output. Its tokens are bytes: 256 of them. Its attention is
    transformers' `eager` one, which a card can run (socpuppet.lowering).
    """
    torch.manual_seed(seed)
    config = LlamaConfig(
        vocab_size=256,
        hidden_size=72,
        intermediate_size=192,
        num_hidden_layers=layers,
        num_attention_heads=9,
        num_key_value_heads=3,
        max_position_embeddings=CONTEXT,
        rms_norm_eps=1e-5,
        rope_theta=100000.0,
        initializer_range=0.25,
        tie_word_embeddings=True,
        use_cache=False,
        attn_implementation="eager",
    )
    return LlamaForCausalLM(config).eval()


def fetch_smollm2(into: str | os.PathLike[str]) -> Path:
    """🧵 SmolLM2-135M's files in the directory `into`, fetched if not there.

    From the Hugging Face Hub, at `SMOLLM2_REVISION`: about 270 MB, once.
    """
    return _fetched(SMOLLM2, SMOLLM2_REVISION, SMOLLM2_FILES, Path(into))


def fetch_smol_llama_220m(into: str | os.PathLike[str]) -> Path:
    """🧵 smol_llama-220M-GQA's files in the directory `into`, fetched if not.

    From the Hugging Face Hub, at `SMOL_LLAMA_220M_REVISION`: about 436 MB,
    once.
    """
    return _fetched(
        SMOL_LLAMA_220M,
        SMOL_LLAMA_220M_REVISION,
        SMOL_LLAMA_220M_FILES,
        Path(into),
    )


def _fetched(
    repository: str, revision: str, files: Sequence[str], directory: Path
) -> Path:
    """`directory`, with `files` of the Hub's `repository` at `revision`."""
    if not all((directory / name).exists() for name in files):
        snapshot_download(
            repo_id=repository,
            revision=revision,
            allow_patterns=list(files),
            local_dir=directory,
        )
    return directory


def smollm2(directory: str | os.PathLike[str]) -> LlamaForCausalLM:
    """🧵 SmolLM2-135M, from its files in `directory`, as the cards take it.

    Its weights as 32-bit floats, its attention transformers' `eager`
    one, which a card can run, and no key-value cache, so each run reads
    the whole context afresh: `WithACache` gives it one.
    """
    return LlamaForCausalLM.from_pretrained(
        directory,
        dtype=torch.float32,
        attn_implementation="eager",
        use_cache=False,
    ).eval()


def encode(text: str) -> list[int]:
    """`text` as the tiny model's tokens: its bytes, in UTF-8."""
    return list(text.encode())


def decode(tokens: Sequence[int]) -> str:
    """The text the tiny model's `tokens` stand for."""
    return bytes(tokens).decode(errors="replace")


def answer(
    logits_of: Callable[[torch.Tensor], torch.Tensor],
    prompt: Sequence[int],
    count: int,
    *,
    context: int = CONTEXT,
) -> list[int]:
    """🧵 The `count` tokens a model answers `prompt` with, greedily.

    `logits_of` is the model: a context of `context` tokens in, a batch
    of one, and its logits out, a row for each position. Each token is
    the likeliest at the position after those before it; the positions
    after them are 0s, which the causal mask keeps from reaching back.
    """
    tokens = list(prompt)
    for _ in range(count):
        if len(tokens) >= context:
            raise ValueError(
                f"The context of {context} tokens is full: compile the model "
                "for a longer one, or ask for fewer tokens."
            )
        padded = torch.tensor([[*tokens, *[0] * (context - len(tokens))]])
        logits = logits_of(padded)
        tokens.append(int(logits[0, len(tokens) - 1].argmax()))
    return tokens[len(prompt) :]


# ---- A key-value cache.


class WithACache(torch.nn.Module):
    """🧵 `model`, worked out a token a call, from a key-value cache.

    🎓 Called with a token and its position, it answers with that
    position's logits: each attention block keeps the token's keys and
    values in the cache's row for the position, and attends to the rows
    up to it. The cache is transformers' own `StaticCache`: tensors of a
    fixed size, a row for each of `context` positions, written in place,
    which is what `torch.compile` asks of a cache and what a card can
    keep. Compiled for a card (`socpuppet.torch_backend`), the cache is in
    the card's memory, and stays there from run to run.

    A request starts at position 0, and nothing is cleared for it: the
    rows after a position are masked. `model` may be a card's part of one
    split layer by layer (`tensor_parallel`), whose cache is then of its
    own heads. ⚠️ The model is copied, so that its positions can be a
    table.
    """

    def __init__(self, model: LlamaForCausalLM, *, context: int = CONTEXT):
        super().__init__()
        self.model = copy.deepcopy(model)
        config = self.model.config
        head = config.hidden_size // config.num_attention_heads
        self.model.model.rotary_emb = RotaryTable(
            self.model.model.rotary_emb, context
        )
        self.cache = StaticCache(config=config, max_cache_len=context)
        # 💡 A cache's tensors are made at its first use, unless asked for
        # ahead: and a compiler must be handed them, not make them.
        self.cache.early_initialization(
            batch_size=1,
            num_heads=[
                _kv_heads(layer, head) for layer in self.model.model.layers
            ],
            head_dim=head,
            dtype=torch.float32,
            device=torch.device("cpu"),
        )

    def forward(
        self, token: torch.Tensor, position: torch.Tensor
    ) -> torch.Tensor:
        """The logits at `position`, a batch of one, for the `token` there."""
        # 💡 transformers' cache counts the positions it has taken; here
        # the caller says the position, so that a request can start again
        # at 0, or anywhere, with nothing to reset on the card.
        for layer in self.cache.layers:
            layer.cumulative_length.copy_(position.squeeze(0))
        logits: torch.Tensor = self.model(
            input_ids=token,
            position_ids=position.unsqueeze(0),
            cache=self.cache,
            use_cache=True,
        ).logits
        return logits


def answer_from_a_cache(
    logits_of: Callable[[torch.Tensor, torch.Tensor], torch.Tensor],
    prompt: Sequence[int],
    count: int,
    *,
    context: int = CONTEXT,
    cached: int = 0,
) -> list[int]:
    """🧵 `answer`, of a model that keeps a key-value cache (`WithACache`).

    `logits_of` is the model: a token and its position in, a batch of
    one, and that position's logits out. It is called once for each token
    of `prompt`, in order from position 0, which fills the cache, and then
    once for each token of the answer but the last. `cached` is how many
    of the prompt's tokens the cache holds already, which are not run
    again: for a request taken up again whose cache was not lost.
    `context` is the one the model was given.

    With a `count` of 0 it fills the cache with all of the prompt but its
    last token, and answers with nothing: what puts a lost cache back.
    """
    if len(prompt) + count > context:
        raise ValueError(
            f"The prompt's {len(prompt)} tokens and the {count} asked for "
            f"are more than the cache's {context} positions: compile the "
            "model for a longer one, or ask for fewer tokens."
        )
    if not 0 <= cached < max(len(prompt), 1):
        raise ValueError(
            f"The cache was said to hold {cached} of the prompt's "
            f"{len(prompt)} tokens, and the last is always run, for its "
            f"logits: say 0 to {max(len(prompt) - 1, 0)}."
        )

    def logits_at(position: int) -> torch.Tensor:
        return logits_of(
            torch.tensor([[tokens[position]]]), torch.tensor([position])
        )

    tokens = list(prompt)
    # 🎓 Prefill: the prompt goes into the cache, and nothing is read.
    for position in range(cached, len(prompt) - 1):
        logits_at(position)
    # 🎓 Decode: the last token's logits say the next, which goes in.
    for position in range(len(prompt) - 1, len(prompt) + count - 1):
        tokens.append(int(logits_at(position)[0, -1].argmax()))
    return tokens[len(prompt) :]


class RotaryTable(torch.nn.Module):
    """🧵 A model's rotary positions, as a table with a row for each position.

    `rotary` is transformers' module that works them out
    (`LlamaRotaryEmbedding`), which this one stands in the place of, and
    `context` how many positions the table has.

    🎓 transformers works a position's rotations out from its number, with
    a cosine and a sine. A run of fixed shapes knows every position it
    will ever be given, so they are worked out once, here, and a run looks
    its position's row up: Meta's own Llama code keeps such a table too.
    """

    def __init__(self, rotary: torch.nn.Module, context: int) -> None:
        super().__init__()
        with torch.no_grad():
            cos, sin = rotary(
                torch.zeros(1), position_ids=torch.arange(context)[None]
            )
        self.register_buffer("cos", cos[0])
        self.register_buffer("sin", sin[0])

    def forward(
        self, x: torch.Tensor, position_ids: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """The cosines and the sines of the positions `position_ids`.

        As transformers' module answers; `x` is its, and is not read.
        """
        # 💡 A row looked up as an embedding is, not by indexing: that is
        # the card's GATHER, which the lowering has a rule for.
        embedding = torch.nn.functional.embedding
        return embedding(position_ids, self.cos), embedding(
            position_ids, self.sin
        )


def _kv_heads(layer: torch.nn.Module, head: int) -> int:
    """How many heads of keys and values `layer`'s attention has here.

    None, for a card's part of a split model that has no heads at all.
    """
    if isinstance(layer.self_attn, _NoHeads):
        return 0
    return int(layer.self_attn.k_proj.out_features) // head


# ---- A model split across cards.


def shares(count: int, ranks: int) -> list[range]:
    """`count` things shared out among `ranks`, in order, as evenly as can be.

    ⚠️ The first ranks take one more where they do not divide: 3 among 4
    is one each for the first three, and none for the last.
    """
    each, more = divmod(count, ranks)
    starts = [rank * each + min(rank, more) for rank in range(ranks + 1)]
    return [range(starts[r], starts[r + 1]) for r in range(ranks)]


def tensor_parallel(
    model: LlamaForCausalLM, *, rank: int, ranks: int
) -> LlamaForCausalLM:
    """🧵 Card `rank`'s part of `model`, split layer by layer across `ranks`.

    🎓 Tensor parallelism, as vLLM's layers do it: each card has a share
    of every attention block's heads and of every feed-forward block's
    units, works out its part of each block, and the parts are added up
    across the cards (`all_reduce`) before the next. The rest (the
    embeddings, the norms, the output) every card works out whole, and
    every card answers with the logits.

    The heads go by the keys' and values' heads, each with the queries'
    heads that share it. ⚠️ So with SmolLM2's 3 among 4 cards, the last
    card has no heads at all, only feed-forward units: vLLM would refuse
    to split it four ways.
    """
    part = copy.deepcopy(model)
    config = part.config
    head = config.hidden_size // config.num_attention_heads
    group = config.num_attention_heads // config.num_key_value_heads
    kv_heads = shares(config.num_key_value_heads, ranks)[rank]
    units = shares(config.intermediate_size, ranks)[rank]
    for layer in part.model.layers:
        attention = layer.self_attn
        if len(kv_heads):
            kv = _rows(kv_heads, head)
            queries = _rows(
                range(kv_heads.start * group, kv_heads.stop * group), head
            )
            attention.q_proj = _rows_of(attention.q_proj, queries)
            attention.k_proj = _rows_of(attention.k_proj, kv)
            attention.v_proj = _rows_of(attention.v_proj, kv)
            attention.o_proj = _AllReduced(
                _columns_of(attention.o_proj, queries)
            )
        else:
            layer.self_attn = _NoHeads()
        mlp = layer.mlp
        mlp.gate_proj = _rows_of(mlp.gate_proj, units)
        mlp.up_proj = _rows_of(mlp.up_proj, units)
        mlp.down_proj = _AllReduced(_columns_of(mlp.down_proj, units))
    return part


class PipelineStage(torch.nn.Module):
    """🧵 Card `rank`'s stage of a model split as a pipeline across `ranks`.

    🎓 A pipeline: the layers are shared out among the cards in order, and
    each card takes the activations from the card before it (`receive`),
    runs its layers, and hands them on to the next (`send`). The first
    card also looks the tokens up, and the last works out the logits,
    which it answers with; the others answer with the activations they
    sent. Every stage is given the tokens.
    """

    def __init__(self, model: LlamaForCausalLM, *, rank: int, ranks: int):
        super().__init__()
        self.rank = rank
        self.ranks = ranks
        self.config = model.config
        layers = shares(model.config.num_hidden_layers, ranks)[rank]
        self.embed_tokens = model.model.embed_tokens if rank == 0 else None
        self.rotary_emb = model.model.rotary_emb
        self.layers = torch.nn.ModuleList(
            model.model.layers[index] for index in layers
        )
        last = rank + 1 == ranks
        self.norm = model.model.norm if last else None
        self.lm_head = model.lm_head if last else None

    def forward(self, input_ids: torch.Tensor) -> torch.Tensor:
        """This stage's part of a run on `input_ids`."""
        batch, length = input_ids.shape
        shape = [batch, length, self.config.hidden_size]
        if self.embed_tokens is not None:
            hidden = self.embed_tokens(input_ids)
        else:
            hidden = receive(shape, self.rank - 1)
        positions = torch.arange(length).unsqueeze(0)
        mask = create_causal_mask(
            config=self.config,
            inputs_embeds=hidden,
            attention_mask=None,
            cache=None,
            position_ids=positions,
        )
        rotary = self.rotary_emb(hidden, position_ids=positions)
        for layer in self.layers:
            hidden = layer(
                hidden,
                attention_mask=mask,
                position_embeddings=rotary,
                position_ids=positions,
            )
        if self.lm_head is None:
            return send(hidden, self.rank + 1)
        assert self.norm is not None
        return self.lm_head(self.norm(hidden))


def pipeline_stage(
    model: LlamaForCausalLM, *, rank: int, ranks: int
) -> PipelineStage:
    """Card `rank`'s stage of `model`, split as a pipeline across `ranks`."""
    return PipelineStage(model, rank=rank, ranks=ranks)


class _AllReduced(torch.nn.Module):
    """A layer whose answer is a part, added up across the cards."""

    def __init__(self, layer: torch.nn.Module) -> None:
        super().__init__()
        self.layer = layer

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return all_reduce(self.layer(x))


class _NoHeads(torch.nn.Module):
    """An attention block's part on a card with none of its heads: 0s.

    It still takes part in adding the parts up, as every card must.
    """

    def forward(
        self, hidden_states: torch.Tensor, *args: Any, **kwargs: Any
    ) -> tuple[torch.Tensor, None]:
        return all_reduce(torch.zeros(hidden_states.shape)), None


def _rows(heads: range, size: int) -> range:
    """The rows of `heads`, each `size` rows."""
    return range(heads.start * size, heads.stop * size)


def _rows_of(layer: torch.nn.Linear, rows: range) -> torch.nn.Linear:
    """`layer` with only the outputs `rows`. A Llama's layers have no bias."""
    assert layer.bias is None
    made = torch.nn.Linear(layer.in_features, len(rows), bias=False)
    made.weight = torch.nn.Parameter(
        layer.weight[rows.start : rows.stop].clone(), requires_grad=False
    )
    return made


def _columns_of(layer: torch.nn.Linear, columns: range) -> torch.nn.Linear:
    """`layer` with only the inputs `columns`. A Llama's have no bias."""
    assert layer.bias is None
    made = torch.nn.Linear(len(columns), layer.out_features, bias=False)
    made.weight = torch.nn.Parameter(
        layer.weight[:, columns.start : columns.stop].clone(),
        requires_grad=False,
    )
    return made
