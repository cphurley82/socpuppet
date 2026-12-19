"""🧵 A tiny Llama of SmolLM2's shape, compiled for a card.

`socpuppet.llama.tiny` is a language model built by transformers from a
config of small sizes, its weights from a seed. Compiled for a card
(`socpuppet.torch_backend.capture`) and run on 🎭 a card in numpy
(numpy_card.py), it must answer a prompt with the tokens PyTorch gives
on the CPU, greedily. The largest difference between the card's logits
and PyTorch's goes into the test report.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

import numpy_card  # noqa: E402
from socpuppet import llama  # noqa: E402
from socpuppet.torch_backend import capture  # noqa: E402

pytestmark = pytest.mark.usefixtures("fresh_dynamo")


@pytest.mark.long
class TestTheTinyModelOnACard:
    def test_answers_the_prompt_with_pytorchs_tokens(self, record_property):
        model = llama.tiny()
        lowered = capture(model, context())
        differences = []

        def on_the_card(tokens):
            output = numpy_card.run(
                lowered.program.image(), lowered.input_bytes([tokens])
            )
            logits = lowered.output_tensor(output)
            with torch.no_grad():
                expected = model(tokens).logits
            differences.append(float((logits - expected).abs().max()))
            return logits

        answer = llama.answer(on_the_card, prompt(), llama.TOKENS)

        record_property(
            "report",
            f"🧦 the tiny Llama on a card in numpy: tokens {answer}, logits "
            f"within {max(differences):.2g} of PyTorch's",
        )
        assert answer == pytorchs_answer(model)


class TestSharingOut:
    def test_gives_the_first_ranks_one_more_where_they_do_not_divide(self):
        assert [len(each) for each in llama.shares(3, 4)] == [1, 1, 1, 0]

    def test_gives_each_rank_its_own_in_order(self):
        assert llama.shares(10, 4) == [
            range(0, 3),
            range(3, 6),
            range(6, 8),
            range(8, 10),
        ]


class TestTensorParallelParts:
    def test_share_out_the_heads_by_the_keys_and_values(self):
        parts = split(llama.tensor_parallel)

        heads = [
            part.model.layers[0].self_attn.k_proj.out_features // HEAD
            if hasattr(part.model.layers[0].self_attn, "k_proj")
            else 0
            for part in parts
        ]

        assert heads == [1, 1, 1, 0]

    def test_have_the_model_s_feed_forward_units_between_them(self):
        model = llama.tiny()
        parts = split(llama.tensor_parallel, model)

        together = torch.cat(
            [part.model.layers[0].mlp.up_proj.weight for part in parts]
        )

        assert torch.equal(together, model.model.layers[0].mlp.up_proj.weight)


class TestPipelineStages:
    def test_have_the_model_s_layers_between_them_in_order(self):
        model = llama.tiny()

        layers = [
            layer
            for stage in split(llama.pipeline_stage, model)
            for layer in stage.layers
        ]

        assert layers == list(model.model.layers)

    def test_look_the_tokens_up_first_and_work_out_the_logits_last(self):
        stages = split(llama.pipeline_stage)

        assert [stage.embed_tokens is not None for stage in stages] == [
            True,
            False,
            False,
            False,
        ]
        assert [stage.lm_head is not None for stage in stages] == [
            False,
            False,
            False,
            True,
        ]


class TestFetchingSmolLM2:
    def test_with_its_files_there_asks_the_hub_for_nothing(
        self, tmp_path, monkeypatch
    ):
        for name in llama.SMOLLM2_FILES:
            (tmp_path / name).write_bytes(b"")
        monkeypatch.setattr(llama, "snapshot_download", refuse_to_download)

        assert llama.fetch_smollm2(tmp_path) == tmp_path

    def test_without_them_asks_for_its_pinned_revision_and_no_more(
        self, tmp_path, monkeypatch
    ):
        asked = {}
        monkeypatch.setattr(
            llama, "snapshot_download", lambda **given: asked.update(given)
        )

        llama.fetch_smollm2(tmp_path)

        assert asked == {
            "repo_id": "HuggingFaceTB/SmolLM2-135M",
            "revision": llama.SMOLLM2_REVISION,
            "allow_patterns": list(llama.SMOLLM2_FILES),
            "local_dir": tmp_path,
        }


def refuse_to_download(**_):
    raise AssertionError("the Hub was asked for the model")


#: How many numbers each of the tiny model's heads has.
HEAD = 8


def split(part_of, model=None):
    """The tiny model's parts for four cards, made by `part_of`."""
    model = model or llama.tiny()
    return [part_of(model, rank=rank, ranks=4) for rank in range(4)]


def pytorchs_answer(model):
    """The tokens PyTorch's own greedy search answers the prompt with."""
    with torch.no_grad():
        made = model.generate(
            torch.tensor([prompt()]),
            max_new_tokens=llama.TOKENS,
            min_new_tokens=llama.TOKENS,
            do_sample=False,
        )
    return made[0, len(prompt()) :].tolist()


def prompt():
    """The prompt, as the tiny model's tokens."""
    return llama.encode(llama.PROMPT)


def context():
    """A context of the length the model is compiled for: its shape."""
    return torch.zeros(1, llama.CONTEXT, dtype=torch.long)
