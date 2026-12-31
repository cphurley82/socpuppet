# How socpuppet is put together 🧦

socpuppet simulates a system-on-chip in [SystemC](https://systemc.org) and lets you compose and drive it from Python. This page explains the parts, the words used for them, and why they are shaped the way they are.

Today the whole cast is on stage: a chiplet host (one chip built from two *dies*, pieces of silicon in one package) whose dies are joined by a link in the style of UCIe, the open standard for joining dies, that a manager CPU trains; an NVMe SSD (a solid-state drive speaking NVMe, the protocol for storage over PCIe, the bus a computer's cards plug into) with a CPU and firmware of its own; three Zephyr images (Zephyr is a small open-source operating system for firmware) booting in one simulation with a debugger on each CPU; a boot ROM and a flash; the interrupt architecture RISC-V servers use; OpenSBI and UEFI on the host (the firmware a RISC-V operating system boots through, and the standard boot interface above it); and 🎭 virtio stand-ins beside them, simplified models of the devices a virtual machine's guest expects (virtio is the standard interface for those). 🐧 Linux boots on all of it ([linux.md](linux.md)). Beside that server there are two boards of AI accelerator cards, each card an SoC of its own with a CPU, firmware and a compute engine, which share a model across a scale-up link, the fast link accelerators have to each other: the blade, a host and four cards joined by a switch, and the grid, cards in rows and columns joined to each other with none ([scale-up.md](scale-up.md) starts there). [roadmap.md](roadmap.md) says what comes next, and [vision.md](vision.md) why any of it is built. 🎭 Every stand-in is still there to be chosen, for when a part is not what you are working on.

## The picture

```mermaid
flowchart LR
    subgraph py["🧵 Python"]
        direction TB
        desc["Platform description<br/>components, groups, connections"]
        script["script (a generator)"]
    end
    subgraph core["socpuppet._core (C++)"]
        direction TB
        plat["Platform<br/>ports, wiring, run control"]
        reg["Registry<br/>implementations by name"]
        exec["PythonExecutor"]
        plat --> reg
    end
    sim(["One SystemC kernel:<br/>the models, wired as described<br/>(the next picture)"])
    desc -- "build()" --> plat
    reg -- "makes each model,<br/>by its name" --> sim
    script <-. "drives a 🎭 stand-in CPU,<br/>one op at a time" .-> exec
    exec <-. "a process inside the kernel" .-> sim
```

How to read it: left to right, from what you write to what runs. Python describes a platform; `build()` hands the description to the C++ core, whose registry makes each model by name inside one SystemC kernel. The dotted line is the other way Python reaches in: a script that plays a CPU, a step at a time.

Inside the kernel, for the host board with a drive:

```mermaid
flowchart TB
    subgraph computedie["the compute die"]
        direction TB
        cpu["CPU"]
        bus["router"]
        ram["memory"]
        rom["boot ROM"]
        timer["timer"]
        syscon["system controller"]
        wdt["watchdog"]
        caplic["APLIC"]
        imsic["IMSIC"]
        cpu --> bus
        bus --> ram
        bus --> rom
        bus --> timer
        bus --> syscon
        bus --> wdt
        bus --> caplic
        bus --> imsic
        wdt -. "bite" .-> syscon
        syscon -. "reset" .-> cpu
        wdt -. "irq" .-> caplic
        caplic -. "interrupt messages" .-> imsic
    end
    link["🎭 pass-through link"]
    subgraph iodie["the IO die"]
        direction TB
        iobus["router"]
        uart["UART"]
        aplic["APLIC"]
        flash["boot flash"]
        rc["PCIe root complex"]
        iobus --> uart
        iobus --> aplic
        iobus --> flash
        iobus --> rc
        uart -. "irq" .-> aplic
    end
    subgraph drive["the drive"]
        direction TB
        ep["PCIe endpoint"]
        nvme["🎭 behavioral NVMe"]
        ep --> nvme
    end
    bus --> link --> iobus
    rc == "PCIe" ==> ep
    aplic -. "interrupt messages,<br/>back across the link" .-> imsic

    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class link,nvme standin
```

How to read it: solid arrows are who can reach whom, from the CPU outwards through each router (a bus: it passes an access on to whichever block answers at that address). Dotted arrows are single wires and interrupt messages, which run back towards the CPU.

This is the host board, with the drive that `tests/python/test_nvme_over_pcie.py` plugs into its IO die. The boot ROM is there when the board is described with `boot=from_rom`: the CPU then starts in it, and its program finds the firmware in the boot flash on the other die ([boards.md](boards.md#booting-from-flash)). The system controller is the one driver of the CPU's reset, which it pulses when the watchdog bites or the firmware asks. The dotted lines are how the console interrupts: a wire as far as the APLIC beside it (the interrupt controller that takes wires, in RISC-V's Advanced Interrupt Architecture), and from there a message to the CPU's IMSIC (the controller that takes interrupt messages for a CPU), which is how the drive's interrupts go too. [pcie.md](pcie.md) follows the drive's path end to end, from the root complex to the function and back, and shows the other way to give it a host. The SSD that takes the stand-in drive's place has a picture of its own, below. The CPU runs real firmware. A script can take its place: the 🎭 scripted bus master, a stand-in that plays bus operations from a Python generator instead of executing instructions.

The yellow blocks are 🎭 stand-ins. A stand-in holds a block's place on stage so that the rest of the cast can rehearse: it has the same connections as the real thing and does a simplified version of its job.

## The SSD

```mermaid
flowchart LR
    host["the host"]
    subgraph ssd["the SSD"]
        ep["PCIe endpoint"]
        fe["NVMe frontend"]
        cpu["CPU and firmware<br/>(or 🎭 a script)"]
        dma["DMA engine"]
        flash["flash controller"]
        nand["🎭 ideal NAND"]
        buf["buffer"]
        ep -- "registers" --> fe
        fe -- "a command" --> cpu
        cpu -- "its completion" --> fe
        cpu -- "copy this" --> dma
        cpu -- "move this page" --> flash
        dma <--> buf
        flash <--> buf
        flash --> nand
        fe -- "commands, completions" --> ep
        dma -- "data" --> ep
    end
    host == "PCIe link" ==> ep

    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class nand standin
```

🎓 A real SSD's controller is built this way round: hardware for what is the same every time, and firmware for what takes judgement. The [NVMe frontend](models/nvme-frontend.md) keeps the queues, fetches each command and posts its completion. The firmware reads the command and decides. The [DMA engine](models/dma-engine.md) copies a command's data between the host's memory and the SSD's buffer, and the [flash controller](models/flash-controller.md) moves pages between the buffer and the NAND, the flash chips that keep the data. The host sees none of it: behind the endpoint is an NVMe drive, as the stand-in drive is.

`socpuppet.boards.ssd` describes it. `examples/ssd_hello.py` runs it with 🎭 a script for its firmware, and `examples/ssd_firmware_hello.py` with the real thing, the Zephyr application in `firmware/ssd`. [The firmware's page](models/ssd-firmware.md) is about both.

The two pictures join. `host(drive_blocks=4096, drive=add_ssd)` is the host of the first picture with this SSD where 🎭 the behavioral NVMe is, and then one SystemC kernel holds two CPUs with a firmware image each: a 64-bit one running the host's Zephyr and a 32-bit one running the SSD's. Neither image changes, because the host sees an NVMe drive either way and the SSD sees a host either way. `examples/host_and_ssd_hello.py` runs it and prints both consoles as one story. One kernel is what makes that story the same every time it is told, and it is why the two CPUs share one clock and one quantum ("Words you will meet", below).

## Words you will meet

| Term | Meaning |
|---|---|
| **TLM** | Transaction-level modeling. Blocks talk by handing each other whole transactions ("write these 4 bytes at this address") through function calls, instead of wiggling individual wires. It is what makes a virtual platform fast enough to boot software. socpuppet uses the TLM-2.0 standard that ships with SystemC. |
| **Initiator / target** | The block that starts a transaction (a CPU) and the block that answers it (a memory). Their connection points are *sockets*. |
| **Loosely timed (LT)** | The TLM style socpuppet uses: one function call per transaction, with timing noted as an annotation instead of simulated cycle by cycle. |
| **DMI** | Direct memory interface. A memory can hand an initiator a raw pointer to its bytes, so later accesses skip the bus altogether. It is the main reason a CPU model can run fast. |
| **ISS** | Instruction-set simulator: a model of a processor that executes the firmware's instructions one after another. socpuppet's is DBT-RISE-RISCV. |
| **Temporal decoupling, quantum** | A CPU model runs many instructions in one go, ahead of simulated time, and only then lets the rest of the platform catch up. The quantum is how far ahead it may get. Longer is faster, and shorter means an interrupt is seen sooner. |
| **Debug transport** | A way to read or write through the bus that takes no simulated time and that nothing in the platform notices, the way a debugger reads memory. `peek` and `poke` use it. |
| **Elaboration** | SystemC's construction phase: modules are created and bound, then the structure is frozen. Nothing can be added once simulation starts. |
| **Delta cycle** | One round of "run everything that is ready, then apply updates" at a single moment of simulated time. Many deltas can happen without time moving. |
| **ELF** | The file format a linker produces: the program's bytes in segments, each with the address it belongs at. `load_elf` puts one into memory. |
| **Devicetree** | A description of hardware (what exists, at which address) that firmware such as Zephyr is built against. |

## Layers

```text
python/socpuppet/         🧵 what you import: describe, build, run, inspect
src/socpuppet/bindings/   the pybind11 extension, and the bridge back into Python
src/socpuppet/platform/   composing by name: ports, registry, Platform, tracer, slots
src/socpuppet/models/     the SystemC blocks
src/socpuppet/core/       plain C++ with no simulator: bytes, scripts, trace records
regs/                     the register maps of our own blocks, which every layer's numbers come from
```

Each layer only knows about the ones below it. `core/` has no SystemC in it at all, so its logic is tested without a kernel. `regs/` is beside the layers and not one of them: [what is generated from it](#where-the-hardwaresoftware-interface-is-written-down) is what the C++, the Zephyr drivers and the Python all read.

## Describe, build, run

```python
import socpuppet as sp

platform = sp.Platform()
compute, io = platform.group("compute"), platform.group("io")
cpu = compute.add("cpu", sp.ScriptedBusMaster(script))
d2d = platform.link("d2d", sp.PassThroughLink(), compute, io)
bus = io.add("bus", sp.Router())
ram = io.add("ram", sp.Memory(size=64 * 1024))
platform.connect(cpu.socket, d2d.a.target, trace=True)
platform.connect(d2d.b.initiator, bus.target)
bus.map(ram.socket, base=0x8000_0000)

platform.build()
platform.run()
```

There are three phases, and the order matters.

1. **Describe.** `add`, `group`, `link`, `connect` and `map` only record what you want. This is pure Python: the simulator is not even loaded. That is what lets `socpuppet devicetree my_platform.py` produce a devicetree without simulating anything, from the same description that builds the simulation.
2. **Build.** `build()` loads the simulator, creates each component through the C++ registry, binds the ports and completes SystemC's elaboration. From here on the topology is fixed, and memory can already be peeked and poked.
3. **Run.** `run()`, `run(duration)`, `step()` and `run_until(condition)` advance simulated time.

💡 The Python classes (`sp.Memory`, `sp.Router`, ...) are a catalogue that mirrors the C++ registry. They exist separately so that describing works without the simulator. A catalogue class declares its parameters as annotated attributes and its ports with their kind and direction, so a misspelled keyword is refused when the component is created and a wire connected to a bus when `connect()` is called, both before there is a simulator. A test keeps the two in step: every class's ports, kinds and parameters against what the registry creates.

### Names

Names are dotted paths. `io.ram` is the component `ram` in the group `io`, and a group is typically a die. The same path names the component in SystemC, in traces, in error messages and (as `io_ram`) in the devicetree.

### Ports

A component offers named ports, and `connect` joins a *source* to a *sink*:

| Kind | Source | Sink | Carries |
|---|---|---|---|
| bus | TLM initiator socket | TLM target socket | memory-mapped transactions |
| wire | driver | reader | one boolean line: an interrupt, a reset |

Mixing kinds, or connecting two sources, is refused with a message naming both ports. A wire has one driver: a component whose line can change for more than one reason (a register write, its own timer) still writes it from one process of its own, and SystemC refuses a second one by name. A wire input left unconnected is tied low. A wire output that a component marks as optional may be left unconnected too: an interrupt line of the NVMe stand-in that the host does not use, for example. A link direction nobody uses is tied off.

## ⚠️ One platform per process

The SystemC kernel is a process-wide singleton and cannot be restarted. After a run it is not resting, it is an ex-kernel. So a process can build exactly one `Platform`, and a second attempt is refused with an explanation. ⚠️ A `build()` that fails part-way counts: SystemC keeps the processes of the modules it had created, and they cannot be taken out again. So a description is checked in Python as far as it can be before the simulator is created, and after a failed `build()` the fix is run in a new process.

For tests, each one that builds a platform gets its own process:

- **C++**: `gtest_discover_tests` registers every test with CTest separately, and CTest runs each in a fresh process.
- **Python**: mark the test `@pytest.mark.platform`. The plugin `socpuppet.pytest_plugin` re-runs it in a fresh interpreter and relays the result. pytest finds the plugin by itself wherever socpuppet is installed. A marked test that runs for longer than `socpuppet_platform_timeout` seconds (1800 unless you set it in pytest's configuration, and 5400 on an Intel Mac) is stopped and fails, so a script that loops for ever cannot hold up the whole run. The moment its time runs out, its process writes where every thread's Python was, and a debugger (lldb on a Mac, gdb elsewhere) takes every thread's native stack; each goes in the failure under its own heading, so a hang in C++ on a CI machine nobody can reach still says where it was. Only what the test reported before then counts: a debugger holds a process only while attached, and a test that finishes behind its back has still run out of time. ⚠️ The plugin asks with SIGUSR1, so a platform test that handles that signal itself leaves its failure without its Python stacks. The clock starts with the test, not with its interpreter, so a busy machine that is slow to start one does not eat into it. 🦜 The plugin's `on_demand` marker, and `SOCPUPPET_ON_DEMAND` with it, are gone: a test too long for every run is marked `long`, and runs every night.

## How Python gets called from inside the simulation

A Python script drives a stand-in CPU one bus operation at a time. That means the running simulation has to call back into Python, and there is a catch.

A SystemC *thread process* runs on a small private stack of its own. CPython assumes it is running on the operating system thread's real stack: it measures that stack to catch runaway recursion, and debuggers walk it. Calling Python from a thread process breaks those assumptions. Python 3.14 began checking the stack's bounds, and on a stack it does not know about that check can report an overflow that is not there.

A *method process* is different. The kernel calls it directly, on the stack of whoever called `sc_start()`, which is Python's own.

```mermaid
sequenceDiagram
    participant M as scripted master<br/>(thread process)
    participant E as PythonExecutor<br/>(method process)
    participant P as 🧵 Python generator
    M->>E: next op, please
    Note over M: waits
    E->>P: generator.send(last value)
    P-->>E: yields sp.write32(...)
    E-->>M: op
    Note over M: carries it out on the bus
```

So the rule is: **Python only ever runs on the kernel's main stack.** The master hands the job to the `PythonExecutor` and waits. The hand-over uses immediate notifications, so it costs no simulated time and no delta cycle. As a bonus, tracebacks, `pdb` and Ctrl-C all work normally.

## When something goes wrong

An exception must not escape a SystemC process: the kernel would flatten it into a generic report and refuse to run again. So a failing model *parks* its exception and pauses the kernel, and `run()` raises it once the kernel has handed control back.

The result is that a failed `expect32`, or an exception raised in your script, comes out of `platform.run()` unchanged, with its traceback, and the platform can still be inspected afterwards.

## The IO manager

The host is two dies, and the link between them is not there when the power comes on. Something has to train it, and that something cannot be the compute die, whose CPU is held in reset until the link is up. So the IO die has a manager: a small CPU whose firmware trains the link, then lets the other die go by writing to a register at the far end of it, over the link's sideband, the narrow management channel that works before the link itself does.

```mermaid
flowchart LR
    subgraph compute["compute die · 🎭 a stand-in for all of it"]
        direction TB
        master["🎭 master<br/>a script, in the CPU's place"]
        cbus["bus"]
        ram["ram"]
        master --> cbus --> ram
    end
    subgraph io["IO die"]
        direction TB
        manager["🎭 the manager<br/>firmware/iomgr on a small CPU, or a script"]
        ibus["bus"]
        regs["the link's registers,<br/>reached over its sideband"]
        scratch["scratch memory"]
        manager --> ibus
        ibus --> regs
        ibus --> scratch
    end
    compute == "d2d: the link between the dies<br/>its mainband carries the bus across, once trained<br/>its reset line holds the compute die until then" ==> io
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class master,manager standin
    class regs link
    class ram,scratch memory
```

How to read it: two dies and the link between them. The manager, on the IO die, writes the link's registers to train it; only then does the link let the compute die out of reset, and what the compute die's bus sends across comes out on the IO die's bus.

`socpuppet.boards.io_manager` describes it, with 🎭 a script standing in for the whole compute die. The manager's CPU runs `firmware/iomgr`, a Zephyr application, on the board `socpuppet_iomgr`; or 🎭 [a script plays the manager](models/io-manager.md) where a CPU is not wanted. `examples/io_manager_hello.py` runs it that way and prints [the link's](models/d2d-link.md) bring-up, packet by packet, out of the trace.

The real host goes on the other die with `host(manager=...)`: the host board with this link between its dies where 🎭 the pass-through was, and the manager on a small bus of its own with the link's registers. `add_manager`, in `socpuppet.boards.manager`, is what both boards describe their manager with. The host's firmware does not change, because its CPU sees the same map with either link, and `examples/chiplet_host_hello.py` shows the link coming up and then Zephyr booting across it, with 🎭 the script for a manager. With `host(manager=add_manager)` the manager is the CPU and its kit, and its image is the one built for `socpuppet_iomgr`: its CPU sees that board's map, less the scratch memory. `examples/full_bootchain.py` is the whole of it, with the SSD's firmware as well: three images, and their three consoles as one story.

## Where the hardware/software interface is written down

🎓 Firmware and the hardware it runs on have to agree about a handful of numbers: which address a device answers at, which interrupt line is whose, where each register is in a device's block, and which bit of it means what. Together they are the *hardware/software interface*. A real chip project writes each of them down once and generates everything else, because two copies of a number are a bug that has not happened yet. socpuppet does the same, in two places, one for each kind of number.

| What | Where it is written, once | What is made from it |
|---|---|---|
| Which device is at which address, on whose bus, through which window | A board's Python description: each `bus.map(...)` | The devicetree firmware is built against, `Platform.address_map()`, `socpuppet address-map`, and the tables in [address-map.md](address-map.md) |
| Which interrupt line is which number | The same description: each `platform.connect(device.irq, plic.source3)` | The devicetree's `interrupts-extended`, `Platform.interrupt_map()`, and the same command and page |
| Where a block's registers are, what their bits mean, what they can be told and what they hold at reset | The block's register map, `regs/<block>.rdl` | A C header that the model and its Zephyr driver both include, a Python module for the stand-ins and the boards, and the table on the block's page |

```mermaid
flowchart LR
    rdl(["regs/dma_engine.rdl<br/>written once, by hand"]) --> tool["tools/regs.py"]
    tool --> h["regs/dma_engine.h"]
    tool --> py["regs/dma_engine.py"]
    tool --> table["the table in<br/>docs/models/dma-engine.md"]
    h --> model["the model · C++"]
    h --> driver["the driver · Zephyr's C"]
    py --> standin["🎭 the stand-in and the board · Python"]
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class rdl memory
    class standin standin
```

How to read it: the green box is the only thing a person writes. Everything to its right is generated from it and checked in, so the model, the driver, the stand-in and the documentation cannot disagree about an offset or a bit.

- 🎓 **A register map is written in SystemRDL**, the language the industry writes them in. `regs/` has a file for each block that is socpuppet's own design: the [command device](models/command-device.md), the [DMA engine](models/dma-engine.md), the [flash controller](models/flash-controller.md), the CPU's side of the [NVMe frontend](models/nvme-frontend.md) and the [die-to-die link](models/d2d-link.md). A borrowed model (the UART, the timer, the PLIC) has its registers from its own project, and what a specification lays out (an NVMe controller's registers, PCIe's configuration space) is the specification's to describe.
- **What is generated is checked in**, so the simulator builds with nothing but a compiler and the wheel needs no register compiler. Lint holds every generated file to its source: `uv run python tools/lint.py` fails if a header, a module or a table is not what its map gives, and `--fix` writes it again. The tables in address-map.md are held to the boards the same way.
- 💡 **To move a register, change one line** of its `.rdl` and run `uv run python tools/lint.py --fix`. The model, the driver, the stand-ins, the tests and the docs all follow, and the firmware does when it is next built.
- **A register that two blocks share is at the same place in both.** The DMA engine and the flash controller begin with the command device's three registers, by its types, and `tools/regs.py` refuses a map that puts one of them anywhere else. That is what lets one piece of a driver serve both.
- **There is no file above the boards.** An address is written once, in the board's own file in `python/socpuppet/boards/`, and the Python description is the one place a platform is put together. What the maps add is a way to see the result without reading a devicetree.
- ⚠️ **What is still written by hand**: the drawings and the prose, the gaps a register map leaves reserved, which a test of each block names, and the layout of a sideband packet, which C++ and Python each have a copy of.

## Stand-ins and contracts

Every block in the final platform has a *slot*: a place that a stand-in fills first and the full model fills later. Two things keep the swap honest.

- **Slot concepts** (`src/socpuppet/platform/slots.h`) say what shape an implementation must have, checked by the compiler.
- **Contract suites** (`tests/cpp/contracts/`) say how it must behave. Each is one set of tests that every implementation of the slot has to pass.

| Slot | Contract | Implementations |
|---|---|---|
| memory | `MemoryContract` | `Memory` |
| boot ROM | `RomContract` | `Rom` |
| link endpoint | `LinkContract` | `D2dLinkEndpoint`, 🎭 `PassThroughLinkEndpoint` |
| CPU | `BusMasterContract` | `DbtRiseCpu`, 🎭 `ScriptedBusMaster` |
| UART | `UartContract` | `Ns16550` |
| machine timer | `MachineTimerContract` | `MachineTimer` |
| interrupt controller | `InterruptControllerContract` | `Plic` |
| message controller | `MessageControllerContract` | `Imsic` |
| APLIC | `AplicContract` | `Aplic` |
| IOMMU (translates a device's addresses, as a CPU's MMU does its own) | `IommuContract` | `Iommu`, socpuppet's own, written for VPV-Peripherals |
| watchdog | `WatchdogContract` | `Watchdog` |
| SPI controller | `SpiControllerContract` | `SpiController` |
| GPIO | `GpioContract` | `Gpio` |
| NVMe function | `NvmeContract` | 🎭 `BehavioralNvme`, and the SSD's hardware (`NvmeFrontend`, `DmaEngine`, `FlashController`, a NAND) with 🎭 firmware. The Zephyr firmware is held to its share of the contract by `tests/python/test_ssd_firmware.py` |
| NAND flash chip | `NandContract` | 🎭 `IdealNand` |
| virtio device | `VirtioDeviceContract` | 🎭 `VirtioRng`, `VirtioConsole`, `VirtioBlk`, `VirtioNet`, `VirtioFs`, `Virtio9p`, each behind the [virtio-mmio](models/virtio-mmio.md) transport |

The real die-to-die link passes `LinkContract` beside the stand-in, and the platform around it does not change. What does change is that the real one has to be trained first, so the contract's rigs say how: the stand-in's does nothing, and the real one's writes to the link's registers and waits.

### Borrowed models

💡 socpuppet borrows before it builds. The CPU, the UART, the timer, the PLIC, the APLIC, the watchdog, the SPI controller and the GPIO are other projects' models, each behind a small adapter of ours. A contract suite does a second job for a borrowed model: it is written first, it says what socpuppet relies on, and it found real bugs in every model it was pointed at. Those are fixed with small patches, and each patch is written up in [upstream.md](upstream.md), ready to send back.

## The models

Each has a page saying what real hardware it stands for and what it leaves out. A page opens with the block's three names: its Python class (`sp.Memory`), its C++ class, and its **registry name** (`memory`), which is the name the Python class asks the C++ registry for when `build()` creates the block, and the name a board or `socpuppet run --cpu` picks an implementation by.

- [Accelerator frontend](models/accelerator-frontend.md), the host's way into the [accelerator card](models/accelerator-card.md)
- [Bus isolator](models/bus-isolator.md), which keeps a CPU that is being reset off its bus
- [Command device](models/command-device.md), which is what the DMA engine and the flash controller share
- [CPU (DBT-RISE-RISCV)](models/dbt-rise-cpu.md)
- [CPU (QBox)](models/qbox-cpu.md), QEMU's, in a build with QBox, which wraps QEMU's CPUs as SystemC models
- [Die-to-die link](models/d2d-link.md)
- [DMA engine](models/dma-engine.md)
- [DSP core](models/dsp-core.md), QEMU's too, in a build whose QBox has it: a processor with a vector unit, the kind an accelerator card's engines are made of
- [DSP engine](models/dsp-engine.md), that core with firmware of ours, behind the registers of the card's 🎭 tensor engine
- 🔌 [Ethernet cable](models/ethernet-cable.md), a network card plugged into this machine's network through libslirp, which is no model but a far end
- [Flash controller](models/flash-controller.md)
- [GPIO](models/gpio.md)
- [I2C controller](models/i2c-controller.md)
- [Interrupt controller (APLIC)](models/aplic.md)
- [Interrupt controller (IMSIC)](models/imsic.md)
- [Interrupt controller (PLIC)](models/plic.md)
- [IOMMU](models/iommu.md)
- [Machine timer](models/machine-timer.md)
- [Memory](models/memory.md)
- [NVMe frontend](models/nvme-frontend.md)
- [PCIe endpoint](models/pcie-endpoint.md)
- [PCIe host (this machine's, through pciem)](models/pciem-host.md), 🐧 this machine's own Linux as a drive's host, in a build with pciem, a Linux kernel module that lets a program be a PCIe device
- [PCIe host (a QEMU guest, through vfio-user)](models/vfio-user-host.md), 🐧 a QEMU guest of this machine's own as the accelerator cards' host, in a build with libvfio-user, a library that lets a program be a PCI device for a virtual machine
- [The accelerator card's Linux driver](models/card-linux-driver.md), 🐧 a kernel module that binds each card as a compute accelerator, `/dev/accel/accelN`, in the QEMU guest and on the simulated RISC-V host, with the runtime over it
- [PCIe root complex](models/pcie-root-complex.md)
- [PCIe root port](models/pcie-root-port.md)
- [PCIe switch](models/pcie-switch.md), one link of the host's shared by many devices
- [Process bridge](models/process-bridge.md), a connection whose two ends are in two processes, each with a kernel of its own
- [Real-time clock](models/rtc.md)
- [ROM](models/rom.md)
- [Router](models/router.md)
- [Scale-up forwarder](models/scale-up-forwarder.md), a card's links to its neighbours with no switch between
- [Scale-up link](models/scale-up-link.md), between accelerator cards, and each card's [scale-up port](models/scale-up-port.md)
- [SPI flash](models/spi-flash.md)
- [System controller](models/system-controller.md)
- [UART (16550)](models/ns16550.md)
- [Watchdog](models/watchdog.md)
- [Boot image](models/boot-image.md), which is no model but a file format: what a boot ROM finds in a flash
- 🎭 [Behavioral NVMe](models/behavioral-nvme.md)
- 🎭 [Ideal NAND](models/ideal-nand.md)
- 🎭 [IO-die manager](models/io-manager.md)
- 🎭 [Memory error log](models/memory-error-log.md), where a memory's error detection says what it has found
- 🎭 [MSI receiver](models/msi-receiver.md), one register that takes an interrupt sent as a write (an MSI, message-signalled interrupt)
- 🎭 [NVMe host driver](models/nvme-host.md)
- 🎭 [PCIe host](models/pcie-host.md)
- 🎭 [Pass-through link](models/pass-through-link.md)
- 🎭 [Scale-up switch](models/scale-up-switch.md), where the cards' scale-up links meet
- 🎭 [Scripted bus master](models/scripted-bus-master.md)
- 🎭 [SSD firmware](models/ssd-firmware.md)
- 🎭 [Tensor engine](models/tensor-engine.md), the accelerator card's NPU, with Python's arithmetic
- 🎭 [Virtio 9P transport](models/virtio-9p.md), served by Python's `socpuppet.ninep`
- 🎭 [Virtio block device](models/virtio-blk.md)
- 🎭 [Virtio console](models/virtio-console.md)
- 🎭 [Virtio entropy device](models/virtio-rng.md)
- 🎭 [Virtio file system device](models/virtio-fs.md), served by Python's `socpuppet.fuse`
- 🎭 [Virtio host driver](models/virtio-host.md)
- 🎭 [Virtio network device](models/virtio-net.md)
- [Virtio over MMIO](models/virtio-mmio.md), the transport the six virtio devices sit behind
- [Tracer](models/tracer.md)

## What is in the box, and where it came from

| Piece | Source |
|---|---|
| Simulation kernel, TLM-2.0 | [SystemC 3.0](https://github.com/accellera-official/systemc) (Accellera) |
| Router, logging, the signal sockets of the SPI controller's wires | [SystemC-Components](https://github.com/Minres/SystemC-Components) (SCC, Minres) |
| CPU | [DBT-RISE-RISCV](https://github.com/Minres/DBT-RISE-RISCV) (Minres) |
| UART, machine timer, interrupt controllers, watchdog, SPI controller, GPIO | [VPV-Peripherals](https://github.com/VP-Vibes/VPV-Peripherals) (TU Munich, Minres) |
| Reading ELF files | [ELFIO](https://github.com/serge1/ELFIO) |
| FAT disk images and Ethernet frames, in the tests | [pyfatfs](https://github.com/nathanhi/pyfatfs), [dpkt](https://github.com/kbandla/dpkt) |
| The layouts of NVMe's registers and commands | [SPDK](https://github.com/spdk/spdk) (one header) |
| Python bindings | [pybind11](https://github.com/pybind/pybind11) |
| Everything else | this repo |

All of it is built from source as static libraries and linked into the one Python extension, so installing the package needs nothing else. See [development.md](development.md) for building it yourself.

💡 The optional parts are borrowed too, and none is in the package: QBox for QEMU's CPUs, pciem for this machine's Linux as a host, SIL Kit for a board across machines, libvfio-user for a QEMU guest or a Python program as the accelerator cards' host, and PyTorch and vLLM for real models on the cards. [setup.md](setup.md) has a step for each, and what each is.

To run firmware of your own, see [boot-your-firmware.md](boot-your-firmware.md).

🚧 Not built yet: the rest of a real SoC's cast (memory that two SoCs on a board share, Ethernet, a DRAM controller, and an AI processor on the host's own die, where the [accelerator card](models/accelerator-card.md) has one today), then a NAND that wears out and has to be tidied, and the scenarios that put the whole platform through faults and resets. See [roadmap.md](roadmap.md).
