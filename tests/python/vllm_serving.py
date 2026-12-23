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
from pathlib import Path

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


def _errors_in(said):
    return [line for line in said.splitlines() if " ERROR " in line]
