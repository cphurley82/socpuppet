# Scale-up, from the start 🌱

This page is where to begin if you want to learn how the accelerators in one AI server share a model, or to test the software that makes them do it. It says what scale-up is, shows the whole cast in one picture, defines every word the other pages use, gives an order to read them in, and lists what you can test, with the command for each.

🧪 If you would rather do than read, there are two labs, each half an hour of commands that need nothing but the build: [the blade's](labs/blade.md), four cards joined by a switch, and then [the grid's](labs/grid.md), chips joined to each other with no switch. Five more are about one card: [how it boots from its host](labs/card-boot.md), [how several users share it](labs/channels.md), [what it says when something inside it goes wrong](labs/card-errors.md), [what becomes of a program that crashes on it](labs/card-crashes.md), and [what it does when it gets too hot](labs/card-telemetry.md).

## What scale-up is

🎓 A language model is mostly big tables of numbers (its *weights*), and answering a prompt is mostly multiplying by them. An *accelerator* is a chip built to do that fast: a GPU is one, and so are the inference chips made for data centres. When a model is too big, or too slow, for one accelerator, it is split across several in the same server, and then those accelerators have to pass each other their intermediate results, thousands of times for one answer.

A server with a host CPU and several accelerators is a **blade** here: one drawer of a rack. Three kinds of connection meet at each accelerator, and they do different jobs:

```mermaid
flowchart TB
    subgraph blade["a blade: one server of the rack"]
        direction TB
        host["the host CPU<br/>🐧 Linux, the serving software"]
        subgraph accs["the accelerators"]
            direction LR
            a0["card 0"] ~~~ a1["card 1"] ~~~ a2["card 2"] ~~~ a3["card 3"]
        end
        sw["a scale-up switch"]
        host -- "PCIe: control<br/>load a program, start a run, fetch the answer" --> accs
        accs <== "the scale-up link: the work itself<br/>card to card, with no CPU in the way" ==> sw
    end
    other["🚧 other blades"]
    blade -. "scale-out: Ethernet or InfiniBand<br/>between servers · not modelled here" .- other
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class a0,a1,a2,a3 link
    class sw standin
```

How to read it: thin arrows are PCIe, the thick one is the scale-up link, and the dotted one is the network between servers, which socpuppet does not model.

| Connection | Joins | Carries | Real examples |
|---|---|---|---|
| **PCIe** | the host to each accelerator | Control: the host finds the card, loads a model into it, starts a run and fetches the result. Slow by comparison, and every byte passes the host | PCI Express, in every server |
| **Scale-up** | the accelerators of one server, or one rack's pod, to each other, through a switch | The work: one accelerator reads and writes another's memory directly. Short, fast, and the host never sees the data | NVIDIA's NVLink and NVSwitch; UALink, the open standard |
| **Scale-out** 🚧 | servers to servers | Whole requests, and models split across servers | Ethernet, InfiniBand |

💡 The interesting part of scale-up is not the wire. It is the software around it: something has to give each accelerator an address, tell the switch the way to each, notice when a link goes down, and put things right while jobs are running. That software is what socpuppet's blade lets you run and test, with no hardware.

🎓 A switch is one way to join accelerators. The other is to join the chips to each other directly, in rows and columns, and have each chip *forward* what is for another. socpuppet has both: the blade has a switch, and [the grid](grid.md) is cards that each have a [forwarder](models/scale-up-forwarder.md), at any number of rows and columns. The rest of this page is about the blade, and says where the grid differs.

⚠️ socpuppet's link is of UALink's kind, written from the consortium's public overview alone. It claims no compliance with any standard, so the pages call it "the scale-up link", its "port" and its "switch" ([why](models/scale-up-link.md#what-it-stands-for)).

## The cast

One blade: a host, four accelerator cards and a switch. The boxes are the parts, and each has a page.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 330}}}%%
flowchart TB
    subgraph host["the host · software"]
        direction TB
        app["a workload<br/>a script · PyTorch · vLLM"]
        col["🧵 the collectives<br/>all_reduce · all_gather · send · receive"]
        rt["🧵 the runtime: sp.Card<br/>load · run · abort · reset"]
        fm["🧵 the fabric manager: sp.FabricManager<br/>bring_up · mend · watch"]
        app --> col --> rt
        app --> fm
    end
    subgraph card["an accelerator card · one of four, each a chip of its own"]
        direction TB
        fe["the frontend<br/>rings and a doorbell"]
        fw["the firmware<br/>Zephyr, or 🎭 a script"]
        eng["🎭 the tensor engine<br/>runs a program's steps"]
        mem["the card's memory<br/>programs, weights, results"]
        port["the scale-up port<br/>its ID, and its window"]
        fe --> fw --> eng
        eng --> mem
        eng --> port
    end
    subgraph swg["🎭 the scale-up switch"]
        direction TB
        mgmt["its management function<br/>ports · routes · counters"]
        routes["routing<br/>an ID to a port"]
        mgmt -.- routes
    end
    rt -- "PCIe: requests and responses" --> fe
    fm -- "PCIe: an ID for each card" --> fe
    fm -- "PCIe: the routes" --> mgmt
    port <== "the scale-up link" ==> routes
    routes <== "to the other three cards" ==> others["cards 1 to 3"]
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class eng,mgmt,routes standin
    class port,others link
    class mem memory
```

How to read it: the top box is software on the host, the middle box is one card, and the bottom box is the switch. Thin arrows are PCIe and the thick ones the scale-up link. Yellow boxes are 🎭 stand-ins, simplified models that answer the way the real part does: enough for the software around them to be real.

💡 A word here or in the table below that is new to you (SoC, firmware, RISC-V) is in [the words](#the-words), a little further down.

| Part | What it stands for | Here | Its page |
|---|---|---|---|
| The host | A server's CPU, running Linux and the serving software | One of four, by where the host's software runs: 🎭 a Python script inside the simulation; a plain Python program on this machine; 🐧 Linux in a virtual machine (QEMU, an open emulator, runs it, and its Linux is the *guest*); or 🐧 Linux on a simulated RISC-V host. The card page sorts the same hosts by how the software reaches the card: [two drivers and four roads](models/accelerator-card.md#one-runtime-on-every-host) | [the hosts](models/accelerator-card.md#one-runtime-on-every-host) |
| An accelerator card | A data-centre inference card: a PCIe device with a control CPU, memory of its own, a compute engine and a scale-up port | An SoC with its own RISC-V CPU and Zephyr firmware, or 🎭 a script for the firmware. 🎭 The engine does the arithmetic in one step, with no timing | [accelerator card](models/accelerator-card.md) |
| The scale-up port | The part of an accelerator that speaks the scale-up link | Trains its link, holds the card's ID, and lets the other cards into one window of memory | [scale-up port](models/scale-up-port.md) |
| The scale-up switch | An NVSwitch, or a UALink switch | 🎭 Routes each access by its ID at once, with none of a real link's lanes (its wires), packets or latency | [scale-up switch](models/scale-up-switch.md) |
| The scale-up forwarder, on a card with neighbours and no switch; not on the blade | The small switch inside a chip that is joined to others directly | Sends each access out of the port its table names, its own card's and other cards' alike | [scale-up forwarder](models/scale-up-forwarder.md) |
| The fabric manager | NVIDIA's Fabric Manager daemon, or a UALink switch's agent | `sp.FabricManager`, Python that runs on any of the hosts; on a grid, `sp.GridFabricManager` | [scale-up link](models/scale-up-link.md), [the grid](grid.md#how-the-fabric-comes-up) |
| The runtime | A vendor's library that loads models and starts runs | `sp.Card`, Python, over one of two drivers | [accelerator card](models/accelerator-card.md#-a-host-in-python) |
| The collectives | NCCL, the library GPUs combine results with | `sp.Communicator`, which writes them into each card's program, and `run_together` from `socpuppet.collectives`, which runs the group | [the blade](blade.md#the-collectives) |
| The driver | A kernel module that owns the card | `socpuppet_accel`, a real Linux driver, or Python that reaches the registers directly | [the card's Linux driver](models/card-linux-driver.md) |

## A job, from power-on to an answer

Everything that happens on the blade, in order. Each line is drawn in full on the page it links to.

```mermaid
sequenceDiagram
    participant h as the host's software
    participant c as each card
    participant s as 🎭 the switch
    Note over c,s: 1 · power on: each card's firmware trains its link
    c->>s: here I am, serial number n
    Note over h,s: 2 · the host finds the cards and the switch on PCIe
    h->>c: who are you?
    Note over h,s: 3 · the fabric manager brings the fabric up
    h->>c: your accelerator ID is 0x3C
    h->>s: the way to 0x3C is port 2 · the fabric is ready
    Note over h,s: 4 · the runtime loads each card its part of the model
    h->>c: LOAD a program
    Note over h,s: 5 · a run: every card is started, then each is waited for
    h->>c: EXECUTE, with the prompt
    c->>s: a collective: write my part into card 0x0A's window
    s->>c: and the others' parts arrive
    c-->>h: the result, and an interrupt
    Note over h,s: 6 · if a link changes, the fabric manager mends
    h->>s: what changed? reset the port, put the route back
```

How to read it: time runs down. The host talks to the cards and the switch over PCIe. The arrows between a card and the switch, in steps 1 and 5, are the scale-up link: the only traffic that does not pass through the host.

1. **Each card's firmware trains its link** as it starts, and the switch learns which card is on which port ([bringing the link up](models/scale-up-port.md#bringing-the-link-up)).
2. **The host finds its devices** by scanning its PCIe bus, as any host does ([PCIe](pcie.md)).
3. **The fabric manager brings the fabric up**: an ID for each card, a route for each ID, and a mark that says the fabric is ready ([how a fabric comes up](models/scale-up-link.md#how-a-fabric-comes-up)).
4. **The runtime loads each card a program**: a list of steps and the weights they use ([a program](models/accelerator-card.md#a-program)).
5. **The cards run together**, and where a program says so, a card reads or writes another card's memory across the link ([one access, end to end](models/scale-up-link.md#one-access-end-to-end), [the collectives](blade.md#the-collectives)).
6. **When something changes**, a link down or a card reset, the fabric manager and the runtime notice and recover ([when a link changes](models/scale-up-link.md#when-a-link-changes), [when things go wrong](blade.md#when-things-go-wrong)).

## The words

Each word is used with one meaning on every page. ⚠️ **Switch** alone is always the scale-up switch. A PCIe switch is another thing, a part that lets one host reach many cards, and it is always called by both words. First the words of scale-up, then the few from the rest of chip design that these pages lean on.

| Word | What it means | More |
|---|---|---|
| **board** | The description of a whole machine to simulate: which SoCs it has and how they are joined. A Python function writes one: `blade`, `grid`, and `accelerator`, which is one host with its cards | [a board on a budget of cores](placement.md) |
| **blade** | One server: a host CPU, accelerator cards, and the switch that joins the cards | [the blade](blade.md) |
| **grid** | The other shape: accelerators in rows and columns, each joined to every other of its row and of its column, with no switch | [the grid](grid.md) |
| **chip** | On the grid's pages, one of its accelerators: a card with a forwarder. (Where a page says what real hardware a model stands for, a chip is any piece of silicon.) The code calls it `card`, and so do the pages about software that runs on a blade and a grid alike | [the grid](grid.md#what-it-is) |
| **head node** | The computer that manages a grid's chips, over PCIe | [the grid](grid.md#what-it-is) |
| **card** | An accelerator, as the host sees it: a PCIe device with its own CPU, firmware, memory and engine. ⚠️ On a board the first is named `card` and the others `card1`, `card2`, `card3`; counted, they are cards 0 to 3, so `card` is card 0 and `card1` is card 1 | [accelerator card](models/accelerator-card.md) |
| **access** | One read, one write or one atomic that a card makes of another card's memory, across the link. What the switch and the forwarders count | [what crosses it](models/scale-up-link.md#what-crosses-it) |
| **program** | What a card runs: a list of steps (multiply, add, copy…) with its weights. A model is compiled into one program for each card | [a program](models/accelerator-card.md#a-program) |
| **scale-up link** | The connection from a card's port to a port of the switch, or on a grid straight to a neighbour's port, and by extension the whole network of them | [scale-up link](models/scale-up-link.md) |
| **port** | Either end of one link: a card has one scale-up port, the switch has one for each card, and a forwarder has one for its own card and one for each neighbour | [scale-up port](models/scale-up-port.md) |
| **neighbour** | A card at the other end of a link, with no switch between | [scale-up forwarder](models/scale-up-forwarder.md) |
| **forward** | What a card's hardware does with an access that arrives from one neighbour and is for another card: it sends it out again, by the port its table names. The part that does it is the card's **forwarder**. "Passed on" in these pages means the same: a chip that "passes nothing on" forwarded nothing. What a switch does with every access is called *routing* it, and never forwarding | [where an access goes](models/scale-up-forwarder.md#where-an-access-goes) |
| **training** | What the two ends of a link do before it can carry anything. A link is *up* once it has trained, and *down* before, or after it fails | [bringing the link up](models/scale-up-port.md#bringing-the-link-up) |
| **accelerator ID** | A card's address on the link, ten bits. A program names another card by its ID | [scale-up link](models/scale-up-link.md#what-it-stands-for) |
| **route** | The switch's note, or a forwarder's, that an ID is reached through one of its ports | [scale-up switch](models/scale-up-switch.md#what-it-does) |
| **fabric** | The cards and what joins them, the blade's switch or a grid's forwarders, once every card has an ID and there is a route to each. A fabric is *ready* when its manager says so | [how a fabric comes up](models/scale-up-link.md#how-a-fabric-comes-up) |
| **fabric manager** | The software on the host that makes the fabric and keeps it: `sp.FabricManager`, or `sp.GridFabricManager` for a grid's | [scale-up link](models/scale-up-link.md#how-a-fabric-comes-up) |
| **mend** | What the fabric manager does after a link changes: take the card out, reset its port, give it its ID again if it lost it, and bring it back in | [mending](models/scale-up-link.md#mending-fabricmend) |
| **window** | The one stretch of a card's memory that other cards may touch. Anything outside it is refused | [what a peer may touch](models/scale-up-port.md#what-a-peer-may-touch) |
| **atomic** | A read and a write of one word that nothing can come between: how one card tells another "your data has landed" | [what crosses it](models/scale-up-link.md#what-crosses-it) |
| **runtime** | The software on the host that loads programs and starts runs: `sp.Card` | [a host, in Python](models/accelerator-card.md#-a-host-in-python) |
| **token**, **context**, **position** | A token is one piece of text as a language model reads it: a word or part of one in a real model, a letter in the small one here. The context is the run of tokens a model reads at once, and a token's position is its place in that run. A model answers a token at a time | [the model](blade.md#the-model) |
| **job** | One piece of work for the whole group: every card's run of its program, started together. Answering one prompt is a job for each token. ⚠️ The runtime's `Job` is smaller: one card's run in flight, which `card.execute` returns, and a job of the group is one `Job` on each card | [the collectives](blade.md#the-collectives) |
| **rank** | A card's place in a group that shares a job, from 0 | [the collectives](blade.md#the-collectives) |
| **collective** | A step several cards take together, such as an all-reduce | [the collectives](blade.md#the-collectives) |
| **all-reduce** | Every card contributes a tensor, and every card ends with the sum of them all. Through a switch every card sends to every other; on a grid the cards add up along each row, and then down each column | [the collectives](blade.md#the-collectives), [on a grid](grid.md#how-the-chips-add-up) |
| **all-gather** | Every card contributes a tensor, and every card ends with all of them, one after another in the order of their ranks. Each card sends its own and nothing else; on a grid, along its row, and then its row's down its column | [the collectives](blade.md#the-collectives), [on a grid](grid.md#how-the-chips-add-up) |
| **tensor parallel** | A way to split a model: every card holds a slice of every layer, and they all-reduce at every layer | [split layer by layer](blade.md#split-layer-by-layer) |
| **pipeline parallel** | The other way: each card holds whole layers, and passes its result to the next | [split as a pipeline](blade.md#split-as-a-pipeline) |
| **key-value cache** | What a card keeps of the tokens it has seen, in its own memory, so that the next token is one position's work and not the whole context's. Also *KV cache* | [the key-value cache](blade.md#the-key-value-cache) |
| **stand-in** 🎭 | A simplified model that holds a real part's place, and answers as it does. What it must answer is written as a **contract**: a suite of tests that the stand-in and the real part are both held to | [stand-ins and contracts](architecture.md#stand-ins-and-contracts) |
| **placement** | Which of this machine's processes each SoC of a board (the host, the switch, each card) is simulated in. It changes the speed, never the result | [a board on a budget of cores](placement.md) |

| Word, from the rest of chip design | What it means | More |
|---|---|---|
| **SoC** | System on a chip: a CPU, memory and devices on one piece of silicon. Each card is one, and so are the host and the switch | [architecture](architecture.md) |
| **firmware** | The program an SoC's own CPU runs to work its hardware. A card's is a [Zephyr](https://zephyrproject.org) application (Zephyr is a small operating system for such chips), on a RISC-V CPU (RISC-V is an open instruction set) | [accelerator card](models/accelerator-card.md) |
| **register** | A numbered word a device shows its CPU or its host: writing it tells the device something, reading it asks | [architecture](architecture.md#where-the-hardwaresoftware-interface-is-written-down) |
| **PCIe function** | One device as a host finds it on its PCIe bus. The host reaches a function's registers through its **BAR** (base address register), the piece of the host's address map the function's registers sit in | [PCIe](pcie.md) |
| **DMA** | Direct memory access: a device reading and writing the host's memory itself, at addresses the host gave it | [PCIe](pcie.md) |
| **interrupt**, **MSI-X** | How a device tells the host "look now". MSI-X is PCIe's kind: the device sends a message | [PCIe](pcie.md) |
| **ring** | A queue in the host's memory, a fixed row of slots used round and round. The host puts **requests** for a card in one, and the card puts its **responses** in another | [messages](models/accelerator-card.md#messages) |
| **channel** | A pair of those rings, with a doorbell and an interrupt of its own. Every card has a **control channel**, and may have **data channels** beside it, one for each program that shares the card | [several users of one card](models/accelerator-card.md#several-users-of-one-card) |
| **doorbell** | A register the host writes to say "there is something new in the ring" | [accelerator frontend](models/accelerator-frontend.md) |
| **handle** | The number a card gives back for a program it has loaded, which the host names the program by afterwards. A card that is reset forgets its programs, and their handles are *stale* | [a reset](models/accelerator-card.md#a-reset) |
| **export** | What a program does to let the other cards in: it names a stretch of its memory, and the card's firmware opens the port's window over it | [what a peer may touch](models/scale-up-port.md#what-a-peer-may-touch) |

## What to read, in order

| | Page | What you get from it |
|---|---|---|
| 1 | 🧪 [The blade's lab](labs/blade.md) | The whole thing running, with something to look at in each step |
| 2 | [Accelerator card](models/accelerator-card.md) | What a card is, how the host talks to it, a run from request to response, and what a reset forgets |
| | 🧪 [The card boot lab](labs/card-boot.md), if your cards have no flash and boot from their host | One card handed its loader and its firmware, and then the boot broken on purpose: what each failure looks like |
| | 🧪 [The channels lab](labs/channels.md), if several programs share your cards | Two users of one card at once: one leaves, one is refused, the card is reset under both, and what each is told |
| | 🧪 [The card errors lab](labs/card-errors.md), if you look after cards that fail | A card's memory goes bad, its firmware hangs, its link goes down: what the card says, what its host does, and what its users are told |
| | 🧪 [The card crashes lab](labs/card-crashes.md), if your programs crash, or your neighbours' do | One user's engine crashes beside another's runs: who is told what, a crash dump taken apart, and the program brought back |
| | 🧪 [The card telemetry lab](labs/card-telemetry.md), if you watch over machines that get hot | A card warmed up under a user's runs: where it warns, where it stops, a sensor that falls silent, and the same numbers in Linux's files |
| 3 | [Scale-up link](models/scale-up-link.md) | The mechanism: bring-up, an access end to end, the refusals, and `mend` |
| 4 | [Scale-up port](models/scale-up-port.md), then [scale-up switch](models/scale-up-switch.md) | The two ends, register by register |
| | [Scale-up forwarder](models/scale-up-forwarder.md), if your chips are joined with no switch | Three cards in an L, and an access that crosses the one between |
| 5 | [The blade](blade.md) | Four cards sharing a model both ways, the collectives, and five things going wrong |
| | 🧪 [The grid's lab](labs/grid.md), then [the grid](grid.md), if your chips are joined with no switch | Any number of rows and columns, every chip reaching every other, and the way round a link that is down |
| 6 | [A board on a budget of cores](placement.md) | Running it on several of this machine's cores |
| 7 | [A QEMU guest as the host](models/vfio-user-host.md) and [the card's Linux driver](models/card-linux-driver.md) | The same software driving the cards from a real Linux, through a real kernel driver |
| 8 | [PyTorch on the cards](torch-backend.md) and [vLLM on the cards](vllm-plugin.md) | A real model, compiled for the cards and served by real serving software |
| 9 | [vLLM on Linux, driving the blade](vllm-in-the-guest.md) | All of it at once: vLLM on Linux, through the plugin, the driver and the runtime, a request followed down to a register |

## What you can test

Every row is a thing the software must get right, and a command that runs the tests that hold it, from the top of a checkout. "Nothing" in the last column means the build alone ([setup](setup.md)), with numpy, which `uv sync` brings with it, and the other needs are in [the table after these](#what-each-need-is).

🎭 Most tests run twice, once on the stand-in for the cards' firmware and once on Zephyr, the real firmware. Where a row says "Zephyr too", the Zephyr half is skipped until the firmware is built, and says how to build it. `-rA` prints each test's report ([reading a report](#reading-a-report)).

### One card, the link and the fabric manager

| To test | Run | Needs |
|---|---|---|
| A card's host interface: load, run, abort, reset, every refusal | `uv run pytest tests/python/test_accelerator_contract.py` | Nothing; Zephyr too |
| [Several users of one card](models/accelerator-card.md#several-users-of-one-card): runs at once, a user that leaves, a card reset or closed beneath them, and what a card's firmware owes them; 🧪 [the lab](labs/channels.md) shows each | `uv run pytest tests/python/test_accelerator_users.py tests/python/test_accelerator_channels_contract.py` | Nothing; Zephyr too |
| A [workload that crashes](models/card-crashes.md) on a card of several engines: what the card's firmware does about it, its crash dump, what its user is told and the restart, and its neighbour, who notices nothing; 🧪 [the lab](labs/card-crashes.md) shows each | `uv run pytest tests/python/test_accelerator_crashes_contract.py tests/python/test_accelerator_crash_dumps_contract.py tests/python/test_accelerator_host_crashes.py -rA` | Nothing; Zephyr too |
| A card's [telemetry](models/card-telemetry.md): its temperatures and its power, the limit a host sets and the one it cannot, runs stopped and refused while the card is too hot, and sensors that fall silent; 🧪 [the lab](labs/card-telemetry.md) shows each | `uv run pytest tests/python/test_accelerator_telemetry_contract.py tests/python/test_accelerator_host_telemetry.py -rA` | Nothing; Zephyr too |
| A [program of several entries](models/accelerator-card.md#a-program-of-several-entries): a run names one, each has an input and an output of its own, and they share the weights and what the program keeps; on one card, and on a group's cards together | `uv run pytest tests/python/test_accelerator_contract.py tests/python/test_accelerator_program.py tests/python/test_collectives.py -k "Entry or Entries"` | Nothing; Zephyr too |
| 🎭 The [tensor engine](models/tensor-engine.md): a step's operands handed to Python's arithmetic, each standard operation, and each fault | `uv run pytest tests/python/test_tensor_engine_contract.py tests/python/test_tensor_operations_contract.py` and `uv run ctest --preset fast -R TensorEngine` | Nothing |
| The link's contract, in C++: training, an access landing in a window, each refusal, atomics | `uv run ctest --preset fast -R ScaleUpLinkContract` | Nothing |
| The fabric manager's decisions, with each piece of news arriving exactly when the test says | `uv run pytest tests/python/test_fabric_manager.py` | Nothing |
| A fabric coming up, routing, the refusals, the switch's counters, a link down and mended, a card reset | `uv run pytest tests/python/test_scale_up_link.py` | Nothing; Zephyr too |
| The fabric interrupting its manager: [`watch`](models/scale-up-link.md#waiting-for-a-change-fabricwatch) waits for the switch's interrupt, or a forwarder's, and reads no register while no link changes | `uv run pytest tests/python/test_scale_up_link.py tests/python/test_grid_mending.py tests/python/test_grid_scenarios.py -k Interrupt` | Nothing; Zephyr too |
| A card forwarding, in C++: training, tables, counters, each refusal and where it was | `uv run ctest --preset fast -R ScaleUpForwarderContract` | Nothing |
| Three cards in an L: one reaches another's memory through the idle card between, or is refused with a link down | `uv run pytest tests/python/test_scale_up_forwarder.py` | Nothing; Zephyr too |

### The blade

| To test | Run | Needs |
|---|---|---|
| The collectives: send, receive, all-reduce and all-gather on four cards, all-reduce and all-gather on a grid by rows and then columns, and a run that fails | `uv run pytest tests/python/test_collectives.py` | Nothing; Zephyr too |
| The model split both ways gives numpy's answer | `uv run pytest tests/python/test_transformer.py` | Nothing |
| The blade: both splits at three placements, the traffic each sends, [two users of one card](blade.md#two-users-of-one-card), and the five scenarios | `uv run pytest tests/python/test_blade.py -rA` | Nothing; Zephyr too |
| A key-value cache on the cards: the same tokens from a run a token, on the blade and on a grid, a thirty-second of the bytes in each part sent, and a fault that costs the cache | `uv run pytest tests/python/test_transformer.py tests/python/test_blade.py tests/python/test_grid_model.py tests/python/test_grid_scenarios.py -k "cache or Cache" -rA` | Nothing; Zephyr too |
| A board placed onto cores, and the bridge between processes | `uv run pytest tests/python/test_placement.py` and `uv run ctest --preset fast -R ProcessBridge` | Nothing |
| The blade with its cards on another machine, and an 8 by 8 grid with four of its rows there: on a 🎭 stand-in for one, and on a real one reached by ssh | `uv run pytest tests/python/test_across_machines.py tests/python/test_on_two_machines.py -rA` | SIL Kit; for a real machine, one set up as [placement.md](placement.md#across-machines) says, named by `SOCPUPPET_OTHER_MACHINE` |
| The blade driven from a plain Python program outside the simulation, the five scenarios included, and its fabric manager waiting for the switch's interrupt | `uv run pytest tests/python/test_blade_from_this_machine.py -rA` | libvfio-user; Zephyr too |
| The cards served to such a program, or to a guest, from a process of the simulation's: on one core or several, a card reset, an engine broken or a card made hot when the process is told, and how it stops | `uv run pytest tests/python/test_serving_process.py` | libvfio-user |
| Cards with no flash, on a blade and on a grid: the host boots them again after a reset, or when a CPU starts again by itself; and one that refuses its image is named, with the others left usable | `uv run pytest tests/python/test_a_fabric_of_cards_with_no_flash.py` and `uv run pytest tests/python/test_blade.py tests/python/test_grid.py tests/python/test_grid_scenarios.py -k "FromTheirHost or from_host or FromTheHeadNode"` | Nothing; Zephyr too |
| The same cards booted by a plain Python program outside the simulation | `uv run pytest tests/python/test_blade_from_this_machine.py tests/python/test_served_grid.py -k "True or BootFrom"` | libvfio-user; Zephyr too |

### The grid

[The grid's page](grid.md#test-it) has these again with what each asserts, and the grid under Linux and under vLLM, which are in the two tables below.

| To test | Run | Needs |
|---|---|---|
| A grid at 2 by 2, 4 by 4 and 8 by 8: every chip reaches every other, and each link carried what the routes say | `uv run pytest tests/python/test_grid.py -rA` | Nothing; Zephyr too |
| A model on a grid: its chips answer the prompt with one card's tokens, at 2 by 2, 4 by 4 and 8 by 8, and what crossed the links | `uv run pytest tests/python/test_grid_model.py -rA` | Nothing; Zephyr too |
| The grid's fabric manager: tables, wiring it was not told, links that are not a grid's, the ready marks, and mending, with each fault coming exactly when the test says | `uv run pytest tests/python/test_grid_fabric_manager.py tests/python/test_grid_mending.py` | Nothing |
| A grid with a link down, a chip reset or a chip late: the others go round it, and then as before; and a model that answers with the same tokens after each | `uv run pytest tests/python/test_grid_scenarios.py` | Nothing; Zephyr too |

### 🐧 Linux as the host

| To test | Run | Needs |
|---|---|---|
| Linux in a QEMU guest and the blade: it finds the cards, binds its driver, runs jobs, aborts, resets, brings the fabric up, has the four cards answer the prompt both ways, and mends the five scenarios | `uv run pytest tests/python/test_qemu_guest.py` | libvfio-user, QEMU 10.1, the guest |
| The guest's cards on one, three and five cores, each card's vfio-user server beside it, with the same answers; and eight cards on nine | `uv run pytest tests/python/test_qemu_guest.py -k "PlacedOntoCores or OnACoreEach"` | The same; Zephyr too |
| Several programs in the guest share a card by its driver: each has its own answers and interrupt, one is killed, one resets the card, and a fabric manager gives the card its ID beside them | `uv run pytest tests/python/test_qemu_guest_shares_a_card.py tests/python/test_qemu_guest_gives_a_card_its_id.py -rA` | The same; Zephyr too |
| A workload crashes on a card of the guest's: the line in the kernel's log, its dump in the kernel's collector, and its neighbour's runs answered all the while | `uv run pytest tests/python/test_qemu_guest_outlives_a_crash.py -rA` | libvfio-user, QEMU 10.1, the guest |
| A card of the guest's gets hot: every number in hwmon's files, a limit written and read back, the lines in the kernel's log, and a program that sleeps until an alarm | `uv run pytest tests/python/test_qemu_guest_watches_a_cards_heat.py -rA` | libvfio-user, QEMU 10.1, the guest |
| Linux in a QEMU guest brings a grid up, 2 by 2 and 4 by 4, through the card's driver, and every chip reaches every other | `uv run pytest tests/python/test_qemu_guest.py -k GridUp -rA` | The same; Zephyr too |
| Linux in a QEMU guest mends a grid with a link down, a chip reset or a chip late: every chip reaches every other, and a model answers with the same tokens | `uv run pytest tests/python/test_qemu_guest.py -k GridGoes -rA` | The same |
| Cards with no flash, booted by the card's driver: how a boot ends, and each way it fails; and on a blade and on a 2 by 2 grid, a card reset and booted again, and one left out because its firmware's file is damaged | `uv run pytest tests/python/test_qemu_guest_boots_cards.py -rA` | The same, and Zephyr |
| The fabric's interrupt under Linux: [the kernel takes it and wakes the fabric manager](models/card-linux-driver.md#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs), which reads nothing while no link changes, on the blade and on a 2 by 2 grid; and two listeners are woken by one link | `uv run pytest tests/python/test_qemu_guest.py -k "ByInterrupt or Listeners" -rA` | The same |
| Linux on the simulated RISC-V host, in one simulation with the cards' firmware: it binds the driver, brings the fabric up, and has the four cards answer the prompt both ways | `SOCPUPPET_CPU=qbox_cpu uv run pytest tests/python/test_linux_card_driver.py` on QBox's hart (a hart is RISC-V's word for a CPU core as software sees it, and QBox's is the quicker of the two models of one); or the same without the variable, on the interpreter, the model every build has | The firmware built from source and the host's driver; QBox for the first command |

### Real models: PyTorch and vLLM

| To test | Run | Needs |
|---|---|---|
| PyTorch's graphs put in the cards' terms, with no simulation: each operation lowered, a graph lowered after another into [a program with both as entries](torch-backend.md#fixed-shapes-weights-on-the-card), and a backend that compiles each new shape as an entry, or refuses to once it is sealed | `uv run pytest tests/python/test_lowering.py tests/python/test_torch_backend.py` | PyTorch |
| A tiny Llama with a [key-value cache](torch-backend.md#a-key-value-cache), compiled by PyTorch for one card and split across the blade's four, and the collectives in PyTorch's graph | `uv run pytest tests/python/test_llama.py tests/python/test_torch_cache_on_the_blade.py tests/python/test_torch_collectives.py -rA` | PyTorch; Zephyr too |
| A PyTorch model compiled for one card and for four | `uv run pytest tests/python/test_torch_on_cards.py` | libvfio-user, PyTorch; Zephyr too |
| A PyTorch model that [goes on after a card's engine crashes, or the card is too hot](torch-backend.md#when-a-card-fails), whole on one card and split across four | `uv run pytest tests/python/test_torch_outlives_a_fault.py -rA` | PyTorch; Zephyr too |
| A tiny Llama compiled by PyTorch's backend and split across a 4 by 4 grid, by rows and then columns | `uv run pytest tests/python/test_torch_on_a_grid.py -rA` | libvfio-user, PyTorch; Zephyr too |
| vLLM's plugin, its parts one by one with no simulation: vLLM's operations and its attention in the cards' terms, a step from [the cards' cache](vllm-plugin.md#the-key-value-cache), [a prompt in one run](vllm-plugin.md#a-prompt-in-one-run) by its buckets, and the operator that tends the fabric | `uv run pytest tests/python/test_vllm_plugin.py tests/python/test_vllm_step.py tests/python/test_vllm_operator.py` | vLLM |
| [Several requests in a run](vllm-plugin.md#several-requests-in-a-run), with no simulation: attention through a block table, a step's tokens laid out as the slots of runs, what vLLM's scheduler hands a worker, the requests a worker keeps, and a card that forgets with a block handed on or a request started over | `uv run pytest tests/python/test_vllm_pages.py tests/python/test_vllm_step.py` | vLLM |
| What each of vLLM's workers does so that a group comes through a fault: two ranks, a card each, a fault between two steps and in the middle of one, an engine that crashes and a card that is too hot, and the runs done again | `uv run pytest tests/python/test_vllm_rank.py` | libvfio-user, vLLM |
| vLLM serving a model from four cards, from the cards' key-value cache and with the prompt in one run, a card reset or its link down on the way included; and five prompts asked at once, a card reset among several, and a cache too small for them | `uv run pytest tests/python/test_vllm_on_cards.py -rA` | libvfio-user, vLLM; Zephyr too |
| vLLM serving a model split sixteen ways from a 4 by 4 grid, by rows and then columns, one prompt and five asked at once | `uv run pytest tests/python/test_vllm_on_a_grid.py -rA` | libvfio-user, vLLM, 16 GB of memory free; Zephyr too |
| 🐧 vLLM on Linux in a QEMU guest serving from four cards through the card's driver: one request; a card's reset or a link down, between two requests and in the middle of one, a card with [no flash](vllm-in-the-guest.md#cards-with-no-flash) among them; the cards on five cores; and cards that [another program and the operator share](vllm-in-the-guest.md#cards-with-data-channels) with vLLM | `uv run pytest tests/python/test_vllm_in_the_guest.py -k "not Grid" -rA` | libvfio-user, QEMU 10.1, the guest, the vLLM guest, PyTorch |
| 🐧 The same guest serving from a 4 by 4 grid's sixteen chips: in one process and with a row of chips to a core; and a link down or a chip's reset, between two requests and in the middle of one | `uv run pytest tests/python/test_vllm_in_the_guest.py -k Grid -rA` | The same, and 20 GB of memory free |

### What each need is

| Need | Get it with | More |
|---|---|---|
| Zephyr, the cards' firmware | `uv run firmware/build.py rom zephyr` (the first build fetches a toolchain and takes a while). The images land in `build/firmware`, where the tests look. 💡 A skipped test's message is written for someone with the installed package, so it speaks of cloning the repository and of `SOCPUPPET_FIRMWARE_DIR`: in a checkout, the build is all there is to do | [boot your firmware](boot-your-firmware.md) |
| libvfio-user 🐧 | `uv run tools/build_vfio_user.py`, then `uv run cmake --preset vfio-user && uv run cmake --build --preset vfio-user` | [setup, step 8](setup.md#8-vfio-user-optional) |
| The guest 🐧 | `uv run tools/build_guest.py` | [setup, step 8](setup.md#8-vfio-user-optional) |
| The host's driver 🐧 | `uv run tools/build_host_driver.py`, after the whole firmware (`uv run firmware/build.py`) | [the card's Linux driver](models/card-linux-driver.md#on-the-simulated-risc-v-host) |
| QBox | `uv run tools/build_qbox.py`, then `uv run cmake --preset qbox && uv run cmake --build --preset qbox` | [setup, step 5](setup.md#5-qbox-optional) |
| SIL Kit | `uv run tools/build_silkit.py`, then `uv run cmake --preset silkit && uv run cmake --build --preset silkit` | [setup, step 7](setup.md#7-sil-kit-optional) |
| The vLLM guest 🐧 | `uv run tools/build_vllm_guest.py`, after the guest | [setup, step 9](setup.md#9-pytorch-optional) |
| PyTorch | `uv sync --group pytorch` | [setup, step 9](setup.md#9-pytorch-optional) |
| vLLM 🐧 | `uv sync --group vllm`, which brings PyTorch too | [setup, step 9](setup.md#9-pytorch-optional) |

`uv run python tools/doctor.py vfio-user` 🩺 says what this machine still lacks.

⚠️ `uv run pytest` uses whichever build was made last: each preset's build copies its Python extension into `python/socpuppet/`, over the last one's. So after building `dev` again, build `vfio-user` (or `qbox`, or `silkit`) again before the tests that need it; a test that finds its library missing is skipped, and says which build brings it.

### Reading a report

With `-rA`, the blade's tests print what happened as well as whether it passed:

```text
🧦 the blade, tensor parallel, on 5 cores, cards on the stand-in: 0.36 s by the wall clock
   tokens em?kkkkk
   sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes
   sent card1: 192 writes, 192 atomics, 0 reads, 787200 bytes
   …
```

The first line is the run: how the model was split, the placement, the firmware, and how long this machine took. Then the answer, and the switch's count of what each card sent across the link. A scenario's report is the host's own story instead, a line for each thing it `saw` and `did` ([reading the report](blade.md#reading-the-report)).

## A test of your own

Three ways in, from the least machinery to the most.

**A host script.** The host is a Python generator, and each step hands over with `yield from`. Give the board your script, and assert on what it found. `examples/blade_fabric.py` is one to copy, and this is its shape:

```python
import socpuppet as sp
from socpuppet.boards.accelerator import (
    accelerator, bring_up_the_cards, bring_up_the_switch, scripted_firmware,
)

found = {}

def script():
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    fabric = sp.FabricManager(switch, cards)
    yield from fabric.bring_up([0x0A, 0x2B, 0x3C, 0x4D])
    found["ready"] = yield from fabric.ready()

board = accelerator(
    host=script, cards=4, scale_up=True,
    firmware=[scripted_firmware().script for _ in range(4)],
)
board.platform.build()
board.platform.run_until(lambda: "ready" in found, timeout=sp.ms(1000))
assert found["ready"]
```

⚠️ One simulation to a process: SystemC, the simulation library beneath socpuppet, has a scheduler called its kernel, and the kernel cannot be started twice, so each test that builds a board runs in a process of its own. Mark such a test `@pytest.mark.platform`, and socpuppet's pytest plugin, which comes with the package, runs it in one: that is how `tests/python/test_scale_up_link.py` runs many.

**A fault.** Something goes wrong when the script makes it: the manager's own `fabric.hold_down(port)` and `fabric.let_up(port)`, or, behind the manager's back, the helpers in `socpuppet.blade_scenarios`:

| Fault | Does | Stands for |
|---|---|---|
| `Faults.hold_down(port)` | Has the switch hold a port's link down | A cable out, or a link that failed |
| `Faults.let_up(port)` | Lets it train again | The cable back in |
| `Faults.reset_card(number)` | Resets a card through its own register: it forgets its ID and its programs | A card that crashed and restarted |

In a host script they are made with `faults = Faults([card_registers(n) for n in range(4)], switch)`, with `card_registers` from `socpuppet.boards.accelerator`: where the host placed each card's registers. Then ask the fabric manager what it makes of it: `events = yield from fabric.mend()` returns what it saw and did, an event each, and a test asserts on the events it cares about (`IdGiven(card=2, id=0x3C) in events`, with `IdGiven` from `socpuppet.fabric_manager`). `examples/blade_mend.py` does both, and [the events](models/scale-up-link.md#mending-fabricmend) are listed with `mend`.

On [a grid](grid.md#make-something-go-wrong) they are `GridFaults`, from `socpuppet.grid_scenarios`, and a link is named by a card and a port of that card's own. The module has a `play` too, with seven scenarios.

**A scenario on the whole blade.** `play(scenario, cards, fabric, faults, ids=..., split=..., say=...)`, from the same module, is the host's part of each of the five scenarios, and it runs on any host: the scripted one, a Python program outside the simulation, or Linux in a guest. `sp.run_on_cores(blade, cores=5, split="tensor parallel", scenario="card reset", until=...)` runs one placed onto cores, as `examples/blade_show.py` does.

💡 A fault "mid-job" lands at a moment, and on more than one core the moment varies: `link down` and `card reset mid-job` are best run on one core, where it does not. Assert what is true whatever the moment (every run ended, the port was reset, the answer afterwards is right), and put the rest in the report, as the blade's own tests do.

## Where it stands

What is built and tested, by who plays the host. ✅ is done and held by a test, 🚧 is not built, and a dash is a pairing nobody has a use for. The four hosts are the cast's: 🎭 a script inside the simulation, a plain Python program on this machine, 🐧 Linux in a QEMU guest, and 🐧 Linux on the simulated RISC-V host.

| | 🎭 A script | Python on this machine | 🐧 Linux in a guest | 🐧 Linux on the RISC-V host |
|---|---|---|---|---|
| **The blade**: the fabric up, and the four cards answering the prompt, split both ways | ✅ at any placement, and with its cards [on another machine](placement.md#across-machines) | ✅ | ✅ through [the card's driver](models/card-linux-driver.md), with the cards on one core or several | ✅ [in one simulation](models/card-linux-driver.md#on-the-simulated-risc-v-host) with the cards' firmware |
| [Several users of one card](models/accelerator-card.md#several-users-of-one-card), each on a channel of its own | ✅ and two users on [the blade](blade.md#two-users-of-one-card) beside its fabric manager | – (a card's socket takes one client) | ✅ [a file opened on the card](models/card-linux-driver.md#several-users-of-one-card) is a user, and [vLLM's operator](vllm-in-the-guest.md#cards-with-data-channels) and another program are two beside vLLM | ✅ |
| Several workloads on a card of several [engines](models/card-engines.md), each with an engine of its own | ✅ a split model and a whole one, on [the blade](blade.md#an-engine-for-each-of-them) and on a grid, and a fault under both | ✅ the same two [compiled by PyTorch](torch-backend.md#beside-another-model), in one program, and [vLLM](vllm-plugin.md#an-engine-of-its-own) with an engine of its own | ✅ [two programs on one card](models/card-linux-driver.md#an-engine-of-ones-own); and [two vLLMs](vllm-in-the-guest.md#two-vllms-on-one-card) | 🚧 |
| [A workload that crashes](models/card-crashes.md), contained and restarted beside another's | ✅ | 🚧 no test has tried it there | ✅ and [its dump in the kernel's collector](models/card-linux-driver.md#a-workload-that-crashes) | 🚧 |
| [A card that says how hot it is](models/card-telemetry.md), and does no work past its limit | ✅ | 🚧 no test has tried it there | ✅ in [hwmon's files](models/card-linux-driver.md#how-hot-the-card-is), which the 🧵 runtime reads | 🚧 |
| The blade's five scenarios, mended | ✅ | ✅ | ✅ | 🚧 |
| [PyTorch's compiler](torch-backend.md) and [vLLM](vllm-plugin.md) serving from the blade's four cards | – (but for the cache's test, below, where PyTorch drives a scripted host) | ✅ | ✅ [end to end](vllm-in-the-guest.md) | – ([too slow](history/blade-software-spike.md)) |
| vLLM coming through a card's reset or a link down, between two requests and [in the middle of one](vllm-plugin.md#when-a-card-or-a-link-fails) | – | ✅ | ✅ | – |
| A [key-value cache](blade.md#the-key-value-cache) on the cards, a run a token, and a fault that costs the cache | ✅ the small transformer on the blade and on a grid, their scenarios with it, and a Llama [compiled by PyTorch](torch-backend.md#a-key-value-cache) across the blade's four | ✅ [vLLM's own model](vllm-plugin.md#the-key-value-cache), from the blade's four cards and a grid's sixteen, and the blade's faults in the middle of a request | ✅ vLLM's, on the blade and on the grid, with [the faults of both](vllm-in-the-guest.md#when-a-card-or-a-link-fails) in the middle of a request | 🚧 |
| A prompt in one run (*prefill*, where a prompt's tokens are worked out together and not one to a run), each kind of run an [entry](models/accelerator-card.md#a-program-of-several-entries) of the card's one program | ✅ a program of several entries, on one card and on a group's cards together; 🚧 the small transformer's prompt is still a run a token | ✅ [vLLM's plugin](vllm-plugin.md#a-prompt-in-one-run), from the blade's four cards and a grid's sixteen, a link failing in the middle of the prompt included | ✅ vLLM's, on the blade and on the grid | 🚧 |
| Several requests in a run (*batching*), their caches in the blocks vLLM's scheduler hands out, read through [a block table](vllm-plugin.md#the-key-value-cache) | – (vLLM's scheduler is the one that hands out blocks) | ✅ [vLLM's plugin](vllm-plugin.md#several-requests-in-a-run): five prompts asked at once from the blade's four cards and a grid's sixteen, four at a time; on the blade a card reset among them, and a cache too small, where vLLM starts a request over | 🚧 the guest's tests ask one request at a time | 🚧 |
| The fabric [interrupting its manager](models/scale-up-link.md#waiting-for-a-change-fabricwatch) when a link changes, so that the manager reads nothing while none does | ✅ the blade's switch and a grid's forwarders | ✅ both | ✅ both: [the kernel takes the interrupt](models/card-linux-driver.md#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs) and wakes the manager, vLLM's operator included | 🚧 |
| **[The grid](grid.md)**: the fabric up, at any number of rows and columns, and every chip reaching every other | ✅ up to 239 chips | ✅ up to 16 chips | ✅ up to 16 chips | 🚧 |
| [The blade's small transformer](grid.md#a-model-on-the-grid) shared across the grid's chips | ✅ up to 64 chips: in one process, with a row of an 8 by 8 grid on each of eight cores, and with half of those rows [on another machine](grid.md#on-two-machines) | – (PyTorch's and vLLM's models, below) | ✅ at 4 by 4, in its scenarios | 🚧 |
| A link down, a chip reset and a chip late on the grid, mended, with the model answering as before | ✅ | 🚧 | ✅ on 🎭 the stand-in firmware, and a chip reset on Zephyr too, [with no flash](grid.md#-with-linux-as-the-head-node) | 🚧 |
| PyTorch's compiler and vLLM serving from [a 4 by 4 grid's sixteen chips](vllm-plugin.md#on-a-grid-of-sixteen) | – | ✅ | ✅ [in one process and with a row to a core](vllm-in-the-guest.md#on-a-grid-of-sixteen) | – |
| vLLM coming through a link down or a chip's reset on the grid, between two requests and [in the middle of one](vllm-plugin.md#on-a-grid) | – | 🚧 [nobody can tend it there](vllm-plugin.md#what-the-grid-leaves-out), since a chip's socket takes one client | ✅ [its operator tends the fabric](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails) | – |

Beneath all of them, and done: the card, the link, the port and the switch; a card that forwards for its neighbours, tried with three in an L; the two fabric managers; and the collectives.

- **What is not built is in the table**, each a 🚧. The roadmap has each milestone, of [the blade](roadmap.md#the-blade-phase-10), of [the grid](roadmap.md#the-grid-phase-11) and of what came after, [a more realistic AI system](roadmap.md#a-more-realistic-ai-system-phase-12), with what is next.
- **Left out on purpose**: timing. The link has no latency, no bandwidth and no flow control, and the engine no speed: the blade checks that the software is right, not how fast the hardware would be. Each page ends with what its model leaves out.
