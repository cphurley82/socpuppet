"""The TinyStories Llamas: fetched from where their author keeps them, and
converted from llama2.c's checkpoints to transformers' files."""

import hashlib
from pathlib import Path

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

from socpuppet import stories  # noqa: E402

#: Where the models are kept once fetched, as the other tests keep theirs.
MODELS = Path(__file__).parents[2] / "build" / "models"


class TestFetchingStories42M:
    def test_with_its_files_there_fetches_nothing(self, tmp_path):
        for name in stories.CONVERTED_FILES:
            (tmp_path / name).write_bytes(b"")

        fetched = stories.fetch_stories42m(
            tmp_path, download=refuse_to_download
        )

        assert fetched == tmp_path

    def test_refuses_a_download_that_is_not_the_pinned_file(self, tmp_path):
        def download(url, path):
            path.write_bytes(b"not the checkpoint")

        with pytest.raises(ValueError, match="sha256") as refused:
            stories.fetch_stories42m(tmp_path, download=download)

        assert "stories42M.pt" in str(refused.value)
        assert hashlib.sha256(b"not the checkpoint").hexdigest() in str(
            refused.value
        )

    def test_asks_for_the_checkpoint_first_at_its_pinned_revision(
        self, tmp_path
    ):
        asked = []

        def download(url, path):
            asked.append(url)
            path.write_bytes(b"")

        with pytest.raises(ValueError, match="sha256"):
            stories.fetch_stories42m(tmp_path, download=download)

        assert asked == [stories.STORIES42M.url]
        assert stories.STORIES42M.url.startswith(
            "https://huggingface.co/karpathy/tinyllamas/resolve/"
            f"{stories.TINYLLAMAS_REVISION}/"
        )


class TestConvertingACheckpoint:
    def test_turns_each_heads_pairs_into_halves_for_transformers(self):
        # 🎓 llama2.c rotates each head's numbers in neighbouring pairs,
        # (0, 1), (2, 3), and transformers rotates its two halves against
        # each other, (0, 2), (1, 3): the same rotation, once the rows of
        # the queries' and keys' weights are put in the other order.
        weight = torch.arange(8.0).reshape(8, 1)

        halves = stories.pairs_to_halves(weight, heads=2)

        assert halves.flatten().tolist() == [0, 2, 1, 3, 4, 6, 5, 7]

    def test_says_what_the_checkpoint_says_of_the_model(self, tmp_path):
        checkpoint = tmp_path / "tiny.pt"
        torch.save(llama2c_checkpoint(), checkpoint)

        config = stories.convert_weights(checkpoint, tmp_path)

        assert config == {
            "architectures": ["LlamaForCausalLM"],
            "model_type": "llama",
            "hidden_size": 16,
            "intermediate_size": 24,
            "num_hidden_layers": 2,
            "num_attention_heads": 4,
            "num_key_value_heads": 2,
            "vocab_size": 32,
            "max_position_embeddings": 64,
            "rms_norm_eps": 1e-5,
            "rope_theta": 10000.0,
            "hidden_act": "silu",
            "tie_word_embeddings": True,
            "bos_token_id": 1,
            "eos_token_id": 2,
            "torch_dtype": "float32",
        }

    def test_refuses_an_output_not_tied_to_the_embeddings(self, tmp_path):
        made = llama2c_checkpoint()
        made["model"]["output.weight"] = torch.ones(32, 16)
        checkpoint = tmp_path / "untied.pt"
        torch.save(made, checkpoint)

        with pytest.raises(ValueError, match="tied"):
            stories.convert_weights(checkpoint, tmp_path)


@pytest.mark.long
def test_the_converted_260k_model_tells_its_authors_greedy_story():
    # 💡 The author's own run of the smallest of them, greedily from the
    # first token, is in its readme: the conversion must tell the same.
    pytest.importorskip(
        "sentencepiece",
        reason="🧵 sentencepiece comes with vLLM: `uv sync --group vllm`",
    )
    from transformers import AutoTokenizer, LlamaForCausalLM

    directory = stories.fetch_stories260k(MODELS / "stories260K")
    tokenizer = AutoTokenizer.from_pretrained(directory)
    model = LlamaForCausalLM.from_pretrained(
        directory, dtype=torch.float32, use_cache=False
    ).eval()

    tokens = [tokenizer.bos_token_id]
    with torch.no_grad():
        for _ in range(40):
            logits = model(torch.tensor([tokens])).logits
            tokens.append(int(logits[0, -1].argmax()))

    assert tokenizer.decode(tokens, skip_special_tokens=True).startswith(
        "Once upon a time, there was a little girl named Lily. She loved to "
        "play outside in the park."
    )


def refuse_to_download(url, path):
    raise AssertionError(f"asked to download {url}")


def llama2c_checkpoint():
    """A checkpoint as llama2.c's train.py saves one, of a tiny model."""
    generator = torch.Generator().manual_seed(7)
    dim, layers, heads, kv_heads, hidden, vocab = 16, 2, 4, 2, 24, 32
    head = dim // heads

    def weight(*shape):
        return torch.randn(*shape, generator=generator)

    model = {"tok_embeddings.weight": weight(vocab, dim)}
    for layer in range(layers):
        at = f"layers.{layer}."
        model |= {
            at + "attention.wq.weight": weight(heads * head, dim),
            at + "attention.wk.weight": weight(kv_heads * head, dim),
            at + "attention.wv.weight": weight(kv_heads * head, dim),
            at + "attention.wo.weight": weight(dim, heads * head),
            at + "feed_forward.w1.weight": weight(hidden, dim),
            at + "feed_forward.w2.weight": weight(dim, hidden),
            at + "feed_forward.w3.weight": weight(hidden, dim),
            at + "attention_norm.weight": weight(dim),
            at + "ffn_norm.weight": weight(dim),
        }
    model["norm.weight"] = weight(dim)
    model["output.weight"] = model["tok_embeddings.weight"]
    return {
        # torch.compile's wrapper leaves its prefix on every name.
        "model": {f"_orig_mod.{name}": value for name, value in model.items()},
        "model_args": {
            "dim": dim,
            "n_layers": layers,
            "n_heads": heads,
            "n_kv_heads": kv_heads,
            "vocab_size": vocab,
            "multiple_of": 4,
            "max_seq_len": 64,
            "dropout": 0.0,
        },
        "iter_num": 0,
        "best_val_loss": 0.0,
        "config": {},
    }
