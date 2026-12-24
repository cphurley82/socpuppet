"""🧵 The plugin's steps of vLLM's own model, on 🎭 a card in numpy.

A step is what a worker of the plugin's compiles for its card and runs
for a token (`socpuppet_vllm.step`): of the whole context, read afresh,
or of one token and its position, from a key-value cache the card keeps,
a prompt's tokens as many to a run as one of the step's buckets holds.
Here vLLM loads a seeded tiny Llama as a worker does, in a process of its
own (vllm_stepping.py), each step is compiled for a card in numpy, with
no simulator, and both must answer a prompt with the tokens PyTorch's own
greedy search gives. vLLM serving from the simulated cards with each is
test_vllm_on_cards.py's.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

import torch
import transformers

from greedy import pytorchs_answer
from socpuppet import llama
from vllm_serving import PATIENCE, its_environment

pytestmark = pytest.mark.long

PROMPT = [1, 2, 3, 4, 5]
#: The bytes a run is given for a token and its position, two integers,
#: and for eight of each.
A_TOKEN = 2 * 4
EIGHT_TOKENS = 8 * A_TOKEN


@pytest.fixture(scope="module")
def tiny(tmp_path_factory):
    """A seeded tiny Llama, and the directory it is saved in."""
    torch.manual_seed(0)
    model = transformers.LlamaForCausalLM(
        transformers.LlamaConfig(
            vocab_size=256,
            hidden_size=64,
            intermediate_size=128,
            num_hidden_layers=2,
            num_attention_heads=4,
            num_key_value_heads=2,
            max_position_embeddings=64,
            tie_word_embeddings=False,
            # Weights far from 0, so that no two tokens come close to a tie.
            initializer_range=0.2,
            dtype=torch.float32,
        )
    )
    directory = tmp_path_factory.mktemp("tiny")
    model.save_pretrained(directory)
    return model, directory


def stepping(directory, prompt, *, buckets):
    """What each step of vLLM's model of the Llama in `directory` answered
    `prompt` with on a card in numpy, the step from a cache with runs of
    as many positions as `buckets` says."""
    run = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("vllm_stepping.py")),
            str(directory),
            ",".join(map(str, prompt)),
            str(llama.TOKENS),
            ",".join(map(str, buckets)),
        ],
        env=its_environment({}),
        capture_output=True,
        text=True,
        timeout=PATIENCE,
        check=False,
    )
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    (said,) = [line for line in run.stdout.splitlines() if line[:1] == "{"]
    return json.loads(said)


@pytest.fixture(scope="module")
def stepped(tiny):
    """The tiny Llama, and what each step answered `PROMPT` with, the
    step from a cache a token at a time."""
    model, directory = tiny
    return model, stepping(directory, PROMPT, buckets=[1])


class TestAStepOfTheWholeContext:
    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["whole_context"]["tokens"] == pytorchs_answer(model, PROMPT)


class TestAStepFromACache:
    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["from_a_cache"]["tokens"] == pytorchs_answer(model, PROMPT)

    def test_says_a_prompt_is_a_run_for_each_token_and_its_position(
        self, stepped
    ):
        _, said = stepped

        assert said["from_a_cache"]["runs_of_the_prompt"] == [
            [[token], [position]] for position, token in enumerate(PROMPT)
        ]

    def test_refuses_a_run_of_a_shape_it_was_not_compiled_for(self, stepped):
        _, said = stepped

        # 💡 Compiling for it then would load the card's program again, and
        # empty the cache in the middle of a request.
        assert "the backend is sealed" in said["from_a_cache"]["refused"]

    def test_gives_a_run_a_token_and_its_position_and_no_more(self, stepped):
        _, said = stepped

        assert set(said["from_a_cache"]["given"]) == {A_TOKEN}


class TestAStepFromACacheWithABucketThatHoldsThePrompt:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from a cache answered `PROMPT`
        with, its runs of 1, 8 or 16 positions."""
        model, directory = tiny
        return model, stepping(directory, PROMPT, buckets=[1, 8, 16])

    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["from_a_cache"]["tokens"] == pytorchs_answer(model, PROMPT)

    def test_says_the_prompt_is_one_run_of_the_smallest_bucket_that_holds_it_filled_with_its_last_token(
        self, stepped
    ):
        _, said = stepped

        assert said["from_a_cache"]["runs_of_the_prompt"] == [
            [[1, 2, 3, 4, 5, 5, 5, 5], [0, 1, 2, 3, 4, 4, 4, 4]]
        ]

    def test_gives_the_prompts_run_eight_tokens_and_each_later_run_one(
        self, stepped
    ):
        _, said = stepped

        assert said["from_a_cache"]["given"] == [
            EIGHT_TOKENS,
            *[A_TOKEN] * (llama.TOKENS - 1),
        ]


#: A prompt of more tokens than the largest of the buckets 1, 2 and 4.
A_LONG_PROMPT = [1, 2, 3, 4, 5, 6, 7]
FOUR_TOKENS = 4 * A_TOKEN


class TestAStepFromACacheOfAPromptLongerThanItsLargestBucket:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from a cache answered
        `A_LONG_PROMPT` with, its runs of 1, 2 or 4 positions."""
        model, directory = tiny
        return model, stepping(directory, A_LONG_PROMPT, buckets=[1, 2, 4])

    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["from_a_cache"]["tokens"] == pytorchs_answer(
            model, A_LONG_PROMPT
        )

    def test_says_the_prompt_is_a_run_of_the_largest_and_one_of_the_rest(
        self, stepped
    ):
        _, said = stepped

        assert said["from_a_cache"]["runs_of_the_prompt"] == [
            [[1, 2, 3, 4], [0, 1, 2, 3]],
            [[5, 6, 7, 7], [4, 5, 6, 6]],
        ]

    def test_gives_the_prompts_two_runs_four_tokens_each(self, stepped):
        _, said = stepped

        assert said["from_a_cache"]["given"][:2] == [FOUR_TOKENS, FOUR_TOKENS]


class TestAStepFromACacheOfMoreBucketsThanPyTorchKeepsShapesOfAModel:
    def test_answers_with_pytorchs_tokens(self, tiny):
        model, directory = tiny
        # 💡 torch.compile keeps what it compiled of a model for 8 sets
        # of shapes, unless it is told to keep more.
        one_more = torch._dynamo.config.recompile_limit + 1

        said = stepping(directory, PROMPT, buckets=range(1, one_more + 1))

        assert said["from_a_cache"]["tokens"] == pytorchs_answer(model, PROMPT)
