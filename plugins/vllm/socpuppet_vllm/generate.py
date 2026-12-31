"""🧵 A prompt, served by vLLM through its Python API: the example to run.

    python -m socpuppet_vllm.generate MODEL --prompt "The puppet show begins"

It loads MODEL (a directory of transformers' files, or a name on the Hub),
answers the prompt greedily, and prints what it answered as a line of
JSON: the prompt's tokens, the answer's, the answer's text, why it ended
("length", or "error" for a request that failed), and the seconds vLLM
took to start and to answer. Whichever platform vLLM picks
serves it: plain vLLM on the CPU with VLLM_TARGET_DEVICE=cpu. Served from
socpuppet's cards, the line also says the runs the cards did for the
request (`runs`: how many tokens a run was of, how many it answered, and
how many such runs there were), how many of them each rank's worker
did again (`ran_again`): runs whose keys and values its card had, and
lost to a fault's mending (`socpuppet_vllm.rank`), and how many times vLLM
started a request over (`started_over`): one it had stopped to give its
blocks of the cache to another, which --cache-blocks makes it do, with
fewer blocks than the requests want between them. And it says what each
rank's program on its card is (`programs`): how many entries it has, which
of the card's engines are its own, whether other cards may reach its
memory, and what room its collectives want there
(`socpuppet_vllm.program.described`). For a model
with no tokenizer, give the prompt's tokens instead (--prompt-tokens 1,2,3).
With --prompt -, it answers each line of its standard input in turn, until
the input ends, so whoever writes the lines has it wait between two.
Given --prompt several times, or a line of several prompts with a tab
between two, it asks vLLM all of them at once, and prints a line for each,
in the order given: the seconds and the counts are then of them all
together.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any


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
        action="append",
        help="the prompt, as text, or - to answer each line of standard "
        "input; given several times, or several to a line with a tab "
        "between two, the prompts are asked at once",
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
    parser.add_argument(
        "--cache-blocks",
        type=int,
        help="how many blocks vLLM's key-value cache has, block 0 among "
        "them, which is nobody's: as many as its requests can fill, if "
        "not given",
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
        num_gpu_blocks_override=given.cache_blocks,
        # 💡 As the cards' platform has it, said here so that it need
        # not warn of turning vLLM's default off.
        enable_prefix_caching=False,
    )
    ready = time.monotonic()
    # Each is asked at once: a line of the input, or every prompt given.
    at_once: Iterable[list[Any]] = (
        (line.rstrip("\n").split("\t") for line in sys.stdin)
        if given.prompt == ["-"]
        else [given.prompt or [{"prompt_token_ids": given.prompt_tokens}]]
    )
    on_the_cards = _serves_from_the_cards()
    ran_again: list[int] = (
        llm.collective_rpc("ran_again") if on_the_cards else []
    )
    ran: Counter[tuple[int, int]] = (
        _runs_of_the_first_rank(llm) if on_the_cards else Counter()
    )
    started_over = _started_over(llm) if on_the_cards else 0
    for prompts in at_once:
        asked = time.monotonic()
        answers = llm.generate(
            prompts,
            SamplingParams(
                temperature=0,
                max_tokens=given.tokens,
                detokenize=given.prompt is not None,
            ),
        )
        done = time.monotonic()
        if on_the_cards:
            before, ran_again = ran_again, llm.collective_rpc("ran_again")
            ran_before, ran = ran, _runs_of_the_first_rank(llm)
            over_before, started_over = started_over, _started_over(llm)
            programs = llm.collective_rpc("program")
        for answer in answers:
            said = {
                "prompt": list(answer.prompt_token_ids or []),
                "tokens": list(answer.outputs[0].token_ids),
                "text": answer.outputs[0].text or "",
                "ended": answer.outputs[0].finish_reason,
                "started": ready - started,
                "answered": done - asked,
            }
            if on_the_cards:
                said["ran_again"] = [
                    now - was
                    for now, was in zip(ran_again, before, strict=True)
                ]
                said["runs"] = [
                    [*shape, count]
                    for shape, count in sorted(
                        (ran - ran_before).items(), reverse=True
                    )
                ]
                said["started_over"] = started_over - over_before
                said["programs"] = programs
            print(json.dumps(said), flush=True)
    return 0


def _runs_of_the_first_rank(llm: Any) -> Counter[tuple[int, int]]:
    """How many runs the first rank's worker has done, by their shape.

    Every rank does the same runs: a run is of them all together.
    """
    first, *_ = llm.collective_rpc("ran")
    return Counter({(slots, answers): count for slots, answers, count in first})


def _started_over(llm: Any) -> int:
    """How many times vLLM has started a request over.

    Every rank's worker is handed the same steps: the first's count is
    each one's.
    """
    first, *_ = llm.collective_rpc("started_over")
    return int(first)


def _serves_from_the_cards() -> bool:
    """Whether vLLM's workers are socpuppet's, each with a card.

    Plain vLLM's keep no count of runs done again.
    """
    from vllm.platforms import current_platform

    from socpuppet_vllm.platform import CardPlatform

    return isinstance(current_platform, CardPlatform)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
