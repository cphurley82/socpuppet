"""🧵 The cards' attention, as vLLM's attention backend: what vLLM asks of it.

🎓 vLLM keeps what differs between devices' attention behind an
`AttentionBackend`: which sizes of block its key-value cache may come in,
which numbers it takes, and the kernel that reads and writes the cache. A
GPU's backend names a kernel in CUDA. A backend from outside vLLM's tree
is registered under the one name vLLM keeps for it, `CUSTOM`.

The cards' backend answers the questions, and has no kernel to call:

- **Blocks of 8 positions** (`BLOCK_SIZE`), where vLLM's own default is
  64. A request of a card's context of 32 then has four blocks, and which
  four is the scheduler's to say, so the table of them means something.
- **The attention itself is in the card's program.** vLLM's layer calls
  its attention as one operation in the model's graph, and the worker
  replaces that operation, before the graph is lowered for the card, with
  `socpuppet_vllm.operations.attention_from_pages`: plain PyTorch, which
  writes and reads the pool through the scheduler's block table.
"""

from __future__ import annotations

from typing import Any, override

import torch
from vllm.v1.attention.backend import AttentionBackend, AttentionImpl
from vllm.v1.attention.backends.registry import (
    AttentionBackendEnum,
    register_backend,
)

#: How many positions a block of the cards' key-value cache has.
BLOCK_SIZE = 8


class CardAttention(AttentionImpl[Any]):
    """What vLLM's layer keeps of its attention: its heads and its scale."""

    @override
    def __init__(
        self,
        num_heads: int,
        head_size: int,
        scale: float,
        num_kv_heads: int | None = None,
        *_: Any,
        kv_cache_dtype: str = "auto",
        **__: Any,
    ) -> None:
        self.num_heads = num_heads
        self.head_size = head_size
        self.scale = scale
        self.num_kv_heads = num_heads if num_kv_heads is None else num_kv_heads
        self.kv_cache_dtype = kv_cache_dtype

    @override
    def forward(self, *_: Any, **__: Any) -> torch.Tensor:
        raise NotImplementedError(
            "The cards' attention is not called from Python: it is in the "
            "program a worker compiles for its card, where vLLM's attention "
            "operation is replaced by "
            "socpuppet_vllm.operations.attention_from_pages. Serve through "
            "the cards' worker (socpuppet_vllm.worker.CardWorker)."
        )


@register_backend(AttentionBackendEnum.CUSTOM)
class CardAttentionBackend(AttentionBackend):
    """🧵 vLLM's attention backend for socpuppet's accelerator cards."""

    #: The cards' attention writes a run's keys and values itself.
    forward_includes_kv_cache_update = True
    supported_dtypes = [torch.float32]  # noqa: RUF012

    @staticmethod
    @override
    def get_name() -> str:
        return "CUSTOM"

    @staticmethod
    @override
    def get_impl_cls() -> type[CardAttention]:
        return CardAttention

    @staticmethod
    @override
    def get_builder_cls() -> type:
        raise NotImplementedError(
            "The cards' worker makes a run's attention metadata itself, as "
            "inputs of the card's program (socpuppet_vllm.step.laid_out): "
            "vLLM's model runner, which asks for a builder, does not run "
            "on the cards."
        )

    @staticmethod
    @override
    def get_supported_kernel_block_sizes(*_: Any) -> list[Any]:
        return [BLOCK_SIZE]

    @classmethod
    @override
    def supports_block_size(cls, block_size: int | None) -> bool:
        # 💡 vLLM would take any multiple of a backend's size, its own
        # default of 64 among them: a card's program is of this one.
        return block_size in (None, BLOCK_SIZE)
