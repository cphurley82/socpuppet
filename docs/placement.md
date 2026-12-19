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
flowchart LR
    subgraph c1["cores=1 · one process"]
        direction LR
        h1["host<br/>root complex"] == "pcie:<br/>connected directly" ==> s1["ssd<br/>endpoint"]
    end
    subgraph c2["cores=2 · two processes"]
        direction LR
        subgraph p1["this process · its own SystemC kernel"]
            direction LR
            h2["host<br/>root complex"] --> e1["a process<br/>bridge's end"]
        end
        subgraph p2["a far process · its own SystemC kernel"]
            direction LR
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
- **A run ends from this process outward.** When `until` is true this process says goodbye across its bridges, a promise that nothing here will cross one again, and each far process says goodbye once the far ends nearer this one have: so the goodbyes pass along a chain of processes, and every process ends. ⚠️ So the first process's goodbye ends the board's traffic: a far SoC that asks something of a nearer one after it, a drive's DMA through a switch on another SoC say, may find a nearer process gone.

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

🎓 It is the rule the blade spike placed by ([history/blade-spike.md](history/blade-spike.md#how-a-placement-would-be-chosen)), where grouping SoCs in a process never lost to leaving them to the system's scheduler, and won up to 17 times on two cores where they talk. A list the user gives, and a placement chosen from the crossings counted in a one-kernel run, are for later.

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

## Over SIL Kit

Between two processes a link's bridge is carried by a local socket unless told otherwise. `pipe="silkit"`, in a build with SIL Kit ([setup.md](setup.md#7-sil-kit-optional)), carries it over SIL Kit, Vector's open middleware for simulators that talk to each other, instead ([process-bridge.md](models/process-bridge.md#the-second-pipe-sil-kit)): the run starts a SIL Kit registry on this machine and stops it at the end, and each process joins it. `registry=` names one already running instead, which the run leaves running.

```python
run = sp.run_on_cores(the_host_and_its_ssds, cores=2, until=a_verdict,
                      pipe="silkit", in_step=True, ssds=1, ...)
```

The board, the firmware and the verdict are the same as over a socket, free or in step. `tests/python/test_over_silkit.py` runs the disk test and the scripted host and its accelerator card so.

## Not yet

- 🚧 More than one machine: placed the same way, machine by machine, a later milestone.
