"""What one step of the tensor engine costs, by what the step is.

    uv run python spikes/faster-simulations/steps.py [TIMES]

A card's memory and its tensor engine, with a script in the CPU's place:
the script writes a list of 2,000 steps, each on two operands of 64 floats,
and has the engine carry the list out TIMES times, 20 if not given (more
gives a profiler something to look at). It says the microseconds a
step took by the wall for each operation in turn: a Python function that
does nothing, the standard `ADD`, and the standard `REARRANGE`. What the
first one costs is the engine's own work and the hand-over to Python, with
no arithmetic.
"""

import struct
import sys
import time

import numpy as np

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.regs import tensor_descriptor, tensor_engine
from socpuppet.time import us

MEMORY = 0x4000_0000
ENGINE = 0x1004_0000
#: The list of steps, and the tensors after it.
LIST = MEMORY
A = MEMORY + 0x10_0000
B = MEMORY + 0x10_1000
RESULT = MEMORY + 0x10_2000
#: The steps of a list, and how often the engine carries it out.
STEPS = 2000
TIMES = int(sys.argv[1]) if len(sys.argv) > 1 else 20
FLOATS = 64
WORD = 4
#: The number each operation is given in the engine's table.
NOTHING, ADD, REARRANGE = 1, 2, 3


def nothing(operands, parameters):
    """An operation with no arithmetic: the same bytes each time."""
    return _NOTHING


_NOTHING = bytes(FLOATS * 4)


def a_step(operation, operands, parameters=(0, 0, 0, 0)):
    """One step's descriptor: `operation` on `operands`, (address, length)."""
    words = bytearray(tensor_descriptor.SIZE)

    def put(offset, value):
        struct.pack_into("<I", words, offset, value)

    put(tensor_descriptor.OPERATION, operation)
    put(tensor_descriptor.OPERANDS, len(operands))
    put(tensor_descriptor.RESULT_ADDRESS, RESULT)
    put(tensor_descriptor.RESULT_LENGTH, FLOATS * 4)
    for index, (address, length) in enumerate(operands):
        put(tensor_descriptor.OPERAND_ADDRESS + WORD * index, address)
        put(tensor_descriptor.OPERAND_LENGTH + WORD * index, length)
    for index, parameter in enumerate(parameters):
        put(tensor_descriptor.PARAMETER + WORD * index, parameter)
    return bytes(words)


#: Each operation's step: its name, and its descriptor.
KINDS = {
    "a function that does nothing": a_step(
        NOTHING, [(A, FLOATS * 4), (B, FLOATS * 4)]
    ),
    "ADD": a_step(ADD, [(A, FLOATS * 4), (B, FLOATS * 4)], (8, 8, 0, 0)),
    # The 8 rows of 8 floats, turned: a layout of two dimensions.
    "REARRANGE": a_step(REARRANGE, [(A, FLOATS * 4), (B, 5 * 4)], (2, 0, 0, 0)),
}


#: The microseconds a step of each kind took.
took: dict[str, float] = {}


def script():
    """Steps that carry each kind's list out, saying how long each took."""
    yield sp.write(A, np.arange(FLOATS, dtype="<f4").tobytes())
    for name, step in KINDS.items():
        if name == "REARRANGE":
            layout = np.array([0, 8, 1, 8, 8], dtype="<i4")
            yield sp.write(B, layout.tobytes())
        else:
            yield sp.write(B, np.ones(FLOATS, dtype="<f4").tobytes())
        yield sp.write(LIST, step * STEPS)
        yield sp.write32(ENGINE + tensor_engine.LIST_ADDRESS, LIST)
        yield sp.write32(ENGINE + tensor_engine.LIST_LENGTH, STEPS)
        began = time.perf_counter()
        for _ in range(TIMES):
            yield sp.write32(
                ENGINE + tensor_engine.COMMAND, tensor_engine.COMMAND_RUN
            )
            while (yield sp.read32(ENGINE + tensor_engine.STATUS)) & (
                tensor_engine.STATUS_BUSY
            ):
                yield sp.wait(us(100))
        status = yield sp.read32(ENGINE + tensor_engine.STATUS)
        if status & tensor_engine.STATUS_ERROR:
            raise RuntimeError(f"the engine failed a step of {name}")
        took[name] = (time.perf_counter() - began) / (STEPS * TIMES)


if __name__ == "__main__":
    platform = sp.Platform()
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script))
    bus = platform.add("bus", sp.Router())
    memory = platform.add("memory", sp.Memory(size=0x20_0000))
    engine = platform.add(
        "engine",
        sp.TensorEngine(
            operations={
                NOTHING: nothing,
                ADD: tensor_operations.add,
                REARRANGE: tensor_operations.rearrange,
            }
        ),
    )
    platform.connect(cpu.socket, bus.target)
    bus.map(memory.socket, base=MEMORY)
    bus.map(engine.cpu, base=ENGINE)
    platform.connect(engine.local, bus.add_input())
    platform.build()
    platform.run()
    for name, seconds in took.items():
        print(f"{name:30} {seconds * 1e6:6.2f} µs a step")
    sys.exit(0)
