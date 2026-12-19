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
#: special show." The cards must answer with the same.
REFERENCE = [29889, 739, 471, 263, 1407, 4266, 1510, 29889]

#: What vLLM needs on a machine with no accelerator of its own. ⚠️ On the
#: CPU it takes most of the machine's memory for its cache unless it is
#: told (in GiB), and its CPU build's Triton would pick an NVIDIA GPU if
#: it saw one, and fail.
_QUIET_CPU = {"VLLM_CPU_KVCACHE_SPACE": "1", "CUDA_VISIBLE_DEVICES": ""}
_REPO = Path(__file__).parents[2]


def generate(model, *, tensor_parallel=1, environment=None, timeout=600):
    """vLLM's answer to `PROMPT`, `TOKENS` greedy tokens of `model`.

    `environment` is added to this one's: it is how vLLM is pointed at the
    CPU (VLLM_TARGET_DEVICE=cpu) or at socpuppet's plugin. Returns what the
    process said: the prompt's tokens, the answer's, its text, and the
    seconds the engine took to start and to answer.
    """
    env = {
        **os.environ,
        **_QUIET_CPU,
        "PYTHONPATH": os.pathsep.join(
            [str(_REPO / "python"), os.environ.get("PYTHONPATH", "")]
        ),
        **(environment or {}),
    }
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "socpuppet_vllm.generate",
            str(model),
            "--tensor-parallel",
            str(tensor_parallel),
            "--prompt",
            PROMPT,
            "--tokens",
            str(TOKENS),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if run.returncode != 0:
        raise AssertionError(
            f"vLLM's process ended with {run.returncode}:\n"
            + run.stderr[-6000:]
        )
    # vLLM logs to standard output too: the answer is the line of JSON.
    (answer,) = [
        line for line in run.stdout.splitlines() if line.startswith("{")
    ]
    return json.loads(answer)
