# How socpuppet got here 🧦

The story of how the platform was built, for anyone who wants it. What is on stage today is in [architecture.md](../architecture.md), what comes next in [roadmap.md](../roadmap.md), and why in [vision.md](../vision.md); nothing here is needed to use socpuppet. It is kept because a decision is easier to revisit when its reason is written down, and because the mistakes were the expensive part of the lesson.

- [decisions.md](decisions.md): every decision that settled how socpuppet is built, dated, with its reason and where the reasoning lives. Newest first.
- [lessons.md](lessons.md): what building it taught, by topic. The gotchas a contributor wants to know before touching that area.
- [founding-brief.md](founding-brief.md): the brief the project started from on 2026-10-03, kept as it was written.
- The spike reports, below. A **spike** is a short, time-boxed experiment that answers a design question by trying it; its code is thrown away once the answer is rebuilt test-first, and the report names the last commit that held it.

| Spike | For | Run | The question | The answer |
|---|---|---|---|---|
| [iss-spike.md](iss-spike.md) | M1 | 2026-10-03 to 04 | Which CPU model goes in the CPU slot? | DBT-RISE-RISCV, with QBox (QEMU's CPUs as SystemC models) optional and from source |
| [pcie-spike.md](pcie-spike.md) | M2 | 2026-10-05 | Borrow the PCIe endpoint of VCML, an open-source SystemC modelling library, or write our own? | Our own; VCML stays out of the build |
| [gdb-spike.md](gdb-spike.md) | M8 | 2026-10-10 | Can each of three CPUs have a debugger at once? | Yes, by three patches; a stopped CPU stops the world, by design |
| [npu-spike.md](npu-spike.md) | M12 | 2026-10-10 | A Hexagon from QBox, or a behavioral NPU (neural processing unit, an AI accelerator) of our own? | 🎭 A behavioral NPU of ours, its arithmetic in Python |
| [aia-spike.md](aia-spike.md) | M13 | 2026-10-10 | Does Zephyr build for an IMSIC (RISC-V's interrupt controller for messages) and no PLIC (the classic one for wires)? | Yes, with glue the module supplies |
| [boot-spike.md](boot-spike.md) | M14 | 2026-10-11 | Four questions before a CPU boots from flash | All four answered; no change of scope |
| [twister-spike.md](twister-spike.md) | M21 | 2026-10-11 | Can Zephyr's test runner run Zephyr's own tests on the puppet? | Yes; it became `socpuppet run` and [twister.md](../twister.md) |
| [speed-spike.md](speed-spike.md) | M26 | 2026-10-13 | Where to do the Linux work, and which CPU ships? | The interpreter ships, unchanged; QBox became the second hart (CPU core) |
| [virtio-spike.md](virtio-spike.md) | M25 | 2026-10-16 to 17 | What does it take to boot Linux on virtio's cast? | The virtio road to Linux first, on the host as it is |
| [real-host-spike.md](real-host-spike.md) | M30 | 2026-10-22 | Can this machine's own Linux mount the puppet's SSD, through pciem (a Linux kernel module that lets a program be a PCIe device)? | Yes, all three drives; build M31 as planned, with corrections |
| [blade-spike.md](blade-spike.md) | M40 | 2026-12-17 | How does a transaction cross between two processes' SystemC kernels, what carries it, and does a process for each SoC pay? | 🧦 A bridge of ours on a local socket, shared memory for RAM; it pays only with about a millisecond of work between crossings |
| [blade-software-spike.md](blade-software-spike.md) | M49 | 2026-12-17 | Where can vLLM (an open inference server) run as the blade's host, how does a card plug into it, and which software does the blade need, layer by layer? | On a QEMU guest joined to the cards by vfio-user, as it is; on the simulated RISC-V host with four small changes, in 54 minutes; a platform plugin with a compiler, as PCIe inference cards do; nine layers, beside NVIDIA's, Qualcomm's and Modular's. Accepted |
| [hexagon-engine-spike.md](hexagon-engine-spike.md) | M78 | 2026-12-27 | Could QBox's Hexagon (Qualcomm's DSP, as QEMU models it) be the accelerator card's engine? | It runs the card's descriptors on its vector unit, about 75 times slower than the stand-in. Recommended as an optional tier from source, for the engine's firmware; decided: built, as the DSP engine (M79 to M81) |

Four spikes still have code in the tree. Three are behind the `spike` CMake preset: `spikes/npu`, which M19 keeps until it has rebuilt what the decision kept, `spikes/speed`, which stays so that every later change to the core can be timed against its results ([development.md](../development.md#spikes)), and `spikes/blade`, which M42 keeps until it has rebuilt the bridge. `spikes/hexagon-engine` is built in the `qbox` preset's tree, with a QBox that has a Hexagon, and stays until M78 is decided. `spikes/blade-software` holds recipes, outside CMake, for the blade's software spike.
