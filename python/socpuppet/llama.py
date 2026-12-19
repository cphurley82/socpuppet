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
- `answer` is the host's side: greedy tokens, a run a token, on a context
  of fixed length.

⚠️ PyTorch and transformers are not socpuppet's own dependencies: `uv sync
--group pytorch`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import torch
from transformers import LlamaConfig, LlamaForCausalLM

#: What the tiny model is asked, how many tokens it answers with, and how
#: many tokens a run reads at once: its prompt and its answer together.
PROMPT = "the puppet show begins"
TOKENS = 8
CONTEXT = 32
#: The seed its weights come from, unless it is given another.
SEED = 1975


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
