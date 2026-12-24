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
from greedy import answered, context, pytorchs_answer  # noqa: E402
from socpuppet import llama  # noqa: E402
from socpuppet.torch_backend import CardBackend, capture  # noqa: E402

pytestmark = pytest.mark.usefixtures("fresh_dynamo")


@pytest.mark.long
class TestTheTinyModelOnACard:
    def test_answers_the_prompt_with_pytorchs_tokens(self, record_property):
        model = llama.tiny()
        lowered = capture(model, context())

        answer, differences = answered(model, prompt(), on_a_card(lowered))

        record_property(
            "report",
            f"🧦 the tiny Llama on a card in numpy: tokens {answer}, logits "
            f"within {max(differences):.2g} of PyTorch's",
        )
        assert answer == pytorchs_answer(model, prompt())


class TestTheTinyModelWithACache:
    def test_answers_a_token_a_call_as_the_model_does_on_pytorchs_cpu(self):
        model = llama.tiny()
        a_token_a_call = llama.WithACache(model)

        with torch.no_grad():
            answer = llama.answer_from_a_cache(
                a_token_a_call, prompt(), llama.TOKENS
            )

        assert answer == pytorchs_answer(model, prompt())

    def test_asked_for_more_tokens_than_its_cache_has_positions_is_refused(
        self,
    ):
        too_many = llama.CONTEXT - len(prompt()) + 1

        with pytest.raises(ValueError, match=rf"{llama.CONTEXT} positions"):
            llama.answer_from_a_cache(None, prompt(), too_many)

    def test_said_to_hold_the_whole_prompt_is_refused(self):
        with pytest.raises(ValueError, match="the last is always run"):
            llama.answer_from_a_cache(None, prompt(), 1, cached=len(prompt()))


@pytest.mark.long
class TestTheTinyModelWithACacheOnACard:
    def test_answers_the_prompt_with_pytorchs_tokens(self):
        model = llama.tiny()
        logits_of = compiled_with_a_cache(model)

        answer = llama.answer_from_a_cache(logits_of, prompt(), llama.TOKENS)

        assert answer == pytorchs_answer(model, prompt())

    def test_its_logits_at_each_position_are_pytorchs_within_a_tolerance(
        self,
    ):
        model = llama.tiny()
        logits_of = compiled_with_a_cache(model)
        with torch.no_grad():
            of_the_whole_prompt = model(torch.tensor([prompt()])).logits[0]

        a_position_a_run = [
            logits_of(torch.tensor([[token]]), torch.tensor([position]))[0, 0]
            for position, token in enumerate(prompt())
        ]

        # 💡 The tokens alone would not say that a run attends to the right
        # rows. The logits are up to 8.4 and differ by 1.7e-5 at most, the
        # last bits of numpy's sums and PyTorch's (test_lowering.close_to).
        assert torch.stack(a_position_a_run).flatten().tolist() == (
            pytest.approx(
                of_the_whole_prompt.flatten().tolist(), rel=1e-4, abs=1e-4
            )
        )

    def test_answers_a_second_request_after_a_longer_one(self):
        model = llama.tiny()
        logits_of = compiled_with_a_cache(model)
        longer = llama.encode("an earlier and a longer request")
        llama.answer_from_a_cache(logits_of, longer, 1)

        answer = llama.answer_from_a_cache(logits_of, prompt(), llama.TOKENS)

        assert answer == pytorchs_answer(model, prompt())

    def test_a_run_is_given_a_token_and_its_position_and_no_more(self):
        card = RecordingWhatItIsGiven()
        logits_of = compiled_with_a_cache(llama.tiny(), card=card)

        logits_of(torch.tensor([[7]]), torch.tensor([3]))

        two_integers = 2 * 4
        assert len(card.given[-1]) == two_integers

    def test_goes_on_with_a_request_from_the_tokens_its_cache_holds(self):
        model = llama.tiny()
        logits_of = compiled_with_a_cache(model)
        first_tokens = 3
        first = llama.answer_from_a_cache(logits_of, prompt(), first_tokens)
        so_far = [*prompt(), *first]

        rest = llama.answer_from_a_cache(
            logits_of,
            so_far,
            llama.TOKENS - first_tokens,
            cached=len(so_far) - 1,
        )

        assert [*first, *rest] == pytorchs_answer(model, prompt())

    def test_loaded_again_answers_as_one_freshly_loaded_with_nothing_cached(
        self,
    ):
        model = llama.tiny()
        backend = a_backend()
        logits_of = compiled_with_a_cache(model, backend=backend)
        llama.answer_from_a_cache(logits_of, prompt(), 1)
        fresh = compiled_with_a_cache(model)
        a_token_late_in_a_request = torch.tensor([[7]]), torch.tensor([20])

        backend.load_again()

        assert (
            logits_of(*a_token_late_in_a_request).tolist()
            == fresh(*a_token_late_in_a_request).tolist()
        )

    def test_loaded_again_answers_once_the_tokens_so_far_are_run_again(self):
        model = llama.tiny()
        backend = a_backend()
        logits_of = compiled_with_a_cache(model, backend=backend)
        first_tokens = 3
        first = llama.answer_from_a_cache(logits_of, prompt(), first_tokens)
        so_far = [*prompt(), *first]

        backend.load_again()

        llama.answer_from_a_cache(logits_of, so_far, 0)
        rest = llama.answer_from_a_cache(
            logits_of,
            so_far,
            llama.TOKENS - first_tokens,
            cached=len(so_far) - 1,
        )
        assert [*first, *rest] == pytorchs_answer(model, prompt())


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
    def test_share_out_the_keys_and_values_heads_by_rank(self):
        model = llama.tiny()
        parts = split(llama.tensor_parallel, model)

        together = torch.cat(
            [
                attention.k_proj.weight
                for attention in first_attention_of(parts)
                if hasattr(attention, "k_proj")
            ]
        )

        assert torch.equal(
            together, model.model.layers[0].self_attn.k_proj.weight
        )

    def test_leave_the_last_card_no_heads_where_there_are_three(self):
        parts = split(llama.tensor_parallel)

        assert [
            hasattr(attention, "k_proj")
            for attention in first_attention_of(parts)
        ] == [True, True, True, False]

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
        hub = Hub()
        monkeypatch.setattr(llama, "snapshot_download", hub.snapshot_download)

        assert llama.fetch_smollm2(tmp_path) == tmp_path
        assert hub.asked == []

    def test_without_them_fetches_its_files_at_its_pinned_revision(
        self, tmp_path, monkeypatch
    ):
        hub = Hub()
        monkeypatch.setattr(llama, "snapshot_download", hub.snapshot_download)

        directory = llama.fetch_smollm2(tmp_path)

        assert hub.asked == [
            ("HuggingFaceTB/SmolLM2-135M", llama.SMOLLM2_REVISION)
        ]
        assert sorted(each.name for each in directory.iterdir()) == sorted(
            llama.SMOLLM2_FILES
        )


class TestFetchingSmolLlama220M:
    def test_with_its_files_there_asks_the_hub_for_nothing(
        self, tmp_path, monkeypatch
    ):
        for name in llama.SMOL_LLAMA_220M_FILES:
            (tmp_path / name).write_bytes(b"")
        hub = Hub()
        monkeypatch.setattr(llama, "snapshot_download", hub.snapshot_download)

        assert llama.fetch_smol_llama_220m(tmp_path) == tmp_path
        assert hub.asked == []

    def test_without_them_fetches_its_files_at_its_pinned_revision(
        self, tmp_path, monkeypatch
    ):
        hub = Hub()
        monkeypatch.setattr(llama, "snapshot_download", hub.snapshot_download)

        directory = llama.fetch_smol_llama_220m(tmp_path)

        assert hub.asked == [
            (
                "BEE-spoke-data/smol_llama-220M-GQA",
                llama.SMOL_LLAMA_220M_REVISION,
            )
        ]
        assert sorted(each.name for each in directory.iterdir()) == sorted(
            llama.SMOL_LLAMA_220M_FILES
        )


class Hub:
    """🎭 The Hugging Face Hub: every file of every model, empty.

    It keeps which repositories it was asked for, at which revisions.
    """

    def __init__(self):
        self.asked = []

    def snapshot_download(
        self, *, repo_id, revision, allow_patterns, local_dir, **_
    ):
        self.asked.append((repo_id, revision))
        for name in allow_patterns:
            (local_dir / name).write_bytes(b"")
        return str(local_dir)


def split(part_of, model=None):
    """The tiny model's parts for four cards, made by `part_of`."""
    model = model or llama.tiny()
    return [part_of(model, rank=rank, ranks=4) for rank in range(4)]


def first_attention_of(parts):
    """Each part's attention block of its first layer."""
    return [part.model.layers[0].self_attn for part in parts]


class RecordingWhatItIsGiven(numpy_card.Card):
    """🎭 A card in numpy that keeps each run's input, in `given`."""

    def __init__(self):
        super().__init__()
        self.given = []

    def run(self, handle, given, output_length, **which):
        self.given.append(given)
        return super().run(handle, given, output_length, **which)


def a_backend(card=None):
    """A backend for 🎭 a card in numpy that keeps its memory from run to
    run, as a card does."""
    return CardBackend(numpy_card.Host(), card or numpy_card.Card())


def compiled_with_a_cache(model, *, backend=None, card=None):
    """`model` with a key-value cache, compiled by `backend`, or for
    `card`, or for a card in numpy of its own: its logits for a token and
    its position. It is called once, held back, so that it is compiled
    and loaded."""
    backend = backend or a_backend(card)
    compiled = torch.compile(
        llama.WithACache(model), backend=backend, dynamic=False, fullgraph=True
    )

    def logits_of(token, position):
        with torch.no_grad():
            return compiled(token, position)

    with backend.held_back():
        logits_of(torch.tensor([[0]]), torch.tensor([0]))
    return logits_of


def on_a_card(lowered):
    """The logits 🎭 the card in numpy answers with, run on some tokens."""

    def logits_of(tokens):
        output = numpy_card.run(
            lowered.program.image(), lowered.input_bytes([tokens])
        )
        return lowered.output_tensor(output)

    return logits_of


def prompt():
    """The prompt, as the tiny model's tokens."""
    return llama.encode(llama.PROMPT)
