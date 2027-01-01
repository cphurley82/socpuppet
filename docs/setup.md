# Setting up a machine for development

This page takes a fresh machine to one that builds socpuppet, passes every test, builds the firmware the tests boot, and (if you want them) has the optional extras built and ready: QBox, which puts QEMU's faster CPU in the simulation (step 5), pciem, a Linux kernel module that puts the simulated SSD on this machine's own PCIe bus (step 6), SIL Kit, a second pipe for the process bridge between simulations (step 7), and libvfio-user, which serves the simulated accelerator cards to a QEMU guest of this machine's own (step 8). It was last walked through from a bare Ubuntu 26.04 install, and every timing below comes from that run, on a 24-core Intel machine (a Core Ultra 9 285K).

🧦 Once it is done, [Building and testing](development.md) is the everyday page.

## What gets installed, and by whom

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 560, "nodeSpacing": 18, "rankSpacing": 40}}}%%
flowchart LR
    apt["apt / Homebrew"]
    uv["uv"]
    cmake["cmake --preset"]
    fw["firmware/build.py"]
    qbox["tools/build_qbox.py<br/>(tools/qbox.py: that, socpuppet with it, and Linux)"]
    pciem["tools/build_pciem.py"]
    silkit["tools/build_silkit.py"]
    vfio["tools/build_vfio_user.py"]
    guest["tools/build_guest.py"]
    docker["Docker Desktop"]
    subgraph system["the system · needs root, once"]
        s1["the C++ compiler, git, zlib, dtc,<br/>libuuid and iasl for EDK2,<br/>QBox's build packages, if you want QBox"]
    end
    subgraph home["your home · no root"]
        h1["Python 3.13, CMake, Ninja, pytest,<br/>clang-format, clang-tidy, ruff, the linters"]
    end
    subgraph build["the checkout's build/ · delete it to start over"]
        b1["build/dev/_deps<br/>SystemC, SCC, DBT-RISE, Boost and friends"]
        b2["build/firmware<br/>the Zephyr SDK, Zephyr, Zephyr's Python, OpenSBI, EDK2"]
        b3["build/qbox<br/>QBox and its QEMU"]
        b4["build/pciem · optional<br/>pciem's kernel module: this machine's Linux as the SSD's host"]
        b5["build/silkit · optional<br/>SIL Kit: the process bridge over it"]
        b6["build/vfio-user · optional<br/>libvfio-user: a QEMU guest as the cards' host"]
        b7["build/guest · optional<br/>that guest: Linux, busybox, Python and numpy"]
    end
    subgraph dd["Docker's own disk"]
        d1["the devcontainer's image: the firmware on an Intel Mac,<br/>and QBox for Linux, if wanted"]
    end
    apt --> s1
    uv --> h1
    cmake --> b1
    fw --> b2
    qbox --> b3
    pciem --> b4
    silkit --> b5
    vfio --> b6
    guest --> b7
    docker --> d1
```

How to read it: on the left, what you run; on the right, what it brings and where it puts it, grouped by where that is.

💡 Only the first row needs root, and pciem's module when it is loaded (step 6). Everything else lives in your home directory or in the checkout, so deleting `build/` takes the machine back to where it started.

💡 **clang-format and clang-tidy come from uv, not from apt or Homebrew.** `pyproject.toml` pins them as Python wheels (`uv sync` installs them), so that every machine and CI format and check the code with exactly the same versions. A clang-format of another version formats some lines differently, and the lint check would fail on code that looks right to you. You do not need a system clang at all: the build uses GCC on Linux and Apple clang on a Mac.

## 1. System packages

### Ubuntu (26.04 or 24.04)

```sh
sudo apt-get update && sudo apt-get install -y \
  build-essential git curl xz-utils zlib1g-dev device-tree-compiler uuid-dev acpica-tools flex bison bc e2fsprogs gdb \
  libslirp-dev openssh-client
```

| Package | Why |
|---|---|
| `build-essential` | GCC and make. socpuppet needs C++20, which GCC 13 (24.04) and GCC 15 (26.04) both have |
| `git`, `curl`, `xz-utils` | fetching the dependencies at configure time, and the Zephyr SDK |
| `zlib1g-dev` | the FST trace writer of SCC (SystemC-Components, the library socpuppet's bus router and tracing come from), which waveform viewers such as GTKWave open, needs it |
| `device-tree-compiler` | `dtc`, which checks the devicetrees (the files that describe a board's hardware to its firmware) socpuppet generates and compiles the one OpenSBI, the RISC-V boot firmware, is handed. The tests that need it skip without it |
| `uuid-dev`, `acpica-tools` | libuuid's header, which the `BaseTools` of EDK2, the UEFI firmware, are built with, and `iasl`, which compiles EDK2's ACPI tables, both for `firmware/build.py` |
| `flex`, `bison`, `bc`, `e2fsprogs` | what the Linux kernel's build generates its parsers and does its arithmetic with, and `mkfs.ext4`, which makes the kernel's root filesystem, all for `firmware/build.py` |
| `gdb` | debugging the simulator, and every thread's native stack in the failure of a platform test that runs out of time (a Mac's lldb does that there). The firmware's own GDB comes with the SDK of Zephyr, the small open-source operating system most of the test firmware runs on |
| `libslirp-dev`, `openssh-client` | 🐧 libslirp, QEMU's user-mode network, which plugs Linux's network card into this machine's network with no root, and `ssh` and `scp` to reach Linux over it. Optional: without them Linux boots with its card unplugged, and the tests that need them skip. 🩺 The doctor, `tools/doctor.py` (step 2), checks for them in its `cable` area |

For QBox (step 5), add its build packages now, while you have `sudo` to hand. They are the ones the devcontainer, the Docker image of a ready-made Ubuntu development machine that VS Code can open the repository in and CI builds in, has for it (`.devcontainer/Dockerfile`):

```sh
sudo apt-get install -y \
  bison flex libasio-dev libelf-dev libepoxy-dev libglib2.0-dev \
  libjpeg-turbo8-dev libpixman-1-dev libsdl2-dev libslirp-dev \
  libvirglrenderer-dev libzip-dev lld llvm meson ninja-build \
  ocl-icd-opencl-dev pkg-config python3-dev python3-pip python3-venv
```

For a QEMU guest as the accelerator cards' host (step 8), add libvfio-user's build packages, what the guest's kernel is built with, and the QEMU of this machine's own architecture (`qemu-system-arm` on an Arm machine):

```sh
sudo apt-get install -y libjson-c-dev meson ninja-build pkg-config qemu-system-x86 libelf-dev libssl-dev
```

### macOS

```sh
xcode-select --install       # Apple clang, git, make
brew install dtc acpica libslirp
```

⚠️ To build a Mac's wheel (the installable Python package) with `tools/ci.py`, which is optional, install python.org's CPython of the version in `.python-version` (the `.pkg` from [python.org/downloads/macos](https://www.python.org/downloads/macos/)): `cibuildwheel`, the tool CI builds the wheels with, builds with it, and outside of CI it will not install it for you, since it is a system-wide install that asks for your password. The doctor's `wheel` area checks for it, and `tools/ci.py` skips the wheel job, and says why, where it is missing.

For QBox (step 5), add its Homebrew packages, which are QBox's own list without the LLVM that only its tests use:

```sh
brew install asio glib jpeg-turbo libelf libslirp libzip meson ninja pixman pkgconf sdl2
```

⚠️ On an Intel Mac, `firmware/build.py` needs [Docker Desktop](https://www.docker.com/products/docker-desktop/), because the Zephyr SDK has no toolchain for one, and it builds every part there, so `acpica`, `e2fsprogs` and the other programs of the table above are of no use to that Mac: the doctor asks for Docker in their place, and in place of `curl` and `make` too. On an Apple silicon Mac the kernel builds in Docker too, and EDK2 on the Mac, with `acpica`. [development.md](development.md#firmware) has the details. QBox builds natively on a Mac with the packages above, and it can be built in the devcontainer's image instead, with Docker Desktop (step 5).

## 2. uv

[uv](https://docs.astral.sh/uv/) manages Python and every tool the repository pins. It installs into your home directory:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

It adds `~/.local/bin` to your shell's start-up files, so open a new terminal (or `source ~/.local/bin/env`) before going on. On a Mac, `brew install uv` works too.

🩺 To see what this machine still lacks, ask the doctor. It checks each area (socpuppet's build, the firmware's, EDK2's, QBox's packages, the network and Docker), marks each ✅, ❌ or, for what is optional, ⚠️, and gives the command that installs whatever is missing:

```sh
uv run python tools/doctor.py              # every area
uv run python tools/doctor.py qbox docker  # just those
```

## 3. Build socpuppet and run the tests

```sh
git clone https://github.com/cphurley82/socpuppet && cd socpuppet
uv sync                                  # Python 3.13 and the tools
uv run cmake --preset dev                # fetch and configure the dependencies, about 100 s
uv run cmake --build --preset dev        # build, about 1 minute here
uv run ctest --preset fast               # the inner loop, about 25 s (development.md has the tiers)
uv run ctest --preset dev                # every test, every boot: about 5 minutes
```

⚠️ The first configure and build take a few minutes, because SystemC, SCC, the CPU model and the parts of Boost they need are compiled from source. After that, builds are incremental.

💡 A preset is a named set of CMake or ctest settings, kept in `CMakePresets.json`: `--preset dev` is the everyday configure and build, and each `ctest` preset is one tier of the tests, from the inner loop (`fast`) to everything (`dev`). [development.md](development.md#the-loop) has the tiers.

At this point the boot tests that want firmware are skipped, and each says so. The next step gives them their firmware.

## 4. Build the firmware

```sh
uv run firmware/build.py                 # about 6 minutes the first time
```

The first run downloads the Zephyr SDK's RISC-V toolchain and its LLVM, OpenSBI, EDK2 with its submodules, Zephyr itself, and a Python for Zephyr's and EDK2's build scripts into `build/firmware` (about 4 GB on disk, half of it EDK2's sources and build), then builds every image the tests boot. Later runs take a minute or two, most of it EDK2's.

Now run the suite as CI does, where a missing image is a failure and not a skip:

```sh
SOCPUPPET_REQUIRE_FIRMWARE=1 uv run ctest --preset dev
```

✅ You should see `100% tests passed`, with nothing skipped.

## 5. QBox (optional)

🎓 [QBox](https://github.com/qualcomm/qbox) is Qualcomm's library for putting QEMU's CPUs inside a SystemC simulation. QEMU translates the guest's instructions into the host's instead of interpreting them, which makes it many times faster than socpuppet's default CPU. socpuppet has it as a second hart (RISC-V's word for one hardware thread: a CPU core, as software sees it), the `qbox_cpu` ([models/qbox-cpu.md](models/qbox-cpu.md)), for telling a bug in a hart from a bug in the firmware.

⚠️ QEMU is GPL-2.0. QBox is always built from source beside socpuppet and never goes into the wheel.

🧦 One command does all of it, on Linux or a Mac with the packages from step 1. It asks 🩺 the doctor for what is missing, builds QBox and its QEMU, builds socpuppet against them, and boots 🐧 Linux on QBox's hart at this terminal:

```sh
uv run tools/qbox.py                  # QBox, socpuppet with it, then Linux's prompt: 6 to 15 minutes the first time
```

💡 From a fresh clone on a 24-core Linux machine it took 5½ minutes to Linux's prompt, and 5.7 GB under `build/`; a laptop takes longer, the Macs' times are below. Type at Linux's shell as at any other; `poweroff` or Ctrl-] ends it. Run it again and QBox is not built again, only socpuppet's build checked, so Linux prompts within a minute. It needs no firmware built: Linux's images are fetched the first time, as in [linux.md](linux.md). If QBox's pin or its patches change later, `uv run tools/build_qbox.py` brings it up to date, building only what changed.

The same, step by step, with the whole suite on QBox's hart after it:

```sh
uv run tools/build_qbox.py            # QBox and its QEMU, into build/qbox/install: about 5 to 10 minutes
uv run cmake --preset qbox            # socpuppet linked with it, in build/qbox-dev
uv run cmake --build --preset qbox
SOCPUPPET_REQUIRE_FIRMWARE=1 uv run ctest --preset qbox
```

💡 `uv run` is there to put uv's CMake on the path for the tool. QBox's tree is about 3 GB, in `build/qbox`. The `qbox` test preset runs everything with the hart's tests on QBox's CPU (`SOCPUPPET_CPU=qbox_cpu`).

✅ You should see `100% tests passed`, with QBox's fates among the skipped: a fate is a test skipped on QBox because its CPU does something differently, and each says why ([models/qbox-cpu.md](models/qbox-cpu.md)).

⚠️ The Python extension (the compiled module the `socpuppet` package imports, `_core`) is copied into `python/socpuppet/` by whichever tree built last, so after building `qbox` the Python tests run against QBox's build until `dev` is built again.

💡 The native build on a Mac takes four patches of socpuppet's to QBox and QEMU ([upstream.md](upstream.md)), and it works on both kinds of Mac, Intel and Apple silicon. On an Apple silicon MacBook Air (M4, macOS 26) QBox took 5½ minutes, socpuppet 2 and the suite 1; on an Intel 2019 Mac Pro, 9 minutes for QBox and 4 for the suite. CI builds it natively on an Apple silicon runner and on an Intel one too.

On a Mac the same four commands can also run in the devcontainer's image, which is Linux with GCC, as CI builds, and has QBox's packages already. `tools/devcontainer.py` goes in front of each:

```sh
tools/devcontainer.py uv run tools/build_qbox.py     # about 7 minutes on an M4 Air, 10 on a 2019 Mac Pro
tools/devcontainer.py uv run cmake --preset qbox
tools/devcontainer.py uv run cmake --build --preset qbox
SOCPUPPET_REQUIRE_FIRMWARE=1 tools/devcontainer.py uv run ctest --preset qbox
```

💡 What these build is socpuppet and QBox for Linux, run in a container on the Mac. The tool builds the image the first time and keeps QBox's two trees on Docker volumes named for the image's Ubuntu (`socpuppet-qbox-ubuntu-26.04` and `socpuppet-qbox-dev-ubuntu-26.04`), because a compiler reading the Mac's files through Docker is ten times slower. In the container the volumes sit where `build/qbox` and `build/qbox-dev` are, in front of whatever the Mac has there, so a native build and this one do not disturb each other. `docker volume rm socpuppet-qbox-ubuntu-26.04 socpuppet-qbox-dev-ubuntu-26.04` is how to start this one again. The Linux extension it builds sits in `python/socpuppet/` beside the Mac's, under a name of its own, so neither build disturbs the other. [development.md](development.md#qbox-the-second-hart) says more.

### The DSP core (optional)

🎓 An AI accelerator card does its arithmetic in engines, and an engine is often a **DSP**: a small processor made for long rows of numbers, with firmware of its own. QEMU has a model of one, and QBox can be built with it beside the RISC-V CPU. It is the `dsp_core` ([models/dsp-core.md](models/dsp-core.md)), and the `dsp_engine` is that core with firmware of socpuppet's in it ([models/dsp-engine.md](models/dsp-engine.md)). 🐧 It is for Linux on x86-64 alone, since its compiler is, and it is separate from everything else: without it nothing is missing but the DSP and its tests.

It needs QBox's packages from step 1, and `curl`, `tar` and `zstd` to fetch and unpack the compiler:

```sh
sudo apt-get install -y curl tar zstd
uv run tools/build_qbox.py --dsp      # QBox, its RISC-V CPU and the DSP, into build/qbox/install
uv run tools/dsp_toolchain.py         # the DSP's compiler, 499 MB, into build/dsp-toolchain
uv run cmake --preset qbox            # says "QBox has the DSP core"
uv run cmake --build --preset qbox
uv run ctest --preset qbox -R Dsp     # the core's tests, in seconds
uv run pytest tests/python/test_dsp_engine.py   # and the engine's
```

💡 On four cores of a 24-core Linux machine the first took 8½ minutes, about 3 of them downloads, and 3.2 GB. It goes where the QBox without the DSP goes. To add the DSP to a QBox built already, run `uv run python tools/cleanup.py repair` first, which puts QBox's checkout back as it came, for the patches to go in again. From then on `tools/build_qbox.py` keeps the DSP, asked or not.

🩺 `uv run tools/doctor.py dsp` says which of these is missing. A build with the core and no compiler has the `dsp_core` and the `dsp_engine`, with no firmware for either, and skips their tests, and says so. A compiler kept elsewhere is named with `-DSOCPUPPET_DSP_TOOLCHAIN_DIR=`.

## 6. pciem (optional)

🐧 [pciem](https://github.com/cakehonolulu/pciem) is a Linux kernel module that lets a program be a PCIe device on this machine's own bus. With it, this machine's Linux is the host of the puppet's SSD, the simulated drive: its own `nvme` driver binds the drive, `lsblk` lists it, and `mkfs.ext4` and `mount` use it, while the drive runs in the simulation ([models/pciem-host.md](models/pciem-host.md)). It is Linux's alone, for a kernel of 6.6 or later.

⚠️ pciem is GPL-2.0-only. Like QBox, it is built from source beside socpuppet and never goes into the wheel.

Building it needs the running kernel's headers and no root:

```sh
sudo apt install linux-headers-$(uname -r)
uv run tools/build_pciem.py           # pciem at its pin, its module into build/pciem/kernel/pciem.ko
uv run cmake --preset pciem           # socpuppet with sp.PciemHost, in build/pciem-dev
uv run cmake --build --preset pciem
```

Loading it needs root, and memory the kernel leaves alone, which needs a reboot. On x86, set aside 64 MiB at 256 MiB, inside the RAM below 1 GiB (`/sys/firmware/memmap` says where yours is), in a file of its own so that it is easy to take out. The three backslashes become one in `grub.cfg`, which GRUB turns into the `$` the kernel wants:

```sh
echo 'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT memmap=64M\\\$0x10000000"' | sudo tee /etc/default/grub.d/pciem.cfg
sudo update-grub
sudo reboot
# and after it, and after every reboot
sudo insmod build/pciem/kernel/pciem.ko pciem_phys_region=0x10000000:0x4000000
```

`sudo rm /etc/default/grub.d/pciem.cfg && sudo update-grub` and a reboot take it out again. ⚠️ Secure Boot refuses a module nobody has signed; switch it off, or sign the module yourself.

💡 To try it without the reboot, a QEMU guest of this machine's own runs the tests with pciem loaded, as CI does every night ([development.md](development.md#pciem-a-real-host)).

💡 pciem makes `/dev/pciem` open to every user, so the drive's program needs no root. If `ls -l /dev/pciem` says otherwise on your machine, a udev rule gives it back: `echo 'KERNEL=="pciem", MODE="0666"' | sudo tee /etc/udev/rules.d/70-pciem.rules`, then load the module again.

What the host does to the drive does need root: binding and unbinding Linux's driver, reading the drive's registers through `/sys`, `mkfs.ext4` and `mount`. The tests run each of those with `sudo -n`, which never asks, so they run where the user is root or sudo asks no password. The simplest is to run them as root:

```sh
sudo PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider \
    tests/python/test_pciem_contract.py tests/python/test_this_machines_linux_mounts_the_ssd.py tests/python/test_drive_command.py -v -rs
```

💡 sudo leaves `uv` behind, so the venv's Python runs pytest itself, and the two settings keep root from leaving files of its own in the checkout. ⚠️ A line in `/etc/sudoers.d/` that lets your user run anything as root without a password works too, and lets every program you run do the same; keep it to a machine that is only for this.

Check it with the doctor, which says what is missing and how to fix it:

```sh
uv run python tools/doctor.py pciem
```

✅ You should see each of pciem's needs met. Without them the tests that need pciem are skipped, each saying why, so a machine without pciem passes everything else.

⚠️ The Python extension is copied into `python/socpuppet/` by whichever tree built last, as with QBox: build `pciem` again after building `dev`, before the tests that need it.

Then put a drive on the bus yourself, and look at it from a second terminal:

```sh
PYTHONPATH=python uv run python -m socpuppet drive    # the SSD with its Zephyr firmware; --firmware behavioral for the stand-in
lsblk                                                  # a new 64 MiB NVMe drive
```

## 7. SIL Kit (optional)

🎓 A **process bridge** joins two SoCs that run in two processes, each with a SystemC kernel of its own ([models/process-bridge.md](models/process-bridge.md)), and a **pipe** carries its messages. The everyday pipe is a local socket, and needs nothing. [SIL Kit](https://github.com/vectorgrp/sil-kit) is Vector's open middleware for simulators that talk to each other, and the bridge's second pipe: a **registry**, a small program, introduces the processes to each other, and they then talk directly, on one machine or across a network. It is what joins processes on two machines.

⚠️ SIL Kit is MIT-licensed, a shared library of its own, and not part of the wheel: it is built from source beside socpuppet, with no root and nothing to install but the compiler from step 1. It is pinned to release 5.0.8.

```sh
uv run tools/build_silkit.py          # SIL Kit at its pin, into build/silkit/install: about 2 minutes
uv run cmake --preset silkit          # socpuppet with SIL Kit's pipe, in build/silkit-dev
uv run cmake --build --preset silkit
SOCPUPPET_REQUIRE_FIRMWARE=1 uv run ctest --preset silkit
```

🧵 With it, `sp.run_on_cores(..., pipe="silkit")` carries a placed board's bridges over SIL Kit, starting a registry for the run and stopping it at the end ([placement.md](placement.md#over-sil-kit)), and `other_machines=` places a board across machines ([placement.md](placement.md#across-machines)). A machine that holds part of a board needs this step too, with the same socpuppet: its setup is this page's, steps 1 to 3 and this one.

It builds and runs on macOS too: SIL Kit's build and the process bridge's tests over it pass on an Intel Mac Pro (macOS 26), and a Mac has held either half of the blade.

💡 Its build takes about 230 MB under `build/silkit`, and the install 14 MB, of which the library is 7 MB stripped. The doctor checks what its build needs (`uv run python tools/doctor.py silkit`). A build without it skips the process bridge's tests over SIL Kit, saying so, and refuses `pipe="silkit"` with an error that says how to build it.

⚠️ The Python extension is copied into `python/socpuppet/` by whichever tree built last, as with QBox: build `silkit` again after building `dev`, before the tests that need it.

## 8. vfio-user (optional)

🐧 [libvfio-user](https://github.com/nutanix/libvfio-user) lets a program be a PCI device for a QEMU virtual machine, which reaches it over a UNIX socket by the vfio-user protocol. With it, a QEMU guest of this machine's own architecture is the host of the puppet's accelerator cards: Linux in the guest finds each card on its PCI bus, while the cards run in the simulation. It needs no root and no kernel module, where pciem needs both, and QEMU 10.1 or later, whose `vfio-user-pci` is the client. Linux's alone: the library is built on Linux's VFIO headers and eventfds.

libvfio-user is BSD-3-Clause. It is built from source, as a static library, with the system's json-c (`libjson-c-dev`, step 1):

```sh
uv run tools/build_vfio_user.py       # libvfio-user at its pin, into build/vfio-user/install
uv run cmake --preset vfio-user       # socpuppet with libvfio-user, in build/vfio-user-dev
uv run cmake --build --preset vfio-user
uv run tools/build_guest.py           # the guest QEMU boots, into build/guest
uv run python tools/doctor.py vfio-user
```

🚧 The guest is Linux, at the firmware's pin, with Alpine's busybox and Python 3.14 (and the three libraries Python needs, musl, libffi and zlib), numpy from PyPI's own wheel for musl (which brings OpenBLAS with it, so it adds one pin and no more of Alpine's packages), and the card's Linux driver ([models/card-linux-driver.md](models/card-linux-driver.md)), built here by a recipe of the repo's: there is no released image of it yet. It is built for x86_64 alone so far. It is a kernel of 15 MB and a root of 76 MB (numpy is 50 of them), and the first build takes a minute or two on a 24-core machine, after downloads of about 180 MB; a second fetches nothing and takes seconds. [models/vfio-user-host.md](models/vfio-user-host.md) says what the host does with it.

💡 For the card's driver on the simulated RISC-V host as well, with the firmware built from source (step 4), `uv run tools/build_host_driver.py --firmware build/firmware` builds it against the firmware's Linux, with Alpine's Python and numpy for riscv64, compiled to bytecode by a Python 3.14 that uv finds or fetches, into `build/host-driver` (seconds, after a download of about 20 MB). [The driver's page](models/card-linux-driver.md#on-the-simulated-risc-v-host) says what runs on it.

✅ You should see the area's needs met. Without them the tests that need libvfio-user or QEMU are skipped, each saying why. 💡 The library's build alone is an area of its own, `uv run python tools/doctor.py libvfio-user`: it is all the coverage jobs need ([development.md](development.md#coverage)), whose tests are QEMU's client themselves and boot no guest.

⚠️ The Python extension is copied into `python/socpuppet/` by whichever tree built last, as with QBox and pciem: build `vfio-user` again after building `dev`, before the tests that need it.

## 9. PyTorch (optional)

🧵 PyTorch lets a model of its own run on the puppet's accelerator cards: `socpuppet.torch_backend` is a backend for `torch.compile` that turns the model into programs for the cards. It comes with what loads a language model from Hugging Face's Hub (transformers, tokenizers, safetensors and the Hub's client), as a dependency group of the project's own, never installed unless asked for and never a requirement of the wheel:

```sh
uv sync --group pytorch       # PyTorch's CPU wheels, about 1 GB installed
```

PyTorch comes from its own index of CPU wheels, `download.pytorch.org/whl/cpu`, since PyPI's for Linux brings CUDA's libraries, gigabytes of them, which a simulated card has no use for. Every package of the group is pinned. PyTorch is BSD-3-Clause, and transformers and the rest Apache-2.0.

✅ The tests of the backend run once it is there, and without it each is skipped, saying so. Those that run SmolLM2-135M on the cards fetch it from the Hub into `build/models/` the first time, 270 MB. ⚠️ A plain `uv sync` takes the group away again; `uv run` leaves it. How to use it is [PyTorch on the cards](torch-backend.md).

🧵 vLLM, the server of language models, is a second group of its own, on Linux alone, for socpuppet's platform plugin, which serves a model from the cards through vLLM. The group holds the PyTorch group, since vLLM's build for the CPU pins the very PyTorch that group pins, so one environment holds both:

```sh
uv sync --group vllm          # vLLM and Triton for the CPU, with PyTorch: about 3.5 GB installed
```

vLLM publishes its builds for the CPU on GitHub rather than PyPI, so the group names the wheel by its address, for x86-64 and Arm, which pins it as surely as a version does. The packages vLLM brings that are built against PyTorch (torchvision, torchaudio, torchcodec) come from PyTorch's index of CPU wheels too. vLLM is Apache-2.0 and Triton MIT. The group installs socpuppet's plugin for vLLM too, from `plugins/vllm/`, editable ([vLLM on the cards](vllm-plugin.md)). ⚠️ A plain `uv sync` takes this group away too, and `uv sync --group pytorch` takes vLLM away and keeps PyTorch.

✅ The tests of the plugin run once it is there, and without it each is skipped, saying so. Those that serve stories42M fetch it from the Hub into `build/models/` the first time, 167 MB, with llama2.c's tokenizer from GitHub, and those that serve from a grid fetch smol_llama-220M-GQA, 436 MB, Apache-2.0. ⚠️ stories42M is MIT, and its tokenizer is Llama 2's, Meta's, as llama2.c's repository carries it.

💡 Some of them ask plain vLLM, on this machine's CPU, for the answer the cards must give. Triton compiles its kernels the first time, about 5 s of it on a 24-core machine, and the tests have it keep them in `build/triton-cache`, 12 MB, where a run of yours would use `~/.triton/cache`. ⚠️ That one is shared by every checkout, and vLLM stops with an error once the checkout that compiled the kernels in it is deleted (`libsleef.so.3: cannot open shared object file`). If you run vLLM from several, set `TRITON_CACHE_DIR` for each ([upstream.md](upstream.md#triton)).

🐧 For vLLM on Linux in the QEMU guest as well, with step 8's guest built, the vLLM guest has a root disk of its own, with glibc, Python, PyTorch and vLLM at the versions `uv.lock` pins:

```sh
uv run tools/build_vllm_guest.py   # the vLLM guest's root disk, into build/vllm-guest
```

It needs `dpkg-deb` and `mke2fs` (`sudo apt install dpkg e2fsprogs`, on Ubuntu already there) and no root. It downloads about 63 MB of Ubuntu's and Python's the first time, and takes the group's packages from uv's cache, which `uv sync --group vllm` has filled (or, if it has not, downloads them as that would): about 15 s on a 24-core machine once both are there. The disk is 4.4 GB. [vLLM on Linux, driving the blade](vllm-in-the-guest.md) says what is on it and why.

## 10. Before your first push

CI runs two checks that `ctest` does not, on Linux on every push and on a Mac every night. Run them once now to be sure the toolchain is complete:

```sh
uv run cmake --build --preset dev --target tidy            # clang-tidy, about 1 minute here
uv run cmake --build --preset dev --target check_headers   # each header compiles alone
```

✅ Both finish without an error. [development.md](development.md#before-you-push) says what each catches.

To run CI's jobs here, the way CI runs them, there is one command. It runs what CI runs every night, takes the better part of an hour the first time, and says how far it has got as it goes ([development.md](development.md#running-cis-jobs-here)):

```sh
uv run python tools/ci.py               # add --docker for the wheels and the devcontainer on both Ubuntus
uv run python tools/ci.py --quick       # just what a push runs, before you push
```

## When something goes wrong

- **Something seems to be missing**: `uv run python tools/doctor.py` says what, and how to install it. `tools/ci.py` asks it the same before every run.
- **`uv: command not found`** after installing it: the shell was started before the installer changed its start-up files. Open a new terminal, or `source ~/.local/bin/env`.
- **CMake cannot find a C++ compiler**: the compiler from step 1 is missing. On Ubuntu, `build-essential`; on a Mac, `xcode-select --install`.
- **A test fails after a `git pull` that changed `cmake/patches/`**: the build tree still holds the dependency patched the old way. Delete `build/dev/_deps/<dependency>-*` and configure again ([development.md](development.md#dependencies)).
- **QBox's configure stops at `Unknown CMake command "CPMUsePackageLock"`**: QBox's configure downloads `CPM.cmake` from GitHub every time, and it carries on with an empty file when the download fails. Check the network (`uv run python tools/doctor.py network`) and run it again.
- **QBox's build stops at a missing header or `pkg-config` package**: one of QBox's packages from step 1 is missing. `tools/build_qbox.py` checks for most of them before it starts, and names what is missing for apt and for Homebrew. Past that the log is in the terminal, and on Ubuntu the package is usually the header's name with `-dev` on the end.
