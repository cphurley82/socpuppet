"""🧵 A prompt, served by vLLM through its Python API: the example to run.

    python -m socpuppet_vllm.generate MODEL --prompt "The puppet show begins"

It loads MODEL (a directory of transformers' files, or a name on the Hub),
answers the prompt greedily, and prints what it answered as a line of
JSON: the prompt's tokens, the answer's, the answer's text, why it ended
("length", or "error" for a request that failed), and the seconds vLLM
took to start and to answer. Whichever platform vLLM picks
serves it: plain vLLM on the CPU with VLLM_TARGET_DEVICE=cpu. For a model
with no tokenizer, give the prompt's tokens instead (--prompt-tokens 1,2,3).
With --prompt -, it answers each line of its standard input in turn, until
the input ends, so whoever writes the lines has it wait between two.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence


def main(arguments: Sequence[str]) -> int:
    """Serve the prompt, as the module's docstring says."""
    parser = argparse.ArgumentParser(
        prog="python -m socpuppet_vllm.generate",
        description="Serve a prompt with vLLM, greedily.",
    )
    parser.add_argument("model", help="a directory of transformers' files")
    one_of = parser.add_mutually_exclusive_group(required=True)
    one_of.add_argument(
        "--prompt",
        help="the prompt, as text, or - to answer each line of standard input",
    )
    one_of.add_argument(
        "--prompt-tokens",
        type=lambda listed: [int(each) for each in listed.split(",")],
        help="the prompt as its tokens, for a model with no tokenizer",
    )
    parser.add_argument("--tokens", type=int, default=8)
    parser.add_argument("--tensor-parallel", type=int, default=1)
    parser.add_argument(
        "--context",
        type=int,
        default=32,
        help="the longest a prompt and its answer may be, in tokens",
    )
    given = parser.parse_args(arguments)

    from vllm import LLM, SamplingParams

    started = time.monotonic()
    llm = LLM(
        model=given.model,
        tensor_parallel_size=given.tensor_parallel,
        dtype="float32",
        max_model_len=given.context,
        enforce_eager=True,
        seed=0,
        skip_tokenizer_init=given.prompt is None,
    )
    ready = time.monotonic()
    prompts = (
        (line.rstrip("\n") for line in sys.stdin)
        if given.prompt == "-"
        else [given.prompt or {"prompt_token_ids": given.prompt_tokens}]
    )
    for prompt in prompts:
        asked = time.monotonic()
        (answer,) = llm.generate(
            prompt,
            SamplingParams(
                temperature=0,
                max_tokens=given.tokens,
                detokenize=given.prompt is not None,
            ),
        )
        done = time.monotonic()
        print(
            json.dumps(
                {
                    "prompt": list(answer.prompt_token_ids or []),
                    "tokens": list(answer.outputs[0].token_ids),
                    "text": answer.outputs[0].text or "",
                    "ended": answer.outputs[0].finish_reason,
                    "started": ready - started,
                    "answered": done - asked,
                }
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
