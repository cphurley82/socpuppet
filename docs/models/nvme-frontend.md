# NVMe frontend

`sp.NvmeFrontend(vectors=2)` · C++ `socpuppet::NvmeFrontend` · registry name `nvme_frontend`

## What it stands for

The part of an SSD's controller chip that speaks NVMe to the host (🎓 NVMe is the protocol a computer speaks to a modern SSD). It is where an SSD stops being the [stand-in drive](behavioral-nvme.md), the simplified model that answers every command itself, and becomes hardware with firmware behind it.

🎓 A real controller splits the work between the two. Hardware does what has to be done the same way every time and fast: keeping track of the queues, fetching commands, writing completions, raising interrupts. Firmware does what takes judgement: what each command means, whether the host may have what it asks for, and where the data really is. The frontend is the hardware's half.

```mermaid
sequenceDiagram
    participant h as the host
    participant f as the frontend
    participant c as the SSD's CPU
    Note over h: write a command into the submission queue, in host memory
    h->>f: ring the doorbell
    Note over f: fetch the command into its one slot
    f->>c: cpu_irq
    c->>f: read the command
    Note over c: the firmware does the work
    c->>f: what the completion says
    Note over f: post it in the completion queue, in host memory
    f-->>h: interrupt
    Note over f: fetch the next command, and so on
```

How to read it: time runs down, the host on the left and the SSD's own CPU on the right. The frontend is the hardware between them: it does the queues and the interrupt, and hands the firmware one command at a time.

## What it does

```python
frontend = ssd.add("frontend", sp.NvmeFrontend())
platform.connect(endpoint.bar0, frontend.bar0)                  # the host's registers
platform.connect(frontend.dma, uplink.target)                   # its way to the host's memory
platform.connect(frontend.irq0, endpoint.irq0)                  # its interrupts to the host
bus.map(frontend.cpu, base=0x1001_0000)                         # the CPU's registers
platform.connect(frontend.cpu_irq, plic.source1)                # its interrupt to the CPU
```

It has two faces.

| Port | What it is |
|---|---|
| `bar0` | The host's register block, 8 KiB: an NVMe controller's registers, and the doorbells after them (🎓 a doorbell is a register the host writes to say it has put a command in a queue). Connect it to a [PCIe endpoint](pcie-endpoint.md), as the stand-in drive's is. |
| `dma` | How it reads commands from the host's memory and writes completions to it (🎓 DMA, direct memory access: the device reaching the host's memory itself). |
| `irq0`, `irq1`, ... | One interrupt line to the host per vector (🎓 an interrupt vector is one of the numbered interrupts a device may raise). The admin queue uses `irq0`. A line may be left unconnected. |
| `cpu` | The register block of the SSD's own CPU, 128 bytes. |
| `cpu_irq` | High while the frontend has something to tell the CPU that the CPU asked to be told. Firmware that polls can leave it unconnected. |

### To the host

It is an NVMe controller, and what the [stand-in drive's page](behavioral-nvme.md) says of registers, doorbells and interrupt lines holds here too: the two share that code. Two things differ, because there is firmware.

- **Ready is the firmware's to say.** Setting `CC.EN` does not make the controller ready. `CSTS.RDY` is what the firmware said of the controller the host has enabled now, and the firmware says so when it has finished starting up. A reset takes it back at once.
- **So the host is told to wait.** `CAP.TO` says one second. A host that has just enabled the controller may find the firmware still booting.

### To the SSD's CPU: the registers

Each is 32 bits wide, except the command.

<!-- regs:nvme_frontend start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `CONTROL` | read, write | What the firmware says of itself. Bit 0 `READY`: The firmware is ready for the host's commands. The host sees it as `CSTS.RDY`. |
| `0x04` | `STATUS` | read, write | What the host has done, and whether a command is waiting. Bit 0 `ENABLED` (write one to clear): The host has enabled the controller. Bit 1 `DISABLED` (write one to clear): The host has disabled the controller, which is a reset. Writing the one says the firmware holds nothing from before it. Bit 2 `COMMAND_WAITING` (read only): A command is waiting. Set for exactly as long as one is. Bit 3 `SHUTDOWN` (write one to clear): The host has asked the controller to shut down (`CC.SHN`), as it does before the power goes, and sees the shutdown under way (`CSTS.SHST`). Writing the one says the firmware has kept what must outlive the power: the host then sees the shutdown complete. |
| `0x08` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise `cpu_irq` while they are set. Bit 0 `ENABLED`. Bit 1 `DISABLED`. Bit 2 `COMMAND_WAITING`. Bit 3 `SHUTDOWN`. |
| `0x0C` | `LIMITS` | read | What the frontend has, for the firmware to tell the host. Bits 15 to 0 `IO_QUEUE_PAIRS`: How many pairs of I/O queues. Bits 31 to 16 `VECTORS`: How many interrupt vectors it has for the host. |
| `0x10` | `COMMAND_QUEUE` | read | Which submission queue the waiting command came from. 0 is the admin queue. |
| `0x14` | `COMPLETION_RESULT` | read, write | The first 32 bits of the completion: the command's answer, for the few that have one. |
| `0x18` | `COMPLETION_STATUS` | read, write | How the command went, laid out as the status field of a completion is, less the phase bit. The other bits read back as zero. Bits 7 to 0 `CODE`: The status code, zero for success. Bits 10 to 8 `TYPE`: Which list of codes that is from. |
| `0x1C` | `COMPLETION_POST` | write | Has the completion of the waiting command posted. Reads as zero. Bit 0 `NOW`: Write a one, and nothing else, to post it. |
| `0x20` | `QUEUE_ID` | read, write | Which queue to create: its identifier, from 1 up. |
| `0x24` | `QUEUE_BASE_LOW` | read, write | Where the queue to create is in the host's memory, the low 32 bits. |
| `0x28` | `QUEUE_BASE_HIGH` | read, write | The high 32 bits of where it is. |
| `0x2C` | `QUEUE_LAST` | read, write | The last slot of the queue to create, which is its size less one. |
| `0x30` | `QUEUE_LINK` | read, write | What goes with the queue to create: a completion queue's interrupt vector, or the completion queue that a submission queue's completions go to. |
| `0x34` | `QUEUE_CREATE` | write | Write which kind of queue, to create the one the five registers before this describe. Reads as zero. 1 `COMPLETION_QUEUE`: Create the completion queue the queue registers describe. 2 `SUBMISSION_QUEUE`: Create the submission queue they describe. |
| `0x40` | `COMMAND[16]` | read | The waiting command, 64 bytes, read whole or a piece at a time. Zeros when none is waiting. |

<!-- regs:nvme_frontend end -->

`0x38` and `0x3C` are reserved, with nothing there. `STATUS` and `INTERRUPT_ENABLE` are where a [command device](command-device.md) has its own, and work the same way: a bit of `STATUS` that can be cleared is cleared by writing a one to it, and `cpu_irq` is high while a bit that is enabled is set.

`STATUS` has two kinds of bit. `ENABLED` and `DISABLED` say what the host has done, and each stays set until the CPU writes a one to it. For `DISABLED` that write means something: see "A reset" below. `COMMAND_WAITING` is the frontend's to say, and is set for exactly as long as a command is waiting.

### One command at a time

The frontend holds one command for the CPU. It fetches the next when the firmware has had this one's completion posted.

- **`COMMAND_WAITING` falls and rises once per command.** The command stops waiting the moment the CPU writes `COMPLETION_POST`, and the next one, if there is one, starts waiting a delta cycle or two later. So `cpu_irq` has a rise for every command, and an interrupt controller that hears rises hears them all.
- **The frontend fills in what it knows.** The completion says which command it is for, which queue that came from and how far the queue has been read, and the firmware never has to. The firmware supplies only how it went.
- **Which command comes next** is the frontend's choice: the lowest-numbered queue with one, so admin commands go first. A command whose completion queue is full is not fetched until the host has made room, which is what keeps a full queue from being written over.

### Queues

The admin queues are the frontend's own: the host says where they are in registers, and the frontend sets them up when the host enables the controller. An I/O queue exists once the firmware has had it created. 🎓 The host asks for one with an admin command, and the firmware decides: is the identifier one the drive has, is the queue a sensible size, does the completion queue it names exist? If so, it passes on where the queue is, and the frontend takes that queue's doorbell from then on.

### A reset

When the host clears `CC.EN` the frontend does its part at once: every queue is gone, the waiting command is gone, a completion not yet posted never will be, the host's interrupt lines fall, and the controller is no longer ready. It sets `DISABLED`, and the firmware does the rest, which is to forget its own record of the queues.

⚠️ The firmware may be in the middle of a command when the reset comes, and the host may enable the controller again and submit before the firmware has even noticed. So the frontend keeps the two apart, with a handshake:

```mermaid
sequenceDiagram
    participant h as the host
    participant f as the frontend
    participant c as the firmware
    h->>f: CC.EN = 0
    Note over f: queues gone, command gone, not ready, DISABLED set
    rect rgb(254, 243, 199)
        Note over f,c: until the firmware acknowledges:<br/>no command is fetched<br/>COMPLETION_POST is taken, and nothing is posted<br/>QUEUE_CREATE is taken, and nothing is created<br/>READY is not heard
    end
    Note over c: forget the queues
    c->>f: write 1 to DISABLED: I have let go of everything from before
    c->>f: write 1 to ENABLED, set READY
    f-->>h: the host sees the controller ready
```

How to read it: time runs down. The shaded band is the stretch in which the frontend ignores the firmware's late work on behalf of the controller that was, so that nothing from before the reset leaks into after it.

- **The acknowledgement is a promise.** Writing a one to `DISABLED` says the firmware holds nothing from before the reset: no command it will still complete, no queue it will still ask for. Firmware does that from wherever it does its work, and not from an interrupt handler while a thread is still busy.
- **Nothing in the window is the firmware's mistake.** The completion of a command the reset took away has nowhere to go, so it is dropped, and not refused.
- **`READY` is only heard when it is true**: the host has the controller enabled, and no reset is waiting to be acknowledged. So firmware that finds both `DISABLED` and `ENABLED` set deals with the reset first, then says it is ready, and need not ask which came last. If the host has disabled the controller again by then, the frontend does not hear it.

### A shutdown

🎓 Before a host switches the power off it asks the drive to shut down, by setting `CC.SHN`, and waits for `CSTS.SHST` to say the shutdown is complete: whatever the drive keeps only in RAM, its flash translation layer's table (the map from the host's block numbers to places in the flash) among it, has to reach the flash first. 🐧 Linux waits five seconds for a drive that does not say how long it takes, and then says the drive was not ready and switches off all the same.

```mermaid
sequenceDiagram
    participant h as the host
    participant f as the frontend
    participant c as the firmware
    h->>f: CC.SHN = 01
    Note over f: SHUTDOWN set, CSTS.SHST = under way
    Note over c: keep the table on the NAND
    c->>f: write 1 to SHUTDOWN
    Note over f: CSTS.SHST = complete
    f-->>h: the host switches the power off
```

How to read it: time runs down. The host asks, the firmware saves what it must, and only its acknowledgement lets the frontend tell the host it is safe to cut the power.

- **The acknowledgement is a promise**, as for a reset: writing a one to `SHUTDOWN` says the firmware has kept what must outlive the power. The SSD's firmware erases the reserve, programs the table and writes the header last ([ssd-firmware.md](ssd-firmware.md)).
- **A reset ends a shutdown**, with any word about it the firmware has yet to give: an acknowledgement after a reset is of the controller that is gone.
- 🎭 **The behavioral NVMe** has nothing to keep: everything is in RAM and goes with the power. Its shutdown is complete as soon as it is asked for.

## What it leaves out

- **More than one command at a time.** A real frontend hands firmware many commands at once, and firmware works on them in whatever order suits the flash. Here they go one by one, which is easy to follow and would be slow. 🚧 Nothing takes time yet, so nothing notices.
- **Deleting a queue.** A queue lasts until the next reset.
- **Checking the host.** The page size and entry sizes in `CC` are taken as read, as on the stand-in drive, and interrupts cannot be masked.
- **`CSTS.CFS`**, the bit by which a controller says it has failed.
- **DMA failures.** A queue at an address where nothing answers is not noticed: the command fetched from it is zeros, and a completion posted to it goes nowhere.
- **Refusals as status.** ⚠️ A write the frontend refuses gets a bus error: a completion with no command waiting, a queue it cannot create (one that exists, an identifier or a vector it does not have, a submission queue whose completion queue is missing, any queue while the host does not have the controller enabled), a write to a register that only says something. Firmware that checks before it asks never sees one, because what a reset takes from under it is not refused.
- **A debugger's hands, on the CPU's side.** A debugger can read the CPU's registers and cannot write them. On the host's side it can do both, as on the stand-in drive, and a write there starts nothing.

## Under the hood

- `src/socpuppet/core/nvme_frontend_logic.h` is the CPU's registers, the one slot, and when a command is fetched and a completion posted, with no simulator in it.
- `src/socpuppet/core/nvme_queues.h` and `nvme_host_registers.h` are what it shares with the stand-in drive: the queues, and the host's register block.
- `src/socpuppet/models/nvme_frontend.h` is the SystemC wrapper: the sockets, the process that does the frontend's work in the host's memory, and the lines.
- `tests/cpp/unit/nvme_frontend_logic_test.cpp` and `tests/cpp/platform/nvme_frontend_test.cpp` say what it does, one behaviour each.
- `python/socpuppet/zephyr_module/drivers/ssd/nvme_frontend.c` is Zephyr's driver for the CPU's side, with its functions in `<socpuppet/drivers/nvme_frontend.h>`. Its interrupt handler switches the frontend's interrupts off and wakes the firmware, which switches them on again when it next waits. 🎓 "A command is waiting" is a level, so a handler that only returned would be entered again at once, for ever.
- 🎭 With a firmware stand-in in the CPU's place (`tests/cpp/support/ssd_firmware.h`), the frontend, the [DMA engine](dma-engine.md), the [flash controller](flash-controller.md) and the [ideal NAND](ideal-nand.md) together pass the NVMe contract, `tests/cpp/contracts/nvme_contract.h`, every item the stand-in drive is held to.
