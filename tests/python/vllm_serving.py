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
#: and `cards.DEFAULT_BUCKETS`. ⚠️ Said again here, not imported: the
#: guest's tests read this module on a machine that may have neither vLLM
#: nor the plugin, where they are to be skipped, not to fail as they are
#: collected. The tests that serve hold them to the plugin's, by what
#: crosses the link with each step.
WHOLE_CONTEXT = "SOCPUPPET_WHOLE_CONTEXT"
CONTEXT = 32
PREFILL = "SOCPUPPET_PREFILL"
BUCKETS = (1, 8)
#: How many requests the cards run at a time, told nothing: the plugin's
#: `cards.DEFAULT_REQUESTS`.
REQUESTS = 4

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
#: Five prompts to ask at once, of 6, 5, 4, 8 and 4 tokens, and plain
#: vLLM's answer to each on this machine's CPU: what it says to each asked
#: alone, and to them all asked at once.
AT_ONCE = {
    PROMPT: REFERENCE,
    "Once upon a time": [29892, 727, 471, 263, 2217, 7826, 4257, 365],
    "The parrot": [471, 1407, 24173, 29889, 940, 471, 1048, 304],
    "A sketch about spam and eggs": (
        [29889, 2296, 471, 1407, 24173, 304, 1018, 372]
    ),
    "Nobody expects": [3926, 1476, 372, 29889, 7569, 2462, 29892, 1183],
}
#: The model for sixteen cards, whose 32 heads split sixteen ways as
#: stories42M's 8 do not, and plain vLLM's answer to the same prompt on
#: this machine's CPU: " with a brief introduction to the puppet".
SMOL_LLAMA_220M = STORIES42M.parent / "smol_llama-220M-GQA"
SMOL_LLAMA_220M_REFERENCE = [411, 263, 11473, 18707, 304, 278, 2653, 7988]
#: And its answers to the five prompts asked at once: to the last,
#: " a man to be a hero."
SMOL_LLAMA_220M_AT_ONCE = dict(
    zip(
        AT_ONCE,
        [
            SMOL_LLAMA_220M_REFERENCE,
            [29892, 727, 471, 263, 767, 4257, 379, 3019],
            [338, 263, 1407, 5972, 11199, 297, 278, 3186],
            [29889, 13, 13, 6295, 306, 29915, 29885, 2675],
            [263, 767, 304, 367, 263, 13444, 29889, 13],
        ],
        strict=True,
    )
)


class Step(NamedTuple):
    """A step a worker of the plugin's compiles, as the tests know it."""

    #: What a worker is told, to compile this one.
    told: dict
    #: The runs of a request asked alone, in order, each as how many
    #: positions it is of and how many it gives the logits after: of a
    #: prompt and an answer of so many tokens.
    runs: Callable[[int, int], list[tuple[int, int]]]


def _from_pages(buckets):
    """The runs of a step from pages whose runs are of as many positions
    as one of `buckets`: the prompt's, as many tokens to a run as fit (the
    largest bucket while more are left than it holds, then the smallest
    that holds the rest), and one of a position for each token of the
    answer but the last. 💡 A run gives the logits after as many positions
    as the cards run requests at a time, `REQUESTS`, or as it has: asked
    alone, a request reads the first's."""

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
        return [
            (each, min(each, REQUESTS))
            for each in [*of_the_prompt, *[1] * (answer - 1)]
        ]

    return runs


#: The step of a worker told a largest bucket of 2, which holds no prompt
#: here: so the prompt is several runs, one straight after another.
IN_SEVERAL_RUNS = "from pages, the prompt in several runs"
#: The steps, by name. From pages, the cache its card keeps, unless a
#: worker is told otherwise: the prompt in a run of a bucket that holds it,
#: or in several of a bucket that does not, as a worker is told its
#: buckets. Or of the whole context afresh: a run for each token of the
#: answer, of every position.
STEPS = {
    "from pages": Step({}, _from_pages(BUCKETS)),
    IN_SEVERAL_RUNS: Step({PREFILL: "2"}, _from_pages((1, 2))),
    "of the whole context": Step(
        {WHOLE_CONTEXT: "1"}, lambda prompt, answer: [(CONTEXT, 1)] * answer
    ),
}

#: What vLLM needs on a machine with no accelerator of its own. ⚠️ On the
#: CPU it takes most of the machine's memory for its cache unless it is
#: told (in GiB), and its CPU build's Triton would pick an NVIDIA GPU if
#: it saw one, and fail.
_QUIET_CPU = {"VLLM_CPU_KVCACHE_SPACE": "1", "CUDA_VISIBLE_DEVICES": ""}
_REPO = Path(__file__).parents[2]
#: Where Triton, the compiler of plain vLLM's kernels on the CPU, keeps
#: them: in this checkout, not in ~/.triton/cache. ⚠️ Each kernel has the
#: path of the Triton that compiled it written in, and no other checkout
#: can load it once that one is gone.
_TRITON_CACHE = _REPO / "build" / "triton-cache"
#: Seconds a run may take: five times the slowest seen, Zephyr's cards with
#: every core of a 24-core machine busy, about two minutes.
PATIENCE = 600


def generate(model, **asked):
    """vLLM's answer to `PROMPT`, `TOKENS` greedy tokens of `model`.

    Or to `prompt_tokens`, for a model with no tokenizer. `environment` is
    added to this one's: it is how vLLM is pointed at the
    CPU (VLLM_TARGET_DEVICE=cpu) or at socpuppet's plugin. Returns what the
    process said: the prompt's tokens, the answer's, its text, and the
    seconds the engine took to start and to answer.
    """
    (answer,) = generate_at_once(model, [PROMPT], **asked)
    return answer


def generate_at_once(
    model,
    prompts,
    *,
    tensor_parallel=1,
    environment=None,
    timeout=PATIENCE,
    prompt_tokens=None,
    cache_blocks=None,
):
    """vLLM's answers to `prompts`, asked at once: as `generate`, of each,
    in their order. The seconds are of them all together. `cache_blocks`
    is how many blocks vLLM's key-value cache has, if not its own
    number."""
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "socpuppet_vllm.generate",
            str(model),
            "--tensor-parallel",
            str(tensor_parallel),
            *(
                [part for each in prompts for part in ("--prompt", each)]
                if prompt_tokens is None
                else ["--prompt-tokens", ",".join(map(str, prompt_tokens))]
            ),
            "--tokens",
            str(TOKENS),
            *(
                ["--cache-blocks", str(cache_blocks)]
                if cache_blocks is not None
                else []
            ),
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
    # vLLM logs to standard output too: an answer is a line of JSON.
    return [
        json.loads(line)
        for line in run.stdout.splitlines()
        if line.startswith("{")
    ]


def its_environment(more):
    """vLLM's process's environment: this one's, and `more`."""
    return {
        **os.environ,
        **_QUIET_CPU,
        "TRITON_CACHE_DIR": str(_TRITON_CACHE),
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


def runs_of_one_request(answered, step):
    """The runs the cards do for a request asked alone, by a step's name
    in `STEPS`, each as how many positions it is of and how many it gives
    the logits after. `answered` is what vLLM said of the request."""
    return STEPS[step].runs(len(answered["prompt"]), len(answered["tokens"]))


def runs_the_cards_said(answered):
    """The runs the cards said they did for requests asked at once, as
    `runs_of_one_request` gives them, the largest first. `answered` is
    what vLLM said of the requests: each says the runs of them all."""
    return [
        (slots, answers)
        for slots, answers, count in answered[0]["runs"]
        for _ in range(count)
    ]


def sent_to_each_peer(model, runs, *, rows=1, columns):
    """What a card sends each card it combines with for `runs`, of cards in
    `rows` of `columns`: the blade's four are one row.

    `model` is the model's directory, and each run is how many positions
    it is of and how many it gives the logits after. 🎓 A run all-reduces the hidden
    states after the embedding, whose table vLLM shares out among the
    cards, and after each layer's attention and its feed-forward block,
    and then all-gathers the logits: each card works out those of its
    share of the vocabulary, sends them to the cards of its row, and
    sends its row's down its column.
    """
    config = json.loads((Path(model) / "config.json").read_text())
    of_the_hidden_states = 1 + 2 * config["num_hidden_layers"]
    hidden_states = sum(
        of_the_hidden_states * _part(positions * config["hidden_size"])
        for positions, _ in runs
    )
    # 💡 vLLM shares the vocabulary out evenly, once it is a whole number
    # of 64s: both models' are. A run gathers the logits after each
    # position it answers, however many it is of.
    share = config["vocab_size"] // (rows * columns)
    return SentToAPeer(
        parts=len(runs) * (of_the_hidden_states + 1),
        bytes_to_one_of_its_row=hidden_states
        + sum(_part(answers * share) for _, answers in runs),
        bytes_to_one_of_its_column=hidden_states
        + sum(_part(answers * columns * share) for _, answers in runs),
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
