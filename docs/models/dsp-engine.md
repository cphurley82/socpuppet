# DSP engine

🚧 Being built: it has the operations so far that move numbers or are exact (`COPY`, `GATHER`, `REARRANGE`, `CONCATENATE`, `INTEGER`, `SELECT` and `SCATTER`), and none on floats. It is the accelerator card's engine as a real one is made: a [DSP core](dsp-core.md) that runs firmware of its own, behind the registers of the 🎭 [tensor engine](tensor-engine.md), the simplified model that otherwise has the part.

`sp.DspEngine(memory_base=..., memory_size=...)` describes one, and says which of the card's memory it may touch. It has the tensor engine's ports, and once the platform is built `load_firmware()` gives it its program, `firmware/dsp/engine`. It is in a build with the DSP core and its compiler ([DSP core](dsp-core.md) has how to make one).

## The mailbox

What stands between the card's CPU and the engine's firmware. 🎓 A **mailbox** is how two processors that share no program hand each other work: registers that one writes and the other reads, and a **doorbell**, an interrupt that says there is something to read.

On the CPU's side are [the tensor engine's registers](tensor-engine.md#the-registers), the same for either engine. On the firmware's side:

<!-- regs:dsp_engine_mailbox start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `ASKED` | read | What the card's CPU asks. The doorbell, input 0 of the core's interrupt controller, rises as `LIST` is set. Bit 0 `LIST`: There is a list to carry out, which has not ended. Bit 1 `ABORT`: The CPU has asked for that list to be stopped. |
| `0x04` | `LIST_ADDRESS` | read | Where in the card's memory the list starts, as the CPU gave it. |
| `0x08` | `LIST_LENGTH` | read | How many descriptors the list has, as the CPU gave it. |
| `0x0C` | `STEP` | read, write | Which step of the list the firmware is at, counted from 0. If the list ends in a fault, it is what the CPU reads in `FAILED_AT`. |
| `0x10` | `ENDED` | write | Write how the list ended: what the CPU is to read in `FAULT`, which is 0 if every step was carried out. Reads as zero. Refused with no list to end. |
| `0x14` | `MEMORY_ADDRESS` | read | Where the memory the engine is given starts, in the card's address map. |
| `0x18` | `MEMORY_LENGTH` | read | How many bytes of it there are. |

<!-- regs:dsp_engine_mailbox end -->

Its logic, with no simulator in it, is `src/socpuppet/core/dsp_engine_mailbox.h`, and what it does, one behaviour each, `tests/cpp/unit/dsp_engine_mailbox_test.cpp`.
