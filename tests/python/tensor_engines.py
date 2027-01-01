"""The tensor engines that are held to the engine's contract.

The contract is in docs/models/tensor-engine.md, and the suite in
test_tensor_engine_contract.py and test_tensor_operations_contract.py. Every
test there runs once for each engine in `ENGINES`, so an engine is put under
the contract by adding it here, and nowhere else:

    EngineUnderContract(
        name="the DSP engine",
        add=lambda platform: platform.add("engine", ...),
        load=lambda platform, engine: platform.load_elf(...),
        operations=frozenset({tensor_operations.COPY, ...}),
        has=frozenset({WAIT}),
        tolerance=1e-5,
        patience=sp.ms(50),
        missing=lambda: None if it_was_built else "how to build it",
    )

What an engine does not have yet, it leaves out of `operations` and `has`, and
each test that wants it is skipped with a reason that says so.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.boards.accelerator_card import MEMORY_BASE
from socpuppet.regs import tensor_descriptor

#: What an engine may have beside its operations, as its skips call it.
REMOTE = "reaching another card's memory (REMOTE)"
ATOMICS = "the atomics (ATOMIC_ADD, COMPARE_AND_SWAP)"
WAIT = "waiting for a word (WAIT)"
SIGNS_OF_LIFE = "a sign that it is alive (PROGRESS)"
OWN_RESET = "a reset of its own (RESET)"
EVERYTHING = frozenset({REMOTE, ATOMICS, WAIT, SIGNS_OF_LIFE, OWN_RESET})

#: Each standard operation's name, by its number.
OPERATION_NAMES = {
    getattr(tensor_operations, name): name
    for name in dir(tensor_operations)
    if name.isupper()
    and not name.startswith(("_", "UNARY_", "INTEGER_"))
    and name not in ("OPERATIONS", "RMS_NORM_EPSILON")
}


class LongStep(NamedTuple):
    """A step that an engine is at for longer than any test looks at it.

    Its tensors are so many bytes each, and all zeros.
    """

    operation: int
    operand_lengths: tuple[int, ...]
    result_length: int
    parameters: tuple[int, ...]


#: A wait for a word to be 1, which lasts for as long as nobody writes it.
A_WAIT = LongStep(tensor_descriptor.OPERATION_WAIT, (4,), 4, (1,))


@dataclass(frozen=True)
class EngineUnderContract:
    """An engine, and what it says of itself to the contract's suite."""

    #: What the tests' names and the skips call it.
    name: str
    #: Adds it to a platform that is being described. What it returns has the
    #: engine's ports: `cpu`, `local`, `remote`, `irq` and `reset`.
    add: Callable[[sp.Platform], Any]
    #: The numbers of the standard operations it has.
    operations: frozenset[int]
    #: Which of `EVERYTHING` it has.
    has: frozenset[str] = EVERYTHING
    #: How far a float it has worked out may be from numpy's, as a share of
    #: the largest number in the answer. 0 is numpy's answer exactly. What an
    #: operation only moves or compares is exact on every engine.
    tolerance: float = 0.0
    #: What keeps it busy, for a test that looks at it meanwhile.
    long_step: LongStep = A_WAIT
    #: How much simulated time any list of the suite's is given to end in.
    patience: int = sp.ms(1)
    #: How many bytes a test's process may allocate. Some steps say lengths and
    #: counts far past what is there, and an engine that believed one would
    #: otherwise take the machine's memory: here its test fails, and no other.
    #: 💡 4 GiB, since the longest result takes more than 2 on the stand-in:
    #: 256 MiB each for the card's memory, numpy's answer and the engine's
    #: copy of it, on top of what a platform's process has anyway.
    memory_limit: int = 4 << 30
    #: Gives it what it runs, once the platform is built: its firmware, say.
    load: Callable[[sp.Platform, Any], None] = lambda platform, engine: None
    #: Why it cannot be tested here, and what to do about it, or None if it
    #: can: an engine that is an optional part of the build may not be there.
    missing: Callable[[], str | None] = lambda: None

    def lacks(self, needed: str | int) -> str | None:
        """Why a test that needs `needed` is skipped, or None if it runs.

        `needed` is one of `EVERYTHING`, or an operation's number.
        """
        if isinstance(needed, int):
            if needed in self.operations:
                return None
            needed = f"the operation {OPERATION_NAMES[needed]} ({needed})"
        elif needed in self.has:
            return None
        return f"{self.name} does not have {needed}"


#: 🎭 The stand-in, whose arithmetic is numpy's.
STAND_IN = EngineUnderContract(
    name="the stand-in",
    add=lambda platform: platform.add(
        "engine", sp.TensorEngine(operations=tensor_operations.OPERATIONS)
    ),
    operations=frozenset(tensor_operations.OPERATIONS),
)


def _add_a_dsp_engine(platform):
    """Adds one that is given the whole of the card's memory."""
    memory = platform.port("memory.socket").placed.component
    return platform.add(
        "engine",
        sp.DspEngine(memory_base=MEMORY_BASE, memory_size=memory.size),
    )


def why_there_is_no_dsp_engine():
    """What this build lacks for one, and how to get it. None if nothing."""
    from socpuppet import _core

    if not _core.has_dsp_core:
        return (
            "this build has no DSP core. `tools/build_qbox.py --dsp` and "
            "`cmake --preset qbox` make one that has"
        )
    if _core.dsp_engine_firmware is None:
        return (
            "this build has no firmware for it. `tools/dsp_toolchain.py` "
            "fetches the compiler, and `cmake --preset qbox` finds it"
        )
    return None


#: Attention over so many positions, of one number each: short rows, and very
#: many of them, in little memory. It takes the DSP engine's core over half a
#: second of simulated time.
_POSITIONS = 4096
_LONG_ATTENTION = LongStep(
    tensor_operations.ATTENTION,
    (4 * _POSITIONS,) * 3,
    4 * _POSITIONS,
    (_POSITIONS, 1, 1),
)

#: The one that is a DSP core and firmware (docs/models/dsp-engine.md).
DSP_ENGINE = EngineUnderContract(
    name="the DSP engine",
    add=_add_a_dsp_engine,
    load=lambda platform, engine: engine.load_firmware(),
    operations=frozenset(tensor_operations.OPERATIONS),
    # 🚧 Its signs of life and its own reset come with M80
    # (docs/roadmap.md).
    has=frozenset(),
    # The most any answer has been seen to be off is under a tenth of it.
    tolerance=1e-5,
    long_step=_LONG_ATTENTION,
    # The longest result, of 256 MiB, takes the core between 5 and 10.
    patience=sp.ms(50),
    missing=why_there_is_no_dsp_engine,
)

#: Every engine the contract's suite runs on.
ENGINES = [STAND_IN, DSP_ENGINE]
