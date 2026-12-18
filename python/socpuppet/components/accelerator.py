"""The accelerator card's own blocks: 🎭 its tensor engine."""

from __future__ import annotations

from collections.abc import Buffer, Callable, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, override

from socpuppet.components.base import (
    Component,
    DeviceNode,
    Dialect,
    initiator,
    not_a_parameter,
    target,
    wire_out,
)
from socpuppet.regs import tensor_engine

if TYPE_CHECKING:
    from socpuppet import _core
    from socpuppet.address_map import Reached

#: 🧵 One of the tensor engine's operations: a Python callable that takes a
#: step's operands, each as `bytes`, and its four parameters, and returns
#: its result as anything with the buffer protocol, such as a numpy array,
#: or None to fail the step (operands of shapes its parameters do not
#: say, say). One that raises stops the run with its exception.
type TensorOperation = Callable[
    [Sequence[bytes], tuple[int, ...]], Buffer | None
]


class TensorEngine(Component):
    """🎭 The accelerator card's tensor engine: the behavioral NPU.

    🎓 An NPU (neural processing unit) is the block a chip hands its
    tensor arithmetic to. The card's CPU writes a list of steps into the
    card's memory, each a descriptor naming an operation, its operands and
    where its result goes, and tells the engine where the list is; the
    engine carries the steps out one after the other and interrupts.

    `cpu` is its register block, `local` is how it reads and writes the
    card's memory, and `irq` is high while it has something to tell the
    CPU, if the CPU asked to be told. `operations` is its table, by
    number: 🧵 the arithmetic is Python's, a callable for each operation
    (`TensorOperation`), and `socpuppet.tensor_operations` has numpy's.
    With none, every step fails.
    """

    implementation = "tensor_engine"
    port_specs = (
        target("cpu"),
        initiator("local"),
        # Firmware may poll the status register and leave the line alone.
        wire_out("irq", required=False),
    )
    #: What the engine's register map says it takes.
    mapped_size = tensor_engine.SIZE

    #: 🧵 What the engine can do, by the number a descriptor names.
    operations: Mapping[int, TensorOperation] = not_a_parameter(
        default=MappingProxyType({})
    )

    @override
    def configure(self, native: _core.Platform, path: str) -> None:
        native.tensor_engine_operations(path, dict(self.operations))

    @override
    def device_node(
        self, reached: Mapping[str, Reached], *, dialect: Dialect
    ) -> DeviceNode:
        return DeviceNode(
            "tensor-engine",
            ((reached["cpu"].address, self.mapped_size),),
            ('compatible = "socpuppet,tensor-engine";',),
        )
