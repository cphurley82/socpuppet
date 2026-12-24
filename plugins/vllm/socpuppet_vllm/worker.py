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
  (`socpuppet_vllm.step`): once for each number of positions a run may
  be of, its buckets, 8 and 1 unless `SOCPUPPET_PREFILL` names others,
  each an entry of the card's one program. Then the backend is sealed,
  so that nothing compiles in a request. vLLM's own operations in its
  graph are put in terms the cards run first
  (`socpuppet_vllm.operations`), and its all-reduces become the cards'
  (`sp.Communicator`), carried out across the scale-up link: every card
  to every other through a blade's switch, and by rows and then columns
  on a grid, as the operator's record says the cards are. Every rank
  loads its program before any runs.
- **A step.** Once a token. The card keeps a **key-value cache**: each
  token's keys and values, of every attention layer, in its row of
  tensors the program keeps in the card's memory. So a run is of tokens
  and their positions, 8 bytes a token, and the logits after the last
  come back, every rank's the whole vocabulary's. A new request's first
  step is its prompt in one run (prefill), from position 0, or in several
  if it is longer than the largest bucket, and every step after it one
  run, of the token the step before answered with. The next token is the
  likeliest.
- **A fault.** A step in which a card or a link failed is mended and run
  again, with the other ranks (`socpuppet_vllm.rank`), so the request
  never knows. A program loaded again in the mending has lost its cache,
  so every rank runs the request's tokens again from position 0. A step
  that could not be mended in time fails its request alone
  (`socpuppet_vllm.scheduler`), and vLLM serves the next.

With `SOCPUPPET_WHOLE_CONTEXT=1` the card keeps no cache, as before there
was one: a step is one run of the request's tokens so far, padded to the
context, which works every earlier token's keys and values out again.

⚠️ What it leaves out: the cache is the cards' own, a row a position of
one request, not vLLM's pages, which its scheduler still counts and
nothing reads; one request at a time; greedy sampling alone; and a prompt
and its answer no longer than the context
(`socpuppet_vllm.platform.CONTEXT`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Callable
from typing import Any, override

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
from socpuppet_vllm.scheduler import failed_step
from socpuppet_vllm.step import (
    FromACache,
    Step,
    WholeContext,
    buckets_told,
    warmed_up,
)

#: The memory vLLM is told its key-value cache has, for its scheduler's
#: sums: the cards keep their own, and none of vLLM's pages (see above).
_CACHE_BYTES = 64 * 1024 * 1024

#: 💡 Beneath vLLM's own logger, whose handler and level it so has.
_log = logging.getLogger("vllm.socpuppet")


def _what_every_rank_said(mine: Any) -> list[Any]:
    """`mine`, and the same of the group's other ranks, by rank: by gloo."""
    group = get_tp_group()
    said: list[Any] = [None] * group.world_size
    torch.distributed.all_gather_object(said, mine, group=group.cpu_group)
    return said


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
        #: The tokens of each request, its prompt and its answer so far.
        self._tokens: dict[str, list[int]] = {}
        #: The runs the cards hold, in order: those of the one request
        #: that is being served, which left its tokens' rows in the
        #: key-value cache; and how many tokens those are.
        self._held: list[Run] = []
        self._kept = 0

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
        """Keep none of vLLM's pages: the cards' cache is the step's own."""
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
        self._step = (
            WholeContext(self._model, context=context)
            if os.environ.get(WHOLE_CONTEXT) == "1"
            else FromACache(
                self._model,
                layers=layers,
                context=context,
                buckets=buckets_told(os.environ.get(PREFILL), context=context),
            )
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
        """Run the step the scheduler handed out: a token, or none."""
        for request in scheduler_output.scheduled_new_reqs:
            self._tokens[request.req_id] = list(request.prompt_token_ids or [])
            # A request starts at position 0: the cards hold no run of it.
            self._held, self._kept = [], 0
        for finished in scheduler_output.finished_req_ids:
            self._tokens.pop(finished, None)
        if scheduler_output.total_num_scheduled_tokens == 0:
            return EMPTY_MODEL_RUNNER_OUTPUT
        (request_id,) = scheduler_output.num_scheduled_tokens
        tokens = self._tokens[request_id]
        try:
            token = self._next_token(tokens)
        except StepFailed as failure:
            _log.error("Request %s failed: %s", request_id, failure)
            return failed_step(request_id, str(failure))
        tokens.append(token)
        return ModelRunnerOutput(
            req_ids=[request_id], sampled_token_ids=[[token]]
        )

    def _next_token(self, tokens: list[int]) -> int:
        """The likeliest token after `tokens`, the request's so far.

        From a run on every card, or as many as the step takes that the
        cards do not hold. Raises StepFailed if the cards could not do it.
        """
        assert self._backend is not None
        assert self._rank is not None
        assert self._step is not None
        assert self._compiled is not None
        # 💡 After a mend the ranks do these again as they were, a run a
        # token of the answer so far, not the tokens packed into buckets
        # afresh: fewer runs would do, and this keeps a run done again the
        # run it was.
        runs = list(self._held) if self._step.keeps else []
        held = len(runs)
        with (
            set_current_vllm_config(self.vllm_config),
            set_forward_context(None, self.vllm_config),
            torch.no_grad(),
            self._backend.held_back(),
        ):
            # 💡 Held back, the model works out its program's input and runs
            # nothing: the runs are the rank's, in step with the others'.
            for inputs in self._step.runs(tokens, self._kept):
                run, entry = self._held_back(inputs)
                runs.append(run)
        *_, output = self._rank.run(runs, held)
        self._held, self._kept = runs, len(tokens)
        # The last run's entry says what its output is.
        return int(entry.output_tensor(output)[0].argmax())

    def _held_back(
        self, inputs: tuple[torch.Tensor, ...]
    ) -> tuple[Run, Lowered]:
        """The run a call of the step with `inputs` is, and its entry.

        Call it with the backend holding back: nothing is run.
        """
        assert self._backend is not None
        assert self._compiled is not None
        self._compiled(*inputs)
        entry = self._backend.held_entry
        assert entry is not None
        return Run(entry.entry, self._backend.held, entry.output_length), entry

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
