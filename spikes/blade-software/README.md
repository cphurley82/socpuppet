# The blade's software spike: recipes 🧪

The recipes behind [the blade's software spike](../../docs/history/blade-software-spike.md) (M49): a riscv64 root filesystem with PyTorch and vLLM for the simulated host, the same for AArch64 and x86-64 to compare, a driver that boots the host on it and times each step, and a QEMU guest finding a card served over vfio-user. A spike: nothing outside `spikes/` may depend on anything here, and none of it is built by CMake.

## What is here

| File | What it does |
|---|---|
| `rootfs.sh OUT torch\|vllm` | Ubuntu 24.04 for riscv64 (glibc 2.39), Python 3.12 from Ubuntu's ports, and PyTorch (with transformers) or vLLM from [RISE's index](https://pypi.riseproject.dev), as `OUT/tree-<kind>` and an ext4 image for the virtio disk. Nothing riscv64 runs to build it: Docker exports the base, apt in an x86 container downloads the `.deb`s, and uv unpacks the wheels for riscv64. Also fetches SmolLM2-135M into `/models/llm` |
| `upstream-tree.sh OUT arm64\|amd64` | The same for AArch64 or x86-64, with vLLM 0.35.0's own `+cpu` wheel and nothing patched, as a directory to run under QEMU's user mode |
| `guest-init` | The simulated host's init: mounts what Python needs, runs the steps that `blade.steps=` names on the kernel's command line between two marks on the console, and switches off |
| `steps/` | The steps: `python`, `torch`, `vllm`, `matmul`, `token-hf` (a first token from PyTorch and transformers) and `token-vllm` (a first token from vLLM's offline engine) |
| `vfio-user-proof.sh OUT` | The smallest proof of a QEMU host: in an Ubuntu 26.04 container, QEMU 10.2 with no KVM boots a busybox guest that finds libvfio-user's sample card, served by another process over a UNIX socket |
| `boot.py` | Boots the host with a root filesystem and times each step on the wall here and on the guest's clock there |
| `vllm-requirements.txt` | vLLM 0.32.0's requirements for riscv64: its own, less `oss-harmony`, plus `xgrammar` and `llguidance`, which its markers leave out and its code imports |
| `stubs/openai_harmony/` | 🎭 a stand-in for openai-harmony, which has no riscv64 wheel |
| `vllm-cpu-slot-mapping.patch` | the one fix to vLLM's code: its CPU stand-in for a Triton kernel takes the kernel's old arguments |

## Running it

Needs Docker, uv, `dpkg-deb` and `mke2fs` (for the ext4 image, without root), a socpuppet build with QBox for `qbox_cpu`, and the host's firmware (`fw_jump.bin`, `linux.bin`, which `socpuppet linux` fetches).

```sh
spikes/blade-software/rootfs.sh build/blade-software vllm      # about a minute, 1.8 GB image
PYTHONPATH=python uv run python spikes/blade-software/boot.py \
    --rootfs build/blade-software/rootfs-vllm.ext4 \
    --steps python,torch,vllm,token-vllm --cpu qbox_cpu --ram-mib 4096
```

Each step prints a line like `⏱️  torch  exit 0  wall 94.5 s  guest 1088.5 s  ≈ 8.50 G instr`: the guest's seconds over the hart's fixed time per instruction (100 ns on `dbt_rise_cpu`, 128 ns on `qbox_cpu`) are the instructions it ran, while it was busy.

## What is downloaded, and how big

| What | Where from | Size |
|---|---|---|
| Ubuntu 24.04's base, per architecture | Docker Hub, `ubuntu:24.04` | 30 MB |
| Python 3.12 and what it links | Ubuntu's archive and ports | 21 MB of `.deb`s |
| PyTorch 2.14 (torch root) / 2.13 (vLLM root), riscv64 | RISE's index, from its GitHub releases | 490 MB unpacked |
| vLLM 0.32.0, riscv64 | RISE's index | 31 MB wheel, 1.7 GB root in all |
| vLLM 0.35.0+cpu, aarch64 and x86-64 | vLLM's GitHub release, PyTorch's CPU index | 2.4 GB root each |
| SmolLM2-135M | Hugging Face, `HuggingFaceTB/SmolLM2-135M`, Apache-2.0 | 270 MB |
| QEMU's user mode, to try a root before booting it | Ubuntu 24.04's `qemu-user-static` (8.2), unpacked with `dpkg-deb -x` | 15 MB |

All of it lands in `build/blade-software/`, which git ignores.
