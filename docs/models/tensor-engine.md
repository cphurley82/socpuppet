# Tensor engine

`sp.TensorEngine(operations=...)` · C++ `socpuppet::TensorEngine` · registry name `tensor_engine`

## What it stands for

🎭 The tensor engine of socpuppet's accelerator card: a stand-in for an NPU (a neural processing unit, the block a chip hands its tensor arithmetic to), as the [NPU spike](../history/npu-spike.md) chose. The card's CPU writes a list of steps into the card's memory, each a descriptor naming an operation, its operands and where its result goes, and the engine carries them out one after the other. 🧵 The arithmetic is Python's: a table of callables by number, `socpuppet.tensor_operations` has numpy's, and nothing about it is fixed in C++.

🚧 The rest of this page is written as the card is built.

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
