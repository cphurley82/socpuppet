"""🧵 The plugin's steps of vLLM's own model, on 🎭 a card in numpy.

A step is what a worker of the plugin's compiles for its card and runs
for the tokens vLLM's scheduler hands out (`socpuppet_vllm.step`): of
the whole context, read afresh, or of the new tokens alone, from a
key-value cache the card keeps in vLLM's blocks, as many tokens to a run
as one of the step's buckets holds, of one request or of several. Here
vLLM loads a seeded tiny Llama as a worker does, in a process of its own
(vllm_stepping.py), each step is compiled for a card in numpy, with no
simulator, and each must answer a prompt with the tokens PyTorch's own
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
#: The bytes a run from pages is given for a slot: its token, its position,
#: the pool's row it writes and its request's four blocks, integers; and
#: for a slot whose logits are wanted, its number.
A_SLOT = (3 + 4) * 4
AN_ANSWER = 4
#: A run of one token that is answered, and of eight with one answered.
A_TOKEN = A_SLOT + AN_ANSWER
EIGHT_TOKENS = 8 * A_SLOT + AN_ANSWER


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
    `prompt` with on a card in numpy, the step from pages with runs of
    as many positions as `buckets` says."""
    return said_by_vllm_stepping(
        directory,
        ",".join(map(str, prompt)),
        str(llama.TOKENS),
        ",".join(map(str, buckets)),
    )


def stepping_from_pages(directory, asked):
    """What the step from pages of vLLM's model of the Llama in `directory`
    answered several requests with on a card in numpy: `asked` is
    vllm_stepping.py's, the requests and the steps."""
    return said_by_vllm_stepping(directory, "-", "-", "-", json.dumps(asked))[
        "from_pages"
    ]


def said_by_vllm_stepping(directory, *arguments):
    """The line of JSON vllm_stepping.py prints, given `arguments`."""
    run = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("vllm_stepping.py")),
            str(directory),
            *arguments,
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
    step from pages a token at a time."""
    model, directory = tiny
    return model, stepping(directory, PROMPT, buckets=[1])


class TestAStepOfTheWholeContext:
    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["whole_context"]["tokens"] == pytorchs_answer(model, PROMPT)


class TestAStepFromPages:
    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["from_pages"]["tokens"] == pytorchs_answer(model, PROMPT)

    def test_says_a_prompt_is_a_run_for_each_token_and_its_position(
        self, stepped
    ):
        _, said = stepped

        assert said["from_pages"]["runs_of_the_prompt"] == [
            [[token], [position]] for position, token in enumerate(PROMPT)
        ]

    def test_refuses_a_run_of_a_shape_it_was_not_compiled_for(self, stepped):
        _, said = stepped

        # 💡 Compiling for it then would load the card's program again, and
        # empty the cache in the middle of a request.
        assert "the backend is sealed" in said["from_pages"]["refused"]

    def test_gives_a_run_of_one_token_one_slot_and_one_answer_and_no_more(
        self, stepped
    ):
        _, said = stepped

        assert set(said["from_pages"]["given"]) == {A_TOKEN}


class TestAStepFromPagesWithABucketThatHoldsThePrompt:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from pages answered `PROMPT`
        with, its runs of 1, 8 or 16 positions."""
        model, directory = tiny
        return model, stepping(directory, PROMPT, buckets=[1, 8, 16])

    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["from_pages"]["tokens"] == pytorchs_answer(model, PROMPT)

    def test_says_the_prompt_is_one_run_of_the_smallest_bucket_that_holds_it_filled_with_its_last_token(
        self, stepped
    ):
        _, said = stepped

        assert said["from_pages"]["runs_of_the_prompt"] == [
            [[1, 2, 3, 4, 5, 5, 5, 5], [0, 1, 2, 3, 4, 4, 4, 4]]
        ]

    def test_gives_the_prompts_run_eight_tokens_and_each_later_run_one(
        self, stepped
    ):
        _, said = stepped

        assert said["from_pages"]["given"] == [
            EIGHT_TOKENS,
            *[A_TOKEN] * (llama.TOKENS - 1),
        ]


#: A prompt of more tokens than the largest of the buckets 1, 2 and 4.
A_LONG_PROMPT = [1, 2, 3, 4, 5, 6, 7]
FOUR_TOKENS = 4 * A_SLOT + AN_ANSWER


class TestAStepFromPagesOfAPromptLongerThanItsLargestBucket:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from pages answered
        `A_LONG_PROMPT` with, its runs of 1, 2 or 4 positions."""
        model, directory = tiny
        return model, stepping(directory, A_LONG_PROMPT, buckets=[1, 2, 4])

    def test_answers_with_pytorchs_tokens(self, stepped):
        model, said = stepped

        assert said["from_pages"]["tokens"] == pytorchs_answer(
            model, A_LONG_PROMPT
        )

    def test_says_the_prompt_is_a_run_of_the_largest_and_one_of_the_rest(
        self, stepped
    ):
        _, said = stepped

        assert said["from_pages"]["runs_of_the_prompt"] == [
            [[1, 2, 3, 4], [0, 1, 2, 3]],
            [[5, 6, 7, 7], [4, 5, 6, 6]],
        ]

    def test_gives_the_prompts_two_runs_four_tokens_each(self, stepped):
        _, said = stepped

        assert said["from_pages"]["given"][:2] == [FOUR_TOKENS, FOUR_TOKENS]


class TestAStepFromPagesOfMoreBucketsThanPyTorchKeepsShapesOfAModel:
    def test_answers_with_pytorchs_tokens(self, tiny):
        model, directory = tiny
        # 💡 torch.compile keeps what it compiled of a model for 8 sets
        # of shapes, unless it is told to keep more.
        one_more = torch._dynamo.config.recompile_limit + 1

        said = stepping(directory, PROMPT, buckets=range(1, one_more + 1))

        assert said["from_pages"]["tokens"] == pytorchs_answer(model, PROMPT)


#: Three requests, of which spam and eggs are answered together, and ham
#: once they are done, in blocks that were spam's.
TOGETHER = {
    "block_size": 8,
    "blocks": 9,
    # Runs of one slot, or of four with two answers.
    "shapes": [[1, 1], [4, 2]],
    "prompts": {"spam": [1, 2, 3, 4, 5], "eggs": [9, 8, 7], "ham": [5, 4]},
    "blocks_of": {
        "spam": [3, 1, 5, 7],
        "eggs": [4, 2, 8, 6],
        "ham": [1, 3, 7, 5],
    },
    "steps": [
        # Most of spam's prompt, then the rest of it with eggs's, whole.
        {"spam": 4},
        {"spam": 1, "eggs": 3},
        *[{"spam": 1, "eggs": 1}] * 3,
        {"ham": 2},
        *[{"ham": 1}] * 3,
    ],
}


#: What a run of those shapes is given, in bytes: of four slots with two
#: answers, and of one slot.
OF_FOUR = 4 * A_SLOT + 2 * AN_ANSWER
OF_ONE = A_SLOT + AN_ANSWER

#: A block handed on, and then the card forgets: spam ends while eggs goes
#: on, ham is given the blocks that were spam's, and the pools are lost.
#: 💡 Eggs was in every step of spam's, so the runs done again are both
#: owners': spam's rows of block 3, and then ham's over them. And they
#: are of both entries: a step of eggs alone is a run of one slot.
HANDED_ON = {
    "block_size": 8,
    "blocks": 9,
    "shapes": [[1, 1], [4, 2]],
    "prompts": {"spam": [1, 2, 3, 4, 5], "eggs": [9, 8, 7], "ham": [5, 4]},
    "blocks_of": {
        "spam": [3, 1, 5, 7],
        "eggs": [4, 2, 8, 6],
        "ham": [3, 1, 7, 5],
    },
    "steps": [
        {"spam": 5, "eggs": 3},
        {"spam": 1, "eggs": 1},
        {"eggs": 1},
        {"eggs": 1, "ham": 2},
        # The card forgets here, with ham at its third position.
        *[{"eggs": 1, "ham": 1}] * 3,
    ],
    "forgets_before": [4],
}
#: What each of its requests is answered with: so many tokens.
HANDED_ON_ANSWERS = {"spam": 2, "eggs": 7, "ham": 4}
#: What its runs are given, in bytes: those before the card forgets, the
#: same again, and those after.
HANDED_ON_GIVEN = [
    *[*[OF_FOUR] * 3, OF_ONE, OF_FOUR] * 2,
    *[OF_FOUR] * 3,
]

#: A request started over, and then the card forgets: vLLM stops eggs for
#: want of blocks and gives them to ham, starts eggs over once spam has
#: ended, in the blocks that were spam's, and the pools are lost.
#: 💡 The runs done again are of eggs's first start, of ham over its
#: rows, of spam, and of eggs's second start over spam's rows.
STARTED_OVER = {
    "block_size": 8,
    "blocks": 9,
    "shapes": [[1, 1], [4, 2]],
    "prompts": {"spam": [1, 2, 3, 4, 5], "eggs": [9, 8, 7], "ham": [5, 4]},
    "blocks_of": {
        "spam": [3, 1, 5, 7],
        "eggs": [4, 2, 8, 6],
        "ham": [4, 6, 2, 8],
    },
    "steps": [
        {"spam": 5, "eggs": 3},
        {"spam": 1, "eggs": 1},
        # Eggs is stopped, two tokens into its answer.
        *[{"spam": 1, "ham": 2}, {"spam": 1, "ham": 1}],
        # And started over: its prompt and those two tokens.
        {"ham": 1, "eggs": 5},
        # The card forgets here.
        *[{"ham": 1, "eggs": 1}] * 2,
    ],
    "starts_over": [{"step": 4, "request": "eggs", "blocks": [3, 1, 5, 7]}],
    "forgets_before": [5],
}
STARTED_OVER_ANSWERS = {"spam": 4, "eggs": 5, "ham": 5}


def pytorchs_tokens(model, asked, answers):
    """What PyTorch answers each of `asked`'s prompts with, asked alone:
    as many tokens as `answers` says by its name."""
    return {
        name: pytorchs_answer(model, asked["prompts"][name])[:count]
        for name, count in answers.items()
    }


class TestWhenACardForgetsWithABlockHandedOn:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from pages answered
        `HANDED_ON`'s requests with."""
        model, directory = tiny
        return model, stepping_from_pages(directory, HANDED_ON)

    def test_it_is_given_the_runs_held_again_of_both_entries_in_their_order(
        self, stepped
    ):
        _, said = stepped

        assert said["ran_again"] == [5]
        assert said["given"] == HANDED_ON_GIVEN

    def test_each_request_has_pytorchs_tokens_for_its_prompt_alone(
        self, stepped
    ):
        model, said = stepped

        assert said["tokens"] == pytorchs_tokens(
            model, HANDED_ON, HANDED_ON_ANSWERS
        )


class TestWhenACardForgetsAfterARequestWasStartedOver:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from pages answered
        `STARTED_OVER`'s requests with."""
        model, directory = tiny
        return model, stepping_from_pages(directory, STARTED_OVER)

    def test_it_is_given_the_runs_of_both_starts_again(self, stepped):
        _, said = stepped

        # Two of the prompts, a step's, two steps' of spam and ham, and
        # two of ham's token with eggs's five.
        assert said["ran_again"] == [7]

    def test_each_request_has_pytorchs_tokens_for_its_prompt_alone(
        self, stepped
    ):
        model, said = stepped

        assert said["tokens"] == pytorchs_tokens(
            model, STARTED_OVER, STARTED_OVER_ANSWERS
        )


class TestAStepFromPagesOfRequestsWhoseTokensShareItsRuns:
    @pytest.fixture(scope="class")
    @staticmethod
    def stepped(tiny):
        """The tiny Llama, and what the step from pages answered
        `TOGETHER`'s requests with, four tokens each."""
        model, directory = tiny
        return model, stepping_from_pages(directory, TOGETHER)

    @pytest.mark.parametrize("name", ["spam", "eggs", "ham"])
    def test_answers_each_with_pytorchs_tokens_for_its_prompt_alone(
        self, stepped, name
    ):
        model, said = stepped

        assert (
            said["tokens"][name]
            == pytorchs_answer(model, TOGETHER["prompts"][name])[:4]
        )

    def test_gives_a_run_its_slots_and_which_are_to_be_answered_and_no_more(
        self, stepped
    ):
        _, said = stepped

        assert said["given"] == [*[OF_FOUR] * 6, *[OF_ONE] * 3]
