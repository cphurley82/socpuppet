"""🧵 The TinyStories Llamas: small language models that tell stories.

🎓 Andrej Karpathy trained a family of Llamas on TinyStories, a set of
short stories in the words a small child knows, for his llama2.c project,
and published them under the MIT licence. They are Llama 2's shape
(RMSNorm, rotary positions, a SiLU-gated feed-forward block) and tiny,
from 260 thousand weights to 110 million, and they tell a coherent story:

    Once upon a time, there was a little girl named Lily. She loved to
    play outside in the sunshine. ...

stories42M is the one served from the cards through vLLM: 8 heads, which
four cards share two apiece, as vLLM asks of a model it splits four ways,
and 167 MB of 32-bit floats. 💡 SmolLM2-135M's 9 heads do not split by
four.

They come as llama2.c's checkpoints, PyTorch's files of its own model, and
`fetch_stories42m` converts one to the files transformers and vLLM load: a
config, the weights as safetensors, and the tokenizer. The checkpoint is
the author's, from the Hugging Face Hub, and the tokenizer is the one
llama2.c keeps in its repository (Llama 2's, of 32,000 tokens), each at a
pinned revision and checked against its SHA-256. stories260K, with a
tokenizer of its author's own, is what proves the conversion: its greedy
story is in its readme.

⚠️ PyTorch and transformers are not socpuppet's own dependencies, and the
tokenizer's conversion needs sentencepiece too, which comes with vLLM:
`uv sync --group vllm`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import torch

#: karpathy/tinyllamas on the Hugging Face Hub, at the revision the tests
#: were written against, and llama2.c's repository, likewise.
TINYLLAMAS_REVISION = "0bd21da7698eaf29a0d7de3992de8a46ef624add"
LLAMA2C_COMMIT = "350e04fe35433e6d2941dce5a1f53308f87058eb"


class Pinned(NamedTuple):
    """A file to fetch: where from, and the SHA-256 it must have."""

    url: str
    sha256: str


def _hub(name: str) -> str:
    return (
        "https://huggingface.co/karpathy/tinyllamas/resolve/"
        f"{TINYLLAMAS_REVISION}/{name}"
    )


#: stories42M's checkpoint, and the tokenizer it was trained with.
STORIES42M = Pinned(
    _hub("stories42M.pt"),
    "fbe124df8794c2e033432c22b59cff64485455b4644046c52a456d0bbd8859fe",
)
LLAMA2C_TOKENIZER = Pinned(
    "https://raw.githubusercontent.com/karpathy/llama2.c/"
    f"{LLAMA2C_COMMIT}/tokenizer.model",
    "9e556afd44213b6bd1be2b850ebbbd98f5481437a8021afaf58ee7fb1818d347",
)
#: stories260K's, with its own tokenizer of 512 tokens.
STORIES260K = Pinned(
    _hub("stories260K/stories260K.pt"),
    "eec953f9d0f139e894ef8996302680e64b24813c7a98425424f5c85f7cf4abb1",
)
STORIES260K_TOKENIZER = Pinned(
    _hub("stories260K/tok512.model"),
    "dfff07d929db979913f166ec94a6f5ecad4c70cfed8eb5c9cbe7e464455e46f5",
)

#: The files a converted model has: what transformers and vLLM load.
CONVERTED_FILES = (
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
)
#: What llama2.c's models are, and their tokenizers say, that its
#: checkpoints do not: its RMSNorm's epsilon, its rotary base, and its
#: tokenizer's first and last tokens.
_RMS_NORM_EPSILON = 1e-5
_ROPE_THETA = 10000.0
_BOS, _EOS = 1, 2


#: What fetches a file: given its address and where to put it.
type Download = Callable[[str, Path], None]


def download(url: str, path: Path) -> None:
    """Fetch `url` into `path`, whole or not at all."""
    partial = path.with_suffix(path.suffix + ".part")
    with urllib.request.urlopen(url) as answer, partial.open("wb") as file:
        shutil.copyfileobj(answer, file)
    partial.replace(path)


def fetch_stories42m(
    into: str | os.PathLike[str], *, download: Download = download
) -> Path:
    """🧵 stories42M, converted, in the directory `into`: fetched if not there.

    About 170 MB from the Hub and 500 KB from GitHub, once, by `download`,
    kept in `into/llama2.c/` beside the files made of them.
    """
    return _fetched(into, STORIES42M, LLAMA2C_TOKENIZER, download)


def fetch_stories260k(
    into: str | os.PathLike[str], *, download: Download = download
) -> Path:
    """🧵 stories260K, converted, in the directory `into`: 1 MB, once."""
    return _fetched(into, STORIES260K, STORIES260K_TOKENIZER, download)


def convert(
    checkpoint: str | os.PathLike[str],
    tokenizer: str | os.PathLike[str],
    into: str | os.PathLike[str],
) -> Path:
    """🧵 llama2.c's `checkpoint` and its `tokenizer`, as transformers' files.

    They are written into the directory `into`; the tokenizer is
    SentencePiece's.
    """
    directory = Path(into)
    convert_weights(checkpoint, directory)
    _convert_tokenizer(Path(tokenizer), directory)
    return directory


def convert_weights(
    checkpoint: str | os.PathLike[str], into: str | os.PathLike[str]
) -> dict[str, Any]:
    """Write llama2.c's `checkpoint` as transformers' weights and config.

    They are written into the directory `into`, the weights named as
    transformers names them, and the config is returned. Raises ValueError
    for a checkpoint whose output is not its embeddings, as every
    llama2.c model's is.
    """
    from safetensors.torch import save_file

    directory = Path(into)
    directory.mkdir(parents=True, exist_ok=True)
    # 💡 weights_only: a checkpoint is a pickle, and this way PyTorch reads
    # tensors and plain values from it, and runs no code of the file's.
    saved = torch.load(checkpoint, map_location="cpu", weights_only=True)
    shape = saved["model_args"]
    weights = {
        name.removeprefix("_orig_mod."): value
        for name, value in saved["model"].items()
    }
    if not torch.equal(
        weights["output.weight"], weights["tok_embeddings.weight"]
    ):
        raise ValueError(
            f"{checkpoint}'s output is not tied to its embeddings, as "
            "llama2.c's models' is: it is not one of its checkpoints."
        )
    heads, kv_heads = shape["n_heads"], shape["n_kv_heads"]
    converted = {
        "model.embed_tokens.weight": weights["tok_embeddings.weight"],
        "model.norm.weight": weights["norm.weight"],
    }
    for layer in range(shape["n_layers"]):
        theirs, ours = f"layers.{layer}.", f"model.layers.{layer}."
        converted |= {
            ours + "self_attn.q_proj.weight": pairs_to_halves(
                weights[theirs + "attention.wq.weight"], heads=heads
            ),
            ours + "self_attn.k_proj.weight": pairs_to_halves(
                weights[theirs + "attention.wk.weight"], heads=kv_heads
            ),
            ours + "self_attn.v_proj.weight": weights[
                theirs + "attention.wv.weight"
            ],
            ours + "self_attn.o_proj.weight": weights[
                theirs + "attention.wo.weight"
            ],
            ours + "mlp.gate_proj.weight": weights[
                theirs + "feed_forward.w1.weight"
            ],
            ours + "mlp.down_proj.weight": weights[
                theirs + "feed_forward.w2.weight"
            ],
            ours + "mlp.up_proj.weight": weights[
                theirs + "feed_forward.w3.weight"
            ],
            ours + "input_layernorm.weight": weights[
                theirs + "attention_norm.weight"
            ],
            ours + "post_attention_layernorm.weight": weights[
                theirs + "ffn_norm.weight"
            ],
        }
    save_file(
        {name: value.contiguous() for name, value in converted.items()},
        directory / "model.safetensors",
        metadata={"format": "pt"},
    )
    config = {
        "architectures": ["LlamaForCausalLM"],
        "model_type": "llama",
        "hidden_size": shape["dim"],
        "intermediate_size": weights["layers.0.feed_forward.w1.weight"].shape[
            0
        ],
        "num_hidden_layers": shape["n_layers"],
        "num_attention_heads": heads,
        "num_key_value_heads": kv_heads,
        "vocab_size": shape["vocab_size"],
        "max_position_embeddings": shape["max_seq_len"],
        "rms_norm_eps": _RMS_NORM_EPSILON,
        "rope_theta": _ROPE_THETA,
        "hidden_act": "silu",
        "tie_word_embeddings": True,
        "bos_token_id": _BOS,
        "eos_token_id": _EOS,
        "torch_dtype": "float32",
    }
    (directory / "config.json").write_text(json.dumps(config, indent=2))
    return config


def pairs_to_halves(weight: torch.Tensor, *, heads: int) -> torch.Tensor:
    """A query or key weight of llama2.c's, its rows as transformers has them.

    🎓 Rotary positions turn each head's numbers two at a time. llama2.c
    pairs neighbours, (0, 1), (2, 3) and on; transformers pairs each
    number of the head's first half with its twin in the second, (0, d/2),
    (1, d/2 + 1). Putting the rows in that order makes one the other.
    """
    rows, columns = weight.shape
    head = rows // heads
    return (
        weight.reshape(heads, head // 2, 2, columns)
        .transpose(1, 2)
        .reshape(rows, columns)
    )


def _convert_tokenizer(model: Path, into: Path) -> None:
    """The SentencePiece tokenizer `model`, as transformers' files in `into`.

    transformers converts it on loading; it is told to put the first
    token before every text, as llama2.c does.
    """
    from tokenizers.processors import TemplateProcessing
    from transformers import AutoTokenizer

    shutil.copy(model, into / "tokenizer.model")
    tokenizer = AutoTokenizer.from_pretrained(into)
    bos = tokenizer.convert_ids_to_tokens(_BOS)
    tokenizer.backend_tokenizer.post_processor = TemplateProcessing(
        single=f"{bos} $A", special_tokens=[(bos, _BOS)]
    )
    tokenizer.save_pretrained(into)
    (into / "tokenizer.model").unlink()


def _fetched(
    into: str | os.PathLike[str],
    checkpoint: Pinned,
    tokenizer: Pinned,
    download: Download,
) -> Path:
    """The model of a checkpoint and its tokenizer, converted, in `into`.

    Each file is fetched by `download` and checked first, if the
    conversion is not there.
    """
    directory = Path(into)
    if all((directory / name).exists() for name in CONVERTED_FILES):
        return directory
    originals = directory / "llama2.c"
    originals.mkdir(parents=True, exist_ok=True)
    paths = []
    for pinned in (checkpoint, tokenizer):
        path = originals / pinned.url.rsplit("/", 1)[-1]
        if not path.exists() or _sha256(path) != pinned.sha256:
            download(pinned.url, path)
        found = _sha256(path)
        if found != pinned.sha256:
            path.unlink()
            raise ValueError(
                f"{path.name}, from {pinned.url}, has the sha256 {found}, "
                f"and the one pinned is {pinned.sha256}: the file there is "
                "not the one the tests were written against. Nothing was "
                "kept; if it moved, pin the new one."
            )
        paths.append(path)
    return convert(paths[0], paths[1], directory)


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
