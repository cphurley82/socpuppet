"""The tensor engines that are held to the engine's contract.

The contract is in docs/models/tensor-engine.md, and the suite in
test_tensor_engine_contract.py and test_tensor_operations_contract.py. Every
test there runs once for each engine in `ENGINES`, so an engine is put under
the contract by adding it here, and nowhere else:

    EngineUnderContract(
        name="the DSP engine",
        add=lambda platform, name: platform.add(name, ...),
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

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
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
CRASHES = "word of its own crash (TRAPPED)"
BREAKABLE = "a way for a test to break it for good (broken)"
EVERYTHING = frozenset(
    {REMOTE, ATOMICS, WAIT, SIGNS_OF_LIFE, OWN_RESET, CRASHES, BREAKABLE}
)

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


class Crash(NamedTuple):
    """How to have an engine crash."""

    #: The number of an operation that it crashes at, which takes no operands,
    #: and what the operation is told.
    operation: int
    parameters: tuple[int, ...]
    #: What is different about the engine's entry, for it to have that one.
    changes: Mapping[str, Any]


@dataclass(frozen=True)
class EngineUnderContract:
    """An engine, and what it says of itself to the contract's suite."""

    #: What the tests' names and the skips call it.
    name: str
    #: Adds it, by that name, to a platform that is being described. What it
    #: returns has the engine's ports: `cpu`, `local`, `remote`, `irq` and
    #: `reset`.
    add: Callable[[sp.Platform, str], Any]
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
    #: How to have it crash, if it has `CRASHES`.
    crash: Crash | None = None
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


def stand_in_with(operations):
    """How to add the stand-in with that table."""
    return lambda platform, name: platform.add(
        name, sp.TensorEngine(operations=operations)
    )


#: An operation of nobody's but the tests'.
_A_CRASH = 0x1000

#: 🎭 The stand-in, whose arithmetic is numpy's.
STAND_IN = EngineUnderContract(
    name="the stand-in",
    add=stand_in_with(tensor_operations.OPERATIONS),
    operations=frozenset(tensor_operations.OPERATIONS),
    crash=Crash(
        _A_CRASH,
        (),
        {
            "add": stand_in_with(
                {
                    **tensor_operations.OPERATIONS,
                    _A_CRASH: lambda *_: sp.EngineFailure.TRAPPED,
                }
            )
        },
    ),
)


def _add_a_dsp_engine(platform, name):
    """Adds one that is given the whole of the card's memory."""
    memory = platform.port("memory.socket").placed.component
    return platform.add(
        name,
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


#: The operations that go wrong, as tests/cpp/dsp/accidents.c numbers them.
STORE, LOAD, CALL, LOOP = 0x1000, 0x1001, 0x1002, 0x1003
#: The engine still beats and takes no notice of an ABORT; it says that it
#: failed at a step that its list does not have; it crashes the first time on
#: each engine and then does nothing; and it crashes and has spoiled its own program.
DEAFNESS, MISCOUNT, ONCE, FOR_GOOD = 0x1004, 0x1005, 0x1006, 0x1007


def firmware_with_accidents():
    """The DSP engine's firmware with the operations that go wrong in it
    (tests/cpp/dsp/accidents.c)."""
    from socpuppet import _core

    return Path(_core.dsp_engine_firmware).with_name(
        "dsp_engine_with_accidents.elf"
    )


def load_the_firmware_with_accidents(_, engine):
    """Loads the DSP engine with `firmware_with_accidents`."""
    engine.load_firmware(firmware_with_accidents())


#: The one that is a DSP core and firmware (docs/models/dsp-engine.md).
DSP_ENGINE = EngineUnderContract(
    name="the DSP engine",
    add=_add_a_dsp_engine,
    load=lambda platform, engine: engine.load_firmware(),
    operations=frozenset(tensor_operations.OPERATIONS),
    has=frozenset({SIGNS_OF_LIFE, OWN_RESET, CRASHES}),
    # The most any answer has been seen to be off is under a tenth of it.
    tolerance=1e-5,
    long_step=_LONG_ATTENTION,
    # To address 0, where its MMU has nothing mapped.
    crash=Crash(STORE, (0,), {"load": load_the_firmware_with_accidents}),
    # The longest result, of 256 MiB, takes the core between 5 and 10.
    patience=sp.ms(50),
    missing=why_there_is_no_dsp_engine,
)

#: Every engine the contract's suite runs on.
ENGINES = [STAND_IN, DSP_ENGINE]
