# Accelerator card

One AI accelerator card, from its host's side and from inside: what the host hands it (a program, then inputs), how a request travels to the card and its answer back, what stops a run, and what a reset forgets. 🌱 New to scale-up? [Scale-up, from the start](../scale-up.md) has the words and the reading order, and this page is the second stop, after [the blade's lab](../labs/blade.md).

`socpuppet.boards.accelerator` · the 🧵 runtime is `socpuppet.accelerator_host`

## What it stands for

An AI accelerator card: a card in one of a server's [PCIe](../pcie.md) slots, which the server hands a neural network to, and then the network's inputs, and gets its answers back. The server is the card's **host**. 🎓 Qualcomm's Cloud AI 100 is one, and Linux's `qaic` driver is how a host speaks to it; the shape of this card's host interface is borrowed from that driver's public description, and from NVMe's queues. It claims compliance with neither.

The card is a small computer of its own (an SoC, a system on a chip), as the [SSD](ssd-firmware.md) is: a RISC-V CPU, the **firmware** that CPU runs to work the card (a [Zephyr](https://zephyrproject.org) application; Zephyr is a small operating system for such chips), memory for programs and their tensors, and four devices the firmware drives. 🎓 A **tensor** is a block of numbers, a matrix or the like, and a network's inputs, weights and answers are all tensors.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 340}}}%%
flowchart TB
    subgraph hostg["the host"]
        rt["🧵 the runtime: sp.Card"]
        rings["in the host's memory: the request ring, the response ring,<br/>and buffers for programs, inputs and outputs"]
        rt --> rings
    end
    subgraph card["the card · a SoC of its own"]
        ep["PCIe endpoint · BAR0: 4 KiB of registers"]
        fe["accelerator frontend<br/>the rings' heads and tails, the doorbell, RESET, ABORT"]
        cpu["RISC-V CPU + Zephyr firmware (or 🎭 a Python script)"]
        dma["DMA engine"]
        eng["🎭 tensor engine<br/>🧵 Python does the arithmetic"]
        port["scale-up port"]
        mem["card memory, 16 MiB or more:<br/>programs and their tensors"]
        ep -- "bar0" --> fe
        fe -. "cpu_irq" .-> cpu
        cpu --> fe
        cpu --> dma
        cpu --> eng
        cpu --> port
        dma -- "local" --> mem
        eng -- "local" --> mem
        eng -- "remote" --> port
        port -- "local" --> mem
    end
    peers["🎭 the scale-up switch, and the other cards beyond it"]
    rt -- "PCIe: registers" --> ep
    dma -- "PCIe: DMA,<br/>through the endpoint" --> rings
    fe -. "irq0: MSI-X" .-> rt
    port <== "scale-up link" ==> peers
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class eng,peers standin
    class ep pcie
    class port link
    class mem,rings memory
```

How to read it: the host is at the top and the card's own computer beneath it. The host reaches only the endpoint's **registers**, numbered words that a device shows its host: writing one tells the card something, and reading one asks. They are in the card's BAR0, the piece of the host's address map that PCIe gives them. Everything bigger than a register (a request, a program, an input, an output) the card's firmware fetches from the host's memory itself, with its DMA engine: **DMA**, direct memory access, is a device reading and writing its host's memory at addresses the host gave it. The firmware drives four devices through their registers (the plain arrows out of the CPU), and three of them, the DMA engine, the tensor engine and the scale-up port, read and write the card's memory themselves, with no firmware in the way. Dotted lines are interrupts, and the two drawn are the frontend's: one to the card's CPU and one to the host. The DMA engine, the tensor engine and the port each have one to the CPU as well, left out to keep the picture clear.

- The [accelerator frontend](accelerator-frontend.md) is what the host's registers are: where the rings are, and the slot at each end of them.
- The [DMA engine](dma-engine.md) is the SSD's, borrowed whole: the firmware copies each request in with it, and each response, each program and each input and output across.
- 🎭 The [tensor engine](tensor-engine.md) is a stand-in for an NPU (a neural processing unit, the part of a real card that does the arithmetic): a simplified model that carries out a list of steps on tensors in the card's memory, with Python doing the arithmetic.
- A card described with `engines=n`, up to 16, has so many tensor engines, all on the one memory and the one port. The picture has one ([several engines](#several-engines)).
- The [scale-up port](scale-up-port.md) is the card's end of a [scale-up link](scale-up-link.md) to other cards: the tensor engine reaches their memory through it, and they a window of this card's. It is on every card, and joined to a switch only on a board that asks for one (`scale_up=True`). A **board** is the description of a whole machine to simulate, which SoCs it has and how they are joined, and a Python function writes one: here `accelerator`.
- The [scale-up forwarder](scale-up-forwarder.md) is only on a card described with `neighbours=n`: links straight to n other cards, with no switch, and what arrives for another card sent on in hardware. The picture leaves it out. The host reaches its registers, and the firmware does not know of it.
- The card's memory is RAM the host never sees. Its BAR0 is registers alone, 4 KiB of them (4 KiB more on a card with [telemetry](#telemetry), and 2 KiB more on a card with a forwarder), and everything the host sends crosses by DMA.
- The frontend also holds the card's straps (🎓 what a real card's firmware reads from fuses and pins set when it is made): its serial number, how much memory it has and how many engines. The board sets them, and the firmware reads them as it starts, so one firmware image runs on a card of any size.

🎭 Where there is no CPU, a Python script stands in for the firmware: `scripted_firmware()`, from `socpuppet.boards.accelerator`. It does what the Zephyr firmware does, section for section, and the two are held to the same contract.

## What it does

### A run, end to end

The host and the card talk through two **rings** in the host's memory. A ring is a queue: a fixed row of slots, used round and round. The host puts **requests** in one, and the card puts a **response** to each in the other. The pair of them, with what makes it work, is a **channel**. Every card has one, and a card that several programs share has more, a pair of rings for each ([several users of one card](#several-users-of-one-card)). Four words name what moves:

- A **program** is what the card runs: a list of steps (multiply, add, copy…) and the weights they use. The host loads it once, with a `LOAD` request, and is given a **handle**, a number to name it by afterwards.
- A **run** is one go through a program's steps, on one input: an `EXECUTE` request.
- The **doorbell** is a register the host writes to say "there is something new in the request ring".
- An **interrupt** is how one part tells another "look now" without being asked. The card's is MSI-X, PCIe's kind: a message to the host. A card has one *vector*, one message it can send, which says there are responses; a card with more channels has one more for each, and a card of [the grid](../grid.md) has one after those, which says a link to a neighbour has changed ([the forwarder](scale-up-forwarder.md#each-neighbours-link)).

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant rt as 🧵 the runtime (the host)
    participant fe as the frontend
    participant fw as the card's firmware
    participant dma as the DMA engine
    participant eng as 🎭 the tensor engine
    rt->>rt: write an EXECUTE request into the request ring,<br/>and the input into a buffer
    rt->>fe: REQUEST_TAIL: the doorbell
    fe-)fw: cpu_irq: DOORBELL
    fw->>dma: copy the request in from the host's ring
    fw->>dma: copy the input in, to the program's INPUT_OFFSET
    fw->>eng: LIST_ADDRESS, LIST_LENGTH, COMMAND = RUN
    Note left of eng: carries out the steps<br/>on the card's memory, and across<br/>the scale-up link where a step says so
    eng-)fw: irq: DONE
    fw->>dma: copy the output out, to the host's buffer
    fw->>dma: copy the response out, into the response ring
    fw->>fe: RESPONSE_TAIL
    fe-)rt: irq0, if the response ring was empty
    rt->>rt: read the response: its ID and STATUS
    rt->>fe: RESPONSE_HEAD: the acknowledgement
```

How to read it: time runs down the page, for one `card.run(...)`, from the host's doorbell to its answer. Every copy between the host's memory and the card's is the firmware's doing, through the DMA engine; the host only writes two registers. A `LOAD` is the same with a program's image in place of the input and no run of the engine. The names in capitals are registers and fields. The frontend's (`REQUEST_TAIL`, `RESPONSE_TAIL`, `RESPONSE_HEAD`) are on [its page](accelerator-frontend.md), the tensor engine's (`LIST_ADDRESS`, `LIST_LENGTH`, `COMMAND`) on [its page](tensor-engine.md), and the rest in [the tables](#messages) further down.

### 🧵 A host, in Python

The **runtime** is the software on the host that does the host's half of the picture above, so that a program of yours says "load this" and "run that": `sp.Card`, from `socpuppet.accelerator_host`. 🎓 A real card comes with one too, a library from its maker.

`bring_up_the_card()` finds the card on the host's PCIe bus by its vendor and device ID, enables it, and hands back a `Card`.

The example below is the smallest board with a card: 🎭 a scripted host, which is a Python function inside the simulation standing where a server's CPU and software would, and one card with 🎭 the stand-in for its firmware. It needs nothing but the build, and runs as it is: `PYTHONPATH=python uv run python the_file.py` in a checkout.

```python
import numpy as np
import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

weights = np.arange(12, dtype="<f4").reshape(3, 4)

program = sp.Program()
x = program.input(2 * 3 * 4)                     # a 2 by 3 matrix of floats
w = program.constant(weights)
y = program.scratch(2 * 4 * 4)
program.step(ops.MATMUL, [x, w], y, parameters=(2, 3, 4))
program.output(y)

answers = []

def host():
    card = yield from bring_up_the_card()
    handle = yield from card.load(program.image())
    spam = np.ones((2, 3), dtype="<f4")
    answers.append((yield from card.run(handle, spam.tobytes(), 2 * 4 * 4)))
    yield from card.close()

board = accelerator(host=host, firmware=scripted_firmware().script)
board.platform.build()
# The card never stops by itself, so run until the host has its answer.
board.platform.run_until(lambda: answers, timeout=sp.ms(100))
print(np.frombuffer(answers[0], dtype="<f4").reshape(2, 4))
```

It prints the product of a 2 by 3 matrix of ones and the weights:

```text
[[12. 15. 18. 21.]
 [12. 15. 18. 21.]]
```

**With the card's real firmware.** Leave `firmware=` out, and the card has a RISC-V CPU, which needs the Zephyr firmware loaded into it after `build()`. `images.find` hands back the image a checkout has built (`uv run firmware/build.py zephyr`), or fetches the released one the first time where nothing is built ([how images are found](../boot-your-firmware.md)):

```python
from socpuppet import images

board = accelerator(host=host)
board.platform.build()
board.platform.load_elf(
    images.find("accelerator_socpuppet_accelerator.elf"), via=board.card.cpu.socket
)
```

The answer is the same, and the host's code does not change: the two firmwares are held to one contract.

**What else a `Card` has:**

- `card.execute` starts a run and returns a `Job`, and `card.wait(job)` waits for it, so several can be in flight at once. `card.run` is the two together, and `program.output_length` says how long the output is. Both take `entry=`, for [a program of several entries](#a-program-of-several-entries).
- `card.start_load` sends a program and `card.finish_load` waits for the card to have loaded it, the same way: `card.load` is the two together, and a host with several cards sends each its program before it waits for any ([`load_together`](../blade.md#the-collectives)).
- A response that is not OK raises `sp.AcceleratorError`, which carries the status and the detail.
- `card.open_channel()` gives another user of the card a channel of its own, on a card made with some ([several users of one card](#several-users-of-one-card)).
- `card.identify()` gives the card's `sp.Identity`: how much memory it has and has free, how many programs it holds, its serial number, which version of this interface it speaks, and which firmware it runs (`"socpuppet zephyr"`, or `"socpuppet script"` for the stand-in).

### A program

🎓 A program is what a compiler for a real NPU makes of a network: the steps, and the weights they use. Here it is one image: a list of the tensor engine's own **descriptors**, each a record of 64 bytes that says one step (which operation, where its operands are, where its result goes), and then the constants. 🎓 [An early experiment](../history/blade-software-spike.md) tried several shapes for a program, and this is the one it calls shape B. `sp.Program` makes one from tensors and steps, and works out where each tensor goes.

```mermaid
flowchart LR
    subgraph memory["on the card: MEMORY bytes"]
        direction LR
        subgraph image["the image: IMAGE_LENGTH bytes, what a LOAD copies"]
            direction LR
            header["header"] --- steps["steps<br/>STEPS descriptors,<br/>64 bytes each"] --- constants["constants:<br/>the weights"]
        end
        room["input · scratch · output<br/>room the LOAD leaves after the image"]
        constants --- room
    end
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class room memory
```

How to read it: a program's bytes in order, from its first on the left. The inner box travels from the host; the room after it exists only on the card, and is where each run's input, working tensors and output live.

In the image, each address in a step counts from the image's first byte. A LOAD copies the image whole into a piece of the card's memory `MEMORY` bytes long, the first that fits, and adds where it went to each address. An EXECUTE copies the input to `INPUT_OFFSET`, has the tensor engine carry out the steps, and copies the output from `OUTPUT_OFFSET` back to the host. One execute is one run of the steps, start to finish. (A program may have [several lists of steps to choose from](#a-program-of-several-entries); most have one.)

💡 **A program's memory is its own from its LOAD to its UNLOAD**, and nothing clears it between runs: what a step wrote in one run is there for the next. That is how a program keeps something from run to run, a language model's [key-value cache](tensor-engine.md#a-key-value-cache) say. ⚠️ Nothing clears it before the first run either. The room after the image starts with whatever that memory last held, so a program reads only what it has written. The one exception is the piece that other cards may write to (what the program *exports*, below), which starts as zeros. A reset, or an UNLOAD, and it is gone.

**A program may also use the [scale-up link](scale-up-link.md#a-program-that-uses-the-link)**: a step's tensor may be another card's, and the program may *export* a piece of its own memory, which is to say let the other cards reach it.

- A program that exports is in the header's second layout, or its third if it has [several entries](#a-program-of-several-entries). A LOAD leaves another card's addresses as they are, and opens the port's window on what the program exports.
- The port has one window, so one program at a time may export: another's LOAD is refused with `NO_ROOM` until the first's UNLOAD closes it, and it makes no difference whose the other is: [two users](#several-users-of-one-card) of a card have the one window between them. The runtime's error says so.
- `IDENTIFY` says the card's accelerator ID, whether its link is up and which of the switch's ports it is on.

### A program of several entries

A program's steps are one list with no branches, and each tensor in it has one size. That is a poor fit for a network that is run in more than one shape: a language model takes a prompt's tokens together, then one token at a time, and both runs read the same weights and write the same [key-value cache](tensor-engine.md#a-key-value-cache). Two programs cannot do it, because a program's memory is its own.

So a program may have several **entries**. An entry is one way into the program: some of its steps, in a row, with an input and an output of their own. The entries share everything else the program has: its weights, the tensors it keeps from run to run, and what it exports. An `EXECUTE` says which entry it runs in its `ENTRY` word, counted from 0.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 340}}}%%
flowchart TB
    host["the host: an EXECUTE says which entry"]
    subgraph program["one program"]
        direction TB
        subgraph e1["entry 1"]
            direction TB
            i1["its input"] --> s1["its steps"] --> o1["its output"]
        end
        subgraph e0["entry 0"]
            direction TB
            i0["its input"] --> s0["its steps"] --> o0["its output"]
        end
        shared["what both use:<br/>the weights · what the program keeps from run to run · what it exports"]
        s0 <--> shared
        s1 <--> shared
    end
    host -- "ENTRY = 0" --> e0
    host -- "ENTRY = 1" --> e1
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    classDef entry fill:#bfdbfe,stroke:#1d4ed8,color:#000
    class shared memory
    class i0,s0,o0,i1,s1,o1 entry
```

How to read it: the host is at the top and the card's memory below. A run goes down one blue column, the one its `EXECUTE` names, and the green box is the memory both columns read and write, which is how one entry's run finds what another's left.

`program.entry()` begins another entry and hands back its number, and what is written after it (`input`, the steps, `output`) is that entry's. `card.run(..., entry=)` runs it. The example is the one above with a program of two entries: entry 1 starts a sum from two pairs of numbers, and entry 0 adds one pair more to it.

```python
import numpy as np
import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

FLOAT = 4


program = sp.Program()
total = program.scratch(2 * FLOAT)               # kept from run to run

x = program.input(2 * FLOAT)                     # entry 0: one pair more
program.step(ops.ADD, [total, x], total, parameters=(1, 2))
program.output(total)

two_pairs = program.entry()                      # entry 1: start with two
pairs = program.input(4 * FLOAT)
first = program.part(pairs, 0, 2 * FLOAT)
second = program.part(pairs, 2 * FLOAT, 2 * FLOAT)
program.step(ops.ADD, [first, second], total, parameters=(1, 2))
program.output(total)

answers = []

def host():
    card = yield from bring_up_the_card()
    handle = yield from card.load(program.image())
    spam = np.array([1, 2, 3, 4], dtype="<f4").tobytes()
    eggs = np.array([10, 20], dtype="<f4").tobytes()
    yield from card.run(handle, spam, 2 * FLOAT, entry=two_pairs)
    answers.append((yield from card.run(handle, eggs, 2 * FLOAT)))
    yield from card.close()

board = accelerator(host=host, firmware=scripted_firmware().script)
board.platform.build()
board.platform.run_until(lambda: answers, timeout=sp.ms(100))
print(np.frombuffer(answers[0], dtype="<f4"))
```

It prints what the two runs summed between them, `[14. 26.]`: 1 + 3 + 10, and 2 + 4 + 20.

- **A program of one entry is the program of before.** `sp.Program` writes it in the layout it always had, with no table, and every card takes it. An `EXECUTE` that says nothing of entries has a 0 in `ENTRY`, and runs it.
- **An entry the program has not is refused, and nothing runs.** The status is `BAD_ENTRY`, which is not a fault: the card and the program are as they were, and the next request is answered as usual. The input and the output of an `EXECUTE` are the lengths its entry says, or it is `BAD_LENGTH`.
- **A `LOAD` checks every entry.** Each step is checked whichever entry it is in, so a step that names memory outside the program is `BAD_PROGRAM` at the load, as it always was; and so is an entry whose steps are not the program's, or whose input or output is outside its memory. The card keeps the table for itself at the load, so a program that wrote over its image could not change where its entries go.
- **A card keeps 16 entries of a program at most.** A table of more is `BAD_PROGRAM`, and `sp.Program` will not begin a seventeenth.
- **A step that fails is counted from its entry's first**, in the response's `DETAIL`.

🎓 **What it stands for.** Real runtimes for accelerators have the same thing under other names, because a compiled network has fixed shapes and a language model needs two of them.

| Where | What it calls it | What is shared |
|---|---|---|
| Google's LiteRT (TensorFlow Lite) | A model's **signatures**: named ways in, each with its own inputs and outputs. Its converter for language models writes one signature that decodes a token, and one for each length of prompt it is asked for. | The weights, which the file holds once. |
| Apple's Core ML | A **multifunction model**: several functions in one package, one chosen by name when the model is loaded. | The weights, which the package holds once. |
| Qualcomm's AI Engine Direct (QNN) | Several **graphs** in one context binary: for a language model, one that takes a prompt of 128 tokens and one that takes a single token. | The weights, by what it calls weight sharing. |

⚠️ What those say they share is the weights. Their public examples hand the key-value cache in and out of each run as a tensor (LiteRT's converter, Qualcomm's models), or keep it in a state the host makes and passes along (Core ML). Ours keeps it on the card, in the program's memory, where every entry finds it: the cache never crosses to the host, which is the point of a card that keeps one, and it is this model's choice and not something those three are known to do.

What ours leaves out:

- **Names.** An entry is a number, and what each is for is the host's to know. The real ones are found by name.
- **Named inputs and outputs.** An entry has one input and one output, each a run of bytes the host lays out, as a program always had.
- **A check that the entries agree.** Nothing says which tensors the entries share or that they read them the same way: that is the compiler's work, here `sp.Program`'s and [the lowering](../torch-backend.md)'s.
- **Shapes that change.** Each entry's shapes are still fixed. A prompt of a length no entry has is the host's to fit: pad it to an entry's, or give it in several runs.

### Four cards

`accelerator(host=..., cards=4)` puts four cards beneath the scripted host, each beneath a PCIe root port of its own, as cards in a server are. 🎓 The **root complex** is the part of a host where PCIe begins, and a **root port** is where one link leaves it: a slot's worth. `bring_up_the_cards()` opens every card the scan finds and hands back a `Card` for each, in bus order.

- **Each card has its own of everything the host gives**: a MiB of the host's address map for its registers, a number at the host's MSI receiver for each interrupt vector it has (one for the control channel, one for each [data channel](#several-users-of-one-card), and one each for a forwarder and for its errors; the receiver has 32, and once they have gone round the cards share them), and a share of the host's memory for its rings and buffers.
- ⚠️ **The first card's name has no number.** On the board the cards are `card`, `card1`, `card2` and `card3`: socpuppet names the first of anything plainly and numbers the rest from 1. Counted, they are cards 0 to 3: card n is `board.cards[n]`, its serial number is n, and what a program prints says `card 0`. So `card` and card 0 are one card, and on [the grid's](../grid.md) pages the same thing is called a chip.

```mermaid
flowchart LR
    host["🎭 the scripted host<br/>root complex, bus 0"]
    host --> rp0["root port 0<br/>00:00.0"] == "PCIe link" ==> c0["card · bus 1<br/>serial number 0"]
    host --> rp1["root port 1<br/>00:01.0"] == "PCIe link" ==> c1["card1 · bus 2<br/>serial number 1"]
    host --> rp2["root port 2<br/>00:02.0"] == "PCIe link" ==> c2["card2 · bus 3<br/>serial number 2"]
    host --> rp3["root port 3<br/>00:03.0"] == "PCIe link" ==> c3["card3 · bus 4<br/>serial number 3"]
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    class rp0,rp1,rp2,rp3 pcie
```

How to read it: each card sits alone on a bus of its own beneath a [root port](pcie-root-port.md), as a card in a server's slot does, so the host tells the cards apart by bus number and each by its serial number.

- 🎭 **With the stand-in, each card needs a script of its own**, since each keeps what it knows of its own card: `firmware=[scripted_firmware().script for _ in range(4)]`.
- **With Zephyr, each card's firmware is loaded through its own CPU**: `for card in board.cards: board.platform.load_elf(image, via=card.cpu.socket)`.
- **A host has jobs in flight on every card at once** by calling `execute` on each before it `wait`s for any.
- **The scripted host has room for six cards**, a MiB of its window for each port.

🧦 On [the blade](../blade.md) four cards on a [scale-up link](scale-up-link.md) share a small transformer, split across them.

### One runtime on every host

So far the host has been a script inside the simulation. The same runtime also drives the cards from hosts nearer the real thing, and nothing above it changes. It speaks to the card through a **driver**, a small class that carries its register writes and its buffers to the card, and the driver is the only part that knows what the host is. There are two drivers, and between them four roads to the card.

🎓 Five words from Linux, which this section leans on and the rest of the page does not:

| Word | What it means |
|---|---|
| **kernel driver** | The part of an operating system that owns a device. Programs reach the device through it, and never touch the device's registers themselves |
| **ioctl** | A call a program makes on an open device file (here `/dev/accel/accel0`) to ask its kernel driver for something: "send this request" |
| **mmap** | A call that puts a piece of a device's memory, or the kernel's, into a program's own address space, so that the program reads and writes it as ordinary memory |
| **VFIO** | Linux's way of handing a whole PCIe device to an ordinary program, registers, DMA and interrupts, with no kernel driver written for it |
| **vfio-user** | VFIO's protocol sent over a socket, so that the device can be another program: here the simulation. QEMU, the emulator that runs a virtual machine, speaks it |

```mermaid
flowchart TB
    subgraph same["the same on every host"]
        direction LR
        fm["🧵 sp.FabricManager"] ~~~ col["🧵 the collectives:<br/>run_together"] ~~~ rt["🧵 the runtime:<br/>sp.Card"]
    end
    same --> pcie["PcieCardDriver<br/>the card's registers, and memory its DMA reaches"]
    same --> accel["AccelCardDriver (socpuppet.accel)<br/>an ioctl and an mmap"]
    pcie --> h1["🎭 the scripted host<br/>a script inside the simulation"]
    pcie --> h2["UserSpaceHost + VfioUserFunction<br/>this machine's Python, a vfio-user client"]
    pcie --> h3["UserSpaceHost + VfioFunction<br/>🐧 a program in a Linux, through VFIO"]
    accel --> h4["🐧 the kernel's driver, socpuppet_accel<br/>/dev/accel/accelN"]
    h1 -- "a simulated root complex,<br/>PCIe link and endpoint" --> card["the card"]
    h2 -- "sp.VfioUserHost" --> card
    h3 -- "QEMU, then sp.VfioUserHost" --> card
    h4 -- "QEMU, then sp.VfioUserHost,<br/>or the simulated RISC-V host's root port" --> card
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    class pcie,accel pcie
```

How to read it: the top box is the software a test of scale-up exercises, and it is the same code whichever road it takes to the card. The two orange boxes are the drivers, and the row beneath them the four roads: what the driver's calls go through on their way to the card.

- **`PcieCardDriver`** writes the card's registers itself, and puts the rings and buffers in memory the card's DMA reaches. Three roads use it:
  - 🎭 the scripted host, inside the simulation;
  - a plain Python program on this machine, outside the simulation, as a vfio-user client ([how](vfio-user-host.md#a-program-of-this-machines-drives-the-cards));
  - 🐧 a program in a Linux, through VFIO ([how](vfio-user-host.md#a-program-in-the-guest-drives-a-card)).

  For the two outside the simulation, `socpuppet.user_space.UserSpaceHost` carries out each register and memory access on the card's function.
- **`AccelCardDriver`** (`socpuppet.accel`) touches no register: it asks the card's Linux kernel driver, a module of the repo's, with an ioctl, and shares its buffers with it by mmap ([card-linux-driver.md](card-linux-driver.md)). It is the fourth road, and the nearest to how a real card is used.

💡 [The cast](../scale-up.md#the-cast) counts four hosts too, by where the host's software runs, and the two fours are not the same four. Its script and its plain Python program are the first two roads. Its Linux in a QEMU guest takes either of the last two, and its Linux on the simulated RISC-V host takes the last.

Where that Linux is:

- 🐧 **On the simulated RISC-V host.** socpuppet's host board, the simulated server whose RISC-V CPU boots Linux ([linux.md](../linux.md)), carries cards beside or instead of its drives: `host(cards=4, root_ports=True)`, from `socpuppet.boards.host`, has four cards with 🎭 the stand-in for their firmware on the links after the drives', and `board.cards` has them; with `card=add_accelerator`, from `socpuppet.boards.accelerator_card`, each has a CPU of its own to load the Zephyr firmware into. Linux finds each on a bus of its own, places its registers in its port's window and sees its MSI-X capability. The kernel socpuppet's released Linux image has was built with no driver for the card; [the card's Linux driver](card-linux-driver.md#on-the-simulated-risc-v-host) is built beside it, and with `scale_up=True` Linux brings the fabric up across the cards too.
- 🐧 **In a QEMU guest**, a virtual machine of this machine's own: `guest_accelerator(cards=4)`, from `socpuppet.boards.guest_accelerator`, puts an [`sp.VfioUserHost`](vfio-user-host.md) in front of each card, which serves it to the guest over a socket of its own, and the guest's Linux finds each on its PCI bus. It takes a build with libvfio-user, QEMU 10.1 or later, and the guest `tools/build_guest.py` builds ([setup.md](../setup.md#8-vfio-user-optional)). A program in the guest drives each card with the runtime's `Card`, through VFIO (`socpuppet.vfio` and `socpuppet.user_space`, [vfio-user-host.md](vfio-user-host.md#a-program-in-the-guest-drives-a-card)) or through the kernel driver.

### When a run is stopped

On a board with a [scale-up link](scale-up-link.md), a program may wait for another card: a `WAIT` step waits for a word of this card's memory that the other card adds to when its data has landed. Such a run waits as long as the other card takes, and the firmware has no patience of its own, so a run is stopped from outside it, for one of two reasons:

- **The host asks.** `card.abort(job)`, with the `Job` that `card.execute` returned for one of this card's runs, writes that run's request ID to the frontend's `ABORT`: that run, and every run sent before it that the card has not yet answered, ends with the status `ABORTED`, whether it had started or not. 🎓 It is NCCL's `ncclCommAbort`: a run that waits for a peer that will never come waits for ever otherwise, and only the host, which sees every card, knows the peer is gone.
- **The card's link goes down.** The firmware watches its scale-up port while its engines work, and stops each that is on a run of a program that [uses the link](card-engines.md#when-something-goes-wrong): the run ends with `LINK_DOWN`. If its host aborts it as well, [the worse reason wins](card-engines.md#when-a-run-is-stopped-or-a-user-leaves), which is the link.

Either way the firmware has the engine `ABORT` the list, and `DETAIL` says the step it stopped at. A run that had already finished when the abort came is answered as it went, and not as aborted.

⚠️ **Load the programs again after an abort.** A *collective* is a step several cards take together, such as adding their tensors up ([the blade](../blade.md#the-collectives)), and the words the cards wait on are its *flags*. An aborted collective leaves its flags half counted, so a program that has been part of one is loaded again before the group runs again: what a program exports starts as zeros at each `LOAD`.

### A reset

`card.reset()` resets the whole card, as at power-on, through the frontend's `RESET` register.

- **What the card forgets**: its CPU starts its firmware again, and its frontend, tensor engines, scale-up port and the CPU's interrupt controller forget everything. So its programs are gone, and so is its accelerator ID (its address on the scale-up link), and its link goes down until the firmware trains it again. A card's [forwarder](scale-up-forwarder.md#each-neighbours-link), if it has one, forgets as well: its table, its ready mark and its links to its neighbours.
- **What the runtime does next**: it enables the card again, as `bring_up_the_card()` did, and waits for the firmware to say it is ready. A card with no flash it [boots](#a-boot-from-the-host) first.
- **Handles from before are stale.** One is refused with `sp.StaleHandle`, before anything is sent, because the card gives handles from 1 again and the same number may now be another program's. A plain number, which says nothing of when it was given, is sent as it is.
- **A reset can come in the middle of a request**, between two of the steps that send it or wait for its answer, when a host does several things at a time. The request is lost then: `sp.CardWasReset`, or `sp.StaleHandle` if its handle had not been looked at yet. On a [channel](#several-users-of-one-card) it is `sp.ChannelLost`. The card as it is after the reset never gets a request from before. If the answer had come by then, it is good. What is asked while other steps of the host's are still in the middle of `reset()` or `recover()` is refused with `sp.CardWasReset` too, a second `reset()` among it: let the first end, and ask again. ⚠️ That is for steps that take turns in one thread. Two threads may not share a `Card`.
- 🚧 **One way in is open.** A doorbell that was decided before the reset, and reaches the card only once another user has the same channel, is taken for that user's. It takes a host that holds a step back while it carries out others', which none of socpuppet's does.
- 🎓 **What it stands for**: a card's own reset, a register in its first register block, which is the smallest reset a real card gives its host (Qualcomm's AI 100 has one, in the interface its host manages it through). It needs none of PCIe's own resets, which are bigger and which this model does not have, and the PCIe link stays up.

**A card that somebody else reset**, with a write to `RESET` of their own, is not enabled any more, and its runtime sees that at its next look:

- `card.check(handle)` then refuses every handle from before as stale and leaves the card as it is, and `card.recover()` enables it again. Sending a request recovers it first, so that it can answer.
- A run the card was in the middle of is lost: the card has forgotten it and will never answer, so `card.wait(job)` raises `sp.CardWasReset`.
- 💡 The runtime finds out because it never waits for an interrupt longer than `LOOK_AGAIN`, 10 ms of simulated time: a reset card says nothing, and nor do the cards waiting for its part of a collective.

```mermaid
flowchart TB
    reset(["the host writes<br/>RESET.CARD"]) --> fe["the frontend:<br/>as at power-on, but for its straps;<br/>the rings are gone"]
    fe -- "card_reset,<br/>high for a microsecond" --> cpu["the CPU:<br/>starts its firmware again"]
    fe -- "card_reset" --> eng["🎭 each tensor engine:<br/>a list being carried out stops"]
    fe -- "card_reset" --> port["the scale-up port:<br/>no ID, no window,<br/>its link goes down"]
    cpu --> lost(["every program and handle is gone,<br/>and a run in flight is never answered"])
    port --> told(["the switch is told:<br/>PORT_STATUS says CHANGED"])
```

How to read it: one write, and what each part of the card forgets. What stays is the PCIe link, and the straps: the card's serial number and memory size. The host then sets its rings up and enables the card again, and the fabric manager gives it its ID again ([when a link changes](scale-up-link.md#when-a-link-changes)).

**The card may be busy when the reset comes**, and nothing its old firmware was doing gets into the card that starts again. From the host's write on, the frontend does not listen to the card's CPU, and for as long as `card_reset` is high a [bus isolator](bus-isolator.md), a gate between the CPU and everything else on the card, is shut: a write is lost and a read is all zeros. The CPU itself asks nothing more of the bus from its reset until it starts over. (One store to memory may still land, [the CPU's page](dbt-rise-cpu.md) says how, and memory is not reset anyway.) So the host may set its rings up and enable the card in the same instant as it resets it, and the new firmware finds that and nothing else. 🎓 A real chip has gates like these around any part of it that can be reset while the rest runs on.

⚠️ **A card that will be reset has to start the way silicon does.** `platform.load_elf` is the quick way to load Zephyr: it puts the firmware straight into the card's RAM, variables and all, once. A reset then starts the firmware again with its variables as the last run left them, not as they began, which no firmware is written to expect. So a card whose host resets it is built with `accelerator(boot=from_rom)`: the firmware is kept in the card's flash (memory that keeps its contents), and each time the card starts, a small program in its ROM copies the firmware afresh into RAM and jumps to it. `tests/python/test_accelerator_contract.py` shows how. A card can also have no flash at all, `boot=from_host`, and be handed its firmware by its host after each reset: [a boot from the host](#a-boot-from-the-host).

🐧 Through the card's Linux driver it is the same: the runtime's `card.abort(job)` and `card.reset()` are its `ABORT` and `RESET` ioctls, and a program that closes the card with runs in flight has them aborted for it ([card-linux-driver.md](card-linux-driver.md#the-user-api)).

### A boot from the host

A card can be made with no flash, the memory that keeps its contents with the power off, and then the card has no firmware of its own to start. `accelerator(boot=from_host)` describes one. Its CPU starts in a **ROM**, a small program fixed when the chip was made, and the card's host hands it the rest, at power-on and after every reset:

- **The loader**, a small program whose one job is to fetch bigger ones. The ROM takes it from the host.
- **The firmware**, which the loader then asks the host for.

💡 A bigger firmware takes longer to start, since the loader works out a CRC (explained below) of every byte, with a CPU that does ten instructions in a microsecond: 1.8 ms for each kilobyte. With the firmware's 29 KB, a program that exports a megabyte is loaded 98 ms after power-on. That was measured, and the tests allow 150 ms.

Each crosses as a [boot image](boot-image.md): the program's bytes behind a short header with a CRC, a sum that shows up damage. How far the card has got is its **stage**: `STARTING` until its ROM has spoken, and then `ROM`, `LOADER` and `FIRMWARE`. 🧪 [The card boot lab](../labs/card-boot.md) is a session with such a card, booted well and badly. What passes between the two sides, register by register, is on [the frontend's page](accelerator-frontend.md#a-boot-from-the-host). This section is what a host's program sees of it, which is one more argument:

```python
import socpuppet as sp
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host

logs = []

def host():
    card = yield from bring_up_the_card(images=scripted_images())
    logs.append(card.boot_log)
    yield from card.close()

board = accelerator(host=host, firmware=scripted_firmware().script, boot=from_host)
board.platform.build()
board.platform.run_until(lambda: logs, timeout=sp.ms(100))
print(logs[0], end="")
```

It prints the card's **boot log**, what its ROM and its loader said as it booted:

```text
rom: stand-in loader: 25 bytes to 0x40001000, jumping to 0x40001000
loader: stand-in firmware: 27 bytes to 0x40001100, jumping to 0x40001100
```

🎭 The card here has the stand-in for its firmware, which plays the ROM and the loader before its own part. It copies each image in, checks it and speaks of it as the real two do, and runs neither, because a script runs no instructions. So `scripted_images()` are two small images whose programs are a sentence each.

**With the real programs.** Leave `firmware=` out, and the card has a RISC-V CPU, which runs [the real ROM and loader](../../firmware/accelerator_boot/README.md) and then the Zephyr firmware. That page has what each does and every line it can print. Only the ROM's program is loaded from outside, since silicon has it from the factory, and `real_images()` is the other two, found by `images.find` as any firmware is:

```python
import socpuppet as sp
from socpuppet import images
from socpuppet.boards.accelerator import accelerator, bring_up_the_card, real_images
from socpuppet.boards.boot import from_host

logs = []

def host():
    card = yield from bring_up_the_card(images=real_images())
    logs.append(card.boot_log)
    yield from card.close()

board = accelerator(host=host, boot=from_host)
board.platform.build()
board.platform.load_elf(images.find("rom_accelerator.elf"), via=board.card.cpu.socket)
board.platform.run_until(lambda: logs, timeout=sp.ms(500))
print(logs[0], end="")
```

It prints the same two lines, about other programs (an image's name has room for 32 characters):

```text
rom: loader_accelerator: 2145 bytes to 0x2003d000, jumping to 0x2003d000
loader: accelerator_socpuppet_accelerato: 20700 bytes to 0x20000000, jumping to 0x20000000
```

The host here is the 🧵 runtime. 🐧 On Linux it is the card's driver, which reads the two images from files: `socpuppet.accel.open_card` takes no `images=`, and what follows is as true of it, but for a missing file and how long a silent card is given ([the driver's page](card-linux-driver.md#from-python)).

What the runtime does, whichever plays the card:

- **The images are the host's, so the host gives them.** `sp.CardImages(loader=..., firmware=...)` is the two, as bytes, and `boot_image.wrap("zephyr.elf")` makes one of an ELF file. `bring_up_the_card`, `bring_up_the_cards` (the same images for every card) and `UserSpaceHost.open_card` take them as `images=`. The runtime keeps them, for the next boot; or give it a function that returns them, `images=read_them`, and it asks again at each boot, as a driver reads its files. A card that boots itself needs none, and its host asks it nothing more than which kind it is.
- **A boot starts with a reset.** The runtime cannot know what a host before it left the card in the middle of, so it puts the card back at its ROM first. A card whose firmware already runs is not booted: the runtime disables it, in case the host before it was killed and left it enabled, and then enables it with rings of its own.
- **The boot log is `card.boot_log`**: the text the ROM and the loader wrote in the host's memory, as it was at the end of the last boot that worked. The runtime gives them 4 KiB, takes it back when the boot is over, and boots the card without a log if it has not that much to give.
- **A reset is a boot.** `card.reset()` boots the card again before it enables it, and so does `card.recover()`, or the next request, after [a reset by somebody else](#a-reset).
- **A CPU that starts again by itself is one too.** Its [watchdog](watchdog.md), the timer that resets a CPU whose firmware has hung, may bite. The card is then back at its ROM while its frontend still says it is enabled, so the runtime looks at the stage as well. It treats what it finds as a reset by somebody else: handles from before are stale, a run is lost, and the next request resets the card and boots it.

**When a boot fails**, bringing the card up raises an error, and so do `reset` and `recover`. Each kind is an `sp.CardBootError`, whose `boot_log` is what the card had said by then, and whose message ends with it:

| The error | What happened | What it carries |
|---|---|---|
| `sp.CardBootRefused` | The ROM refused the loader, or the loader the firmware. | `image`, which is `"loader"` or `"firmware"`, and `reason`, one of the results [the frontend's page](accelerator-frontend.md#the-hosts-registers) lists under `IMAGE_RESULT` |
| `sp.CardBootStalled` | The card said nothing for 5 s of simulated time. | `stage`, the one it stopped at. If the card's CPU came to an instruction it could not carry out, the last line of the log says so: `stopped by a trap` ([the line](../../firmware/accelerator_boot/README.md#what-they-say)) |
| `sp.CardBootError` itself | The card was back at its ROM in the middle of its boot: somebody else reset it, or its CPU started again. | |

For the stand-in's firmware with one bit wrong, the message ends:

```text
It said:
rom: stand-in loader: 25 bytes to 0x40001000, jumping to 0x40001000
loader: stand-in firmware: bad CRC: its header says 0x4092591b, and its bytes come to 0x3795698d
```

💡 The runtime does not try again by itself, because a card that fails once with an image will most likely fail with it again, for ever. It resets the card before it takes its memory back, so that the card is not still copying into memory that is somebody else's by then. Mend the image and bring the card up again.

⚠️ For a host outside the simulation, the 5 s are on the wall.

🎓 **What it stands for**: Linux's driver for Qualcomm's Cloud AI 100 does this with files. It points the card's ROM to a loader and serves the loader the images it asks for by number, at every power-on and reset, so a card's firmware is updated by changing a file on the host. What this leaves out is signatures and time. A real card's ROM checks a **signature**, proof of who made the loader, where here a CRC catches damage and not malice; and a real boot is waited for, where the stand-in's takes no time at all.

### How big a program can be

`accelerator(memory_size=...)` gives each card as much memory as it says: 16 MiB unless told otherwise, and up to 3 GiB. What bounds a program, the tightest first:

- **A tensor is at most 256 MiB**, the most the tensor engine takes for one operand or result: an 8192 by 8192 matrix of 32-bit floats, and no bigger, which is room for a small language model's table of embeddings (SmolLM2-135M's is 113 MB). A bigger weight is split across steps.
- **A program fits in the card's memory.** The firmware keeps the first 4 KiB for itself, so the largest program is the card's memory less 4 KiB: its image (header, steps and weights) and the room after it for its input, output and scratch tensors, all at once, since a LOAD places it whole.
- **The card's memory is at most 3 GiB.** It starts at `0x4000_0000` in the card's CPU's 32-bit address map and ends at 4 GiB. Every length in a request, a program's header and a descriptor is 32 bits, which reaches that far and no further.
- **The host has to hold the image too.** A LOAD copies it in one DMA from one buffer of the host's. ⚠️ The scripted host has 1 MiB of RAM, shared among its cards' rings and buffers, so programs there are small; the simulated RISC-V host has 64 MiB unless it is given more.
- ⚠️ **This machine holds every card's memory.** The simulator keeps the whole of it in RAM from the start, so four cards of 3 GiB need 12 GiB of this machine's.

### Messages

Every request carries an `ID`, which its response echoes, and every response a `STATUS`. Requests are answered in the order they come, but for runs on [activations](card-engines.md#in-what-order-things-happen), which are answered as they end.

| Request | What it asks | What it gives back |
|---|---|---|
| `IDENTIFY` | What the card has. | The card's identity, written to `TO_HOST`. |
| `LOAD` | Load the program whose image is `FROM_HOST`. | Its handle, which is never 0. |
| `UNLOAD` | Forget the program `HANDLE`. | Nothing. |
| `EXECUTE` | Run the program `HANDLE`, or the one that `HANDLE` is an activation of, from its entry `ENTRY`, on the input `FROM_HOST`. | The output, written to `TO_HOST`. |
| `ACTIVATE` | Set an idle engine aside for the program `HANDLE` ([several engines](#several-engines)). | A handle for the activation, and which engine it has. |
| `DEACTIVATE` | Give back the engine of the activation `HANDLE`. | Nothing. |
| `ASSIGN_ID` | Be known on the scale-up link by the accelerator ID the request carries. The host's [fabric manager](scale-up-link.md#how-a-fabric-comes-up) sends it. | Nothing. |

`NO_ROOM` has three reasons, and the response's `DETAIL` says which it was: 1, too little memory free, 2, as many programs as the card can hold, or 3, an export window that another program has. A program may meet several at once, and hears of one: the window before the count, and the count before the memory.

⚠️ A request the card does not understand still gets a response: an opcode it does not know is `UNKNOWN_OPCODE`, a handle it does not hold `BAD_HANDLE`, and so on through the statuses below. The card never stays silent and never stops. The one exception is a request it cannot read at all, from a ring where nothing answers, which has no ID to answer with: it is passed over.

### A request

<!-- regs:accelerator_request start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `OPCODE` | read, write | What the host asks for. 1 `IDENTIFY`: Write the card's identity (regs/accelerator_identity.rdl) into the buffer `TO_HOST` says. 2 `LOAD`: Copy the program in the buffer `FROM_HOST` says into the card's memory, and answer with a handle for it. 3 `UNLOAD`: Forget the program `HANDLE` names, and give its memory back. One that is activated is refused, until it is deactivated. 4 `EXECUTE`: Run the program `HANDLE` names, or the one it names an activation of, once, from its entry `ENTRY`, on the input in the buffer `FROM_HOST` says, and put its output in the buffer `TO_HOST` says. 5 `ASSIGN_ID`: Give the card the accelerator ID `ACCELERATOR_ID` says, which it is known by on the scale-up link from now on: the host's fabric manager sends it. The control channel's alone. 6 `ACTIVATE`: Set an idle engine aside for the program `HANDLE` names, and answer with a handle for that activation. Or, if `HANDLE` names an activation that has crashed, restart it: it takes runs again, and the answer has the same handle. 7 `DEACTIVATE`: Give back the engine of the activation `HANDLE` names, once the runs sent before this are over. Its program stays loaded. |
| `0x04` | `ID` | read, write | The host's own number for the request, which the response to it has too. Each channel has its own count. |
| `0x08` | `HANDLE` | read, write | Which program, or which activation of one: the handle the card answered a `LOAD` or an `ACTIVATE` with, on this channel. |
| `0x0C` | `ACCELERATOR_ID` | read, write | An `ASSIGN_ID`'s accelerator ID, ten bits. |
| `0x10` | `FROM_HOST_LOW` | read, write | Where in the host's memory the buffer the card reads is, the low 32 bits: a `LOAD`'s program, an `EXECUTE`'s input. |
| `0x14` | `FROM_HOST_HIGH` | read, write | The high 32 bits of where it is. |
| `0x18` | `FROM_HOST_LENGTH` | read, write | How many bytes the buffer the card reads is. |
| `0x1C` | `ENTRY` | read, write | Which of the program's entries an `EXECUTE` runs, counted from 0. A request that says nothing of entries says 0, and a program with no table of entries has that one. |
| `0x20` | `TO_HOST_LOW` | read, write | Where in the host's memory the buffer the card writes is, the low 32 bits: an `EXECUTE`'s output, an `IDENTIFY`'s identity. |
| `0x24` | `TO_HOST_HIGH` | read, write | The high 32 bits of where it is. |
| `0x28` | `TO_HOST_LENGTH` | read, write | How many bytes the buffer the card writes is. |

<!-- regs:accelerator_request end -->

### A response

<!-- regs:accelerator_response start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `ID` | read, write | The `ID` of the request this answers. |
| `0x04` | `STATUS` | read, write | How the request went. 0 `OK`: Done as asked. 1 `UNKNOWN_OPCODE`: The request's opcode is not one the card knows. 2 `BAD_HANDLE`: No program the card holds has the request's handle, or the one that has it was loaded on another channel: a program belongs to the channel its `LOAD` came by. An activation is no program, and a program no activation: only an `EXECUTE` takes either. 3 `BAD_LENGTH`: A buffer is not the length the request needs: a `LOAD`'s is its image's `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its program's entry says, and an `IDENTIFY`'s has room for the card's identity. 4 `BAD_PROGRAM`: What a `LOAD` was given is not a program the card can run: its header is not one, or it names memory outside its own. 5 `NO_ROOM`: The card has no room for the program: not enough of its memory is free, it holds as many programs as it can, or the program exports memory while another program it holds does: the scale-up port has one window. `DETAIL` says which. 6 `HOST_MEMORY`: The card could not read or write a buffer in the host's memory. 7 `ENGINE_FAULT`: The tensor engine could not carry out a step of the program. `DETAIL` says which, counted from 0. 8 `OUTSIDE_WINDOW`: Another card refused a step's access across the scale-up link: it reached outside the window that card's program exported, or that card exports none. `DETAIL` says which step. 9 `NO_ROUTE`: The scale-up link has no route to the card a step named, or this card has no accelerator ID yet. `DETAIL` says which step. 10 `LINK_DOWN`: A link on the way to the card a step named is down, or this card's own scale-up link went down while a step waited. `DETAIL` says which step. 11 `BAD_ID`: An `ASSIGN_ID`'s ID does not fit in ten bits. 12 `ABORTED`: An `EXECUTE` was stopped before it was done: the host asked, with its `ABORT` register. `DETAIL` says the step it stopped at, or 0 if none had started. 13 `BAD_ENTRY`: An `EXECUTE`'s `ENTRY` is not one of its program's: the program has fewer entries, or no table of them and so only entry 0. 14 `CONTROL_CHANNEL_ONLY`: The request is about the whole card, as an `ASSIGN_ID` is, and it came by a data channel. The card takes it on its control channel. 15 `MEMORY_ERROR`: The card's memory had an error it could not correct in the memory of the program an `EXECUTE` or an `ACTIVATE` names, before the request or during the run. No run of that program will do better: `UNLOAD` it, and `LOAD` it again. 16 `NO_ENGINE`: An `ACTIVATE` found no idle engine, or an `EXECUTE` named a program that is not activated and every engine belongs to an activation. The card keeps neither waiting. 17 `ACTIVATED`: The request named a program that is activated. Runs go to its activation, and it is unloaded or activated again once that is deactivated. 18 `CRASHED`: The workload has crashed: an engine that failed so that it could no longer be believed was on it. An `EXECUTE` that was running ends so, and `DETAIL` is the step it had got to. Any later one that names the activation is refused so, until an `ACTIVATE` that names it restarts it; and one that names a program which exports memory and has crashed, until that is unloaded. `DETAIL` is then `NOT_STARTED`. 19 `TOO_HOT`: The card is past a critical limit of one of its sensors, and does no runs until it has cooled. An `EXECUTE` that was running ends so, and `DETAIL` is the step it had got to, or 0 if none had started. One that comes meanwhile is refused so, and `DETAIL` is then `NOT_STARTED`. Nothing it needs is lost: wait, and send it again. |
| `0x08` | `HANDLE` | read, write | A `LOAD`'s answer, or an `ACTIVATE`'s: the handle the program, or the activation, is known by from now on. Never 0, and never that of another of either. |
| `0x0C` | `DETAIL` | read, write | More about a failure, where `STATUS` says what: the number of a step, or one of these. Firmware from before a `NO_ROOM` had reasons says 0. 1 `NO_ROOM_IN_MEMORY`: Of a `NO_ROOM`: the card has no free piece of its memory as big as the program needs. 2 `NO_ROOM_FOR_PROGRAMS`: Of a `NO_ROOM`: the card holds as many programs as it can. 3 `NO_ROOM_IN_WINDOW`: Of a `NO_ROOM`: the program exports memory, and the scale-up port's one window is another program's. 4294967294 `NOT_STARTED`: Of a `CRASHED`, for a crash before it, or a `TOO_HOT`: the request was refused, and nothing of it was done. 4294967295 `UNKNOWN_STEP`: Of a `CRASHED`: the engine could not say which step it had got to. |
| `0x10` | `ENGINES` | read, write | An `ACTIVATE`'s answer: which engines the activation has, a bit for each, engine 0 lowest. |

<!-- regs:accelerator_response end -->

### The card's identity

<!-- regs:accelerator_identity start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MEMORY_SIZE` | read, write | How many bytes of memory the card has for programs. |
| `0x04` | `MEMORY_FREE` | read, write | How many of those bytes no program has. |
| `0x08` | `PROGRAMS` | read, write | How many programs the card holds. |
| `0x0C` | `MOST_PROGRAMS` | read, write | The most programs it can hold at once. |
| `0x10` | `SERIAL_NUMBER` | read, write | Which card it is: no other card on the host says the same number. |
| `0x14` | `INTERFACE_VERSION` | read, write | Which version of the host interface it speaks: of its requests, responses, identity and program image. 1 `FIRST`: The requests, responses, identity and program image these maps lay out, before the scale-up link. 2 `SECOND`: The first's, and the scale-up link: `ASSIGN_ID`, the identity's `ACCELERATOR_ID`, `LINK` and `SWITCH_PORT`, a program's export, and the link's three refusals. 3 `THIRD`: The second's, and what a fault in the middle of a job needs: a program's step that waits (`WAIT`), the host's `ABORT` and `RESET`, the status `ABORTED`, and an export that starts as zeros. 4 `FOURTH`: The third's, and a program's entries: the image's third layout with its table of them, an `EXECUTE`'s `ENTRY`, and the status `BAD_ENTRY`. 5 `FIFTH`: The fourth's, and data channels: the firmware answers on each that the card has, a program belongs to the channel it was loaded on, and the status `CONTROL_CHANNEL_ONLY`. 6 `SIXTH`: The fifth's, and errors: on a card whose `STATUS.ERRORS` is set the firmware reports each error it has and writes a record of it in the event ring, and the status `MEMORY_ERROR`. 7 `SEVENTH`: The sixth's, on every card, with errors or without, which `STATUS.ERRORS` alone says; and activations: `ACTIVATE`, `DEACTIVATE`, a response's `ENGINES`, the identity's `ENGINES`, the `ENGINE` of an error's record, and the statuses `NO_ENGINE` and `ACTIVATED`. 8 `EIGHTH`: The seventh's, on every card, and crashes: an engine that fails is reset by itself, the status `CRASHED`, an `ACTIVATE` that restarts an activation, the identity's `RETIRED`, and, of an error's record, `CRASH` and `DUMP`, with the dump they tell of. 9 `NINTH`: The eighth's, on every card, and telemetry: on a card whose `TELEMETRY` is not 0 the firmware looks at its sensors and keeps the telemetry page, the status `TOO_HOT`, and, of an error's record, the source `SENSOR` and its `READING`. |
| `0x18` | `FIRMWARE_VERSION` | read, write | Which version of its firmware it runs, as the firmware numbers them. |
| `0x20` | `FIRMWARE_NAME[4]` | read, write | Which firmware it runs: its name, in up to 16 bytes of ASCII, with zeros after it if it is shorter. |
| `0x30` | `ACCELERATOR_ID` | read, write | The card's accelerator ID on the scale-up link, as its port has it. Bits 9 to 0 `ID`: The ID, ten bits. Bit 31 `ASSIGNED`: The host has given the card an ID: until then it has none. |
| `0x34` | `LINK` | read, write | How the card's scale-up link is. Bit 0 `UP`: It is up. |
| `0x38` | `SWITCH_PORT` | read, write | Which of the switch's ports the card's link is on, while it is up. |
| `0x3C` | `ENGINES` | read, write | The card's engines. Zero from firmware that speaks an interface version before `SEVENTH`. Bits 7 to 0 `COUNT`: How many it has. Bits 15 to 8 `IDLE`: How many of them were idle when the card looked: no activation has them, and no run is on them. Bits 23 to 16 `RETIRED`: How many of them are not used any more, since they did not come back from a crash. 0 from firmware before `EIGHTH`. |

<!-- regs:accelerator_identity end -->

### A program's header

<!-- regs:accelerator_program start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MAGIC` | read, write | What says this is a program at all. 1296519251 `NUMBER`: The four bytes `SPGM`, which as a little-endian number is 0x4D475053. |
| `0x04` | `VERSION` | read, write | Which layout the image is in. 1 `FIRST`: The header, then the rest of the program's image, laid out as its offsets say: its steps, as tensor descriptors, and its weights. 2 `SECOND`: The first's, and `EXPORT_OFFSET` and `EXPORT_LENGTH`: the piece of its memory the program lets other cards reach across the scale-up link. 3 `THIRD`: The second's, and `ENTRIES_OFFSET` and `ENTRIES`: a table of the program's entries (regs/accelerator_entry.rdl), each some of its steps in a row with an input and an output of its own, which an `EXECUTE` names one of. The header's `INPUT_*` and `OUTPUT_*` words are not used: each entry has its own. |
| `0x08` | `MEMORY` | read, write | How many bytes of the card's memory the program takes: its image, and the room after it for its input, its output and what it works out on the way. No less than `IMAGE_LENGTH`. |
| `0x0C` | `STEPS_OFFSET` | read, write | Where its steps start, counted from the image's first byte: a list of tensor descriptors, each 64 bytes. |
| `0x10` | `STEPS` | read, write | How many steps it has. |
| `0x14` | `INPUT_OFFSET` | read, write | Where an `EXECUTE`'s input goes, counted from the image's first byte. |
| `0x18` | `INPUT_LENGTH` | read, write | How many bytes the input is. |
| `0x1C` | `OUTPUT_OFFSET` | read, write | Where its output is once its steps are done, counted from the image's first byte. |
| `0x20` | `OUTPUT_LENGTH` | read, write | How many bytes the output is. |
| `0x24` | `IMAGE_LENGTH` | read, write | How many bytes the image is, this header among them: what a `LOAD` copies, and the length of its buffer. |
| `0x28` | `EXPORT_OFFSET` | read, write | Where the piece of the program's memory that other cards may reach starts, counted from the image's first byte. A card's remote addresses count from here. `SECOND` and after. |
| `0x2C` | `EXPORT_LENGTH` | read, write | How many bytes of it other cards may reach. 0: the program exports nothing. `SECOND` and after. |
| `0x30` | `ENTRIES_OFFSET` | read, write | Where the table of its entries starts, counted from the image's first byte: each entry 24 bytes, one after another. `THIRD` and after. |
| `0x34` | `ENTRIES` | read, write | How many entries the table has: at least one. `THIRD` and after. 💡 A program of an earlier layout has no table, and is one entry: all its steps, on the header's input and output. 16 `MOST`: As many entries as a card keeps of a program: a table of more is refused. |

<!-- regs:accelerator_program end -->

### A program's entry

<!-- regs:accelerator_entry start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `FIRST_STEP` | read, write | Which of the program's steps is the entry's first, counted from 0 among them all. |
| `0x04` | `STEPS` | read, write | How many steps the entry is, from that one on: at least one, and none past the program's last. |
| `0x08` | `INPUT_OFFSET` | read, write | Where an `EXECUTE` of the entry puts its input, counted from the image's first byte. |
| `0x0C` | `INPUT_LENGTH` | read, write | How many bytes the entry's input is. |
| `0x10` | `OUTPUT_OFFSET` | read, write | Where the entry's output is once its steps are done, counted from the image's first byte. |
| `0x14` | `OUTPUT_LENGTH` | read, write | How many bytes the entry's output is. |

<!-- regs:accelerator_entry end -->

### Several users of one card

🌱 One card is often shared: two programs on its host, neither knowing of the other, each with a model of its own to run. On one pair of rings they would have to agree on everything, down to which numbers their requests have. So a card can have more pairs. Each pair, with its own doorbell, interrupt and `ABORT`, is a **channel**: the pair every card has, which the rest of this page is about, is the **control channel**, and `accelerator(host=..., channels=2)` has two **data channels** beside it, one for each of two users.

🧪 [The channels lab](../labs/channels.md) is this section by hand, a command at a time. In the 🧵 runtime `card.open_channel()` gives a user the lowest data channel that is free, as an `sp.CardChannel`. It loads, runs, aborts and unloads as a `Card` does, and `close()` gives the channel back:

```python
import struct

import numpy as np
import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

def adding(number):
    """A program that adds `number` to a float."""
    program = sp.Program()
    x = program.input(4)
    more = program.constant(np.array([number], dtype="<f4"))
    y = program.scratch(4)
    program.step(ops.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()

answers = []

def host():
    card = yield from bring_up_the_card()
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    adds_one = yield from spam.load(adding(1))
    adds_ten = yield from eggs.load(adding(10))
    # Both runs are under way before either is waited for.
    half = struct.pack("<f", 0.5)
    spams = yield from spam.execute(adds_one, half, 4)
    eggss = yield from eggs.execute(adds_ten, half, 4)
    answers.append((yield from eggs.wait(eggss)))
    yield from eggs.close()
    answers.append((yield from spam.wait(spams)))
    yield from spam.close()
    yield from card.close()
    answers.append("the end")

board = accelerator(host=host, firmware=scripted_firmware().script, channels=2)
board.platform.build()
board.platform.run_until(lambda: "the end" in answers, timeout=sp.ms(100))
print(*(struct.unpack("<f", answer)[0] for answer in answers[:2]))
```

It prints `10.5 1.5`: each user has its own answer, whichever is asked for first.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant spam as 🧵 spam's CardChannel
    participant eggs as 🧵 eggs's CardChannel
    participant fe as the frontend
    participant fw as the card's firmware
    spam->>fe: channel 1: EXECUTE, and its doorbell
    fe-)fw: cpu_irq
    eggs->>fe: channel 2: EXECUTE, and its doorbell
    fw->>fw: spam's run, to its end
    fw->>fe: channel 1's RESPONSE_TAIL
    fe-)spam: vector 1
    fw->>fw: eggs's run, to its end
    fw->>fe: channel 2's RESPONSE_TAIL
    fe-)eggs: vector 2
    eggs->>fe: close(): channel 2 is disabled
    fw->>fw: stop eggs's runs, unload its programs
    fw->>fe: DISABLED is dealt with
    eggs->>fe: is RELEASING clear?
    eggs->>eggs: give back the memory of its rings and buffers
    Note over spam: goes on as if nothing had happened
```

How to read it: time runs down the page. The card has one tensor engine, so the runs are one after the other, each channel with a run waiting having its turn. All else goes on beside them: the card answers, opens and closes a channel while another's run is under way. At the bottom one user leaves, and only once the card has let go of its channel is its memory anybody else's.

What a user can rely on, and what it is told when it cannot:

- **What it was given is its own.** A program belongs to the channel it was loaded on, and the card refuses its handle on any other. The runtime refuses it sooner: another user's handle or `Job` is a `ValueError`, with nothing sent. 💡 Each channel counts its requests from 1, so another's run would most likely pass for one of your own.
- **Nobody waits for another's run, but for the engine.** A user comes and goes, loads a program and asks what the card is while another's program runs, however long it does. The firmware starts a run and goes on with everything else, looking at how the run does now and then. What does wait is another run, until the engine is free. 💡 A user's own requests are done in the order they were sent, so its `load()` after its own `execute()` waits for that run.
- **With no channel to give**, `open_channel()` raises `sp.NoChannel`, at once when all are in use. It says why and what to do: all are in use, the card was made with none, or its firmware is from before there were any.
- **After `close()`** the card has forgotten the user's programs and stopped its runs, and using the channel is a `ValueError`.
- **When the card is reset or closed**, every channel goes with it. A user's next use of its own, or its wait for a run, raises `sp.ChannelLost`, which is a kind of `sp.CardWasReset`. An output it had not fetched yet is lost too, with the buffer it was in. Open another once the card is up again, and load the programs again.
- **A card that does not open or close a channel within a second** of simulated time makes `open_channel()` and `close()` raise `TimeoutError`. No other user's run is the reason: its firmware is at something else that takes long, a very big `LOAD` say, or has hung. `close()` can be called again, and until one has returned the memory stays the channel's.
- ⚠️ **The first `open_channel()` after a card starts asks the card which version it speaks**, if there is a channel to give. It asks on the card's own channel, so a run started on the `Card` itself, with `card.execute()`, is in the way of the question until it has ended.

`card.with_channel(use)` opens a channel, does the steps `use(channel)`, and closes it however they end. 💡 It is there because a Python `with` block cannot be: closing a channel takes steps on the bus, and the end of a `with` block has no way to `yield` them.

[The frontend's page](accelerator-frontend.md#channels) has the registers, and what a driver and a firmware each have to do. The Zephyr firmware and the 🎭 stand-in for it answer on every channel. 🐧 On Linux the card's driver gives one to each program that opens the card ([its page](card-linux-driver.md#several-users-of-one-card)), and `open_channel()` works over it the same way, but for who waits when a channel is closed: the kernel does.

### Errors

A card described with `errors=True`, which [the blade](../blade.md#run-it) and [the grid](../grid.md#run-it) take too, can tell its host what goes wrong inside it: an error of its memory's, its link's, its engine's or its firmware's own is counted, and a record of it sent to the host in a ring kept for that. For a program of yours:

- `card.errors()` gives an `sp.CardErrors`: how many errors there have been, by source and severity, and the records of them.
- A run of a program whose memory went bad raises `sp.CardMemoryError`: load the program again.
- A card that had an error it cannot go on from has **died**. The runtime resets it and brings it back at its next use, and a run that was waiting raises `sp.CardWasReset`, or `sp.ChannelLost` on a channel, whose `death` says what of.

The card's firmware reports errors, and so does 🎭 the stand-in for it; the runtime reads them, and under Linux [the driver](card-linux-driver.md#the-cards-errors) logs and counts them. [The card's errors](card-errors.md) is the page, with an example, and 🧪 [the card errors lab](../labs/card-errors.md) has each happen, a command at a time.

### Several engines

`accelerator(host=..., engines=4)` is a card with four tensor engines, each with registers and an interrupt of its own, and a card may have up to 16.

A host may **activate** a loaded program: have the card set an idle engine aside for it, so that two programs run at once and neither waits for the other. A run of a program that is not activated borrows an idle engine. 🎭 The stand-in for the firmware and the Zephyr firmware both do this. From Python it is `activate(handle)`, on the `Card` or on a channel, and `examples/card_engines.py` shows two workloads at once ([how, and what the card says no with](card-engines.md#-from-python)). `card.identify()` says how many engines there are, and how many were idle when it was asked. It is the same through the kernel's driver. [The card's engines](card-engines.md) is the contract, and says what is built and what is a draft.

With `engines_are_dsps=True` each of them is [a processor with firmware of its own](dsp-engine.md#a-card-made-with-them), in place of 🎭 the stand-in.

### A workload that crashes

An engine can hang or crash. The card then saves what may explain it, resets that engine alone, and tells the one user it concerns, who restarts the workload when they like. The Zephyr firmware does this, and so does 🎭 its stand-in. 🧵 From Python the user's run raises `sp.WorkloadCrashed`, which has the step, and `restart(activation)`, on the `Card` or on a channel, has the workload take runs again. `examples/card_crashes.py` shows it, with a neighbour that never notices and what the card saved of the crash. [The card's crashes](card-crashes.md) is the page.

### Telemetry

A card described with `errors=True, telemetry=True`, on those boards too, has 🎭 **sensors**, stand-ins for the small chips that measure, for three temperatures and the power it draws, on an I2C bus of its CPU's. 🧵 `card.sensors.engines.celsius = 96.0` is how its engines get hot. Its frontend has a page of registers where the card's firmware writes what they say, for the host to read. Past a limit that the host can set the card says so, and past one of its own it stops its runs and takes no more until it has cooled. [The card's telemetry](card-telemetry.md) is the contract.

🚧 Only 🎭 the stand-in for the firmware does this so far: `firmware=scripted_firmware().script`. The Zephyr firmware does not look at the sensors yet.

🧵 From Python, `card.telemetry()` is what the sensors say, in degrees and watts, and `card.set_warning("engines", 80.0)` moves a warning limit. A run that the card is too hot for raises `sp.CardTooHot`. `examples/card_too_hot.py` shows all three. The first two work [where the runtime works the card's registers itself](card-telemetry.md#-from-python), and 🚧 not through Linux's driver yet, which has both [in files](card-linux-driver.md#how-hot-the-card-is).

## Test it

| To see | Run | It needs |
|---|---|---|
| The host interface's contract: identify, load, run, unload, abort, reset and every refusal, on 🎭 the stand-in for the firmware and on the Zephyr firmware | `uv run pytest tests/python/test_accelerator_contract.py` | the build; the Zephyr firmware for its Zephyr half, and `-k "stand-in"` runs the other half alone |
| A boot from the host, on 🎭 the stand-in: a good one, every refusal, a card that stops or starts again half way, and a reset | `uv run pytest tests/python/test_accelerator_host_boot.py` | the build |
| The same with the real ROM, loader and firmware on the card's CPU | `uv run pytest tests/python/test_accelerator_host_boots_real_firmware.py` | the build; the Zephyr firmware and the boot ROMs (`uv run firmware/build.py zephyr rom`) |
| What the host sees when the Zephyr firmware crashes or hangs, that nothing slow passes for a hang, and how much of its stack it uses | `uv run pytest tests/python/test_accelerator_firmware_fails.py tests/python/test_accelerator_watchdog.py tests/python/test_accelerator_firmware_stack.py` | the build; the Zephyr firmware and the boot ROMs |
| Several users of one card: runs at once, a user that leaves, a card reset or closed beneath them, on 🎭 the stand-in for the firmware and on the Zephyr firmware | `uv run pytest tests/python/test_accelerator_users.py tests/python/test_accelerator_channels_contract.py` | the build; the Zephyr firmware for its Zephyr half, and `-k "stand-in"` runs the other half alone |
| What any firmware of a card that reports its errors has to do, on 🎭 the stand-in for it and on the Zephyr firmware | `uv run pytest tests/python/test_accelerator_errors_contract.py` | the build; the Zephyr firmware and the boot ROMs for its Zephyr half, and `-k "stand-in"` runs the other half alone |
| 🧵 The runtime reading a card's errors, and bringing back a card that has died, on 🎭 the stand-in for the firmware and on the Zephyr firmware | `uv run pytest tests/python/test_accelerator_host_errors.py` | the build; the Zephyr firmware and the boot ROMs for its Zephyr half, and `-k "not Zephyr"` runs the rest alone |
| An engine that crashes: how the card notices, what it tells whom, the dump, the restart, and a neighbour that never notices, on 🎭 the stand-in for the firmware and on the Zephyr firmware | `uv run pytest tests/python/test_accelerator_crashes_contract.py tests/python/test_accelerator_crash_dumps_contract.py` | the build; the Zephyr firmware and the boot ROMs for its Zephyr half |
| 🧵 Taking a crash dump apart, and its page for a person | `uv run pytest tests/python/test_crash_dump.py` | the build |
| 🧵 The runtime on a card whose engines crash, on 🎭 the stand-in for the firmware | `uv run pytest tests/python/test_accelerator_host_crashes.py` | the build |
| Several engines on one card: runs at once, activations, every refusal, and in what order things happen, on 🎭 the stand-in for the firmware and on the Zephyr firmware | `uv run pytest tests/python/test_accelerator_engines_contract.py` | the build; the Zephyr firmware and the boot ROMs for its Zephyr half, and `-k "stand-in"` runs the other half alone |
| What goes wrong with several engines at work: the record names the engine, only programs that use the link fail with it, and the worse of two reasons wins, on both firmwares | `uv run pytest tests/python/test_accelerator_engine_errors_contract.py` | the same |
| What any firmware of a card with sensors has to do: looks, limits, a card that is too hot, a silent sensor, a stuck bus, on 🎭 the stand-in for it | `uv run pytest tests/python/test_accelerator_telemetry_contract.py` | the build |
| 🧵 The runtime on a card with sensors, on 🎭 the stand-in for the firmware | `uv run pytest tests/python/test_accelerator_host_telemetry.py` | the build |
| Four cards beneath one host, each found, enabled and given jobs, with jobs in flight on all four at once | `uv run pytest tests/python/test_accelerator_cards.py` | the build; the Zephyr firmware for its Zephyr half |

## What it leaves out

- **Time.** The card takes no time of its own: the CPU's instructions take time, and nothing else does. A run of a big network takes as long as a small one.
- **Fair shares, and walls, between its users.** [Several users](#several-users-of-one-card) take turns a request at a time, so one with long runs has more of the engine, and nobody has a priority. The card's memory is one pool that any of them can fill, and its window on the scale-up link is one, so one user's program that exports memory leaves no room for another's.
- **PCIe's own resets.** A card is reset through its own register; a root port's secondary bus reset and a function-level reset are not modelled, and nor is a link that goes down and is hot-plugged back.
- **Protection.** The card copies whatever host memory a request names, as a PCIe device can when the host has no [IOMMU](iommu.md), the part of a host that confines a device's DMA to the memory it was given. A request for host memory where nothing answers gets `HOST_MEMORY`.
- **A real compiler.** A program is written by hand with `sp.Program`, or made from a PyTorch model's graph by [the backend for `torch.compile`](../torch-backend.md), and either way its steps are the tensor engine's own.
- **Data types.** The standard operations know 32-bit floats, and 32-bit integers where one takes indices or works on whole numbers ([the list](tensor-engine.md)). A real card also has the narrower types a network is shrunk to: 16-bit floats and 8-bit integers.

## Under the hood

- `python/socpuppet/boards/accelerator_card.py` describes the card: its devices, where each is on its CPU's bus, and the PCIe function the host sees. `python/socpuppet/boards/accelerator.py` puts cards beneath 🎭 a scripted host and brings them up, and `python/socpuppet/boards/host.py` puts them in the host board's slots.
- `firmware/accelerator/` is the Zephyr firmware, and `python/socpuppet/accelerator_firmware.py` 🎭 its stand-in.
- `python/socpuppet/accelerator_host.py` is the 🧵 runtime. Its `CardUser` is what a `Card` and a `CardChannel` have in common, and `CardDriver` what it asks of a driver: `open_channel` there gives another user a way to the card and says nothing of registers, so a kernel's driver can do it by having its device's file opened again. Beside it are `accelerator_boot.py` the host's side of a boot, `accelerator_rom.py` 🎭 the stand-in for the card's ROM and loader, `accelerator_messages.py` the messages and `accelerator_program.py` the programs.
- `regs/accelerator_request.rdl`, `accelerator_response.rdl`, `accelerator_identity.rdl`, `accelerator_program.rdl` and `accelerator_entry.rdl` say the formats once. The tables here, the firmware's C headers and the runtime's Python modules are made from them.
- `tests/python/test_accelerator_contract.py` is the host interface's contract, and both firmwares are held to it, on a card that boots itself and on one its host boots: the same requests, the same answers. `tests/python/test_accelerator_cards.py` holds four cards on one host to it, on both firmwares, `tests/python/test_scale_up_link.py` two cards on a scale-up link, `tests/python/test_scale_up_forwarder.py` three joined with no switch, `tests/python/test_linux_accelerator_cards.py` has Linux find four on the host board, and `tests/python/test_linux_card_driver.py` has its driver bind them ([card-linux-driver.md](card-linux-driver.md)). `tests/python/test_accelerator_board.py` holds the Zephyr board to the card's description.
