# 🐧 vLLM on Linux, driving the blade

This page is about the whole of the blade's software at work at once: vLLM, as it is, on Linux in a QEMU guest, serving a prompt from a model split across the four simulated [accelerator cards](models/accelerator-card.md), through socpuppet's [platform plugin](vllm-plugin.md), the card's [Linux driver](models/card-linux-driver.md) and the runtime, with the fabric brought up first by the fabric manager through the [scale-up switch](models/scale-up-switch.md). It says what runs where, follows one request from vLLM down to a register write and across the scale-up link, and says how the guest is made.

🎓 On a real AI server, this is the stack a request goes through: a serving program (vLLM here), a framework (PyTorch), a vendor's plugin and compiler, a runtime library, a kernel driver, the card's firmware, and the fabric between the cards. The [M49 spike](history/blade-software-spike.md) chose each layer; this page is where they meet.

## Run it

It needs a build with libvfio-user, QEMU 10.1 or later, the guest's kernel, and the vLLM guest's root disk ([setup, step 8](setup.md#8-vfio-user-optional)):

```sh
uv run tools/build_guest.py          # the guest's kernel and the card's driver, into build/guest
uv run tools/build_vllm_guest.py     # the vLLM guest's root disk, into build/vllm-guest
uv run pytest tests/python/test_vllm_in_the_guest.py -rA
```

The test boots the guest four times. Two of them serve one request, once with 🎭 the stand-in for the cards' firmware and once with their Zephyr firmware, and each time vLLM must answer M54's prompt with the tokens plain vLLM gives on this machine's CPU:

```text
🐧 vLLM in the guest on four cards, Zephyr: 'The puppet show begins' → [29889, 739, 471, 263, 1407, 4266, 1510, 29889]
'. It was a very special show.', the engine started in 161.9 s and answered in 7.1 s; the guest took 228 s on the wall;
guest: across the link card0 432 writes of 29812416 bytes, card1 432 writes of 29812416 bytes, …
```

The tokens first, and the text they spell. Then how long vLLM's engine took to start, and to answer, as it measures them in the guest, and the guest's whole run, from QEMU's start to its power-off. Last, what each card sent across the scale-up link, as the switch counted it.

## What runs where

Two programs run on this machine side by side: the simulation, which is the cards and the switch, and QEMU, which is a whole x86-64 computer with Linux on it. Everything in the guest is real software, unchanged, except socpuppet's own pieces, which are the vendor's part of the stack.

| Where | What | Whose |
|---|---|---|
| This machine | the simulation's process: four cards, each with its CPU, firmware and tensor engine, 🎭 the switch, and an `sp.VfioUserHost` in front of each, serving it to QEMU | socpuppet's |
| This machine | QEMU, its `vfio-user-pci` devices the client of each | QEMU's |
| The guest's kernel | Linux 6.18, its PCI core, DRM's compute accelerator subsystem, and `socpuppet_accel`, the card's driver | Linux's, and socpuppet's driver |
| The guest's user space | the init, a short Python program | socpuppet's |
| | the operator: the fabric manager, the cards through their driver and the switch through sysfs (`socpuppet_vllm.accel.the_fabric_up`) | socpuppet's |
| | vLLM 0.35's engine, and a worker process for each of the four ranks | vLLM's |
| | in each worker: vLLM's Llama, its weights sharded by vLLM's loader, compiled by PyTorch's `torch.compile` through socpuppet's backend, run by the runtime (`sp.Card`) through the driver | vLLM's and PyTorch's, then socpuppet's |

## A request, from vLLM to a register and across the link

```mermaid
flowchart TB
    subgraph guest["🐧 the QEMU guest: Linux"]
        direction TB
        subgraph user["user space"]
            direction TB
            api["vLLM's API: llm.generate(prompt)"]
            engine["vLLM's engine: schedules a step"]
            worker["CardWorker, rank 2 of 4<br/>(socpuppet's plugin)"]
            compiled["the model, compiled once for the card<br/>(CardBackend, torch.compile)"]
            card["the runtime: sp.Card<br/>EXECUTE: a request of 64 bytes"]
            api --> engine --> worker --> compiled --> card
        end
        subgraph kernel["the kernel"]
            direction TB
            driver["socpuppet_accel: checks the request,<br/>puts it in the ring"]
            doorbell["a write of REQUEST_TAIL:<br/>the doorbell, in BAR0"]
            driver --> doorbell
        end
        card -- "ioctl SEND on /dev/accel/accel2" --> driver
    end
    subgraph sim["the simulation's process"]
        direction TB
        host["sp.VfioUserHost: card 2's"]
        c2["card 2: its firmware fetches the request,<br/>its engine runs the program"]
        sw["🎭 the scale-up switch"]
        others["cards 0, 1 and 3"]
        host --> c2
        c2 == "an all-reduce: writes and atomics<br/>into each peer's window" ==> sw
        sw ==> others
    end
    doorbell -- "vfio-user: REGION_WRITE on a socket" --> host
    c2 -. "MSI-X: the answer is in the ring" .-> driver
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class worker,compiled,card,driver ours
    class c2,others link
    class sw standin
```

How to read it: one rank's road, top to bottom, for one token. The green boxes are socpuppet's software in the guest, everything else in the guest is vLLM's, PyTorch's or Linux's. The request leaves user space as an ioctl, leaves the guest as one register write, the doorbell, which QEMU carries over a socket to the simulation, and the card does the rest: its firmware fetches the request from the guest's memory by DMA, its engine runs the program, and each all-reduce goes card to card across the thick lines of the scale-up link, with no host in the way. The dotted line is the interrupt that tells the driver the answer is there. The other three ranks do the same at the same time, each with its own card.

Before any of it, the operator brings the fabric up, as a blade's fabric manager does at boot:

1. The init loads the driver, which binds each card as `/dev/accel/accel0` to `accel3`.
2. The operator opens every card through its driver and the switch's management function through sysfs, and `sp.FabricManager` gives the cards their accelerator IDs (0x10 to 0x13) and the switch its routes.
3. It writes the IDs down in `/run/socpuppet/fabric.json`, lets the cards go, and keeps the switch, to read its counters at the end and to mend a link with.
4. vLLM starts, told `SOCPUPPET_CARDS=accel:/run/socpuppet`. Each of its four workers opens the card of its rank through the driver, reads the IDs, compiles its share of the model into a program of 40 MB, and loads it into a buffer the driver set aside (`cma=512M` on the kernel's command line gives the driver room for four).

From there it is [vLLM on the cards](vllm-plugin.md#what-happens), through the driver where M54 went over vfio-user from this machine's Python.

## A link down, between two requests

The other two boots ask vLLM the prompt twice, and between the two take card 2's scale-up link down (`tools/vllm_guest/serve_a_prompt.py --link-down 2`), by a write to the switch's register that the operator did not make. The operator's fabric manager mends it while vLLM waits for its next request, and the second answer has the CPU's tokens as the first did, on both firmwares:

```text
fault: the switch holds port 2 down, between two requests
saw card 2's link go down, on port 2
did mark the fabric not ready
did take card 2 out of the fabric
did reset port 2, and its link trained again
did route ID 0x12 to port 2
did mark the fabric ready
```

vLLM is never told. Its workers have the cards open, and one program at a time has a card, so the operator cannot ask a card who it is: it goes by the switch alone (`fabric.let_the_cards_go()`), and takes the card to have kept its ID and its program, as a card whose link alone went down has. 🎓 NVIDIA's Fabric Manager and a serving program are separate in the same way. ⚠️ Without the mend, the second request ends with `LINK_DOWN` from a card, and vLLM's engine with it.

## The vLLM guest

The vLLM guest is the QEMU guest of [the guest's page](models/vfio-user-host.md), its kernel and the card's driver as `tools/build_guest.py` builds them, booted with a root disk of its own in place of the initramfs. The small guest's Python is Alpine's, built on musl, and PyTorch has no wheels for musl, so vLLM needs a root built on glibc. `tools/build_vllm_guest.py` makes it, with no root and no container, in about 15 s once its downloads are kept and uv's cache holds the group's packages:

| On the disk | From | Why |
|---|---|---|
| Ubuntu 24.04's base: glibc 2.39, and what a Linux userland needs | Ubuntu's own tarball of it, pinned by SHA-256 | vLLM's wheel asks for glibc 2.39 or later, and Ubuntu's base is the smallest pinned root that has it, 84 MB |
| CPython 3.13, at `/usr/local` | the standalone build uv installs for the checkout, pinned by SHA-256 | the interpreter of the checkout's own environment, so the guest runs what this machine's tests of the plugin run; it is built to be moved |
| PyTorch, vLLM and 151 more packages | the `vllm` dependency group, as `uv.lock` pins each, installed by its hash with nothing resolved | the same versions as M54's tests, file for file |
| libnuma | Ubuntu's package | vLLM's C++ for the CPU links it |
| the init, `tools/vllm_guest/init` | the repo | the guest's first program |

💡 It is an ext4 filesystem, 4.4 GB, made from a folder by `mke2fs -d`, which needs no root, and the guest mounts it **read-only** from a virtio disk. Read-only, because nothing in it changes: what vLLM and PyTorch write goes to memory (`/tmp`, `/run`, `/dev/shm`), so one disk serves every boot and the next boot starts as clean as the first. Its Python's bytecode is compiled while it is made, since a read-only root could keep none the guest compiled, and compiling vLLM's imports again in each of five processes under QEMU's translation costs minutes. The packages' files are hard links into uv's cache while it is made, so the folder it is made from costs little, and is removed after.

What is not on it comes from the checkout at boot, on two 9p shares, so it is never a stale copy:

- `program`: the program to run (`tools/vllm_guest/serve_a_prompt.py`), socpuppet's Python package and its vLLM plugin with the entry point vLLM finds it by, and the card's driver built for the kernel;
- `model`: stories42M, as [vLLM on the cards](vllm-plugin.md#the-model) fetches it.

🎓 **The init is Python.** Ubuntu's base has no shell tools for loading a module or powering a machine off, and a busybox would be a second userland in the root, so the guest's first program is a page of Python: it mounts `/proc`, `/sys` and the memory filesystems, brings the loopback network up (vLLM's processes talk to each other over it, by gloo), mounts the shares, loads the driver with `finit_module`, runs the program with the arguments the kernel's command line gives after `--`, and powers the guest off with `reboot`.

## What it found

On this machine, a 24-core x86-64, for "The puppet show begins" and eight tokens. The test takes KVM where `/dev/kvm` opens to its user (🎓 KVM is Linux's way of running a guest's instructions on the machine's own CPU), and QEMU's translation of every instruction where it does not:

| The cards' firmware | How the guest runs | Engine started (s) | Answered (s) | The guest, start to power-off (s) |
|---|---|---|---|---|
| 🎭 the stand-in | KVM | 12.9 | 7.3 | 29 |
| Zephyr | KVM | 15.0 | 8.2 | 32 |
| 🎭 the stand-in | translation | 157 to 177 | 7.2 to 7.8 | 218 to 239 |
| Zephyr | translation | 162 to 192 | 7.1 to 34.8 | 228 to 292 |

Under KVM each is one run on a quiet machine, and the two boots take about a minute. Under translation each is the range of two runs, the second with much more of the machine's other work running: on a busy machine the same run takes a minute longer.

Under translation, starting is most of it: five processes each import PyTorch and vLLM, every instruction translated, and each worker compiles its rank's model for its card and loads its 40 MB program. The tokens are plain vLLM's on the CPU, and what crossed the link is what crossed it in M54: each card 432 writes, 29.8 MB, for the eight tokens. 💡 Answering takes the same seven seconds either way: that part is the simulation's work, the cards' firmware and engines, which KVM does not touch. ⚠️ The cards' arithmetic takes no simulated time, so these are this machine's times, and say nothing of a real card's.

## What it leaves out

- **A card that is reset.** Its worker's program is gone and so is its accelerator ID, and neither side can put both back. The operator cannot give the ID, since the worker has the card open. The worker could, but the compiled model keeps the handle the card gave its program, now stale, and nothing loads the program again. What is missing: the worker enabling its card, giving it the recorded ID and loading its program again; a way for it to tell the operator, which must then route to the card; and every rank waiting until that is done.
- **A fault in the middle of a request.** A run that fails raises in its worker, and vLLM takes a worker's error as its engine's end. The ranks are separate processes, so none aborts the others' runs as the blade's one runtime does.
- **The record of the fabric does not follow the mending**: `fabric.json` is there while the switch says the fabric is not ready. Workers read it only as they load, before any request.
- **The image is not released.** It is built here, for x86-64 alone, as the small guest is.
- **The simulated RISC-V host**, the other Linux host, where the driver, the runtime and the fabric manager have the four cards answer a smaller model's prompt in one kernel with their firmware, without vLLM, whose programs are bigger than a buffer there can be: see [the card's Linux driver](models/card-linux-driver.md#on-the-simulated-risc-v-host).
- What [vLLM on the cards](vllm-plugin.md#what-it-leaves-out) leaves out: no KV cache, one request at a time, greedy sampling, a context of 32 tokens.
