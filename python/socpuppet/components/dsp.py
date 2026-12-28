"""The DSP core, which runs firmware of its own, and the engine made of one."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, override

from socpuppet.components.base import (
    Component,
    initiator,
    target,
    wire_in,
    wire_out,
)
from socpuppet.placed import PlacedDspEngine
from socpuppet.regs import tensor_engine

if TYPE_CHECKING:
    from socpuppet.platform import Platform


class DspCore(Component):
    """A DSP core with a vector unit, running real firmware.

    🎓 A DSP (digital signal processor) is a processor made for arithmetic
    on long rows of numbers. The engines of an AI accelerator card are often
    DSPs: small cores beside the card's main CPU, each with firmware of its
    own and a unit that works on 128 bytes at a time.

    The model is QEMU's, of the Hexagon architecture, inside SystemC by way
    of QBox. It is not in every build of socpuppet: `tools/build_qbox.py
    --dsp` builds QBox with it, on Linux for x86-64, and
    `tools/dsp_toolchain.py` fetches a compiler for its firmware
    (docs/models/dsp-core.md). It has one hardware thread, and counts 1 ns
    of simulated time for each packet of instructions, so that two runs
    agree exactly.

    `reset_vector` is the address of the first instruction, which is also
    where firmware/dsp's start-up code has its table of events.
    `interrupt_controller` is the address the core finds its own interrupt
    controller's registers at, 4 KiB of them. They are inside the core, so
    nothing on the bus can be reached there. Its inputs are `irq0` to
    `irq7`: a rise of one is an interrupt, kept until firmware arms the
    input. While `reset` is high the core does nothing, and when it goes
    low the core starts from its reset vector. Unconnected, either stays
    low.
    """

    implementation = "dsp_core"
    #: How many of the interrupt controller's inputs there are to connect.
    INTERRUPTS = 8
    port_specs = (
        initiator("socket"),
        wire_in("reset"),
        *(wire_in(f"irq{number}") for number in range(INTERRUPTS)),
    )
    is_bus_master = True

    reset_vector: int
    interrupt_controller: int

    @override
    def refuse_image(
        self,
        *,
        image: str,
        xlen: int,
        entry: int,
        path: str,
        what_is_at: Callable[[int], Component | None],
    ) -> None:
        if entry != self.reset_vector:
            raise ValueError(
                f"{image} starts at {entry:#x}, and {path} starts executing "
                f"at its reset vector, {self.reset_vector:#x}. Link the "
                "firmware to start there, or describe the core with "
                f"reset_vector={entry:#x}."
            )


class DspEngine(Component):
    """The accelerator card's engine as a DSP core with firmware of its own.

    It has the ports and the registers of the 🎭 `TensorEngine`, and can take
    its place: the card's CPU writes a list of steps into the card's memory
    and tells the engine where it is. Here a `DspCore` inside the engine then
    wakes, and its firmware (firmware/dsp/engine) carries the steps out with
    the core's own arithmetic. 🚧 It has no way to other cards yet: a step
    for one is refused, and nothing goes out through `remote`.

    The engine reads and writes the card's memory through `local`, at the
    card's own addresses. `memory_base` and `memory_size` say which of them
    are its to touch, in whole pages of 4 KiB from 0x0400_0000 up: a step
    with a tensor anywhere else is refused. ⚠️ Give it no more than there
    is. The core says nothing of a store to where no memory answers.

    Once the platform is built, `load_firmware` gives the engine its
    program:

        engine = card.add(
            "engine", sp.DspEngine(memory_base=0x4000_0000, memory_size=size)
        )
        ...
        card.build()
        engine.load_firmware()

    It is in the builds of socpuppet that have the DSP core
    (docs/models/dsp-engine.md).
    """

    implementation = "dsp_engine"
    port_specs = (
        target("cpu"),
        initiator("local"),
        initiator("remote", required=False),
        # The card's CPU may poll the status register instead.
        wire_out("irq", required=False),
        wire_in("reset"),
    )
    #: What the engine's register map says it takes.
    mapped_size = tensor_engine.SIZE

    memory_base: int
    memory_size: int

    @override
    def place(self, platform: Platform, path: str) -> PlacedDspEngine:
        return PlacedDspEngine(platform, path, self)
