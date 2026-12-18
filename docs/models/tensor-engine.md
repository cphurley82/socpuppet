# Tensor engine

`sp.TensorEngine(operations=...)` · C++ `socpuppet::TensorEngine` · registry name `tensor_engine`

## What it stands for

🎭 The tensor engine of socpuppet's [accelerator card](accelerator-card.md): a stand-in for an NPU (🎓 a neural processing unit, the block a chip hands its tensor arithmetic to), as the [NPU spike](../history/npu-spike.md) chose. It is the "behavioral NPU" there: the card's CPU writes a list of steps into the card's memory, each a descriptor that names an operation, its operands and where its result goes, and the engine carries them out one after the other and says how it went.

🧵 The engine does no arithmetic of its own. It knows a tensor only as so many bytes at an address, and each operation is a Python callable, looked up by its number in a table that Python gives it. `socpuppet.tensor_operations` has numpy's standard ones, and a table of one's own is a dict away: the same matrix multiply in torch, a convolution, or a deliberately wrong answer, to watch what the firmware makes of it.

```text
 the card's CPU                  the engine                       Python
    │ write the steps ─▶ the card's memory
    │ LIST_ADDRESS, LIST_LENGTH, COMMAND = RUN ─▶ │
    │                                             │ read a descriptor
    │                                             │ read its operands ───▶ operation(operands, parameters)
    │                                             │ ◀──────────────────── the result, as a buffer
    │                                             │ write the result
    │                                             │ ... the next step ...
    │ ◀──────────── STATUS = DONE, irq ────────── │
```

## What it does

```python
from socpuppet.tensor_operations import OPERATIONS

engine = card.add("engine", sp.TensorEngine(operations=OPERATIONS))
bus.map(engine.cpu, base=0x1003_0000)                  # the CPU's registers
platform.connect(engine.local, bus.add_input())         # its way into the card's memory
platform.connect(engine.irq, plic.source3)              # its interrupt to the CPU
```

| Port | What it is |
|---|---|
| `cpu` | Its register block, 32 bytes. |
| `local` | How it reads descriptors and operands from the card's memory and writes results to it. |
| `irq` | High while a bit of `STATUS` that `INTERRUPT_ENABLE` names is set. Firmware that polls can leave it unconnected. |

`operations` is the table: a mapping from an operation's number, 32 bits, to a `TensorOperation`, which is called as `operation(operands, parameters)`. `operands` is a list of `bytes`, one for each operand, and `parameters` is the step's four numbers, which say whatever the operation wants them to, such as a matrix's shape. It returns its result as anything with the buffer protocol (`bytes`, a numpy array, even a view whose elements are not side by side, which is taken in order), or `None` to say the step cannot be carried out. A table whose key is not a number or whose operation cannot be called is refused when the engine is described, with what to do about it.

### What `socpuppet.tensor_operations` has

Each works on 32-bit little-endian floats, a matrix row by row, and answers `None` for operands that are not the shapes its parameters say.

| Number | Name | Parameters | What it is |
|---|---|---|---|
| 1 | `MATMUL` | `m, k, n` | The m by k matrix times the k by n one. |
| 2 | `ADD` | `rows, columns` | A matrix plus a second of the same shape, or plus one row added to each of its rows (a bias). |
| 3 | `RELU` | none | Each number, or 0 where it is below 0. 🎓 ReLU, the rectified linear unit, is the activation between a network's layers. |

⚠️ numpy is not one of socpuppet's own dependencies: `pip install "socpuppet[numpy]"`. It is imported only when an operation is first carried out, so a board with these operations is described and built without it.

### A step that cannot be carried out

The engine stops at the first step that cannot be, sets `ERROR`, and says in `FAILED_AT` which step it was; the steps before it were carried out. A step cannot be when:

- its operation is not in the table, or the operation answers `None`;
- it says it has more than three operands, or an operand is longer than 64 MiB;
- an operand is where nothing answers;
- the result is not as long as `RESULT_LENGTH` says (and then nothing is written);
- the list is empty, which is more likely the firmware's mistake than its meaning.

An operation that raises is a bug in the arithmetic, not something for the firmware to hear about: the run stops with its exception, as it does when a script raises.

### The registers

<!-- regs:tensor_engine start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `COMMAND` | write | Write a command to have the list the other registers say carried out. Reads as zero. 1 `RUN`: Carry out the list of descriptors that `LIST_ADDRESS` and `LIST_LENGTH` say, one after the other. |
| `0x04` | `STATUS` | read, write | How the last command went. Giving the next command forgets it. Bit 0 `DONE` (write one to clear): The command was carried out. Bit 1 `ERROR` (write one to clear): The command was not carried out, or not all of it. Bit 2 `BUSY` (read only): A command has been given and is not yet carried out. No other is taken meanwhile. |
| `0x08` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise the interrupt line while they are set. Bit 0 `DONE`. Bit 1 `ERROR`. |
| `0x0C` | `LIST_ADDRESS` | read, write | Where in the card's memory the list of descriptors starts. Each is 64 bytes, laid out as `tensor_descriptor` says, and the next follows at once. |
| `0x10` | `LIST_LENGTH` | read, write | How many descriptors the list has. |
| `0x14` | `FAILED_AT` | read | Which descriptor of the last list could not be carried out, counted from 0, when `STATUS` says `ERROR`. The ones before it were. 0 for an empty list, which is an error too. |

<!-- regs:tensor_engine end -->

### A descriptor

<!-- regs:tensor_descriptor start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `OPERATION` | read, write | Which operation: a number the engine looks up in its table of operations, which Python sets. |
| `0x04` | `OPERANDS` | read, write | How many operands it takes, 0 to 3: the first that many of `OPERAND_ADDRESS` and `OPERAND_LENGTH`. |
| `0x08` | `RESULT_ADDRESS` | read, write | Where in the card's memory the result goes. |
| `0x0C` | `RESULT_LENGTH` | read, write | How many bytes the result is. An operation whose result is another length has failed. |
| `0x10` | `OPERAND_ADDRESS[3]` | read, write | Where in the card's memory each operand is. |
| `0x1C` | `OPERAND_LENGTH[3]` | read, write | How many bytes each operand is. |
| `0x28` | `PARAMETER[4]` | read, write | Four numbers the engine hands the operation as they are, which it reads as it likes: a matrix multiply, its three dimensions. |

<!-- regs:tensor_descriptor end -->

## What it leaves out

- **Time.** A list is carried out in no simulated time at all, however big its tensors. 🚧 A timing model comes later.
- **Its own memory.** A real NPU has on-chip SRAM it fills and drains with DMA of its own, and tiles a big matrix to fit. This one reads its operands straight from the card's memory, whole.
- **Data types.** The engine knows bytes; what they mean is the operation's. The standard operations know only 32-bit floats.
- **More than one list at a time.** A command is refused while one is being carried out.
- **A debugger's hands.** A debugger can read the registers and cannot write them.

## Under the hood

- `src/socpuppet/core/tensor_engine_logic.h` is the registers and the list, with no simulator in it, and `src/socpuppet/core/tensor_operations.h` the interface its operations are reached through.
- `src/socpuppet/models/tensor_engine.h` is the SystemC wrapper, a [command device](command-device.md) like the DMA engine.
- `src/socpuppet/bindings/python_tensor_operations.h` is the table of Python callables, each called through the executor that runs Python for the simulation.
- `tests/cpp/unit/tensor_engine_logic_test.cpp` and `tests/python/test_tensor_engine.py` say what it does, one behaviour each.
- `python/socpuppet/zephyr_module/drivers/accelerator/tensor_engine.c` is Zephyr's driver, with its one function in `<socpuppet/drivers/tensor_engine.h>`.
