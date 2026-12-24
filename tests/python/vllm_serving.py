"""🧵 vLLM serving a prompt, in a process of its own: on the CPU, or the cards.

What the vLLM tests share: the model and its prompt, the tokens plain
vLLM answers it with on this machine's CPU, and `generate`, which runs
vLLM's Python API in a fresh process and says what it answered. 💡 A
process of its own because vLLM starts processes of its own (its engine,
a worker for each rank), and sets up PyTorch's distributed state, which
a test's process should not keep.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from socpuppet.accelerator_messages import WORD

#: What tells a worker to keep no cache, and how many positions the context
#: has: the plugin's `cards.WHOLE_CONTEXT` and `platform.CONTEXT`. And what
#: tells it its buckets, the numbers of positions a run of a prompt's
#: tokens may be of, and the ones it has when told none: `cards.PREFILL`
#: and `step.DEFAULT_BUCKETS`. ⚠️ Said again here, not imported: the
#: guest's tests read this module on a machine that may have neither vLLM
#: nor the plugin, where they are to be skipped, not to fail as they are
#: collected. The tests that serve hold them to the plugin's, by what
#: crosses the link with each step.
WHOLE_CONTEXT = "SOCPUPPET_WHOLE_CONTEXT"
CONTEXT = 32
PREFILL = "SOCPUPPET_PREFILL"
BUCKETS = (1, 8)

#: The model, kept in build/ once fetched, as the other tests' are.
STORIES42M = Path(__file__).parents[2] / "build" / "models" / "stories42M"
#: What it is asked, and how many tokens it answers with.
PROMPT = "The puppet show begins"
TOKENS = 8
#: Plain vLLM's answer on this machine's CPU, greedily: ". It was a very
#: special show." The cards must answer with the same. 💡 Pinned, rather
#: than asked of plain vLLM beside each run on the cards, to spare a run;
#: test_vllm_reference.py keeps it true of the vLLM pinned.
REFERENCE = [29889, 739, 471, 263, 1407, 4266, 1510, 29889]
#: The model for sixteen cards, whose 32 heads split sixteen ways as
#: stories42M's 8 do not, and plain vLLM's answer to the same prompt on
#: this machine's CPU: " with a brief introduction to the puppet".
SMOL_LLAMA_220M = STORIES42M.parent / "smol_llama-220M-GQA"
SMOL_LLAMA_220M_REFERENCE = [411, 263, 11473, 18707, 304, 278, 2653, 7988]


class Step(NamedTuple):
    """A step a worker of the plugin's compiles, as the tests know it."""

    #: What a worker is told, to compile this one.
    told: dict
    #: How many positions each run of a request is of, in order: of a
    #: prompt and an answer of so many tokens.
    runs: Callable[[int, int], list[int]]


def _from_a_cache(buckets):
    """The runs of a step from a cache whose runs are of as many positions
    as one of `buckets`: the prompt's, as many tokens to a run as fit (the
    largest bucket while more are left than it holds, then the smallest
    that holds the rest), and one of a position for each token of the
    answer but the last."""

    def runs(prompt, answer):
        of_the_prompt = []
        while prompt > 0:
            of_the_prompt.append(
                min(
                    (each for each in buckets if each >= prompt),
                    default=max(buckets),
                )
            )
            prompt -= of_the_prompt[-1]
        return [*of_the_prompt, *[1] * (answer - 1)]

    return runs


#: The step of a worker told a largest bucket of 2, which holds no prompt
#: here: so the prompt is several runs, one straight after another.
IN_SEVERAL_RUNS = "from a cache, the prompt in several runs"
#: The steps, by name. From a key-value cache its card keeps, unless a
#: worker is told otherwise: the prompt in a run of a bucket that holds it,
#: or in several of a bucket that does not, as a worker is told its
#: buckets. Or of the whole context afresh: a run for each token of the
#: answer, of every position.
STEPS = {
    "from a cache": Step({}, _from_a_cache(BUCKETS)),
    IN_SEVERAL_RUNS: Step({PREFILL: "2"}, _from_a_cache((1, 2))),
    "of the whole context": Step(
        {WHOLE_CONTEXT: "1"}, lambda prompt, answer: [CONTEXT] * answer
    ),
}

#: What vLLM needs on a machine with no accelerator of its own. ⚠️ On the
#: CPU it takes most of the machine's memory for its cache unless it is
#: told (in GiB), and its CPU build's Triton would pick an NVIDIA GPU if
#: it saw one, and fail.
_QUIET_CPU = {"VLLM_CPU_KVCACHE_SPACE": "1", "CUDA_VISIBLE_DEVICES": ""}
_REPO = Path(__file__).parents[2]
#: Seconds a run may take: five times the slowest seen, Zephyr's cards with
#: every core of a 24-core machine busy, about two minutes.
PATIENCE = 600


def generate(
    model,
    *,
    tensor_parallel=1,
    environment=None,
    timeout=PATIENCE,
    prompt_tokens=None,
):
    """vLLM's answer to `PROMPT`, `TOKENS` greedy tokens of `model`.

    Or to `prompt_tokens`, for a model with no tokenizer. `environment` is
    added to this one's: it is how vLLM is pointed at the
    CPU (VLLM_TARGET_DEVICE=cpu) or at socpuppet's plugin. Returns what the
    process said: the prompt's tokens, the answer's, its text, and the
    seconds the engine took to start and to answer.
    """
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "socpuppet_vllm.generate",
            str(model),
            "--tensor-parallel",
            str(tensor_parallel),
            *(
                ["--prompt", PROMPT]
                if prompt_tokens is None
                else ["--prompt-tokens", ",".join(map(str, prompt_tokens))]
            ),
            "--tokens",
            str(TOKENS),
        ],
        env=its_environment(environment or {}),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if run.returncode != 0:
        # 💡 vLLM's workers log their errors to standard output, and the
        # engine's ends in standard error: the root cause is in the first.
        raise AssertionError(
            f"vLLM's process ended with {run.returncode}. Its workers said:\n"
            + "\n".join(_errors_in(run.stdout)[-60:])
            + "\nand it ended with:\n"
            + run.stderr[-3000:]
        )
    # vLLM logs to standard output too: the answer is the line of JSON.
    (answer,) = [
        line for line in run.stdout.splitlines() if line.startswith("{")
    ]
    return json.loads(answer)


def its_environment(more):
    """vLLM's process's environment: this one's, and `more`."""
    return {
        **os.environ,
        **_QUIET_CPU,
        "PYTHONPATH": os.pathsep.join(
            [str(_REPO / "python"), os.environ.get("PYTHONPATH", "")]
        ),
        **more,
    }


def generate_on_the_cpu(model, **asked):
    """Plain vLLM's answer, on this machine's CPU: as `generate`."""
    return generate(model, environment={"VLLM_TARGET_DEVICE": "cpu"}, **asked)


class SentToAPeer(NamedTuple):
    """What a card sends another for a request: how many parts, and their
    bytes, to a card of its row and to one of its column."""

    parts: int
    bytes_to_one_of_its_row: int
    bytes_to_one_of_its_column: int


def sent_to_each_peer(model, answered, step, *, rows=1, columns):
    """What a card sends each card it combines with for a request, by a
    step's name in `STEPS`, of cards in `rows` of `columns`: the blade's
    four are one row.

    `model` is the model's directory and `answered` what vLLM said of the
    request. 🎓 A run all-reduces the hidden states after the embedding,
    whose table vLLM shares out among the cards, and after each layer's
    attention and its feed-forward block, and then all-gathers the logits:
    each card works out those of its share of the vocabulary, sends them
    to the cards of its row, and sends its row's down its column.
    """
    config = json.loads((Path(model) / "config.json").read_text())
    of_the_hidden_states = 1 + 2 * config["num_hidden_layers"]
    runs = STEPS[step].runs(len(answered["prompt"]), len(answered["tokens"]))
    hidden_states = sum(
        of_the_hidden_states * _part(positions * config["hidden_size"])
        for positions in runs
    )
    # 💡 vLLM shares the vocabulary out evenly, once it is a whole number
    # of 64s: both models' are. A run gathers the logits of one position,
    # its last, however many it is of.
    share = config["vocab_size"] // (rows * columns)
    return SentToAPeer(
        parts=len(runs) * (of_the_hidden_states + 1),
        bytes_to_one_of_its_row=hidden_states + len(runs) * _part(share),
        bytes_to_one_of_its_column=hidden_states
        + len(runs) * _part(columns * share),
    )


def runs_sent_again(first, second, answered, step):
    """How many whole runs more the cards sent for a request than for one
    like it that nothing went wrong with, from their caches.

    `first` is what they sent for that one, `second` for the other, both
    in writes or both in accesses, `answered` what vLLM said of the first,
    and `step` the step's name in `STEPS`. 💡 A fault that cuts a run
    short has every program loaded again, which empties the caches, so
    the ranks run the request's tokens again: those runs cross the link a
    second time. What the run cut short had sent is less than a run's. A
    run is as many writes whatever its bucket: only their bytes differ.
    """
    runs = STEPS[step].runs(len(answered["prompt"]), len(answered["tokens"]))
    return (second - first) // (first // len(runs))


def _part(numbers):
    """The bytes a card sends another for `numbers` numbers: 32-bit floats,
    and an atomic on a word that says they are there."""
    return numbers * 4 + WORD.size


def _errors_in(said):
    return [line for line in said.splitlines() if " ERROR " in line]
