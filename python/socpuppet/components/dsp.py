"""The DSP core: a processor for arithmetic, which runs firmware of its own."""

from __future__ import annotations

from collections.abc import Callable
from typing import override

from socpuppet.components.base import Component, initiator, wire_in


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
