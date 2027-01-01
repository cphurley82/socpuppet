"""The accelerator card's own blocks: its frontend, and 🎭 its tensor engine."""

from __future__ import annotations

import enum
from collections.abc import Buffer, Callable, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, override

from socpuppet.components.base import (
    Component,
    DeviceNode,
    Dialect,
    PortSpec,
    initiator,
    not_a_parameter,
    target,
    wire_in,
    wire_out,
)
from socpuppet.placed import PlacedTensorEngine
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_rings,
    accelerator_telemetry,
    tensor_descriptor,
    tensor_engine,
)

if TYPE_CHECKING:
    from socpuppet import _core
    from socpuppet.address_map import Reached
    from socpuppet.platform import Platform


class EngineFailure(enum.Enum):
    """🎭 A way for a tensor engine itself to fail, until it is reset.

    🧵 An operation that returns one, in place of a result, has the engine
    that carries it out fail in that way. What the engine's registers say
    then is all that a card's firmware has to tell them apart by
    (docs/models/card-crashes.md).
    """

    #: It stops at the step: `BUSY`, and `PROGRESS` no longer changes.
    HUNG = 1
    #: It goes on with the step for ever: `BUSY`, with a beat, and it takes no
    #: notice of `ABORT`.
    DEAF = 2
    #: It says that it has crashed: `ERROR`, with the `FAULT` `TRAPPED`.
    TRAPPED = 3
    #: Its registers say what cannot be: done, failed and still busy, at a
    #: step and with a fault that there are not.
    NONSENSE = 4


#: 🧵 One of the tensor engine's operations: a Python callable that takes a
#: step's operands, each a read-only view of its bytes, and its four
#: parameters, and returns its result as anything with the buffer protocol,
#: such as a numpy array, or None to fail the step (operands of shapes its
#: parameters do not say, say), or an `EngineFailure` to have the engine
#: itself fail. One that raises stops the run with its exception. ⚠️ An
#: operand is lent, with no copy made, and is good only while the operation
#: runs: one that keeps it, or a numpy array of its bytes, past its return
#: stops the run. Keep `bytes(operand)` instead.
type TensorOperation = Callable[
    [Sequence[memoryview], tuple[int, ...]], Buffer | EngineFailure | None
]


class AcceleratorFrontend(Component):
    """The frontend of socpuppet's accelerator card.

    The hardware between the host and the card's firmware. The host keeps
    a ring of requests and a ring of responses in its own memory, and says
    in the frontend's registers where they are; the firmware reads the
    requests and writes the responses there itself, with the card's DMA
    engine. The frontend keeps each ring's head and tail, tells the
    firmware when the host rings the doorbell, and interrupts the host
    when its response ring goes from empty to not.

    That pair of rings is the card's control channel, which every card has.
    With `channels`, up to 15, it has so many data channels beside it: each
    a pair of rings with registers of its own on both sides, for one of
    several users of the card.

    To the host it is a function with no PCIe around it: `bar0` is its
    register block, and `irq0` is the line for its first interrupt vector,
    the control channel's. Data channel n has a vector of its own, on
    `irq<n>`. To the card's own CPU it is a device on its bus: `cpu` is a second
    register block, and `cpu_irq` is high while the frontend has something
    to tell the CPU that the CPU asked to be told.

    With `errors`, the card reports its errors
    (docs/models/card-errors.md): the frontend counts each that the firmware
    reports, and keeps track of one ring more, of events, which the firmware
    writes a record of each in. `event_irq` is the line for the last of the
    card's vectors, which says there are records, or that the card has had
    an error it cannot go on from. `bite` is the line of its CPU's watchdog,
    which says so when the firmware cannot.

    With `telemetry`, it has a second page of registers on each side, the
    telemetry page, where the firmware writes what the card's sensors say
    for the host to read (docs/models/card-telemetry.md). Such a card always
    reports its `errors` too.

    When the host resets the card, `card_reset` is high for a microsecond:
    it goes to everything on the card that a reset starts again, and the
    frontend resets itself.

    It also holds the card's straps, what the board says of the card for its
    firmware to read: its `serial_number`, which no other card on the host
    may share, its `memory_size`, how many bytes of memory it has, and how
    many tensor `engines`. Another is for its host: `forwarder_offset`,
    where in the card's BAR0 its scale-up forwarder's registers are, or 0 if
    it has none. And one is for both: `boots_from_host`, for a card with no
    flash, whose host boots it through the boot registers that both blocks
    have. Unless it is given, the card says it boots itself. 🎓 A real card's
    firmware learns these from fuses and pins set when the card is made.
    """

    implementation = "accelerator_frontend"

    serial_number: int = 0
    memory_size: int = 0
    forwarder_offset: int = 0
    boots_from_host: bool = False
    channels: int = 0
    errors: bool = False
    #: How many tensor engines the card has: 0 if the board does not say.
    engines: int = 0
    telemetry: bool = False
    #: The host's register block, as big as its register map says: all that
    #: `bar0` has, on a card with no telemetry page.
    BAR0_SIZE: ClassVar[int] = accelerator_rings.SIZE
    #: The most data channels its registers have room for.
    MOST_CHANNELS: ClassVar[int] = accelerator_rings.CHANNEL_COUNT

    def __post_init__(self) -> None:
        if not 0 <= self.channels <= self.MOST_CHANNELS:
            raise ValueError(
                f"An accelerator card's frontend with {self.channels} data "
                "channels was asked for, and its registers have room for 0 "
                f"to {self.MOST_CHANNELS}."
            )
        if self.telemetry and not self.errors:
            raise ValueError(
                "An accelerator card was given telemetry=True and not "
                "errors=True. A card says that it is past a limit as an "
                "error, so one with telemetry reports its errors too: give "
                "it both."
            )

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """Its registers, its lines, and an `irq<n>` for each vector."""
        return (
            target("bar0"),
            target("cpu"),
            # Firmware may poll the status register and leave the line alone.
            wire_out("cpu_irq", required=False),
            # A host may poll a response ring instead.
            *(
                wire_out(f"irq{vector}", required=False)
                for vector in range(1 + self.channels)
            ),
            # A card whose host never resets it may leave this alone.
            wire_out("card_reset", required=False),
            # A host may poll the event ring too, and a card may have no
            # watchdog.
            *(
                (wire_out("event_irq", required=False), wire_in("bite"))
                if self.errors
                else ()
            ),
        )

    @property
    def bar0_size(self) -> int:
        """The bytes of `bar0`: the host's registers, and a telemetry page."""
        return self.bar0_size_with(telemetry=self.telemetry)

    @classmethod
    def bar0_size_with(cls, *, telemetry: bool) -> int:
        """What `bar0_size` is on a card with `telemetry`, or without."""
        return cls.BAR0_SIZE + (accelerator_telemetry.SIZE if telemetry else 0)

    @property
    def _cpu_size(self) -> int:
        """The bytes of the CPU's register block that this card has.

        The control channel has as many as each data channel. A telemetry
        page is after the last channel a card could have.
        """
        if self.telemetry:
            return self._cpu_size_in_the_devicetree
        return (1 + self.channels) * accelerator_frontend.CHANNEL_STRIDE

    @property
    def _cpu_size_in_the_devicetree(self) -> int:
        """The bytes of the CPU's register block as one firmware image sees it.

        They are those of every channel a card could have, then the telemetry
        page if this one has it.
        """
        return accelerator_frontend.SIZE + (
            accelerator_telemetry.SIZE if self.telemetry else 0
        )

    @override
    def size_at(self, port: str) -> int | None:
        return {"bar0": self.bar0_size, "cpu": self._cpu_size}.get(port)

    @override
    def device_node(
        self, reached: Mapping[str, Reached], *, dialect: Dialect
    ) -> DeviceNode | None:
        # The node is for the card's own firmware, which reaches the CPU's
        # register block. A host finds the other one by scanning its PCIe
        # bus. It has the registers of every channel a card could have,
        # because one firmware image is for a card with any number of them:
        # how many there are it reads in CHANNELS. A telemetry page is after
        # those.
        cpu = reached.get("cpu")
        if cpu is None:
            return None
        return DeviceNode(
            "accelerator-frontend",
            ((cpu.address, self._cpu_size_in_the_devicetree),),
            ('compatible = "socpuppet,accelerator-frontend";',),
        )


#: The engine's own operations, which no table may have: its atomics, and
#: its wait.
_ENGINES_OWN = {
    tensor_descriptor.OPERATION_ATOMIC_ADD: "atomic add",
    tensor_descriptor.OPERATION_COMPARE_AND_SWAP: "compare and swap",
    tensor_descriptor.OPERATION_WAIT: "wait",
}


class TensorEngine(Component):
    """🎭 The accelerator card's tensor engine: the behavioral NPU.

    🎓 An NPU (neural processing unit) is the block a chip hands its
    tensor arithmetic to. The card's CPU writes a list of steps into the
    card's memory, each a descriptor naming an operation, its operands and
    where its result goes, and tells the engine where the list is; the
    engine carries the steps out one after the other and interrupts.

    `cpu` is its register block, `local` is how it reads and writes the
    card's memory, `remote` is how it reaches other cards' memory through
    the card's `ScaleUpPort`, and `irq` is high while it has something to
    tell the CPU, if the CPU asked to be told. `operations` is its table, by
    number: 🧵 the arithmetic is Python's, a callable for each operation
    (`TensorOperation`), and `socpuppet.tensor_operations` has numpy's.
    With none, every step fails. As `reset` rises, the engine is as at
    power-on, and a list it was carrying out stops.
    """

    implementation = "tensor_engine"
    port_specs = (
        target("cpu"),
        initiator("local"),
        # A card with no scale-up port: a step for a peer is refused.
        initiator("remote", required=False),
        # Firmware may poll the status register and leave the line alone.
        wire_out("irq", required=False),
        wire_in("reset"),
    )
    #: What the engine's register map says it takes.
    mapped_size = tensor_engine.SIZE

    #: 🧵 What the engine can do, by the number a descriptor names.
    operations: Mapping[int, TensorOperation] = not_a_parameter(
        default=MappingProxyType({})
    )

    def __post_init__(self) -> None:
        for number, operation in self.operations.items():
            if not isinstance(number, int):
                raise ValueError(
                    f"The tensor engine's table has an operation called "
                    f"{number!r}, and a descriptor names its operation by a "
                    "number. Key the table by numbers, as "
                    "socpuppet.tensor_operations does: {1: matmul}."
                )
            if not 0 <= number < 1 << 32:
                raise ValueError(
                    f"The tensor engine's table has operation {number:#x}, "
                    "and a descriptor's OPERATION is 32 bits. Number it from "
                    "0 to 0xFFFFFFFF."
                )
            if number in _ENGINES_OWN:
                raise ValueError(
                    f"The tensor engine's table has operation {number:#x}, "
                    f"which is the engine's own {_ENGINES_OWN[number]}. "
                    "Number the table's operations below it, as "
                    "socpuppet.tensor_operations does."
                )
            if not callable(operation):
                raise ValueError(
                    f"Operation {number} of the tensor engine's table is "
                    f"{operation!r}, which is not callable. Give it a "
                    "function that takes the operands and the parameters and "
                    "returns the result (`TensorOperation`)."
                )

    @override
    def place(self, platform: Platform, path: str) -> PlacedTensorEngine:
        return PlacedTensorEngine(platform, path, self)

    @override
    def configure(self, native: _core.Platform, path: str) -> None:
        native.tensor_engine_operations(
            path, dict(self.operations), EngineFailure
        )

    @override
    def device_node(
        self, reached: Mapping[str, Reached], *, dialect: Dialect
    ) -> DeviceNode:
        return DeviceNode(
            "tensor-engine",
            ((reached["cpu"].address, self.mapped_size),),
            ('compatible = "socpuppet,tensor-engine";',),
        )
