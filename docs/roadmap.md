# The roadmap 🧦

Where socpuppet is going, in phases and milestones, and where it is now. [vision.md](vision.md) is the compass this page is read by: it says why anything here is built and the rules that order it. How it got here is in [history/](history/README.md): the decisions, the lessons and the spike reports. The step-by-step of a finished milestone is in its commits.

## Where we are

Phases 1 to 5 are done, and Phase 6 all but M19, the AI processor, and M17, Ethernet, which waits until Linux asks for a card. **Phase 8, the first release, is under way**: socpuppet is useful enough to put in strangers' hands, and the release gate in [vision.md](vision.md#the-release-gate) says what that takes. M32, M33, M35 and M36 are done: an installed wheel boots Zephyr and Linux with nothing built, fetching each image the first time it is asked for ([boot-your-firmware.md](boot-your-firmware.md)); one command on a bare checkout ends with Linux's prompt on QBox's hart ([models/qbox-cpu.md](models/qbox-cpu.md)); and the docs read as a stranger reads them, with lint holding them to it, a front door, and 🌱 a first show that needs nothing but Python ([first-show.md](first-show.md)); and 🧦 socpuppet 0.0.1 is out, from `pip install socpuppet` on Linux and macOS and from its 🍺 Homebrew tap on a Mac, each release built, tested and published from its tag ([development.md](development.md#the-release)). **M37, the container, is next**, then M34, the labs. Phase 9, the memory, follows them, and M19 comes after both. **Phase 10, the blade, is planned**: a host and several AI accelerator SoCs in one server, each SoC a process of its own so that they run on this machine's cores side by side. Its spike, M40, touches nothing outside `spikes/` and runs beside the release's work.

A milestone is done when its exit test passes in CI. The table is in the order the milestones are done; the numbers are the order they were planned in, and a milestone keeps its number when it moves, so that nothing written about it changes its meaning.

| # | Milestone | Needs | Exit test | Status |
|---|---|---|---|---|
| M0 | Scaffold and stand-in infrastructure | none | a Python script, standing in for the CPU, reads and writes memory through the stand-in link (`tests/python/test_scripted_bus_master_across_the_dies.py`) | ✅ |
| M1 | ISS spike, a decision gate | M0 | a report, and the chosen CPU boots Zephyr's `hello_world` ([history/iss-spike.md](history/iss-spike.md)) | ✅ |
| M2 | PCIe and the behavioral NVMe, no CPUs | M0 | a Python host finds the drive over PCIe, runs Identify, reads and writes blocks (`test_nvme_over_pcie.py`) | ✅ |
| M3 | The host boots standalone | M1, M2 | Zephyr's `hello_world` and `synchronization` on `socpuppet_host`; Zephyr's disk test against the behavioral NVMe (`test_zephyr_on_the_host_board.py`, `test_zephyr_disk_on_the_host.py`) | ✅ |
| M4 | The SSD boots standalone | M2, M3's CPU kit | M2's host tests and the NVMe contract pass against the SSD's Zephyr firmware (`test_ssd_with_its_own_firmware.py` and siblings) | ✅ |
| M5 | The IO manager boots standalone | M0, M3's CPU kit | the manager's firmware trains the link and releases the host's reset (`test_link_training.py`, `test_io_manager_lets_the_compute_die_go.py`) | ✅ |
| M6 | Host firmware and SSD firmware together | M3, M4 | Zephyr's disk test on the host against the Zephyr SSD, neither image changed (`test_host_and_ssd_firmware_together.py`) | ✅ |
| M7 | The chiplet split | M5a, M6 | M6's test across the real die-to-die link; the trace shows every command, DMA and interrupt crossing it (`test_host_across_the_real_link.py`) | ✅ |
| M8 | The full bootchain, three firmwares | M5b, M7 | boot order across three consoles, then end-to-end data integrity, with a debugger on each CPU (`test_full_bootchain.py`, `test_gdb.py`) | ✅ |
| M12 | AI processor spike, a decision gate | M8 | a report; each candidate takes one matrix multiply from a descriptor and interrupts ([history/npu-spike.md](history/npu-spike.md)) | ✅ |
| M13 | AIA: interrupts as messages | M8 | the disk test with every interrupt a message to the IMSIC; Zephyr's shell on a console whose interrupt comes through the APLIC; no PLIC in the host's devicetree (`test_zephyr_shell.py`) | ✅ |
| M14 | Boot ROM, flash, system controller, watchdog | M8 | the three firmwares boot from flash with nothing loaded into RAM; a bad image is refused on the console; an unfed watchdog resets its CPU (`test_rom_boot.py`) | ✅ |
| M21 | Twister and ztest: Zephyr's own tests on the puppet | M14 | Zephyr's suites pass on all three boards under twister in CI, and a ztest suite of ours for each driver ([twister.md](twister.md)) | ✅ |
| M22 | The hart Linux needs | M13 | bare-metal programs run with paging on, in user mode, take a supervisor's interrupt, use the counters, floating point and atomics, and trap where OpenSBI can catch them (`tests/cpp/platform/cpu_test.cpp`) | ✅ |
| M26 | The fast hart, a spike | M22 | a report: the hart timed on every CPU that builds here, and which one ships ([history/speed-spike.md](history/speed-spike.md)) | ✅ |
| M27 | QBox, the second hart | M26 | the bus-master contract, the hart's suite and the Python boots pass on QEMU's CPU, built from source, in CI (`ctest --preset qbox`) | ✅ |
| M23 | OpenSBI boots | M14, M22 | OpenSBI's banner and its test payload on the console, from the ROM and the quick way, on a devicetree in Linux's dialect from `host()` (`test_opensbi_boots.py`) | ✅ |
| M28 | UEFI boots | M23 | the UEFI shell's prompt, with paging on and the timer ticking in supervisor mode, on both harts; Python types `ver` and `memmap` and resets it (`test_uefi_boots.py`) | ✅ |
| M25 | Virtio spike | M23, M28 | five stand-ins behind `virtio-mmio`, driven first by Python and then by Zephyr's and UEFI's own drivers; a report ([history/virtio-spike.md](history/virtio-spike.md)) | ✅ |
| M20 | Linux boots | M23, M25 | a shell prompt on the virtio console, on both harts; Python types `uname -a` and reads the answer; every virtio device under Linux's driver; through UEFI from a server's disk, every night (`test_linux_boots.py`, [linux.md](linux.md)) | ✅ |
| M24 | A root filesystem on the drive | M8, M20 | Linux's own NVMe driver mounts its root on the Zephyr SSD across the link; a file written from Linux is read back by Python, from the SSD's NAND; through UEFI's own NVMe driver, every night (`test_linux_root_on_the_drive.py`, [linux.md](linux.md)) | ✅ |
| M30 | The real-host spike, a decision gate | M4, M8 | a report, and this machine's `lsblk` lists the behavioral drive, then the SSD with its Zephyr firmware, through pciem ([history/real-host-spike.md](history/real-host-spike.md)) | ✅ |
| M31 | A real host: Linux on this machine mounts the drive | M30 | on a prepared Linux machine, the SSD with its Zephyr firmware is a new NVMe drive in `lsblk`; `mkfs.ext4`, mount, a file written, unmount; Python reads the file back from the NAND; nightly, in a QEMU guest on GitHub's runner (`test_this_machines_linux_mounts_the_ssd.py`, [models/pciem-host.md](models/pciem-host.md)) | ✅ |
| M29 | A cable to this machine, and ssh | M20, M31 | Linux boots with its network card bridged to this machine's network, with no root needed; `ssh` from this machine answers `uname -a`, on both harts; a file sent by `scp` is read back at the console (`test_ssh_over_the_cable.py`, [models/ethernet-cable.md](models/ethernet-cable.md)) | ✅ |
| M17 | Ethernet | M13, M20, M29 | Zephyr's `echo_server` answers a datagram Python sends; Linux answers Python's `ping`; the capture opens in Wireshark | deferred 2026-10-27 |
| M15 | IOMMU | M24 | the disk test through a device context the firmware programmed, untranslated and through page tables; DMA to an unmapped page is a fault record and an interrupt; then the root on the drive in a context Linux's own IOMMU driver programmed (`test_iommu.py`, [models/iommu.md](models/iommu.md)) | ✅ |
| M18 | The small essentials: GPIO, SPI, I2C, RTC | M13, M20 | Zephyr's sample or test for each, with Python at the far end of the pins; the boot flash and the RTC under Linux's drivers (`test_zephyr_peripheral_samples.py`, `test_linux_boot_flash.py`, `test_linux_rtc.py`, [models/spi-flash.md](models/spi-flash.md)) | ✅ |
| M32 | Images fetched on first use | M14, M20 | the wheel alone, with no checkout, fetches the images and boots Zephyr's `hello_world` and Linux to its prompt, in CI (`test_fetched_images.py`, [boot-your-firmware.md](boot-your-firmware.md)) | ✅ |
| M33 | QBox in one command | M27 | one command on a bare checkout ends with Linux at a prompt on QBox's hart, on Linux and macOS, in CI (`tools/qbox.py`, the nightly `qbox-one-command`) | ✅ |
| M35 | The docs, read by a stranger | M32, M33 | no machine's or person's name outside the licence and `pyproject.toml`, and no date on a page outside the record, under lint (`tools/stranger.py`); every link resolves, under lint; a stranger reaches a boot from the front door: every program on the README and 🌱 [first-show.md](first-show.md) runs as pasted and prints what the page shows (`test_front_door.py`) | ✅ |
| M36 | The release: PyPI and the tap | M32, M35 | the release gate in [vision.md](vision.md#the-release-gate): the README's first show from `pip install socpuppet` on Linux and macOS and from the tap on a Mac, each release built, tested and published from its tag (`release.yml`'s `installed` and `tap-installed`) | ✅ |
| M37 | The container | M33, M36 | the release's image opens as a devcontainer in VS Code and in a Codespace, and `docker run` of it boots Linux on both harts with nothing fetched or built, in CI | |
| M34 | Labs in twenty-minute sketches | M36, M37 | every lab states a measured length under twenty minutes and its Python steps run under ctest; the 🌱 first-rung lab needs nothing but one of the release's channels | |
| M38 | The memory spike, a decision gate | M14, M5 | a report (`history/memory-spike.md`): which controller, who brings it up, where the DRAM lives, what Linux and Zephyr ask, which timed model is the tier later | |
| M39 | The DRAM controller | M38 | the three firmwares boot from flash with the host's RAM behind a controller firmware brought up, a read before that a bus error on the trace, Linux's prompt unchanged (`test_ddr_controller.py`) | |
| M19 | AI processor | M12, M13, M14, M15 | an inference whose weights are in flash, its data through the IOMMU, its completion a message, its answer checked from Python; then from Linux user space | |
| M40 | The blade spike, a decision gate | M8 | a report ([history/blade-spike.md](history/blade-spike.md)): two processes with a SystemC kernel each, a CPU in one reading and writing memory in the other, free-running and in step, on both harts, timed against the same two in one kernel; and which transport carries it | ✅ |
| M41 | More than one function behind the root complex | M2, M24 | a Python host, then Linux's own drivers, find two drives behind one root complex, each with its own requester ID and its own interrupts (`test_pcie.py`, `test_host_board.py`, `test_linux_nvme.py`, [models/pcie-root-complex.md](models/pcie-root-complex.md)) | ✅ |
| M48 | Root ports | M41 | each device is behind a root port of its own, a bridge with a bus beneath it: a Python host, then Linux's own PCI core, find two drives on buses 1 and 2; a memory access reaches only the device whose port's window holds it, and one outside every window is answered by the root complex and reaches none (`test_pcie.py`, `test_host_board.py`, `test_linux_nvme.py`, `test_iommu.py`, [models/pcie-root-port.md](models/pcie-root-port.md)) | ✅ |
| M42 | The process bridge | M40 | the bridge's contract suite with its two ends in one kernel, and in two processes over each pipe, a local socket of ours and SIL Kit; a board's SoCs placed onto a budget of cores, the SoCs of a process joined in its kernel; M6's disk test with the host a process and the SSD another, neither image changed, free-running and in step (`process_bridge_test.cpp`, `test_host_and_ssd_in_two_processes.py`, `test_placement.py`, `test_in_step.py`, `test_over_silkit.py`, [models/process-bridge.md](models/process-bridge.md), [placement.md](placement.md)) | ✅ |
| M43 | The accelerator card | M48 | an SoC with its own hart and Zephyr firmware takes a model and then a job from the host over PCIe (queues, a doorbell, a completion message), and runs it on its tensor engine, 🎭 the behavioral NPU M12 chose, its arithmetic Python's; a Python host loads a model into a card and checks the inference's answer; a host finds four of them (`test_accelerator_contract.py`, `test_accelerator_cards.py`, `test_linux_accelerator_cards.py`, [models/accelerator-card.md](models/accelerator-card.md)) | ✅ |
| M44 | The scale-up link | M43 | two cards in one kernel: the firmware of each brings its link up, the host gives each its accelerator ID and the switch its routes, and one card's engine reads, writes and atomically updates the other's memory by its ID, through 🎭 a stand-in for the switch; the link's contract suite (`scale_up_link_test.cpp`, `test_scale_up_link.py`, `test_accelerator_contract.py`, [models/scale-up-link.md](models/scale-up-link.md)) | ✅ |
| M45 | The blade | M42, M43, M44 | a host and four cards: a small transformer split across all four answers a prompt with the tokens one card gives alone, split layer by layer and as a pipeline, driven by a Python host, in one kernel, in five processes and placed onto two cores; each wall time, and what crossed the scale-up link, in the test's report (`test_blade.py`, `test_transformer.py`, `test_collectives.py`, [blade.md](blade.md)) | ✅ |
| M49 | The blade's software spike, a decision gate | M29, M31 | a report (`history/blade-software-spike.md`): where [vLLM](https://docs.vllm.ai) can run as the blade's host, on Linux on the simulated CPU or on this machine's Linux, and what its first token costs on each; how a card plugs into vLLM and PyTorch; and which software the blade needs, layer by layer, set beside NVIDIA's, Qualcomm's and Modular's | ✅ |
| M51 | A QEMU guest as the host | M43, M49 | a QEMU guest of this machine's own architecture is joined to the simulation by vfio-user, through a component in `sp.PciemHost`'s place held to a contract suite: Linux in the guest finds four cards, and a program in it loads a model into one and checks the answer, the card's registers, its DMA and its interrupt all crossing (`test_vfio_user_contract.py`, `test_qemu_guest.py`, `test_vfio_card_driver.py`, [models/vfio-user-host.md](models/vfio-user-host.md)) | ✅ |
| M52 | The guest drives the blade | M45, M51 | a program in the QEMU guest finds the four cards and the switch's management function, brings the fabric up with the fabric manager, and has the cards answer M45's prompt with M45's tokens, split both ways (`test_qemu_guest.py`, `answer_the_prompt.py`, [models/vfio-user-host.md](models/vfio-user-host.md)) | ✅ |
| M53 | A PyTorch backend for the card | M45, M51 | a `torch.compile` backend turns a PyTorch model into programs for the cards: a small language model from the Hub answers a prompt with the tokens PyTorch gives on the CPU, on one card and split across four through the collectives; PyTorch runs in this machine's Python, joined to the simulated cards by vfio-user (`test_torch_on_cards.py`, `test_lowering.py`, `test_llama.py`, `test_blade_from_this_machine.py`, [torch-backend.md](torch-backend.md)) | ✅ |
| M54 | vLLM's platform plugin | M53 | vLLM, in this machine's Python, serves a prompt from a model on four cards through a platform plugin of ours, its tensor parallelism's all-reduces carried out by the collectives, with the tokens vLLM gives on the CPU (`test_vllm_on_cards.py`, `test_vllm_plugin.py`, `test_vllm_reference.py`, [vllm-plugin.md](vllm-plugin.md)) | ✅ |
| M55 | The card's Linux driver | M51 | a kernel module in the accel subsystem's shape binds the cards in the QEMU guest and on the simulated RISC-V host, and the runtime drives a card through it as it does through VFIO (`test_qemu_guest.py`, `test_linux_card_driver.py`, `test_accel.py`, [models/card-linux-driver.md](models/card-linux-driver.md)) | ✅ |
| M50 | Linux drives the blade | M52, M54, M55 | vLLM on Linux in M51's guest, through the plugin, the driver and the runtime M49 chose, finds four cards, configures the fabric and serves a prompt from a model split across the four, with the tokens it gives on the CPU; the driver, the runtime and the fabric manager also run on the simulated RISC-V host, in one kernel with the cards' firmware | |
| M47 | A blade across machines | M45 | M45's job with its accelerators on a second machine, each machine's SoCs placed onto its own cores, and the same answer | |
| M46 | Blade scenarios | M45, M50 | the scenario suite, from a Python host and then under Linux, each recovered from by the cards' firmware and the host's software: a link down and retrained in the middle of a job, a card reset, a route to nobody, a card that joins late | |
| M16 | SHRM and the two-socket board | M13 | two hosts in one simulation: one writes into memory the other's SHRM lent it, and the other reads it on its console | |
| M9 | Realistic NAND and garbage collection | M4 | M4's and M6's tests pass under sustained writes | |
| M10 | Validation scenarios | M8, M9 | the scenario suite | |
| M11 | Stretch: power and telemetry | M8 | to be defined | |

## The phases

1. **Foundation.** Infrastructure and 🎭 stand-ins, no CPUs. (M0 to M2)
2. **Each subsystem boots its own firmware**, with everything around it stood in. (M3 to M5)
3. **The full bootchain.** The three images together, one stand-in swapped for the real thing per milestone. (M6 to M8)
4. **The cast of a real SoC.** The interrupt architecture, the boot ROM, and Zephyr's own tests, with Zephyr still the firmware that boots. (M12 to M14, M21)
5. **The road to Linux.** The hart and the board run the way Linux will run them, then OpenSBI, then UEFI, then the kernel. (M22 to M28, M20, M24)
6. **Linux grows, and meets this machine.** A real host for the SSD, a cable to this machine, Ethernet, the IOMMU, the AI processor and the small parts, each under Linux's own driver. (M30, M31, M29, M17, M15, M19, M18)
7. **The rest of the cast, and fidelity.** What nothing on the road to Linux needs. (M16, M9, M10, M11)
8. **The first release.** Images fetched on first use, QBox in one command, the docs read by a stranger, the wheel on PyPI and a Homebrew tap, a container that opens in VS Code with both harts inside, and then the labs in twenty-minute sketches. (M32 to M37)
9. **Memory.** Where the DRAM lives, and a DRAM controller firmware brings up. (M38, M39)
10. **The blade.** A host and several AI accelerator SoCs, joined by PCIe and a scale-up link, as one kernel and as a process each, until Linux on the host runs a real AI workload shared by them all. (M40 to M55)

Phases 8 and 9 come before the rest of 6 and 7 ([history/decisions.md](history/decisions.md), 2026-10-31). Where the order is stricter than the table's "Needs" column, it is on purpose: M22 came after M21 so that every later milestone gets a board tested by Zephyr's own suites; M28 before M25 so that the spike's block device met a driver nobody here wrote; M29 before M17 because `ssh` needs a bridge at the far end of a card, not a card; M36 after M35 because the README it ships must be true; M37 after M36 because the image is built from the release's wheel and images; M34 last, after both releases, because the channels a release ships through shape how every lab begins. The rest of the ordering, and why, is in [history/decisions.md](history/decisions.md).

## How a milestone is done

- Its exit test is automated and runs in GitHub Actions. A spike's exit is a report and a recommendation, and the maintainer decides.
- Every slot has one contract suite, which a 🎭 stand-in and the full model both pass before either is used in a boot ([vision.md](vision.md#what-socpuppet-does-differently)); stand-in configurations from earlier milestones stay in CI.
- Model logic is plain C++, unit-tested without the SystemC kernel; a borrowed model is tested through its contract, behind its adapter.
- Zephyr's own test suites run on every board under twister in CI, and every boot of Linux runs every night.

A milestone's steps are planned when it starts, one `/tdd` session each, and live in its commits. When it is done its row gets a ✅, what it decided goes to [history/decisions.md](history/decisions.md), what it taught to [history/lessons.md](history/lessons.md), and what it left for later joins the loose ends.

## What is next

What each milestone delivers, and why. How is planned when it starts.

### M37: The container

The release as an image, with the wheel installed, the images fetched and QBox's hart built, that opens as a devcontainer in VS Code or a Codespace and runs with `docker run`. For a Windows machine with nothing set up, a classroom that wants every seat the same, and the second hart without the build: the one channel that can carry QBox, since GPL stays out of the wheel but not out of an image whose sources are offered.

- The contributors' devcontainer stays what it is, a build environment.

### M34: Labs in twenty-minute sketches

The Linux tour split, and a lab for each thing socpuppet does: each a sketch of twenty minutes, in the ladder of the four readers, from 🌱 install and change a line to 🐧 a real host. Aim 1: a chip is learned one block at a time. Written after the releases, because how a reader installed is how every lab begins.

### M38: The memory spike

A report: which real controller the model stands for and how a real boot brings DRAM up; where the DRAM lives, the compute die as today or the IO die as a chiplet server's; what Linux and Zephyr ask of a controller; and which open timed model becomes the tier when a question asks. It settles the open decision on the DRAM's die, and looks before anything is written, by *borrow before building*.

- Timing stays out of M39: *what a block does matters; how long it takes is a tier*.

### M39: The DRAM controller

The host's RAM behind a controller that firmware brings up before anything is loaded into it, 🎓 which is why a chip has SRAM and a boot ROM at all; a stand-in that is up from reset and the model, both kept. Aim 1, and *every block arrives the same way*.

- It leaves the timed tier, ECC and file-backed contents as loose ends.

### M19: AI processor

🎭 A behavioral NPU of ours, a simplified model on the compute die whose arithmetic is in Python, chosen by M12's gate ([history/npu-spike.md](history/npu-spike.md)). What the host's firmware does is what it would do with any NPU: describe the work, ring a doorbell, wait for an interrupt; then the same from Linux user space.

- 🧵 The arithmetic is a Python callable and the library behind it is interchangeable: numpy by default, torch a different callable and not a C++ change.
- Its data goes through an IOMMU of its own and its completion is a message, which is why it waits for M13 and M15.
- 🦜 Not QBox's Hexagon, which the spike also ran; a candidate for an optional, from-source component later, behind the same doorbell.

### The blade: Phase 10

🎓 A **blade** is one server of an AI rack: a host CPU and several AI accelerators, each an SoC of its own. The host reaches each accelerator over PCIe, and the accelerators reach each other over a **scale-up link**, which lets one accelerator read and write another's memory fast enough that several work as one. [UALink](https://ualinkconsortium.org) is the open standard for it. The blade here is functional: bring-up, enumeration, routing, firmware and drivers across several SoCs, and what happens when a link goes down. By *what a block does matters; how long it takes is a tier*, how fast the fabric is waits for a question.

**The aim is the whole system working**: Linux on the host's CPU runs a real AI workload, and the blade's accelerators share the work. What makes that happen is software, and verifying it matters as much as the answer: each card's firmware, the host's driver and runtime, and everything that configures and coordinates the fabric (who has which ID, which route leads where, who holds which part of the model, what happens when a card goes away). The accelerator is the part modelled most closely, and the host is whatever drives it best at each step.

- 🎓 **The control plane runs on CPUs, and the data plane runs here.** A card's firmware boots it, brings its links up, takes jobs and reports errors, on a hart, as on a real card. The arithmetic on tensors is the engine's, and the engine's arithmetic is Python's, on this machine: no tensor goes through a simulated CPU an instruction at a time. So the software that is verified is real, and an inference does not take a week.
- **A card** (M43) is what data-centre inference cards share: a PCIe function towards the host, a control CPU with firmware, memory of its own for weights and activations, a tensor engine, and a scale-up port. The host hands it work through queues in the host's memory, a doorbell and a completion message, the shape NVMe has here already and the one Linux's [compute accelerators](https://docs.kernel.org/accel/introduction.html) expect. Its engine is 🎭 the behavioral NPU M12 chose.
- **The host is a script first, and then Linux.** By *a stand-in is the first driver of every block*, a Python host drives the cards through M45: it is the least there is between a test and a card. Then, by *real over toy*, Linux (M50), which is the aim, on two hosts: a QEMU guest of this machine's own architecture, where vLLM runs as it is, and the simulated RISC-V host, where the driver, the runtime and the fabric manager are verified in one kernel with the cards' firmware.
- **The real workload is served by [vLLM](https://docs.vllm.ai)**, the maintainer's choice: an open inference server in wide use, built on PyTorch, which splits a model across devices itself (its tensor parallelism has every device combine its part with the others' after each attention and feed-forward block). A new device reaches it as vendors' do, through vLLM's platform plugins.
- **The software mimics the industry's best known, layer by layer**, and is ours: nothing here is anybody's product. Under the server and PyTorch: a plugin and a backend for the card; a library of collectives across the scale-up link, the part NCCL plays over NVLink; a runtime and a driver for the card, as Linux's compute accelerators have them (Qualcomm's `qaic` is the open one to read); a fabric manager that gives the cards their IDs and the switch its routes, the part NVIDIA's Fabric Manager plays for NVSwitch; what turns a model into work for a card, the part Modular's compiler and Qualcomm's play; and each card's firmware.
- **M49, a spike, said where vLLM runs and what each layer is** ([history/blade-software-spike.md](history/blade-software-spike.md)), by *borrow before building*. vLLM's first token on the CPU alone takes 54 minutes on the simulated RISC-V host, on QBox's hart and with four small changes, and 14 seconds on this machine's own x86. So vLLM's host is a QEMU guest of the machine's own architecture, under KVM where the machine allows, and the cards reach it by **vfio-user** (M51): 🎓 a protocol over a local socket by which a process serves a PCIe device to QEMU, which is its client; the server is [libvfio-user](https://github.com/nutanix/libvfio-user). It needs no root and no kernel module, where M31's pciem needs both. A card plugs into vLLM as a platform plugin with a `torch.compile` backend, which turns the model once into a program the card keeps; the collectives go through a communicator of ours to a library the cards carry out over the link; and the host's driver is a kernel module in the accel subsystem's shape, after the Python host and VFIO from user space as its 🎭 stand-ins.
- **M50 is reached in four steps**, each with a test of its own. The guest drives the blade M45 built, with M45's model (M52). A `torch.compile` backend turns a PyTorch model into programs for the cards (M53), and vLLM's platform plugin serves from them (M54): 💡 both are built with PyTorch in this machine's own Python, which is a vfio-user client as QEMU is, so the compiler and the plugin are tried in seconds, with no guest to boot. A kernel module takes VFIO's place (M55). Then all of it runs on Linux in the guest (M50).
- **M45's workload is a small transformer of ours in numpy**, split across the cards the two ways deployments split one: layer by layer, where the cards combine their parts across the link at every layer, and as a pipeline, where each hands its activations on. The tokens must be the ones a single card gives, and the test reports what crossed the link.
- **Where the blade stands.** Done: the models and the bridge (M40 to M44, M48), the blade (M45), the QEMU guest (M51), the guest driving the blade (M52), the PyTorch backend (M53), vLLM's plugin (M54) and the card's Linux driver (M55). M46 is half done: five scenarios (a link down in the middle of a job, a card reset between jobs and in the middle of one, a route to nobody, a late card) are recovered from by a Python host, in the simulation and from this machine's Python (`test_blade.py`, `test_fabric_manager.py`, `test_blade_from_this_machine.py`), and Linux's turn waits for M50. M50 is half done: vLLM on Linux in the guest finds the four cards through the card's driver, has the fabric manager bring the fabric up through the switch, and serves stories42M split four ways with plain vLLM's tokens, on the stand-in and on Zephyr (`test_vllm_in_the_guest.py`, [vllm-in-the-guest.md](vllm-in-the-guest.md)); on the simulated RISC-V host the driver and the runtime drive one card (M55), and the switch on that board, the fabric manager there and a job split across its cards are left ([what is left](models/card-linux-driver.md#on-the-simulated-risc-v-host)). Left, in order: M50's RISC-V half; M46's scenarios under Linux; and M47, on a second machine.

Two things are new, and they are built apart until M45 joins them:

- **The models, each in one kernel first**, as every block arrives: more than one function behind the root complex (M41), a root port for each (M48), the accelerator card (M43), and the scale-up link with 🎭 a stand-in for its switch (M44). One kernel stays the reference: one clock, a debugger on every CPU, and a run that repeats.
- **The process bridge** (M42): a connection whose two ends are in two processes. 🎓 SystemC runs one thing at a time, so nine CPUs in one kernel take turns on one core of this machine; a process for each SoC gives each a core. It is free-running by default: each process runs as fast as it can and a transaction crosses when it arrives, as with M31's real host, whose clock does not stop for the drive either. ⚠️ A free run does not repeat, and one SoC's clock drifts from another's, so firmware that times its neighbour out is timing this machine. A run that must repeat keeps the processes in step, a coarse step at a time, and pays for it.
- **M40, the spike, chose what carries the bridge** ([history/blade-spike.md](history/blade-spike.md)): a bridge of ours, since none of the borrowed transports knows TLM, a kernel that must keep serving while it waits, or DMI. Its pipe (what joins its two ends) is a seam with two behind it: a local socket of ours, with shared memory for RAM, on one machine, and Vector's [SIL Kit](https://github.com/vectorgrp/sil-kit) between machines, as an option of the build. A process is one thread, so a budget of K cores holds K processes. 🦜 Not QBox's `PassRPC`, which needs QBox's own SystemC and cannot keep processes in step.
- **A blade is placed onto a budget of cores.** The reader says how many cores it may use. With a core for each SoC, each gets a process; with fewer, several SoCs share one kernel, joined as they are in one kernel today, at no cost, and only a connection that leaves a process is a bridge. So one kernel and a process each are the two ends of one scale, and a board is written once whatever its placement.
- **M48 puts each device behind a root port**, as a server has them. 🎓 A root port is a bridge: the host gives it a range of bus numbers and a window of addresses, and it passes down only what falls inside them. M41 offers a memory access to each device in turn until one claims it, which costs nothing in one kernel; with an accelerator a process, each refusal would cross a bridge, and an accelerator that answers wrongly would hide the ones after it. With a port each, the root complex routes by address and one device's fault stays its own. A port is also where a link goes down, is reset and is found again, which M46's scenarios need.
- **M45 runs one blade at three placements**, one kernel, a process for each SoC and something between, and asks for the same answer: a second opinion, as the second hart is.
- **M47 puts the accelerators on a second machine**, placed by each machine's cores. Between machines the bridge's pipe is SIL Kit, and there is no shared memory.
- ⚠️ UALink's kind of link, from public material, and not compliant, as the die-to-die link is with UCIe.
- M43 builds the engine M19 planned, on the card and not yet on the host's compute die; M19 then puts the same engine there, behind the same doorbell. M16's two sockets can cross the same bridge.

### M17: Ethernet

The first network card of real hardware's kind, in the place of 🎭 the virtio card that Linux answers `ping` on and `ssh` reaches. Deferred because Linux does not ask for it ([history/decisions.md](history/decisions.md), 2026-10-27); which card it is, is an open decision below.

### M16: SHRM and the two-socket board

**SHRM** is the shared-memory subsystem: memory on one SoC that another on the same board can use as its own, which is how a server with several sockets pools memory. Here it is a pool on the IO die, decoders that put pieces of it into somebody's address map, a port to the other SoC, a mailbox between the two controllers, and a 32-bit core with its kit. In three steps:

- **a) One SoC's SHRM with 🎭 a script for its firmware**: the host maps a piece of its own pool and uses it.
- **b) Two sockets over 🎭 the pass-through link**: one host writes into the piece it was lent, and the other reads it. Six to eight CPUs in one kernel, so the quantum and the wall time are measured again.
- **c) The firmware, and a link that has to be brought up**, with a board's latency.
- ⚠️ No protocol is modelled between the sockets: memory-mapped TLM, as on the die-to-die mainband. Whether it should be CXL is an open decision below.

### M9, M10, M11

- **M9, realistic NAND**: geometry, program and erase times, erase-before-write, file-backed storage, bad blocks and bit errors behind hooks, held to the NAND contract; the FTL gains garbage collection. It could be pulled forward any time.
- **M10, validation scenarios**: boot-sequencing variants and failures, the link down and retrained during I/O, cross-die data integrity, power loss, IOPS and latency figures.
- **M11, power and telemetry** on the IO die, to be defined.

## Open decisions

Each has a date it must be settled by and what happens until then.

| Decision | Settle by | Until then |
|---|---|---|
| A `native_sim` firmware tier | optional, any time | not built |
| Which network card M17 is: VPV's `ethmac` with drivers of ours, LiteX's LiteEth as a model of ours under both operating systems' own drivers, or a PCIe card after a spike | when M17 starts | 🎭 the virtio card, under Linux's and Zephyr's own drivers |
| Does the boot ROM check an image's signature, which is what makes a boot secure? | when somebody asks | a CRC and nothing more |
| A protocol between sockets, CXL or one like it, where M16 has memory-mapped TLM | after M16 | none |
| Whether the scale-up link is written from UALink's specification, whose evaluation copy asks for a name and comes with terms to read, or from public material alone | when M44 starts | public material alone: the consortium's white paper and overview |
| A die of its own for the AI processor; the host's DRAM on the IO die | in M38 | one compute die a socket, with the DRAM and the NPU on it |
| A self-hosted runner for the tests a GitHub runner cannot run; 💡 M31's real host needed none, its tests run in a QEMU guest on GitHub's runner ([development.md](development.md#pciem-a-real-host)) | when a job needs one | every job on GitHub's runners |
| Which CPU ships in the wheel, and whether a faster one is offered beside it | when a translating backend passes the hart's suite ([history/speed-spike.md](history/speed-spike.md)) | DBT-RISE's interpreter; QBox beside it, built from source, and in the container |
| A board's hardware as data that Python loads: a TOML, JSON or YAML file that `Platform.load(file)` turns into the same `add`, `map`, `connect` and `link` calls, with variants laid over one another as Zephyr lays a shield over a board; everything in Python alone must stay possible | when somebody wants it | boards are Python functions; if tried, the host alone first, with its checked-in `.dts` unchanged as the proof that nothing moved |
| conda-forge, and native Windows wheels | when somebody asks | PyPI and the tap; Windows through WSL |

## Loose ends

Small things that are nobody's milestone, each with a link to where its detail lives.

- Send the fixes we carry upstream, smallest and clearest first ([upstream.md](upstream.md)).
- 🌱 Measure [first-show.md](first-show.md) and [boot-your-firmware.md](boot-your-firmware.md) on a real newcomer, which the release gate asks for ([vision.md](vision.md#the-release-gate)), from `pip install socpuppet`, on PyPI since 0.0.1.
- What the reading pass left: "the host" (the board, not this machine) and "delta cycle" defined on each page that uses them; the 🎭 stand-in pages opening on what each stands in for before the sentence they share; and one name for the IO die's manager across [linux.md](linux.md) and [boards.md](boards.md).
- `pip install socpuppet` and the one command for QBox's hart on Windows under WSL, in CI; the release gate's WSL is here. GitHub has no WSL runner; its `windows-2025` runners carry WSL2, though GitHub does not document it. The checkout belongs inside WSL's own filesystem; the setup action has no Windows branch, and the doctor no fix for one.
- What a release leaves: attestations of the GitHub release's files, beside the ones `uv publish` uploads to PyPI; `socpuppet --version`; wheels for musl (Alpine); a ruleset that keeps a `v*` tag from being moved or deleted; the README's links, relative and so broken on PyPI's page; the README's CI badges, which on PyPI's page show main's nightly and not the commit the version was built from, so a release that passed can sit under a red badge; the tap's Python, the newest a wheel is built for, which Homebrew may not have yet; an install from PyPI that tries again for a minute, since in 0.0.1's run, as in rc2's, PyPI's listing named the version and uv, a third of a second later, was told there was none; and the Intel Mac, which sets a release's pace: its wheel takes 1 h 43 m, its install from PyPI 1 h 24 m, and Homebrew builds its Python and what that needs from source, 40 minutes or more in each of the two jobs from the tap ([development.md](development.md#the-release)).
- 🍺 The nightly tier rehearses Homebrew's formula from the night's wheels (`tools/tap.py render` and `rehearse` already read `build/wheelhouse`) on each Mac the wheel job builds on, and installs the latest release from PyPI on Linux and a Mac and runs the front door, so that neither is first tried on the day of a release ([development.md](development.md#the-release)).
- QBox on a Mac links Homebrew's gnutls when it is there, which [setup.md](setup.md#5-qbox-optional)'s list of packages leaves out.
- Delete the releases of images that no commit on main pins: a change under the firmware's sources makes a new one, even a comment's ([development.md](development.md)).
- A fetch of an image tries again only when its server is out of reach; one cut off partway, or answered with a server's error, fails at once (`python/socpuppet/images.py`).
- Run the C++ NVMe contract against the SSD with its Zephyr firmware: `SsdRig` in `tests/cpp/contracts/nvme_test.cpp` has a C++ stand-in where the CPU goes, and `tests/python/test_ssd_firmware.py` holds the firmware's share until then.
- Mend, or send, what QBox and QEMU get wrong with atomics ([models/qbox-cpu.md](models/qbox-cpu.md), [upstream.md](upstream.md)).
- Make a translating backend pass the hart's suite, LLVM first ([history/speed-spike.md](history/speed-spike.md), [upstream.md](upstream.md)).
- Let whichever CPU is stopped in its debugger answer every debugger ([history/gdb-spike.md](history/gdb-spike.md); the test to write first is in `tests/python/test_gdb.py`).
- Give the CPU user mode behind a PMP, so Zephyr's `CONFIG_USERSPACE` suites can run ([twister.md](twister.md), [history/twister-spike.md](history/twister-spike.md)).
- Have `build()` refuse an address map that loops, as `Platform.address_map()` does; the test to write first is in `tests/python/test_platform.py`.
- Teach `socpuppet run`, and so twister, the two virtio shields; until then the virtio images run from pytest only.
- The IOMMU caches nothing and reads a device context as four doublewords; DTF is refused; a master with no PCIe has no device ID until M19 ([models/iommu.md](models/iommu.md)).
- Translation under Linux, whose DMA API has no IOMMU layer on RISC-V in 6.18 and leaves a device untranslated ([models/iommu.md](models/iommu.md)).
- A second APLIC domain with delegation ([models/aplic.md](models/aplic.md)).
- The IO die's APLIC has no wire source left for a next device: the split moved, or a second APLIC ([address-map.md](address-map.md)).
- 🐧 I2C under Linux, whose driver is not in the stock kernel; a config fragment is the maintainer's decision ([models/i2c-controller.md](models/i2c-controller.md)).
- 🐧 A GPIO pin driven, and its interrupt taken, under Linux ([models/gpio.md](models/gpio.md)).
- The SPI controller's frame format and its memory-mapped mode ([models/spi-flash.md](models/spi-flash.md)).
- A shield's devices are a keyword of `host()` each and a branch in `socpuppet run`; a table from shield to keywords, at the next one.
- Paging beyond Sv39, 2 MiB pages, ASIDs, `wfi` in user mode and the vector state ([models/dbt-rise-cpu.md](models/dbt-rise-cpu.md)).
- The sideband packet's layout lives twice, in C++ and in `socpuppet.ucie`, kept in step only by a decode test; and the reserved gaps in register maps are named by hand in each block's tests.
- Linux's console on the 16550, the next hardware block to take a virtio stand-in's place ([linux.md](linux.md)).
- A boot flash big enough for a kernel ([linux.md](linux.md)).
- A Debian root beside Alpine's mini root, for a reader who wants `apt`.
- The virtio console's size feature, so that `vi` and `top` learn the terminal's size ([linux.md](linux.md)).
- An instruction trace on the DBT-RISE CPU; QBox's is QEMU's ([models/qbox-cpu.md](models/qbox-cpu.md)).
- A guard in `opensbi.lay_out` for a kernel too big for the gap before the devicetree's copy, which only `tests/python/test_linux_images.py` checks today.
- The admin commands Linux sends that every drive here answers Invalid Opcode to, Delete I/O Submission and Completion Queue and Get Log Page; and a version in `VS`, which reads zero so Linux takes NVMe 1.0's road ([models/ssd-firmware.md](models/ssd-firmware.md), [history/real-host-spike.md](history/real-host-spike.md)).
- Several I/O queues under this machine's Linux, which pciem's one legacy interrupt keeps at one ([models/pciem-host.md](models/pciem-host.md)).
- Two drives under a Zephyr host, whose shield describes one and whose root complex driver gives every device the same interrupt identities; and two SSDs with their own firmware under Linux, which refuses the second because the firmware says no serial number ([boards.md](boards.md)). Both need a firmware image released.
- A recipe for pciem in a Linux VM on a Mac ([setup.md](setup.md#6-pciem-optional)).
- Power lost without a shutdown, with M10's power-loss scenarios ([models/ssd-firmware.md](models/ssd-firmware.md)).
- The NVMe frontend's ztest does not yet have its shield's host shut the drive down; the SSD's contract tests hold both firmwares to it.
- The 9P messages `socpuppet.ninep` answers `EOPNOTSUPP` ([models/virtio-9p.md](models/virtio-9p.md)).
- The accelerator card: the cards on the host board, the one Linux boots on, run 🎭 the stand-in for their firmware, and a card's CPU is the interpreter's hart only; numpy is an extra of the wheel, `socpuppet[numpy]`, and not a dependency ([models/accelerator-card.md](models/accelerator-card.md)).
- The process bridge: RAM shared between processes, which brings DMI and a debugger's look at a far RAM back; SIL Kit's pipe is an option of the build, on Linux, and not in the wheel; and in step it carries the bridge's own marks, where the gate's decision named SIL Kit's time synchronization between machines, which is M47's to settle ([models/process-bridge.md](models/process-bridge.md))
- The scale-up link: a card's port has one window, so one program at a time exports memory; a step names one other card at most; a card's engine waits for a peer's word with no timeout of its own, stopped only by the host's abort or its link going down; and a link fails only when the switch holds it down, since nothing on the link fails of its own accord ([models/scale-up-link.md](models/scale-up-link.md), [blade.md](blade.md#what-it-leaves-out))
- The blade: its model works each token out from the whole context again, with no KV cache; an all-reduce sends every card's part to every other, where a real one passes big tensors round a ring; its scenarios are mended by the host's Python script, in the simulation or from this machine's Python, with Linux's turn to come, and a link goes down by a write to the switch's register behind the fabric manager's back, since the link has no cable to pull; and its wall times are of a model small enough that starting the processes costs more than they save ([blade.md](blade.md))
- The QEMU guest as the host: an x86-64 guest only, built here and not released as an image; never yet run under KVM; the function it serves is conventional PCI, with no PCI Express capability; a program's DMA is one 2 MiB huge page, by VFIO's no-IOMMU mode, and a guest with an IOMMU is refused; and the guest's numpy is PyPI's wheel for musl, pinned for the Python Alpine pins, so a new Alpine Python needs a new pin, which the recipe asks for ([models/vfio-user-host.md](models/vfio-user-host.md))
- The card's Linux driver: a buffer is one contiguous range the card's DMA reaches, so its size is what the kernel can set aside (128 MiB in the guest, 4 MiB on the RISC-V host), and a program as big as a Hub model's needs an IOMMU or a load in pieces; one program at a time has a card; the RISC-V host's modules are built beside the released kernel, from the firmware built from source, not into it; a link's change reaches user space only by the fabric manager asking; hot-plug at the root ports is not modelled; and sparse has not been run on it ([models/card-linux-driver.md](models/card-linux-driver.md))
- The PyTorch backend: one shape a backend, a batch of 1 and a context of 32 tokens worked out afresh each token, with no KV cache; a program is loaded whole, weights and all, so the host's shared memory holds the image; it leans on entry points PyTorch keeps private, so PyTorch is pinned; and the Hub model's tests run only in the long tier of a build with libvfio-user, which no workflow builds yet ([torch-backend.md](torch-backend.md))
- vLLM's plugin: no key-value cache, so each token reads the whole context of 32 afresh; one request at a time, greedy sampling alone, and only a tensor-parallel size of four is tested; an all-gather is an all-reduce among zeros; the fabric is brought up by an operator's step before vLLM starts, and a worker takes it as ready while the operator's record of it is there; the model's tokenizer is Llama 2's, fetched from llama2.c's repository, whose licence is the maintainer's to look at; and its tests run only in the long tier of a build with libvfio-user and the `vllm` group, which no workflow builds yet ([vllm-plugin.md](vllm-plugin.md))
- vLLM on Linux in the guest: run only under QEMU's translation, where its test takes about four minutes a firmware on a 24-core machine, and never under KVM; its root disk, 4.4 GB, is built here from Ubuntu 24.04's base, python-build-standalone's CPython and the `vllm` group, for x86-64 alone, and not released; its CPython is pinned by hand, to be kept in step with the one uv installs for the checkout; and its test, in the long tier, needs the guest, the vLLM guest and libvfio-user, which no workflow builds yet ([vllm-in-the-guest.md](vllm-in-the-guest.md))

Known bugs with no milestone, both in the borrowed debugger server ([upstream.md](upstream.md)): a debugger that detaches, or quits at a breakpoint, leaves its CPU stopped, so [boot-your-firmware.md](boot-your-firmware.md) says to leave with `continue`; and one that attaches before the simulation runs is shown registers from before the CPU's reset, so the docs start the run first.

## Keeping this page

This page replaced `docs/plan.md` on 2026-10-17; commit `5be2b90` is the last that holds it, and what was worth keeping is in [history/](history/README.md). A phase is a line, a milestone a row, an undone milestone a few lines of what and why; the how is in the history pages and the commits.
