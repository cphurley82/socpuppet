"""🧵 vLLM's worker on a card: a rank of the model, run for vLLM's steps.

🎓 vLLM starts a worker process for each rank of a model split across
devices, and each runs its part of every step the scheduler hands out.
A GPU's worker keeps its part on its GPU and runs it there; this one keeps
it as a program on its card:

- **Loading.** The model is vLLM's own (its Llama, say), built and loaded
  by vLLM's loader for this rank: its layers are vLLM's tensor-parallel
  ones, each with this rank's share of the weights, as vLLM shards them.
- **Warm-up.** The model is compiled through the cards' backend
  (`socpuppet.torch_backend.CardBackend`), as a step of fixed shapes
  (`socpuppet_vllm.step`): once for each number of tokens a run may
  be of, its buckets, 8 and 1 unless `SOCPUPPET_PREFILL` names others,
  each an entry of the card's one program. Then the backend is sealed,
  so that nothing compiles in a request. vLLM's own operations in its
  graph are put in terms the cards run first
  (`socpuppet_vllm.operations`), and its all-reduces become the cards'
  (`sp.Communicator`), carried out across the scale-up link: every card
  to every other through a blade's switch, and by rows and then columns
  on a grid, as the operator's record says the cards are. Every rank
  loads its program before any runs.
- **A step.** What vLLM's scheduler hands out at once: tokens of one
  request or of several, and for each its blocks of the key-value cache
  (`socpuppet_vllm.scheduled`). The cards keep the cache, a **pool** of
  blocks in tensors the program keeps in each card's memory, and each
  token's keys and values go into the row of its request's blocks that
  the scheduler's table says. So a run is of the tokens that are new,
  each with its position and where its request's blocks are, and the
  logits come back after the last token so far of each request the step
  answers, every rank's the whole vocabulary's. A new request's prompt
  is one run (prefill), or several if it is longer than the largest
  shape, and each token after it a run of one. The next token is the
  likeliest.
- **A fault.** A step in which a card or a link failed is mended and run
  again, with the other ranks (`socpuppet_vllm.rank`), so its requests
  never know. A program loaded again in the mending has lost the pool,
  so every rank does again, in their order, the runs of the requests it
  still serves. A step that could not be mended in time fails its
  requests alone (`socpuppet_vllm.scheduler`), and vLLM serves the next.

With `SOCPUPPET_WHOLE_CONTEXT=1` the card keeps no cache, as before there
was one: a step is one run of one request's tokens so far, padded to the
context, which works every earlier token's keys and values out again.

⚠️ What it leaves out: a new request never starts from blocks an earlier
one filled (vLLM's prefix caching, which the platform leaves off);
greedy sampling alone; and a prompt and its answer no longer than the
context (`socpuppet_vllm.platform.CONTEXT`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections import Counter
from collections.abc import Callable
from typing import Any, NamedTuple, override

import torch
from vllm.config import set_current_vllm_config
from vllm.distributed import get_tp_group
from vllm.forward_context import set_forward_context
from vllm.model_executor.model_loader import get_model
from vllm.v1.outputs import EMPTY_MODEL_RUNNER_OUTPUT, ModelRunnerOutput
from vllm.v1.worker.gpu.attn_utils import get_kv_cache_layer_configs
from vllm.v1.worker.gpu_worker import init_worker_distributed_environment
from vllm.v1.worker.worker_base import CompilationTimes, WorkerBase

from socpuppet.lowering import Lowered
from socpuppet.torch_backend import CardBackend
from socpuppet_vllm.cards import (
    DEFAULT_PATIENCE,
    PATIENCE,
    PREFILL,
    WHOLE_CONTEXT,
    OpenCard,
    open_card,
)
from socpuppet_vllm.rank import Rank, Run, StepFailed
from socpuppet_vllm.requests import Requests
from socpuppet_vllm.scheduled import scheduled
from socpuppet_vllm.scheduler import failed_step
from socpuppet_vllm.step import (
    Asked,
    FromPages,
    Laid,
    Shape,
    Step,
    WholeContext,
    buckets_told,
    shapes_of,
    warmed_up,
)

#: The memory vLLM is told its key-value cache may take. 💡 More than a
#: card has for it: how many blocks the pool has is the platform's to say
#: (`socpuppet_vllm.platform`), and vLLM tells the worker.
_CACHE_BYTES = 64 * 1024 * 1024

#: 💡 Beneath vLLM's own logger, whose handler and level it so has.
_log = logging.getLogger("vllm.socpuppet")


def _what_every_rank_said(mine: Any) -> list[Any]:
    """`mine`, and the same of the group's other ranks, by rank: by gloo."""
    group = get_tp_group()
    said: list[Any] = [None] * group.world_size
    torch.distributed.all_gather_object(said, mine, group=group.cpu_group)
    return said


class _Ready(NamedTuple):
    """A run of a step, made ready and not run."""

    run: Run
    #: The entry of the card's program it is of.
    entry: Lowered
    #: How the step's tokens were laid out in it.
    laid: Laid


class CardWorker(WorkerBase):
    """🧵 vLLM's worker for one rank, its part of the model on its card."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._closing = contextlib.ExitStack()
        self._opened: OpenCard | None = None
        self._model: Any = None
        #: The step, and the function torch.compile made of it.
        self._step: Step | None = None
        self._compiled: Callable[..., torch.Tensor] | None = None
        self._backend: CardBackend | None = None
        self._rank: Rank | None = None
        #: The requests being served, and the runs the cards hold for them.
        self._requests: Requests[Run] = Requests()
        #: How many runs the cards have done, by shape, each counted once.
        self._ran: Counter[Shape] = Counter()

    # ---- Starting.

    @override
    def init_device(self) -> None:
        """Join vLLM's other workers, and open this rank's card."""
        self.device = torch.device("cpu")
        init_worker_distributed_environment(
            self.vllm_config,
            self.rank,
            self.distributed_init_method,
            self.local_rank,
            self.current_platform.dist_backend,
        )
        self._opened = self._closing.enter_context(
            open_card(get_tp_group().rank_in_group)
        )

    @override
    def load_model(self, *, load_dummy_weights: bool = False) -> None:
        """The model, vLLM's own, built and loaded for this rank by vLLM."""
        with set_current_vllm_config(self.vllm_config):
            self._model = get_model(vllm_config=self.vllm_config)

    @override
    def get_model(self) -> Any:
        return self._model

    @override
    def get_supported_tasks(self) -> tuple[str, ...]:
        return ("generate",)

    # ---- The key-value cache vLLM's scheduler counts on.

    @override
    def determine_available_memory(self) -> int:
        return _CACHE_BYTES

    @override
    def get_kv_cache_layer_configs(self) -> dict[str, Any]:
        return dict(get_kv_cache_layer_configs(self.vllm_config))

    @override
    def initialize_from_config(self, kv_cache_config: Any) -> None:
        """Take how many blocks vLLM's scheduler hands out: the pool's."""
        self.cache_config.num_gpu_blocks = kv_cache_config.num_blocks

    # ---- Warm-up: the model, compiled for the cards, and loaded.

    @override
    def compile_or_warm_up_model(self) -> CompilationTimes:
        """Compile the model for the context, load it, and wait for all."""
        assert self._opened is not None
        started = time.monotonic()
        group = get_tp_group()
        context = self.model_config.max_model_len
        # 💡 Cards that are a grid add up along each row and then down each
        # column, told how many are in a row.
        self._backend = CardBackend(
            self._opened.host,
            self._opened.card,
            rank=group.rank_in_group,
            ids=self._opened.ids,
            columns=self._opened.columns,
        )
        self._rank = Rank(
            self._opened,
            self._backend,
            rank=group.rank_in_group,
            everyone=_what_every_rank_said,
            patience=float(os.environ.get(PATIENCE, DEFAULT_PATIENCE)),
        )
        # The fabric may have changed since the operator brought it up. ⚠️ A
        # fault from here until the program is loaded still ends vLLM's
        # start.
        self._rank.join()
        layers = self.vllm_config.compilation_config.static_forward_context
        # ⚠️ Each worker reads what shapes a run for itself, and a run of
        # one rank's program writes into the others': the ranks must have
        # been told one thing, so they say what, and check.
        told: dict[str, Any] = {"the context": context}
        if os.environ.get(WHOLE_CONTEXT) == "1":
            told["the step"] = "of the whole context"
            self._rank.told_alike(told)
            self._step = WholeContext(self._model, context=context)
        else:
            shapes = shapes_of(
                buckets_told(os.environ.get(PREFILL), context=context),
                requests=self.vllm_config.scheduler_config.max_num_seqs,
            )
            block_size = self.cache_config.block_size
            blocks = self.cache_config.num_gpu_blocks
            told["the step"] = "from pages"
            told["the shapes"] = [tuple(shape) for shape in shapes]
            told["a block's positions"] = block_size
            told["the pool's blocks"] = blocks
            self._rank.told_alike(told)
            self._step = FromPages(
                self._model,
                layers=layers,
                context=context,
                block_size=block_size,
                blocks=blocks,
                shapes=shapes,
            )
        with (
            set_current_vllm_config(self.vllm_config),
            set_forward_context(None, self.vllm_config),
            torch.no_grad(),
        ):
            self._compiled = warmed_up(self._step, self._backend, layers=layers)
        # 💡 A card's run writes into its peers' programs' windows: every
        # rank's program is loaded before any rank runs one.
        group.barrier()
        return CompilationTimes(
            language_model=time.monotonic() - started, encoder=0.0
        )

    # ---- A step.

    @override
    def execute_model(self, scheduler_output: Any) -> ModelRunnerOutput:
        """Run the step the scheduler handed out.

        A token comes back for each request it answers, or the step has
        no tokens to run at all.
        """
        asked = self._requests.step(scheduled(scheduler_output))
        if not asked:
            return EMPTY_MODEL_RUNNER_OUTPUT
        names = self._requests.names
        try:
            runs, answers = self._next_tokens(asked)
        except StepFailed as failure:
            _log.error("Requests %s failed: %s", ", ".join(names), failure)
            return failed_step(names, str(failure))
        return ModelRunnerOutput(
            req_ids=names,
            sampled_token_ids=self._requests.answered(runs, answers),
        )

    def _next_tokens(
        self, asked: list[Asked]
    ) -> tuple[list[Run], dict[int, int]]:
        """Do a step that asks `asked` of its requests, on every card.

        Returns the runs it took that the cards now hold something of,
        and the likeliest next token of each request the step answers, by
        its number among `asked`. Raises StepFailed if the cards could
        not do it.
        """
        assert self._rank is not None
        assert self._step is not None
        # 💡 Every rank together: one that could not make its runs ready
        # would leave the others waiting for its part of the first.
        ready = self._rank.each(lambda: self._made_ready(asked))
        held = self._requests.held
        outputs = self._rank.run(
            [*held, *[each.run for each in ready]], len(held)
        )
        answers = {}
        for each, output in zip(ready, outputs, strict=True):
            self._ran[each.laid.shape] += 1
            logits = each.entry.output_tensor(output)
            for row, which in enumerate(each.laid.answers):
                answers[which] = int(logits[row].argmax())
        # 💡 After a mend the ranks do the held runs again as they were,
        # not the tokens laid out afresh: fewer runs would do, and this
        # keeps a run done again the run it was. A step that keeps
        # nothing on the cards has none to hold.
        kept = [each.run for each in ready] if self._step.keeps else []
        return kept, answers

    def _made_ready(self, asked: list[Asked]) -> list[_Ready]:
        """Each run of a step that asks `asked`, with nothing run."""
        assert self._backend is not None
        assert self._step is not None
        assert self._compiled is not None
        ready = []
        with (
            set_current_vllm_config(self.vllm_config),
            set_forward_context(None, self.vllm_config),
            torch.no_grad(),
            self._backend.held_back(),
        ):
            # 💡 Held back, the model works out its program's input and runs
            # nothing: the runs are the rank's, in step with the others'.
            for laid in self._step.runs(asked):
                self._compiled(*laid.given)
                entry = self._backend.held_entry
                assert entry is not None
                run = Run(entry.entry, self._backend.held, entry.output_length)
                ready.append(_Ready(run, entry, laid))
        return ready

    def ran(self) -> list[tuple[int, int, int]]:
        """The runs this rank has done since it started, by their shape.

        How many tokens a run was of, how many it gave the logits after,
        and how many such runs there were, a run done again counted once
        (`ran_again` counts those): the largest shape first.
        """
        return sorted(
            ((*shape, count) for shape, count in self._ran.items()),
            reverse=True,
        )

    def started_over(self) -> int:
        """How many times vLLM started a request over, since this rank did.

        A request it had stopped for want of blocks, handed out again from
        its first token (`socpuppet_vllm.requests`).
        """
        return self._requests.started_over

    def ran_again(self) -> int:
        """How many runs this rank has done again, since it started.

        Runs whose keys and values its card had, and lost when a program
        was loaded again (`socpuppet_vllm.rank.Rank.ran_again`).
        """
        assert self._rank is not None
        return self._rank.ran_again

    # ---- Ending.

    @override
    def shutdown(self) -> None:
        """Unload the program, and let the card go."""
        if self._backend is not None:
            self._backend.unload()
            self._backend = None
        self._closing.close()
