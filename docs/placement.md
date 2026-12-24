# A board on a budget of cores 🧵

This page is for running a board of several SoCs on more than one core of this machine: how a board is described once, how its SoCs are placed onto the cores it may use, and what changes, and what does not, from one placement to another.

🎓 A **SoC** (system-on-chip) is a chip with a whole computer on it; a **board** here is several of them and the links between them, a host and its SSD say, or a host and the accelerator cards of a blade. SystemC, the simulator underneath, runs one thing at a time, so several SoCs in one kernel take turns on one core. Given a core for each, each SoC gets a process of its own, with a kernel of its own, and they run side by side. The **budget** is how many cores the board may use, and the **placement** is which SoCs share a process.

## Describe the board once

A board is a function at the top of a module that is given an `sp.Board` and says two things:

- **What its SoCs are** (`board.soc(name, add)`): each is a function that adds the SoC's parts to a platform and returns an `sp.Soc`, which names its consoles, the ports a link may join (as a board's connector names its pins), and what to do once the platform is built, such as loading its firmware. The platform may hold other SoCs too, so a SoC's parts go in groups of its own.
- **What joins them** (`board.link(name, a, b, to_b=..., to_a=..., extensions=...)`): a bus connection from SoC `a` to SoC `b` and, if the link has one, one back, each as a port name of each SoC's, and what the link's transactions carry beyond address and bytes (`"pcie"` for a PCIe link's, `"scale_up"` for a [scale-up link's](models/scale-up-link.md)).

```python
import functools

import socpuppet as sp
from socpuppet.boards.drive import (
    add_drive_on_another_soc, endpoint_ports, pcie_link, root_complex_ports)
from socpuppet.boards.host import host
from socpuppet.boards.ssd import add_ssd_behind_an_endpoint


def the_host_and_an_ssd(board, *, blocks, host_image, ssd_image):
    board.soc("host", functools.partial(a_host, blocks=blocks, image=host_image))
    board.soc("ssd", functools.partial(an_ssd, blocks=blocks, image=ssd_image))
    pcie_link(board, "pcie", "host", "ssd")


def a_host(platform, *, blocks, image):
    board = host(platform=platform, drive_blocks=blocks,
                 drive=add_drive_on_another_soc)
    return sp.Soc(consoles={"host": board.uart},
                  ports=root_complex_ports(board.drive.root_complex),
                  load=lambda: platform.load_elf(image, via=board.cpu.socket))


def an_ssd(platform, *, blocks, image):
    ssd = add_ssd_behind_an_endpoint(platform, blocks=blocks,
                                     group=platform.group("ssd"))
    return sp.Soc(consoles={"ssd": ssd.cpu_kit.uart},
                  ports=endpoint_ports(ssd.endpoint),
                  load=lambda: platform.load_elf(image, via=ssd.cpu.socket))
```

`tests/python/boards_of_several_socs.py` has it with any number of SSDs (`the_host_and_its_ssds`), each a SoC of its own on a link of its own. 💡 The host leaves its PCIe link free (`add_drive_on_another_soc`), and the SSD is everything behind its endpoint (`add_ssd_behind_an_endpoint`); `pcie_link` joins the root complex's ports for the device to the endpoint's. An accelerator card is a SoC the same way (`add_accelerator_behind_an_endpoint`), and the same file has one beneath a root port of a 🎭 scripted host (`a_scripted_host_and_a_card`).

## Place it, and run it

```python
run = sp.run_on_cores(the_host_and_an_ssd, cores=2, until=a_verdict,
                      blocks=4096, host_image="...", ssd_image="...")
run.transcript.lines   # every console's lines, both processes'
run.placement          # (("host",), ("ssd",)): who was where, this process first
```

```mermaid
flowchart TB
    subgraph c1["cores=1 · one process"]
        direction LR
        h1["host<br/>root complex"] == "pcie:<br/>connected directly" ==> s1["ssd<br/>endpoint"]
    end
    subgraph c2["cores=2 · two processes, each with its own SystemC kernel"]
        direction TB
        subgraph p1["this process"]
            direction TB
            h2["host<br/>root complex"] --> e1["a process<br/>bridge's end"]
        end
        subgraph p2["a far process"]
            direction TB
            e2["a process<br/>bridge's end"] --> s2["ssd<br/>endpoint"]
        end
        e1 == "pcie: a local socket,<br/>carrying the PCIe extensions" ==> e2
    end
    c1 ~~~ c2
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef bridge fill:#f1f5f9,stroke:#475569,color:#000
    class h1,s1,h2,s2 pcie
    class e1,e2 bridge
```

How to read it: the same board twice. On one core the link is a plain connection between two models in one simulator. On two, each SoC has a simulator of its own, and where the link was there is a bridge's end in each process and a socket between them; neither the host's model nor the SSD's can tell the difference.

`sp.run_on_cores` calls the board's function, places its SoCs, starts a process for each place but the first, which is this one, builds each process's SoCs, and runs until `until(transcript)` is true. The far processes call the board's function too, so it is a function at the top of a module and its arguments are what JSON can carry. ⚠️ A far process that ends badly, after its run, ends the run with an error that names its SoCs.

- **Within a process, a link is connected directly**, as in one kernel today: a transaction crosses it as a function call, at no cost.
- **Between two, it is a [process bridge](models/process-bridge.md)**: each process has an end where its SoC's port was, carrying the link's extensions.
- **On one core** it is one kernel, with no bridge and no far process, and the run is the one kernel's (`Transcript.run_until`). On more, each process runs free (`Platform.run_free`).
- **A run ends from this process outward.** When `until` is true, this process says goodbye across each of its bridges: a promise that nothing here will cross that bridge again. A far process says its own goodbyes once every bridge that leads from it towards this process has carried one, so the goodbyes pass along the chain of processes, and every process ends. ⚠️ So the first goodbye ends the board's traffic, and `until` should be true only once the board has gone quiet: a far SoC that still asks something of a nearer one afterwards, a drive's DMA through a switch on another SoC say, may find that process gone.
- **Each process asks for the descriptors it may have.** 🎓 A descriptor is the number a process knows an open file or socket by, and the system lets a process have only so many at once until it asks for more: 256 on macOS, often 1,024 on Linux. A link between two processes takes one or two in each, and [a grid of 64 chips](grid.md#on-two-machines) on eight cores has 280 such links. So `sp.run_on_cores` raises this process's limit as far as it is allowed, up to 10,240, and leaves it there, and each far process does the same, since on another machine it starts with that machine's. ⚠️ Past descriptor 1,023 the wait for far ends outside the simulation, which is Python's `select`, refuses: no board here is near it.

## The rule

The SoCs in the order the board lists them, cut into as many runs as there are cores, or SoCs if there are fewer, of nearly equal size, the longer first (`sp.place_onto_cores`): eight into three is three, three and two. This process holds the first run. So list neighbours next to each other, and SoCs that talk often share a kernel; [the blade](blade.md) lists its host first, then the switch, so that the two share a process, then its accelerators in the order of their links.

```mermaid
flowchart LR
    subgraph listed["the board lists eight SoCs, and may use three cores"]
        direction LR
        subgraph r1["this process"]
            direction LR
            a["1"] ~~~ b["2"] ~~~ c["3"]
        end
        subgraph r2["a far process"]
            direction LR
            d["4"] ~~~ e["5"] ~~~ f["6"]
        end
        subgraph r3["a far process"]
            direction LR
            g["7"] ~~~ h["8"]
        end
        r1 ~~~ r2 ~~~ r3
    end
```

How to read it: the SoCs stay in the order the board lists them, and are cut into runs, never shuffled. That is why the order a board lists its SoCs in is the one lever a board's author has.

🎓 It is the rule the blade spike placed by ([history/blade-spike.md](history/blade-spike.md#how-a-placement-would-be-chosen)), where grouping SoCs in a process never lost to leaving them to the system's scheduler, and won up to 17 times on two cores where they talk. Across machines it is the same rule, machine by machine ([below](#across-machines)).

⚠️ More cores are not always faster. [The grid](grid.md#how-long-it-takes) has the figures for 5 to 226 SoCs whose host tries them one at a time: with 65, on 🎭 the stand-in for their firmware, eight cores take a third longer than one.

## Free, or in step

On more than one core the processes run free unless told otherwise: each as fast as it can, on a clock of its own. `in_step=True` runs them in step instead: every process runs to the same simulated moment, a `step` at a time (1 ms unless told), and none goes past a step's end until all have reached it ([process-bridge.md](models/process-bridge.md#in-step)).

```python
run = sp.run_on_cores(the_host_and_its_ssds, cores=2, until=a_verdict,
                      in_step=True, step=sp.us(100), ssds=1, ...)
```

| | free (the default) | in step |
|---|---|---|
| clocks | each process its own, held to the wall while idle | one, a step at a time |
| a crossing | answered at once, and takes no simulated time; its whole process waits | answered at the step's end; the rest of its side runs meanwhile |
| a run again | the same verdict, but the far lines' times are the wall's say | the same lines at the same times, line for line |
| the transcript | far lines in the order they were heard | in the order of their times, then of their consoles' names |

`tests/python/test_in_step.py` runs Zephyr's disk test in step on two cores twice, in processes of their own, and checks the second run's transcript is the first's. ⚠️ In step `until` should rest on this process's own consoles: a far process's lines come as they are heard, and the last may not have been yet. On one core there is one kernel and nothing to keep in step, so `in_step` changes nothing.

## What changes from one placement to another

- ⚠️ **Time.** SoCs in one kernel share a clock; in two processes running free, each keeps its own, and they do not agree. A transcript's line has its own process's time. Firmware should treat every neighbour as one whose clock is anywhere. In step the clocks agree at each step's end, and a crossing to another process takes up to a step.
- **A crossing stops its whole process**, every SoC in that kernel included, while it waits for its reply: running free. In step only its caller waits.
- **Nothing else**: the same board, the same firmware and the same verdict, whatever the budget.

## A QEMU guest's cards on cores

🐧 A board's host may be outside the simulation: Linux in a [QEMU guest](models/vfio-user-host.md), whose four accelerator cards are the board. Those cards can be placed too, and nothing in the guest knows: its driver, its fabric manager, its programs and vLLM are what they are with the cards in one process, and say the same tokens. So can [a grid's](grid.md) sixteen: `serve_in_a_process(directory, rows=4, columns=4, cores=4)` puts a row on each core, and [vLLM on a grid in the guest](vllm-in-the-guest.md#what-it-found-on-the-grid) has what that gained.

```python
from socpuppet.boards.guest_accelerator import serve_in_a_process

with serve_in_a_process("/tmp/spam", cards=4, scale_up=True, cores=5) as served:
    ...   # QEMU, or a program of this machine's, connects to served.sockets
```

By hand it is `python -m socpuppet.boards.guest_accelerator /tmp/spam --cards 4 --scale-up --cores 5`. The board is `guest_cards`, whose SoCs are the switch and then each card, so with five cores each has a process of its own.

```mermaid
flowchart TB
    guest["🐧 QEMU: the guest<br/>its Linux, the cards' driver, its memory"]
    subgraph p1["a far process"]
        direction TB
        h0["card's sp.VfioUserHost"] <--> c0["card"]
    end
    subgraph p2["a far process"]
        direction TB
        h1["card1's sp.VfioUserHost"] <--> c1["card1"]
    end
    subgraph p0["the first process"]
        direction TB
        hs["the switch's sp.VfioUserHost"] <--> sw["🎭 the scale-up switch"]
    end
    guest <== "card0.sock, and<br/>the guest's memory" ==> h0
    guest <== "card1.sock, and<br/>the guest's memory" ==> h1
    guest <== "switch.sock" ==> hs
    c0 <-- "scale_up:<br/>a process bridge" --> sw
    c1 <-- "scale_up1:<br/>a process bridge" --> sw
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class h0,h1,hs pcie
    class c0,c1 link
    class sw standin
```

How to read it: two of the four cards, for room, and a box for each process. QEMU has a socket for each card and one for the switch, and each goes straight to the process that holds what it is for. The thick arrows are vfio-user, between QEMU and a card's own process: register accesses, interrupts, and the card's DMA, which is a copy into memory the guest shares. The thin arrows between processes are the scale-up links, and they are all that crosses a process bridge.

- **Each card's vfio-user server is beside its card.** An `sp.VfioUserHost` is one function's server, so it goes where the function is. The other way, one process that serves every socket with the cards beyond a bridge, would send every register access and every byte of DMA across one ([the timings](#does-it-pay) have it).
- 🧵 **A SoC names its far ends.** `sp.Soc(far_ends=[...])` lists what a SoC talks to outside the simulation, each what [the pump](models/vfio-user-host.md#a-program-in-the-guest-drives-a-card) takes, and the process the SoC is placed in keeps up with them as it runs: something that comes from one ends an idle wait, as something from a bridge does. `sp.run_on_cores(far_ends=[...])` takes the caller's own, which this process keeps up with: here, the standard input whose end stops the run.
- 🧵 **`once_loaded=`** is called when every process has built and loaded its SoCs, before the run. Here it says where the sockets are, so that nobody connects to a card whose process is still starting.
- 🧵 **A SoC can be told a line as it runs.** `sp.Soc(hear=...)` is what a SoC does about one, and `once_loaded` is handed `tell`, which tells any SoC of the board a line by its name: `tell("card2", "reset")`. It is how a line `reset 2` on the served simulation's standard input resets card 2, whichever process the card is in, for what a hand on the hardware would do. A far process hears it on its own standard input, a pipe only the process that started it holds the other end of, so nothing listens for whoever connects.
- **It runs free.** `in_step=True` with far ends outside is refused, and so is telling a SoC a line in step: they keep to the wall, and what comes from them comes at no step's end.
- **More than one core needs the scale-up links.** The goodbyes that end a run pass along the links, so a board whose SoCs have no link between them is refused on more than one core. Cards with no switch are served by a process each, run once for each.
- ⚠️ **A card's process cannot answer QEMU in the middle of a computation.** It looks at QEMU's socket between two steps of its simulation, and a card's long computation is one step: with a language model on a busy machine, seconds. QEMU hangs up on a device that has not answered in 5 s, for good, so `qemu_arguments` has it wait a minute (`x-msg-timeout`). A guest started some other way should be given the same.
- ⚠️ **Stop it when the cards are idle.** Told to stop in the middle of a job, a card's crossing may find the switch's process gone, and the run ends with an error. Nothing is left running either way.
- **On this machine only.** `other_machines=` cannot place these cards on another machine: QEMU reaches a card by a UNIX socket and shares the guest's memory by a descriptor, and neither leaves the machine. It would take a layout whose servers stay beside QEMU and whose cards are beyond a bridge, or vfio-user over a network with its DMA sent by message, which `sp.VfioUserHost` does not do.

### Does it pay?

Yes: with the cards on five cores, vLLM's answer comes about a third sooner than on one. But only once numpy is told to keep to one thread, and that one setting saves far more than any placement does: ten times and more, in the first table below. ⚠️ A process here is one simulator thread and as many more as numpy likes: the cards' arithmetic is numpy's, whose OpenBLAS starts a thread for every core of the machine in every process, so five processes on 24 cores want 120. So every process the simulation starts, a placed one or the one that serves the cards, is started with `OPENBLAS_NUM_THREADS=1`, unless you have set it yourself, which is kept. ⚠️ The process you run yourself is yours: a simulation in that one process has numpy as it comes, and so have vLLM's workers.

⚠️ Both tables below are older than three changes, and the layouts have not been measured again:

- **A simulation looks sooner at a socket that has just had something to say** ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), which made a guest's answers several times quicker.
- **The cards keep a key-value cache**, so what vLLM's request sends across the link is less than a twelfth of what it was then ([vLLM's cache](vllm-plugin.md#the-key-value-cache)). One run of each layout since, under KVM, on a machine of 24 cores too, answered in 0.7 s on 🎭 the stand-in and 0.4 s on Zephyr with the cards in one process, and in 0.3 s on both with the cards on five cores ([what it found](vllm-in-the-guest.md#what-it-found)).
- **A process looks at its pipes, and sleeps on them, for less** ([how](models/process-bridge.md#what-it-does)), which matters most where a process has many links.

The seconds vLLM took to answer with eight tokens, from its cards in the guest: the median, with the lowest and the highest.

| The cards | 🎭 the stand-in, one numpy thread | Zephyr, one numpy thread | 🎭 the stand-in, numpy as it comes | Zephyr, numpy as it comes |
|---|---|---|---|---|
| on one core | 3.3 (2.4 to 4.1) | 2.9 (2.7 to 7.8) | 40.7 (31.5 to 49.0) | 31.2 (28.9 to 39.2) |
| on three | 2.6 (1.8 to 5.7) | 3.2 (1.9 to 6.3) | 44.4 (33.9 to 55.9) | 46.7 (40.1 to 47.1) |
| on five | 2.3 (1.6 to 5.6) | 1.8 (1.5 to 6.1) | 28.9 (28.7 to 35.0) | 32.4 (27.6 to 34.5) |
| on five, one process serving every socket | 1.0 (0.9 to 1.1) | 1.5 (1.3 to 5.3) | | |

And the small guest's first answer, [the blade's prompt](blade.md#the-model) split layer by layer, from the fabric up to the tokens, with one numpy thread:

| The cards | 🎭 the stand-in | Zephyr |
|---|---|---|
| in one process, by [the pump](models/vfio-user-host.md#a-program-in-the-guest-drives-a-card), with no placement | 0.82 (0.65 to 0.84) | 0.94 (0.79 to 1.12) |
| on one core | 0.77 (0.67 to 0.80) | 0.72 (0.63 to 0.91) |
| on two | 0.47 (0.45 to 0.85) | 0.65 (0.62 to 0.77) |
| on three | 0.35 (0.32 to 0.82) | 0.52 (0.46 to 1.02) |
| on five | 0.14 (0.06 to 1.06) | 0.24 (0.20 to 1.51) |

⚠️ **How far to trust them.** The machine, 24 cores, was busy with other simulations throughout: its load average was 11 to 74 for the one-thread runs, and 37 to 89 for the runs with numpy as it comes, so those two halves of the first table are not one experiment, and numpy as it comes took 7 to 8 s on a quiet machine ([vllm-in-the-guest.md](vllm-in-the-guest.md#what-it-found)). Within a table the layouts took turns, so what else ran fell on each. The first table is six runs a layout with one thread, three with numpy as it comes, and four of the last row; the second is five. The ranges overlap: five cores against one is a trend in the medians, not a promise about a run. `spikes/guest-on-cores` measures them again.

- **The slowest runs are on several cores.** Each process needs a core at the same moment, and on a busy machine one that does not get it holds up the others.
- **Pipeline-parallel gains nothing**: 0.02 s on the stand-in and 0.13 to 0.23 s on Zephyr, whatever the cores. One card works at a time there, so there is nothing to do side by side.
- **The guest's own start is most of a run**: vLLM's engine takes 15 to 20 s to start wherever the cards are, so the whole guest gained nothing that shows.
- 💡 **The layout that was not chosen was no slower**, and on the stand-in it was faster: one process that serves every socket, with every register access and DMA across a bridge. Why has not been looked into. ⚠️ These figures are from before a run looked sooner at a far end that talks ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), which made the guest's answers several times quicker, and which may be some of the why: nobody has measured the layouts again. The board keeps each server beside its card for its shape and not its speed ([decisions](history/decisions.md)).

**What would make it pay more** is more arithmetic between two crossings. When the tables were measured each card made 432 writes across the link for eight tokens, of 69 KB on average, and each stops two processes at least. From the cards' cache the writes are as many and 5.4 KB each. Fewer and bigger writes, several requests in a batch, or a bigger model would each put more work between them.

## Over SIL Kit

Between two processes a link's bridge is carried by a local socket unless told otherwise. `pipe="silkit"`, in a build with SIL Kit ([setup.md](setup.md#7-sil-kit-optional)), carries it over SIL Kit, Vector's open middleware for simulators that talk to each other, instead ([process-bridge.md](models/process-bridge.md#the-second-pipe-sil-kit)): the run starts a SIL Kit registry on this machine and stops it at the end, and each process joins it. `registry=` names one already running instead, which the run leaves running.

```python
run = sp.run_on_cores(the_host_and_its_ssds, cores=2, until=a_verdict,
                      pipe="silkit", in_step=True, ssds=1, ...)
```

The board, the firmware and the verdict are the same as over a socket, free or in step. `tests/python/test_over_silkit.py` runs the disk test and the scripted host and its accelerator card so.

## Across machines

A board may span machines: each machine's SoCs are placed onto that machine's own cores, the same way, and the links between machines are carried over the network. 🧵 `other_machines=` names the others, each an `sp.Machine`; `cores` stays this machine's budget.

```python
run = sp.run_on_cores(
    blade, cores=2, split="tensor parallel", until=the_host_is_done,
    other_machines=[sp.Machine("other.local", cores=4,
                               python=".venv/bin/python",
                               directory="code/socpuppet")],
)
```

**The rule across machines** (`sp.place_onto_machines`): the SoCs are placed onto every machine's cores at once, by [the rule](#the-rule), and the processes then fill the machines in order, this one first, as many on each as it has cores. So neighbours in the board's list share a machine as they share a kernel. The blade lists its host and its switch first: on two cores here and four there, the host and the switch are here and a card is on each core there.

```mermaid
flowchart TB
    subgraph here["this machine · cores=2"]
        direction LR
        reg["SIL Kit's registry<br/>listening on every address"]
        subgraph p0["this process"]
            host["host"]
        end
        subgraph p1["a far process"]
            switch["switch"]
        end
    end
    subgraph far["the other machine · sp.Machine(..., cores=4) · started by ssh"]
        direction LR
        subgraph p2["a far process"]
            card["card"]
        end
        subgraph p3["a far process"]
            card1["card1"]
        end
        subgraph p4["a far process"]
            card2["card2"]
        end
        subgraph p5["a far process"]
            card3["card3"]
        end
    end
    host == "pcie, pcie1… over SIL Kit:<br/>registers, DMA, interrupts" ==> card
    switch == "scale_up, scale_up1… over SIL Kit:<br/>each card's writes, atomics, training" ==> card
    host -- "switch_management: a SIL Kit pipe,<br/>within this machine" --> switch
    p2 -. "its consoles' lines, over ssh" .-> p0
    classDef net fill:#e9d5ff,stroke:#7e22ce,color:#000
    class reg net
```

How to read it: the blade's six SoCs on two machines, a box for each process. Every thick arrow stands for one link a card has, and there are four of each kind, one to each card: each crosses the network between this machine and the other. The registry is on this machine, where each process, here and there, first finds the others; after that, the processes talk to each other directly. The dotted arrow is what ssh carries back: each far process's console lines, and nothing of the board's.

- **Every link between two processes is SIL Kit's**, those within one machine too: a local socket joins processes of one machine only ([process-bridge.md](models/process-bridge.md#the-second-pipe-sil-kit)). `pipe=` may be left out; `pipe="socket"` with other machines is refused, saying so.
- **The registry** is started on this machine for the run and stopped at the end. It listens on every address, and each process joins it at the address its machine reaches this one by (`reaches_this_one_at`, the address a packet to that machine leaves this one from).
- **Nothing is shared between machines but the network.** There is no shared memory between processes yet ([process-bridge.md](models/process-bridge.md#what-it-leaves-out)), so a link whose ends are on two machines carries everything as it does between two processes of one: each transaction and its reply, its data, each wire. With the blade's cards on another machine, that machine's network card counted about 4.4 MB in and 4.1 MB out during a tensor-parallel run, and about 0.6 MB and 0.5 MB during a pipeline-parallel one, ssh's own traffic included.
- **A far process is started by ssh**, the user's own, with a key and no password (`BatchMode=yes`): `cd` to the machine's `directory`, from its user's home, then its `python`, read by its shell, with the program's arguments quoted for it. ⚠️ Nothing listens on the far machine for whoever asks: a far process is a command of yours, run as you.
- **What the far machine lacks is said first.** Before anything starts, each other machine is asked, by its own command, whether its Python imports socpuppet, built with SIL Kit, whether it imports the board's function, whether it has each file the board's arguments name that this machine has, at the same path from its directory, and how many cores it has. What it lacks is one error, with the fix for each.
- **Nothing outlives the run.** A far process ends once its standard input closes, which ssh does when the run's process goes, however it goes; and the registry ends with the run's process too. `tests/python/test_on_two_machines.py` kills a run's process mid-run, and finds nothing left on the far machine.
- **In step** works across machines as on one, by the bridge's own marks over SIL Kit, and a run says the same lines at the same simulated times as on six processes of one machine ([decisions](history/decisions.md)).
- **A grid goes across by its rows.** [The grid](grid.md#on-two-machines) lists its head node and then its chips row by row, so on eight cores in all each row has a process: an 8 by 8 grid with `cores=4` here and four there has rows 0 to 3 here and rows 4 to 7 there, 160 links between the two machines, and answers with one card's tokens. ⚠️ It is slower than one kernel: on a network 2 ms away it took 26 times as long on 🎭 the stand-in and 6 times as long on Zephyr, and on a cable 0.3 ms away 3.6 times and 1.6 times ([the figures](grid.md#on-two-machines)). A round trip is paid for each part a chip waits for.
- ⚠️ **SIL Kit asks nothing of whoever connects**: its registry and its participants take any connection, and their traffic is neither authenticated nor encrypted. Put machines that share a board on a network you trust, as you would a lab's cable.

### Setting up the other machine

The other machine needs the same socpuppet as this one, built with SIL Kit, as [setup.md](setup.md) builds it (steps 1 to 3 and 7); the board's function, importable by its Python as here; and any file the board is given, at the same path from its `directory`. The firmware's images can be copied there (`rsync build/firmware/*.elf other:code/socpuppet/build/firmware/`) and found there as here. On a machine whose socpuppet is built in a container, `python` starts it in the container: `distrobox enter socpuppet-dev -- .venv/bin/python`, say.

`tests/python/test_on_two_machines.py` runs the blade with its cards on the machine the environment names, both splits, on 🎭 the stand-in for the cards' firmware and on Zephyr, free-running and in step, and checks numpy's tokens and that nothing is left running there; and an 8 by 8 grid with a row of its chips on each core the machine may use, four unless `SOCPUPPET_OTHER_MACHINE_CORES` says, free-running, held to the tokens and to what each chip sent. It is skipped unless `SOCPUPPET_OTHER_MACHINE` names one, and its first lines say the rest. `tests/python/test_across_machines.py` runs the same placements, the grid's in the long tier, in every build with SIL Kit, with the other machine a 🎭 stand-in: processes of this one, in a directory of their own, with nothing of this process's environment but where Python finds socpuppet and no descriptor handed over, which share nothing with the run's but the network.

## Not yet

- 🚧 A placement from a list the user gives, or from the crossings counted in a one-kernel run.
- 🚧 A machine reached by IPv6 alone.
