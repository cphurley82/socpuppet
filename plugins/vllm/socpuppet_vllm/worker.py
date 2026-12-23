"""🧵 vLLM's worker on a card: a rank of the model, run once a token.

🎓 vLLM starts a worker process for each rank of a model split across
devices, and each runs its part of every step the scheduler hands out.
A GPU's worker keeps its part on its GPU and runs it there; this one keeps
it as a program on its card:

- **Loading.** The model is vLLM's own (its Llama, say), built and loaded
  by vLLM's loader for this rank: its layers are vLLM's tensor-parallel
  ones, each with this rank's share of the weights, as vLLM shards them.
- **Warm-up.** The model is compiled once, through the cards' backend
  (`socpuppet.torch_backend.CardBackend`), for the one shape it will be
  given: a context of fixed length. vLLM's own operations in its graph
  are put in terms the cards run first (`socpuppet_vllm.operations`), and
  its all-reduces become the cards' (`sp.Communicator`), carried out
  across the scale-up link: every card to every other through a blade's
  switch, and by rows and then columns on a grid, as the operator's
  record says the cards are. Every rank loads its program before any runs.
- **A step.** Once a token: the request's tokens so far, padded to the
  context, go to the card, and the logits of the last come back, every
  rank's the whole vocabulary's. The next token is the likeliest.
- **A fault.** A step in which a card or a link failed is mended and run
  again, with the other ranks (`socpuppet_vllm.rank`), so the request
  never knows. One that could not be mended in time fails its request
  alone (`socpuppet_vllm.scheduler`), and vLLM serves the next.

⚠️ What it leaves out: there is no key-value cache, so each step reads the
whole context afresh, which a cache would spare; one request at a time;
greedy sampling alone; and a prompt and its answer no longer than the
context (`socpuppet_vllm.platform.CONTEXT`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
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

from socpuppet.torch_backend import CardBackend
from socpuppet_vllm.cards import (
    DEFAULT_PATIENCE,
    PATIENCE,
    OpenCard,
    open_card,
)
from socpuppet_vllm.operations import in_socpuppets_terms
from socpuppet_vllm.rank import Rank, StepFailed
from socpuppet_vllm.scheduler import failed_step

#: The memory vLLM is told the key-value cache has, for its scheduler's
#: sums: the cards keep none (see above).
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
        self._step: Any = None
        self._backend: CardBackend | None = None
        self._rank: Rank | None = None
        #: The tokens of each request, its prompt and its answer so far.
        self._tokens: dict[str, list[int]] = {}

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
        """Keep no cache: each step reads the context afresh."""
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
        backend = self._backend
        rank = group.rank_in_group

        def compiler(graph: Any, inputs: list[Any]) -> Any:
            return backend(
                in_socpuppets_terms(graph, rank=rank, layers=layers), inputs
            )

        model = self._model

        def step(tokens: torch.Tensor, last: torch.Tensor) -> torch.Tensor:
            # 💡 The positions are made within, so that the compiler knows
            # them, and works out the rotary embedding's angles for them
            # then rather than on the card at every step.
            hidden = model(tokens, torch.arange(context))
            # 💡 The last token's row of the hidden states, by an embedding
            # of them rather than by indexing: the card's GATHER is it.
            return model.compute_logits(
                torch.nn.functional.embedding(last, hidden)
            )

        self._step = torch.compile(
            step, backend=compiler, fullgraph=True, dynamic=False
        )
        with (
            set_current_vllm_config(self.vllm_config),
            set_forward_context(None, self.vllm_config),
            torch.no_grad(),
            self._backend.held_back(),
        ):
            self._step(
                torch.zeros(context, dtype=torch.long), torch.tensor([0])
            )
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
        """The likeliest token after `tokens`, from a run on every card.

        Raises StepFailed if the cards could not do it.
        """
        assert self._backend is not None
        assert self._rank is not None
        context = self.model_config.max_model_len
        padded = torch.tensor(tokens + [0] * (context - len(tokens)))
        with (
            set_current_vllm_config(self.vllm_config),
            set_forward_context(None, self.vllm_config),
            torch.no_grad(),
            self._backend.held_back(),
        ):
            # 💡 Held back, the model works out its program's input and runs
            # nothing: the run is the rank's, in step with the others'.
            self._step(padded, torch.tensor([len(tokens) - 1]))
        output = self._rank.run(self._backend.held)
        _, lowered = self._backend.loaded()
        return int(lowered.output_tensor(output)[0].argmax())

    # ---- Ending.

    @override
    def shutdown(self) -> None:
        """Unload the program, and let the card go."""
        if self._backend is not None:
            self._backend.unload()
            self._backend = None
        self._closing.close()
