"""🧵 The plugin's steps of vLLM's own model, on 🎭 a card in numpy.

A step is what a worker of the plugin's compiles for its card and runs
for a token (`socpuppet_vllm.step`): of the whole context, read afresh,
or of one token and its position, from a key-value cache the card keeps.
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


@pytest.fixture(scope="module")
def stepped(tmp_path_factory):
    """A seeded tiny Llama, and what each step of vLLM's model of it
    answered `PROMPT` with on a card in numpy."""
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
    run = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("vllm_stepping.py")),
            str(directory),
            ",".join(map(str, PROMPT)),
            str(llama.TOKENS),
        ],
        env=its_environment({}),
        capture_output=True,
        text=True,
        timeout=PATIENCE,
        check=False,
    )
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    (said,) = [line for line in run.stdout.splitlines() if line[:1] == "{"]
    return model, json.loads(said)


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

    def test_gives_a_run_a_token_and_its_position_and_no_more(self, stepped):
        _, said = stepped

        two_integers = 2 * 4
        assert set(said["from_a_cache"]["given"]) == {two_integers}
