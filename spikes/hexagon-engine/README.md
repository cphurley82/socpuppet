# The Hexagon engine spike 🚧

Milestone M78 is an experiment: could a Hexagon, Qualcomm's DSP (digital signal processor), be the engine inside socpuppet's accelerator card, in place of the 🎭 stand-in whose arithmetic is numpy's? The report, with the numbers and the recommendation, is [docs/history/hexagon-engine-spike.md](../../docs/history/hexagon-engine-spike.md).

⚠️ Nothing here is part of socpuppet. It is exploratory code: nothing under `src/`, `python/` or `tests/` may depend on it, it is not written test-first, and the everyday build never sees it. It runs no software of Qualcomm's but open source: QBox and its QEMU, and a build of clang.

## What is here

| Path | What |
|---|---|
| `build_qbox.py` | Builds QBox with a Hexagon in it as well as the RISC-V CPU, with socpuppet's own patches, in `build/qbox-hexagon`. |
| `firmware/` | What runs on the core: the start-up code and its interrupt handler, the interpreter of the card's tensor descriptors, and the matrix multiplies, scalar and with HVX, Hexagon's vector unit. |
| `operations.h` | The operations' numbers: the card's own, and the spike's, which name one kernel each. |
| `hexagon_engine.h`, `hexagon_engine.cpp` | The engine as one block on the card's bus: the core's hardware threads, its TLB, its interrupt controller (the L2VIC), its program memory, and the doorbell of `spikes/npu`. |
| `bench.cpp`, `bench.py` | One job at a time on socpuppet's `Platform`, timed, and held to numpy's answers. |
| `model_step.py` | What one token of a Llama asks of an engine: its steps, its multiply-accumulates, and numpy's time for them. |

## Running it

First, a clang that compiles for Hexagon, with the headers of HVX's intrinsics. The report used release 23.1.6 of the open [toolchain_for_hexagon](https://github.com/quic/toolchain_for_hexagon/releases), for Linux on x86-64: a 204 MB archive to check against the release's `SHA256SUMS` and unpack anywhere. ⚠️ It has no build for macOS.

Then, from the top of the repository, QBox (six minutes with four jobs, 3.2 GB) and the spike:

```sh
uv run spikes/hexagon-engine/build_qbox.py --jobs 4
uv run cmake --preset qbox \
  -DSOCPUPPET_QBOX_DIR=$PWD/build/qbox-hexagon/install \
  -DSOCPUPPET_BUILD_SPIKES=ON \
  -DSPIKE_HEXAGON_TOOLCHAIN=/where/it/is/x86_64-linux-gnu/bin
uv run cmake --build --preset qbox --target hexagon_engine_bench -j4
```

The kernels, three runs each, and some variations:

```sh
uv run --group spike spikes/hexagon-engine/bench.py
uv run --group spike spikes/hexagon-engine/bench.py float-hvx-ieee --threads 4 --host-threads 1
uv run --group spike spikes/hexagon-engine/bench.py float-hvx-ieee --host qbox_cpu
```

The model's step wants PyTorch, and the Python extension of the same tree:

```sh
uv run cmake --build --preset qbox --target _core -j4
OPENBLAS_NUM_THREADS=1 PYTHONPATH=python uv run --group pytorch --group spike \
  spikes/hexagon-engine/model_step.py --cards 16
```

💡 When the core goes quiet, `hexagon_engine_bench --qemu-args "-d in_asm,int"` prints each instruction as it is first met and each interrupt. ⚠️ A core that crashes before it has set `EVB`, the register that says where its vector table is, traps for ever and never answers: `--patience-ms 10` has the host give up on it after that much simulated time.
