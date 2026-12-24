"""🧵 vLLM's own model, a step at a time, on 🎭 a card in numpy.

    python vllm_stepping.py MODEL 1,2,3 8 1,4
    python vllm_stepping.py MODEL - 4 - '{"prompts": {"spam": [1, 2], ...}}'

It has vLLM load MODEL (a directory of transformers' files) as one of its
workers does, for the cards' platform and a tensor-parallel group of one,
compiles each of the plugin's steps for it (`socpuppet_vllm.step`) for a
card in numpy (numpy_card.py), and answers the prompt's tokens greedily
with each, eight of them: the step from pages with runs of 1 slot or of
4, its buckets, the request's blocks the pool's first four. It prints a
line of JSON: by the step's name, the tokens it answered with, how many
bytes each of its runs was given, the tokens and positions the step says
the prompt's runs are given, and what it said to a run of a shape it was
not compiled for. With a fifth argument, JSON, it answers several
requests at once with the step from pages, as the argument says
(`answered_from_pages`). 💡 A process of its own, as
`vllm_serving.generate` is, because vLLM picks its platform once in a
process, and sets up PyTorch's distributed state.
"""

import json
import os
import sys

from socpuppet_vllm import cards

# The cards' platform, and so vLLM's attention as an operation of its own
# in the graph: there are no cards to open.
os.environ[cards.WHERE] = "vfio-user:/nowhere"

import torch
from socpuppet_vllm import step
from socpuppet_vllm.requests import Requests
from socpuppet_vllm.scheduled import New, Scheduled
from vllm.config import set_current_vllm_config
from vllm.engine.arg_utils import EngineArgs
from vllm.forward_context import set_forward_context
from vllm.model_executor.model_loader import get_model
from vllm.utils.network_utils import (
    get_distributed_init_method,
    get_ip,
    get_open_port,
)
from vllm.v1.worker.gpu_worker import init_worker_distributed_environment

import numpy_card
from socpuppet.torch_backend import CardBackend

CONTEXT = 32


class RecordingWhatItIsGiven(numpy_card.Card):
    """🎭 A card in numpy that keeps how long each run's input was."""

    def __init__(self):
        super().__init__()
        self.given = []

    def run(self, handle, given, output_length, **which):
        self.given.append(len(given))
        return super().run(handle, given, output_length, **which)


#: The blocks of the one request `answered` asks of a step: the pool's
#: first four after block 0, which is nobody's.
ITS_BLOCKS = [1, 2, 3, 4]
BLOCK_SIZE = CONTEXT // len(ITS_BLOCKS)


def answered(a_step, vllm_config, prompt, count):
    """What `a_step` answers `prompt` with on a card, `count` tokens, and
    the length of each run's input, once it is warmed up; and what it then
    says to a run of a slot more than any it was compiled for."""
    card = RecordingWhatItIsGiven()
    tokens, done = list(prompt), 0
    with (
        set_current_vllm_config(vllm_config),
        set_forward_context(None, vllm_config),
        torch.no_grad(),
    ):
        compiled = step.warmed_up(
            a_step,
            CardBackend(numpy_card.Host(), card),
            layers=vllm_config.compilation_config.static_forward_context,
        )
        for _ in range(count):
            for laid in a_step.runs(
                [step.Asked(tokens, done, len(tokens) - done, ITS_BLOCKS)]
            ):
                logits = compiled(*laid.given)
            done = len(tokens)
            tokens.append(int(logits[0].argmax()))
        longest = a_step.a_run_of_each_shape()[0]
        refused = None
        try:
            compiled(*[torch.cat([each, each[-1:]]) for each in longest])
        except Exception as refusal:
            refused = str(refusal)
    return {
        "tokens": tokens[len(prompt) :],
        "given": card.given,
        "runs_of_the_prompt": [
            [each.tolist() for each in laid.given[:2]]
            for laid in a_step.runs(
                [step.Asked(prompt, 0, len(prompt), ITS_BLOCKS)]
            )
        ],
        "refused": refused,
    }


def answered_from_pages(a_step, vllm_config, asked):
    """What `a_step`, from pages, answers several requests with on a card:
    by a request's name, its tokens; and the length of each run's input.
    `asked` says the requests' prompts and blocks by name, and the steps,
    each a request's name and how many of its tokens the step runs, as
    vLLM's scheduler would hand them out. A request is new in its first
    step and has ended after its last, and the plugin's own `Requests`
    keeps them from step to step, as a worker's does.

    `asked` may say two things more, as vLLM and a fault would have them.
    `starts_over`: a step's number, a request and its blocks from then on,
    for each request that step starts over, new again with what it was
    answered among its tokens, as vLLM hands out one it had stopped for
    want of blocks. And `forgets_before`: the steps before which the card
    forgets its program's memory, the pools with it, and is given the
    program again and then the runs held, in their order, as the ranks do
    after a fault's mending: how many those were is `ran_again`."""
    card = RecordingWhatItIsGiven()
    backend = CardBackend(numpy_card.Host(), card)
    requests = Requests()
    ran_again = []
    answered = {name: [] for name in asked["prompts"]}
    steps = asked["steps"]
    with (
        set_current_vllm_config(vllm_config),
        set_forward_context(None, vllm_config),
        torch.no_grad(),
    ):
        compiled = step.warmed_up(
            a_step,
            backend,
            layers=vllm_config.compilation_config.static_forward_context,
        )
        for at, counts in enumerate(steps):
            if at in asked.get("forgets_before", ()):
                backend.load_again()
                for laid in requests.held:
                    compiled(*laid.given)
                ran_again.append(len(requests.held))
            before = {name for earlier in steps[:at] for name in earlier}
            ahead = {name for later in steps[at:] for name in later}
            handed = Scheduled(
                new=[
                    New(name, asked["prompts"][name], asked["blocks_of"][name])
                    for name in counts
                    if name not in before
                ]
                + [
                    New(
                        over["request"],
                        asked["prompts"][over["request"]]
                        + answered[over["request"]],
                        over["blocks"],
                    )
                    for over in asked.get("starts_over", ())
                    if over["step"] == at
                ],
                more_blocks={},
                counts=counts,
                # 💡 Said again at every step after, where vLLM says it
                # once: a request that is gone already is no trouble.
                finished=before - ahead,
            )
            runs = a_step.runs(requests.step(handed))
            answers = {}
            for laid in runs:
                logits = compiled(*laid.given)
                for row, which in enumerate(laid.answers):
                    answers[which] = int(logits[row].argmax())
            for name, tokens in zip(
                requests.names, requests.answered(runs, answers), strict=True
            ):
                answered[name].extend(tokens)
    return {"tokens": answered, "given": card.given, "ran_again": ran_again}


def main(model, prompt, count, buckets, pages=None):
    vllm_config = EngineArgs(
        model=model,
        dtype="float32",
        max_model_len=CONTEXT,
        enforce_eager=True,
        seed=0,
        skip_tokenizer_init=True,
    ).create_engine_config()
    with set_current_vllm_config(vllm_config):
        init_worker_distributed_environment(
            vllm_config,
            0,
            get_distributed_init_method(get_ip(), get_open_port()),
            0,
            "gloo",
        )
        vllms = get_model(vllm_config=vllm_config)
    if pages is not None:
        asked = json.loads(pages)
        a_step = step.FromPages(
            vllms,
            layers=vllm_config.compilation_config.static_forward_context,
            context=CONTEXT,
            block_size=asked["block_size"],
            blocks=asked["blocks"],
            shapes=[step.Shape(*each) for each in asked["shapes"]],
        )
        print(
            json.dumps(
                {"from_pages": answered_from_pages(a_step, vllm_config, asked)}
            )
        )
        return
    prompt = [int(each) for each in prompt.split(",")]
    whole = answered(
        step.WholeContext(vllms, context=CONTEXT),
        vllm_config,
        prompt,
        int(count),
    )
    # 💡 After the whole context's: a cache makes the model's positions a
    # table, for good.
    paged = answered(
        step.FromPages(
            vllms,
            layers=vllm_config.compilation_config.static_forward_context,
            context=CONTEXT,
            block_size=BLOCK_SIZE,
            blocks=1 + len(ITS_BLOCKS),
            shapes=step.shapes_of(
                [int(each) for each in buckets.split(",")], requests=1
            ),
        ),
        vllm_config,
        prompt,
        int(count),
    )
    print(json.dumps({"whole_context": whole, "from_pages": paged}))


if __name__ == "__main__":
    main(*sys.argv[1:])
