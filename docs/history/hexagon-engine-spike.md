# The Hexagon engine spike: a real DSP inside the accelerator card?

This is the report of a time-boxed spike for milestone M78 in [roadmap.md](../roadmap.md). It ends with a recommendation, and with [the maintainer's decision](#decisions): it is built, as the DSP engine. The spike's code is in [spikes/hexagon-engine](../../spikes/hexagon-engine/README.md).

**In one paragraph.** Yes, it works: QBox's Hexagon runs HVX, its vector unit, in 8-bit integers and in 32-bit floats, programmed with an open clang and nothing of Qualcomm's proprietary software; it reads the card's own tensor descriptors, sleeps until an interrupt wakes it, and runs on socpuppet's `Platform` beside either RISC-V CPU, all in one process and repeatably. HVX makes it 4 to 20 times as fast as the same core without. It is still about 75 times slower than 🎭 the stand-in, the simplified engine whose arithmetic is numpy's: one token of the 220M model's multiplies is an estimated 2.7 s against 34 ms. And one thing a realistic engine was wanted for is missing: a store to an address where nothing answers is dropped without a fault, and the job ends as done. The recommendation is an optional tier, built from source, for the engine's *firmware* and not for serving models, after the rest of Phase 13, with the stand-in still the default.

## The question

🎓 The engine of an accelerator card is the block that does a neural network's arithmetic. In socpuppet's card a RISC-V CPU runs the card's firmware and hands the [tensor engine](../models/tensor-engine.md) a list of descriptors, each one operation on tensors in the card's memory. The stand-in engine carries them out in numpy, so there is no processor and no program behind that contract. On Qualcomm's AI 100 there is: its engines are Hexagon cores, DSPs (digital signal processors) with a vector unit, **HVX**, and a matrix unit, **HMX**, each running firmware of its own.

[The NPU spike](npu-spike.md) ran QBox's Hexagon in October, polling and without HVX. This one asks whether it could be the card's engine, what a token would cost, and what is left to build.

## What was tried

QBox at `4d63017c` with its QEMU at `libqemu-v11.0-v0.15`, the pins and patches socpuppet has already, built with one more QEMU target. The firmware is C and a little assembly, bare metal, compiled for v73 by clang 23.1.6.

- **The engine as a block** (`hexagon_engine.cpp`): one to four hardware threads, the TLB, the interrupt controller (the L2VIC), 1 MiB of program memory, and the October spike's doorbell, whose kick is now an interrupt.
- **Its firmware** (`firmware/`): an interpreter of the real 64-byte tensor descriptor, with four of the card's operations (`MATMUL`, `LINEAR`, `ADD`, `MULTIPLY`) and the kernels to compare. 🎓 HVX has two kinds of float: IEEE's, the ordinary one, and **qf32**, Qualcomm's own, which rounds differently.
- **The bench** (`bench.py`): a job from the doorbell's ring to the interrupt, on a `Platform`, three processes for each kernel, held to numpy's answer.
- **A token** (`model_step.py`): a Llama's step with the vLLM plugin's own attention and RMSNorm, lowered by socpuppet's lowering to a card's program, whose steps are counted, and carried out by the stand-in's numpy operations. The weights are random; vLLM itself was not run.

### The kernels, timed

Wall-clock milliseconds, three runs. The machine is a 24-core x86-64, with a load average of 8 to 11 from another build (89% idle; no volunteer computing at work). numpy has one thread.

| Kernel | Scalar | HVX | HVX, qf32 | numpy |
|---|---|---|---|---|
| 256 × 256 × 256, int8 | 574, 573, 571 | 28.3, 28.8, 28.7 | | 9.3, 9.0, 9.0 |
| 256 × 256 × 256, float | 1059, 1241, 1194 | 166, 132, 134 | 1832, 1747, 1746 | 0.63, 0.48, 0.40 |
| 1 × 1024 × 4096, float (a feed-forward multiply) | 224, 224, 224 | 57.8, 60.8, 61.4 | 619, 645, 552 | 0.70, 0.70, 0.36 |
| 1 × 1024 × 32,128, float (the output layer) | 1818, 1767, 1726 | 444, 441, 437 | 3801, 3812, 3811 | 5.0, 5.3, 5.0 |

⚠️ These say what a model costs the person waiting for it, not what the hardware would take. qf32 is the hardware's fast path and the emulator's slowest.

**The answers.** int8 is numpy's, bit for bit, and so are the firmware's `ADD` and `MULTIPLY`, which are scalar. In IEEE floats HVX gives the scalar loop's answer bit for bit on the square multiply, and neither is numpy's to the bit: 20% of the numbers are identical, and the largest difference is 2.7e-5, with both about as far from the exact sum (4.8e-5 and 4.4e-5). 🎓 Floats added in another order round differently, and numpy's library picks its own order. qf32 is out by up to 6.9e-5.

**With more hardware threads**, the float multiply, HVX in IEEE floats:

| Threads | On SystemC's one host thread (ms) | Each on a host thread of its own (ms) |
|---|---|---|
| 1 | 166, 132, 134 | 138, 139, 140 |
| 2 | 169, 168, 167 | 73, 74, 75 |
| 4 | 224, 224, 223 | 40, 41, 41 |

### One token, worked out

One token of smol_llama-220M on one card is a program of 640 steps and 185.6 million multiply-accumulates (MACs), counted from the lowered program: 152.7 million in the layers and 32.9 million in the output. Each part is taken at the rate of its own shape above, from the middle of the three runs:

| | The layers | The output | The multiplies of a token |
|---|---|---|---|
| Hexagon, HVX | 152.7 M × 14.5 ns / 1000 = 2.21 s | 0.44 s | **2.7 s** |
| Hexagon, HVX, four host threads | 152.7 M × 5.7 ns / 1000 = 0.87 s | 0.14 s | 1.0 s |
| Hexagon, scalar | 152.7 M × 53.4 ns / 1000 = 8.2 s | 1.8 s | 9.9 s |
| Hexagon, HVX in qf32 | 152.7 M × 148 ns / 1000 = 22.5 s | 3.8 s | 26 s |
| 🎭 The stand-in's numpy, every step, measured | | | **0.034 s** |

- **The other steps** make 4.3 million numbers, nearly all of them copied and not computed. At the 93 ns a number that the firmware's plain scalar `ADD` took, that is 0.4 s more; copied with HVX it would be far less.
- **On sixteen cards** each card's share is 11.9 million MACs: 0.17 s on HVX, against 4.3 ms. The simulation is one thread, so the sixteen take turns and a token is 2.7 s again. The plugin's request of a prompt of eight and eight tokens is 15 tokens' work, so about 41 s for the multiplies, where [the whole answer takes 1.0 s](../vllm-plugin.md#what-it-found-on-the-grid) today.
- **A small model is another matter.** `socpuppet.llama.tiny`, the four-layer Llama of the tests, is 0.24 million MACs a token: about 3.5 ms.

## Answers

| # | Question | Answer | How |
|---|---|---|---|
| 1 | Does HVX run, and on which core? | ✅ Yes, 128-byte vectors, int8 and floats, on v68, v73 and v81. The core started as v66, v68, v69, v73, v79 and v81. QBox refuses v71 and v75, which its QEMU has, and lets through v85, v89 and v91, which it has not. | measured |
| | And HMX, the matrix unit? | ❌ No. Its instructions decode and are sent to a separate program that is not in the source; without it QEMU warns that the coprocessor is disabled. | read; the warning, measured |
| 2 | Is there an open toolchain? | ✅ Release 23.1.6 of the open [toolchain_for_hexagon](https://github.com/quic/toolchain_for_hexagon/releases), 204 MB, unpacked with no root and no container. It has the HVX headers; its linker needs naming. ❌ It has no macOS build. | measured; macOS, read |
| 3 | How fast are the kernels? | HVX is 20 times the scalar core in int8, 9 times in floats, and 4 times on a model's one-row multiplies. numpy is 3 times HVX in int8, and from 87 to about 280 times in floats. | measured |
| 4 | What is a token? | 2.7 s for the 220M's multiplies, against 34 ms. | MACs and rates measured, the token reasoned |
| 5 | Does it fit behind the engine's contract? | 🚧 Partly. The descriptors are read as they are, and four operations work. A model's step uses 14 of the 19 standard ones, and a split model also uses the engine's atomic and its `WAIT`. [What is left](#what-is-left-to-build). | measured for the four and the count; the rest read and reasoned |
| 6 | Do interrupts work? | ✅ The doorbell's kick goes through the L2VIC and wakes the core; three rings, three interrupts. | measured |
| | Do the clocks agree? | ✅ Yes, on one host thread. Simulated time moves by the instructions the core runs, and a RISC-V CPU polling the doorbell looks the same number of times each run: 2343 with QBox's, 3249 with DBT-RISE's. October's clock that stood still is gone. ❌ With a host thread for each hardware thread there is no instruction count, simulated time follows the wall clock, and no two runs agree. | measured |
| | Several hardware threads? | Up to four ran. On one host thread they take turns, are slower than one, and take as much simulated time as one, so they model the programming and not the gain. On several host threads they are 3.4 times as fast. | measured |
| | Does it share a process with the card? | ✅ With `Platform`, SCC's router and either RISC-V CPU, QBox's or DBT-RISE. October's "QBox cannot share a program with SCC" no longer holds. | measured |
| 7 | What does it cost to build? | Six minutes with four jobs for QBox with both CPUs, 3.2 GB of build and source, and 64 MB more library than RISC-V alone. | measured |
| | How could it be delivered? | From source only. QEMU is GPL-2.0, so never in the wheel. QBox builds on macOS, but nobody has tried it there with a Hexagon, and the firmware would have to come ready built, as Zephyr's images do. | read and reasoned |
| 8 | Would Zephyr help? | Not yet. [What Zephyr and upstream QEMU have](#what-zephyr-and-upstream-qemu-have). | read |

## What was found on the way

- ⚠️ **A store to nowhere succeeds.** A multiply whose result ran past the end of the card's memory finished with `DONE`. The router said no 91,136 times, a byte at a time, and the core never heard: QEMU's Hexagon has no hook for a failed bus access, as its RISC-V has, and nor does upstream's. So a wild pointer in the engine's firmware raises nothing, unless the firmware switches the MMU on and maps only what it may touch, which was not tried. 📮 In [upstream.md](../upstream.md).
- **A crashed core does not stop the show.** With no program at all the core traps for ever, simulated time goes on (about 31 ms of waiting for each simulated millisecond), and the host's timeout sees an engine that is still `BUSY`. socpuppet's patch that charges a trap as an instruction, made for the RISC-V CPU, is in this build too.
- **The core wants two registers set that October's program left alone.** `EVB` says where the vector table is once an interrupt arrives: without it the first interrupt went to address `0x48`. `SYSCFG.V2X` asks for 128-byte vectors, and QEMU complains without it.
- **An interrupt can arrive between the look and the sleep.** The handler returns past the `wait` it interrupted, or the core would sleep through its kick.
- **Two of QBox's lists of revisions disagree**, which is why v75 cannot be had. 📮 In [upstream.md](../upstream.md).

## What is left to build

**An interpreter or a compiler?** An interpreter of descriptors, in firmware. It keeps the contract, so the lowering, the card's RISC-V firmware and the driver stay as they are, and one image serves every model. Compiling each model to Hexagon code is what Qualcomm's own stack does, and it would need a Hexagon compiler on every user's machine.

- **The operations.** `COPY`, `GATHER`, `BATCH_MATMUL`, `UNARY` (which includes the inverse square root and the sigmoid), `MEAN`, `SOFTMAX`, `REARRANGE`, `CONCATENATE`, `INTEGER`, `SELECT` and `SCATTER`, beside the three done that a step uses. 14 in all, and perhaps 600 to 900 lines of C, with an exponential of our own as there is no C library. The spike's interpreter and kernels are about 460.
- **Checking.** The stand-in refuses a step whose lengths do not match its shapes. The spike's interpreter does not look, and since a store to nowhere is silent, it would have to.
- **Other cards.** The lowering's collectives reach another card with copies and atomics alone. The core has 32-bit addresses and no notion of a peer, so it needs a small block beside it that takes a peer, an address and a length, and moves the bytes or carries out the atomic over the scale-up link, and says how that went.
- **`WAIT`** becomes a loop on a word of the card's memory, and an abort becomes an interrupt. 🎓 This is where a real core is better than the stand-in: it gives the simulation back every quantum, not only while it waits.
- **A second image.** The card's loader would fetch and check the engine's firmware as well as the CPU's, and hold the core in reset until then. A real card boots so.

## What Zephyr and upstream QEMU have

- **Zephyr** gained the Hexagon architecture and a board, `qemu_hexagon`, in [4.5](https://github.com/zephyrproject-rtos/zephyr/blob/main/doc/releases/release-notes-4.5.rst) (2026-10-28); socpuppet pins 4.4. [The board](https://docs.zephyrproject.org/latest/boards/qemu/hexagon/doc/index.html) runs Zephyr as a guest of Qualcomm's open hypervisor, H2, wants LLVM 23, and cannot boot the kernel directly; its page says nothing of HVX. [H2](https://github.com/qualcomm/hexagon-hypervisor) is BSD-3-Clause, but its page asks for Qualcomm's Hexagon SDK to build it. [Running on a real SoC's DSP](https://github.com/zephyrproject-rtos/zephyr/issues/130578) was opened as work in December. So it would add a hypervisor to a program whose whole job is one loop. Bare metal is simpler today, and this is worth another look once Zephyr runs without H2.
- **Upstream QEMU** has had Hexagon machines since 11.1, and 11.0 had none (its [`hexagon-softmmu` target](https://github.com/qemu/qemu/blob/v11.1.0/configs/targets/hexagon-softmmu.mak) says so). 11.1 documents HVX up to v73. [The development version](https://www.qemu.org/docs/master/system/target-hexagon.html) adds HVX floats and revisions to v85, and says HMX and the core's DMA are "not yet implemented". So Qualcomm's fork is still ahead for floats, and it is the one QBox builds.

## Cost

| | Lines | Notes |
|---|---|---|
| The engine as a block | 265 | C++, with the bus inside it. |
| Its firmware | 570 | 415 of C, the rest assembly, a header and a linker script. |
| The bench and the token's count | 750 | C++ and Python. |
| The builds | 120 | `build_qbox.py` and CMake. |

## Recommendation

**Build it as an optional tier from source, for the engine's firmware and not for its speed, after the other milestones of Phase 13. Keep 🎭 the stand-in as the default.** The rules it rests on are in [vision.md](../vision.md#how-choices-get-made).

1. **"Every block arrives the same way": a stand-in before the full model, and both kept.** The engine has its contract and its stand-in. The Hexagon passed behind the same descriptors and the same kind of doorbell, so it can be the full model without the host's side changing.
2. **"Real over toy", for the part that is firmware.** What it adds is what the stand-in cannot have: a second image to boot, a core to hold in reset, an interrupt to miss, a hang for the card's CPU to notice. It adds nothing to the driver's contract with the card, the channels, the error reports or the virtual functions: those are the card's RISC-V firmware, and the stand-in engine serves them as well. That is why it comes after them.
3. **"A newcomer builds it for free on a laptop."** Six minutes, 3 GB and a toolchain with no macOS build are fine for a tier and wrong for a default. The firmware's image should come ready built, so that only who changes it needs the clang.
4. **Serving a model stays the stand-in's.** At about 75 times the wait, the 220M on sixteen Hexagons is no way to see vLLM work. The tier's exit test should be the tiny Llama, answering with the stand-in's tokens.

**The first slice**, if the answer is yes: one card, the contract suite of the tensor engine run against both, the 14 operations with their checks, one hardware thread on SystemC's own host thread, IEEE floats, and the MMU on so that a wild store faults. If the MMU does not give that, the hook in QEMU is needed first. Other cards and more hardware threads come after.

**What would change this**: if the maintainer wants firmware crashes *inside* the engine before Phase 13's other work, the slice stands alone and can go first.

## Not exercised

- vLLM, or any real model's weights, on the Hexagon; the token's time is an estimate from kernels. That the tokens would be the same is likely from the size of the differences, and untested.
- The stand-in as a block on the platform: its numpy operations were timed by themselves.
- The other eleven operations a step uses, on the core; another card's memory, atomics and `WAIT`; a reset or an abort in the middle of a job.
- The MMU, the core's DMA, VTCM (the core's own fast memory), the watchdog, and an exception in the middle of a job.
- Hardware threads each on a host thread, with a RISC-V CPU beside them.
- macOS, and Arm hosts. Zephyr's board and H2 were read about and not run.
- `MATMUL` of int8 in a model: a quantized model would be about 0.3 s a token at the rate above, but would not give the CPU's tokens.

## For docs/upstream.md

📮 Two entries, added with this spike: QBox's list of Hexagon revisions, and QEMU's Hexagon not hearing of a failed bus access.

## Decisions

The maintainer decided on 2026-12-27: it is built.

- **Now, beside the rest of Phase 13**, not after it, so that several engines (M74) and a crash contained (M75) are designed with a real core in view. The milestones are M79 to M81 in [roadmap.md](../roadmap.md).
- **An optional tier for the engine's firmware**, as recommended, with 🎭 the stand-in still the default and still what serves a model. Its answers need not be the stand-in's to the bit: the arithmetic is not what the tier is for, the configuration and the software around it are. The same tokens from the tiny Llama, and tensors within a stated tolerance, are enough.
- **A neutral name.** In socpuppet's code and pages it is the DSP engine, `dsp_engine`. "Hexagon" is said only of what is someone else's: QEMU's target, the compiler, the architecture a reader must know to find either. It is no product of Qualcomm's and claims to be compatible with none.
- **Linux on x86-64 alone**, since the open compiler has no other build. No image of its firmware is published, and no job of CI builds it, until CI is next reworked.
- **QEMU is patched if it must be**: if the MMU does not make a wild store fault, the fix is a patch in `cmake/patches/` with its entry in [upstream.md](../upstream.md).
- **After the first slice, the firmware's realism comes before the fabric**: a second image booted by the card's loader, a core held in reset, a hang and a crash the card's CPU notices; then other cards.
- **Disk and build time are not a limit**; easy savings are taken where they are found.
- **A card's engines are all one kind**, chosen when the board is made.
