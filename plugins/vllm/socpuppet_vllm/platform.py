"""🧵 socpuppet's cards, as vLLM's platform: what vLLM asks of a device.

🎓 vLLM keeps what differs between devices behind a `Platform`: what a
device is called, how its tensors are kept, which attention and which
collectives it has, and which worker runs a model on it. A plugin gives
vLLM a platform of its own through the `vllm.platform_plugins` entry
point, and vLLM then runs on that device as it does on a GPU.

The cards' platform is a card without CUDA's: its tensors are kept on
this machine's CPU, as PyTorch's CPU tensors, and the model's work goes to
the cards as programs, compiled once at warm-up for the shapes they will
be given (as IBM's Spyre's plugin does). So it answers as such a plugin
does: CPU tensors and the CPU's dispatch, no pinned memory, no CUDA
graphs, gloo for the messages between vLLM's processes, and a worker of
its own (`socpuppet_vllm.worker`), which talks to a card once a run.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any, override

import torch
from vllm.platforms.interface import Platform, PlatformEnum

from socpuppet_vllm.cards import (
    BLOCK_SIZE,
    REQUESTS,
    WHOLE_CONTEXT,
    requests_told,
)

if TYPE_CHECKING:
    from vllm.config import VllmConfig

#: 💡 Beneath vLLM's own logger, whose handler and level it so has.
_log = logging.getLogger("vllm.socpuppet")


def _nothing_to_empty() -> None:
    """There is no accelerator's cache to empty: the tensors are the CPU's."""


# ⚠️ vLLM's shutdown empties the accelerator's caches on every platform but
# its own CPU's, and torch raises where there is no accelerator. So, while
# the cards' platform is vLLM's, emptying them does nothing; in every
# process, the engine's among them, as each loads the platform. 📮 See
# docs/upstream.md.
if torch.accelerator.current_accelerator() is None:
    torch.accelerator.empty_cache = _nothing_to_empty
    torch.accelerator.empty_host_cache = _nothing_to_empty

#: How many tokens a card's program reads at once, prompt and answer
#: together, unless the model is asked for fewer: its context.
CONTEXT = 32


class CardPlatform(Platform):
    """🧵 vLLM's platform for socpuppet's accelerator cards."""

    _enum = PlatformEnum.OOT
    # 🎓 Where the model's tensors are, as PyTorch names a device (vLLM
    # makes a torch.device of both): this machine's memory, as PyTorch's
    # CPU tensors. The card's memory is the programs', which the worker
    # loads.
    device_name = "cpu"
    device_type = "cpu"
    dispatch_key = "CPU"
    # What vLLM's processes pass each other besides the model's collectives,
    # which are the cards': by gloo, PyTorch's for CPU tensors.
    dist_backend = "gloo"
    # vLLM compiles small functions of its own with this; its default,
    # inductor, would compile C++ for them, which nothing here needs.
    simple_compile_backend = "eager"

    @classmethod
    @override
    def get_device_name(cls, device_id: int = 0) -> str:
        return "socpuppet's accelerator card"

    @classmethod
    @override
    def import_kernels(cls) -> None:
        # ⚠️ vLLM's own C++ for the CPU comes built three ways (AVX2,
        # AVX-512, AVX-512 with bf16), and the default loads the last,
        # which stops this machine with an illegal instruction if its CPU
        # lacks them. The CPU's platform picks the one the CPU runs.
        from vllm.platforms.cpu import CpuPlatform

        CpuPlatform.import_kernels()
        # 💡 And, as vLLM's own CPU worker does, stand-ins in torch for the
        # calls vLLM's model runner makes of a GPU (to make streams and
        # events, pin memory), which have nothing to do where the tensors
        # are the CPU's. They are imported here, as vLLM imports its C++,
        # and not as the platform loads, which they need loaded first.
        import vllm.v1.worker.cpu.shm  # noqa: F401

    @classmethod
    @override
    def is_pin_memory_available(cls) -> bool:
        return False

    @classmethod
    @override
    def set_device(cls, device: torch.device) -> None:
        """There is no device to make current: the tensors are the CPU's."""

    @classmethod
    @override
    def manual_seed_all(cls, seed: int) -> None:
        """No device has a generator of its own to seed."""

    @classmethod
    @override
    def get_attn_backend_cls(
        cls,
        selected_backend: Any,
        attn_selector_config: Any,
        num_heads: Any = None,
    ) -> str:
        # vLLM's layers are built with an attention backend, which says
        # how its key-value cache is laid out: the cards' own.
        return "socpuppet_vllm.attention.CardAttentionBackend"

    @classmethod
    @override
    def use_custom_op_collectives(cls) -> bool:
        # 💡 So that a model's all-reduces are operations in its graph,
        # torch.ops.vllm.all_reduce, which the cards' lowering finds.
        return True

    @classmethod
    @override
    def opaque_attention_op(cls) -> bool:
        # So that attention is one operation in the graph, likewise.
        return True

    @classmethod
    @override
    def validate_request(cls, processed_inputs: Any, params: Any) -> None:
        """Refuse a request the cards cannot answer: one not greedy."""
        temperature = getattr(params, "temperature", 0)
        if temperature != 0:
            raise ValueError(
                "socpuppet's cards answer greedily alone, and the request "
                f"asked for temperature {temperature}: ask with "
                "SamplingParams(temperature=0)."
            )

    @classmethod
    @override
    def check_and_update_config(cls, vllm_config: VllmConfig) -> None:
        """Make vLLM's configuration one the cards can serve.

        The worker is the cards'; vLLM's own compilation and CUDA graphs
        are off, the worker compiling for the cards itself; a few
        requests at a time are scheduled, each within the context a
        card's program reads; and the key-value cache is as many blocks
        as those requests can fill, none of them shared.
        """
        from vllm.config import CompilationMode, CUDAGraphMode

        vllm_config.parallel_config.worker_cls = (
            "socpuppet_vllm.worker.CardWorker"
        )
        # Each worker a fresh process, as vLLM's CPU platform has them: a
        # forked one would share its parent's OpenMP threads.
        os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"

        compilation = vllm_config.compilation_config
        # The worker compiles for the cards itself, and there is no GPU to
        # capture CUDA graphs on.
        compilation.mode = CompilationMode.NONE
        compilation.cudagraph_mode = CUDAGraphMode.NONE
        compilation.cudagraph_capture_sizes = []
        # 💡 vLLM's own layers (its rotary embedding, its SiLU-and-multiply)
        # in plain PyTorch, which the lowering takes, rather than its C++.
        compilation.custom_ops = ["none"]

        scheduler = vllm_config.scheduler_config
        # vLLM's own, which also fails a request alone when the cards could
        # not do its step.
        scheduler.scheduler_cls = "socpuppet_vllm.scheduler.CardScheduler"
        # 🎓 As many requests at a time as the cards have blocks for: a
        # step of the whole context keeps no blocks, and is of one.
        scheduler.max_num_seqs = min(
            scheduler.max_num_seqs,
            1
            if os.environ.get(WHOLE_CONTEXT) == "1"
            else requests_told(os.environ.get(REQUESTS)),
        )
        scheduler.async_scheduling = False
        model = vllm_config.model_config
        if model is not None:
            model.enforce_eager = True
            # A prompt and its answer within the context, and the prompt
            # scheduled whole, in one step.
            model.max_model_len = min(model.max_model_len, CONTEXT)
            scheduler.max_model_len = model.max_model_len
            scheduler.max_num_batched_tokens = max(
                scheduler.max_num_batched_tokens, model.max_model_len
            )

        cache = vllm_config.cache_config
        # ⚠️ No request starts from blocks another filled: after a fault
        # the worker could not put those back
        # (`socpuppet_vllm.scheduled`). 🎓 On is vLLM's default, so this
        # cannot tell someone who asked for it from someone who did not,
        # and says it to both.
        if cache.enable_prefix_caching:
            _log.warning(
                "The cards' platform turns prefix caching off "
                "(enable_prefix_caching, on by vLLM's default): no "
                "request may start from blocks another filled, since "
                "after a fault the worker does again the runs of the "
                "requests it still serves, and nothing would write those "
                "blocks again. Start vLLM with enable_prefix_caching=False "
                "(--no-enable-prefix-caching) to say so yourself."
            )
        cache.enable_prefix_caching = False
        if cache.user_specified_block_size and cache.block_size != BLOCK_SIZE:
            raise ValueError(
                f"A card's pool is in blocks of {BLOCK_SIZE} positions, and "
                f"vLLM was asked for blocks of {cache.block_size}: leave "
                "--block-size (block_size) unset. Blocks of another size "
                "were not tried on the cards."
            )
        if model is not None and cache.num_gpu_blocks_override is None:
            # 💡 As many blocks as the requests at a time can fill, and
            # vLLM's null block: the pool is in each card's memory, beside
            # its program, and vLLM would size it for a GPU's.
            a_request = -(-model.max_model_len // BLOCK_SIZE)
            cache.num_gpu_blocks_override = (
                scheduler.max_num_seqs * a_request + 1
            )
