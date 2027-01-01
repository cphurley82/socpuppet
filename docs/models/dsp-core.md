# DSP core

`sp.DspCore(reset_vector=..., interrupt_controller=...)` · C++ `socpuppet::DspCore` · registry name `dsp_core` · only in a build with a QBox that has it, on Linux for x86-64

## What it stands for

The processor inside an engine of an AI accelerator card. 🎓 A **DSP** (digital signal processor) is a processor made for arithmetic on long rows of numbers. A card has one main CPU to run the show and several engines to do the sums, and an engine is often a DSP: a small core with firmware of its own, a **vector unit** that works on 128 bytes in one instruction, and an interrupt to tell it that there is work.

The model is [QEMU](https://www.qemu.org)'s, of a real architecture called Hexagon, inside SystemC by way of [QBox](https://github.com/qualcomm/qbox), as the [QBox CPU](qbox-cpu.md) is of RISC-V. It runs real machine code, compiled by an open clang. It stands for the kind of core, and for no product with one in it.

```mermaid
flowchart LR
    subgraph dsp["dsp_core"]
        core["the core<br/>one hardware thread,<br/>with its vector unit"]
        tlb["the TLB<br/>the pages the MMU knows"]
        l2vic["the interrupt controller"]
        core --- tlb
        l2vic -->|"interrupt 2"| core
        core -->|"interrupt_controller,<br/>4 KiB"| l2vic
    end
    lines["irq0 to irq7"] --> l2vic
    reset["reset"] --> core
    reset --> l2vic
    core -->|"socket: every other address"| bus["the platform's bus"]
```

The [DSP engine](dsp-engine.md) is this core with a mailbox in front and firmware of socpuppet's in it, behind the registers of the [accelerator card](accelerator-card.md)'s engine. 🚧 No card is made with one yet: the card's engine is the 🎭 [tensor engine](tensor-engine.md), a simplified model with no processor in it.

## Getting it

QEMU is GPL-2.0, so the core is never in socpuppet's wheel. Whoever wants it builds it:

```sh
uv run tools/build_qbox.py --dsp    # QBox with the RISC-V CPU and the DSP, into build/qbox/install
uv run tools/dsp_toolchain.py       # a compiler for the DSP's firmware, into build/dsp-toolchain
uv run cmake --preset qbox          # socpuppet with both, in build/qbox-dev
uv run cmake --build --preset qbox
uv run ctest --preset qbox -R Dsp   # the core's tests
```

[setup.md](../setup.md#the-dsp-core-optional) has the packages, the sizes and the times. 🩺 `uv run tools/doctor.py dsp` says what is missing. A build without the core still knows the name `dsp_core`, and refuses it with how to build one.

## What it does

```python
dsp = platform.add(
    "dsp",
    sp.DspCore(reset_vector=0x1000_0000, interrupt_controller=0x3000_0000),
)
platform.connect(dsp.socket, bus.target)
platform.load_elf("spam.elf", via=dsp.socket)
```

- **Runs from its reset vector**, which is also where `firmware/dsp/start.S` has the core's table of events: what to do on reset, on a fault and on an interrupt.
- **Has its vector unit on**, in 128-byte vectors of integers and of IEEE floats (the ordinary kind, as this machine's own CPU has).
- **Eight interrupt inputs**, `irq0` to `irq7`, into an interrupt controller of the core's own. A rise of the line is one interrupt. The controller switches an input off as it delivers its interrupt, and the firmware arms it again; a rise that comes in between is kept.
- **Finds that controller at an address of your choosing**, `interrupt_controller`, 4 KiB long. ⚠️ An access there stays inside the core, so whatever the bus has at those addresses cannot be reached from it.
- **Resets.** While `reset` is high the core does nothing, and when it goes low the core starts from its reset vector with every interrupt input off, as often as you like. ⚠️ See below for what a reset does not touch.
- **Repeatable.** QEMU runs as a coroutine on SystemC's own thread and counts for time, 1 ns for each **packet** (🎓 up to four instructions the core runs together, written in braces). Two runs of one program agree to the picosecond.
- **Shares a platform** with either RISC-V CPU, [DBT-RISE's](dbt-rise-cpu.md) or [QBox's](qbox-cpu.md), and with other DSP cores. 💡 Each core is a QEMU of its own, loaded from a copy of QEMU's library, so nothing of one reaches another. QBox prints `Loading separate instance of library` for each after the first.

## Writing firmware for it

A program is C with no operating system under it. `firmware/dsp` has what each one starts with: `start.S`, `dsp.ld`, which lays it out in one memory, and `dsp.h`, which says what there is to call.

```c
#include "dsp.h"

void dsp_main(void)
{
	for (;;) {
		dsp_arm_interrupt(0);
		dsp_wait_for_interrupt(0);
		/* there are eggs to add up */
	}
}
```

CMake builds it, in a build with the core and its compiler (`SOCPUPPET_HAS_DSP_FIRMWARE`), and the target's property `DSP_IMAGE` is the ELF file (🎓 a program's bytes, each with the address it belongs at):

```cmake
socpuppet_dsp_firmware(spam
  SOURCES spam.c
  BASE 0x10000000 SIZE 0x8000          # its memory, on the core's bus
  INTERRUPT_CONTROLLER 0x30000000)     # what the DspCore was given
```

The programs of the core's tests, in `tests/cpp/dsp`, are the shortest examples, and the [DSP engine](dsp-engine.md#what-the-firmware-does)'s firmware the longest. `DEFINITIONS <name>=<value>...` gives the C more to be compiled with. A program may call picolibc, a small C library, for its mathematics: `#include <math.h>`, and what it calls is linked in.

Two of the core's registers have to be set first, and `start.S` sets both. `evb` says where the event table is: until it is set, the first interrupt goes to address 0 and not to the program. `syscfg` has the switch for all of the core's interrupts, the one for its count of its own cycles, which `dsp_cycles()` reads, and the bit for vectors of 128 bytes. 💡 QEMU's model of this revision has no other length and runs without that bit, so nothing here would tell you that it was missing.

⚠️ **Look, then sleep, has a hole in it.** Firmware looks whether its interrupt has come and, if not, sleeps. An interrupt that comes between the two has been and gone when the core falls asleep, and nothing wakes it. `dsp_wait_for_interrupt` closes the hole: a handler that finds it interrupted those few instructions sends the core back to look again.

## What it leaves out

- **A bus error.** ⚠️ A store to an address where nothing answers is dropped, and the program carries on: QEMU's model does not tell the core ([upstream.md](../upstream.md#a-hexagon-is-not-told-that-a-bus-access-failed)). 💡 The MMU does catch it. Firmware that switches the MMU on, with only the pages it uses mapped, takes a fault on a store, a load or a call to anywhere else, with the address in hand (`tests/cpp/dsp/reach_nowhere.c`, and the DSP engine's firmware, `firmware/dsp/engine/memory.c`). ⚠️ What each page is said to allow is not asked of a program in charge of the core, as every one here is: a page is there or it is not. The start-up code leaves the MMU off.
- **A reset of everything.** QBox's reset of the CPU puts back the hardware thread's registers and not the core's global ones (`evb`, `syscfg`, the record of interrupts being handled) nor the TLB. `start.S` sets the registers it relies on every time it starts. A program that fills the TLB clears it first.
- **More than one hardware thread.** The architecture has several to a core. 🚧
- **The matrix unit**, which in QEMU is a separate program that is not open, and **the core's own DMA**.
- **Real speed.** 1 ns a packet is a round number, and memory costs nothing: what a device on the bus adds to an access is forgotten inside a quantum (🎓 how far ahead of the platform the core may run), as it is for the [QBox CPU](qbox-cpu.md#what-it-leaves-out). Compare two programs by it, not a program with a chip.

## Where it comes from

💡 Borrowed. The core is QEMU's and its SystemC wrapping is QBox's, at the commits and with the patches [the QBox CPU](qbox-cpu.md#where-it-comes-from) has. socpuppet's adapter is `src/socpuppet/models/dsp_core.cpp`: it configures QBox's core, TLB and interrupt controller, parts the core's bus between the controller and the platform, and passes reset and the interrupts on. What it does at the bus is `qbox_bus.h`, shared with the QBox CPU's. The compiler is a build of LLVM's clang by the architecture's maintainers, which `tools/dsp_toolchain.py` fetches at a pinned release and checks.

Its contract is `tests/cpp/contracts/dsp_core_test.cpp`. How it was chosen is in [history/hexagon-engine-spike.md](../history/hexagon-engine-spike.md).
