# 🐧 vLLM on Linux, driving the blade

This page is about the whole of the blade's software at work at once: vLLM, as it is, on Linux in a QEMU guest, serving a prompt from a model split across the four simulated [accelerator cards](models/accelerator-card.md), through socpuppet's [platform plugin](vllm-plugin.md), the card's [Linux driver](models/card-linux-driver.md) and the runtime, with the fabric brought up first by the fabric manager through the [scale-up switch](models/scale-up-switch.md). It says what runs where, follows one request from vLLM down to a register write and across the scale-up link, and says how the guest is made. The same guest, with more memory, serves from the sixteen chips of [a 4 by 4 grid](#on-a-grid-of-sixteen) too, which have no switch, and comes through [a chip's reset or a link down](#when-a-chip-or-a-link-of-the-grid-fails) there as on the blade.

🎓 On a real AI server, this is the stack a request goes through: a serving program (vLLM here), a framework (PyTorch), a vendor's plugin and compiler, a runtime library, a kernel driver, the card's firmware, and the fabric between the cards. A [spike](history/blade-software-spike.md) chose each layer; this page is where they meet.

## Run it

It needs a build with libvfio-user, QEMU 10.1 or later, the guest's kernel, and the vLLM guest's root disk ([setup, step 8](setup.md#8-vfio-user-optional)):

```sh
uv run tools/build_guest.py          # the guest's kernel and the card's driver, into build/guest
uv run tools/build_vllm_guest.py     # the vLLM guest's root disk, into build/vllm-guest
uv run pytest tests/python/test_vllm_in_the_guest.py -rA
```

The test boots the guest twenty-one times with the blade's four cards, and then seventeen times with [a grid's sixteen](#on-a-grid-of-sixteen). Each time vLLM must answer the prompt, "The puppet show begins", with the tokens plain vLLM gives on this machine's CPU. Of the blade's twenty-one:

- **Four serve one request**: with 🎭 the stand-in for the cards' firmware, with their Zephyr firmware, with the stand-in and [no cache on the cards](vllm-plugin.md#the-whole-context-behind-an-option) (`serve_a_prompt.py --whole-context`), and with the stand-in and one data channel a card, which is the worker's, so that the operator [lets the cards go](#cards-with-data-channels) as it does cards with none.
- **Two more do the same with [the cards on five cores](placement.md#a-qemu-guests-cards-on-cores)**.
- **Thirteen have [something go wrong](#when-a-card-or-a-link-fails)**, two of them with the cards on five cores, one with [cards that have no flash](#cards-with-no-flash), and two with [cards that several programs share](#cards-with-data-channels).
- **Two have [two vLLMs](#two-vllms-on-one-card)** at once, one on each firmware, which share a card.

What the second prints:

```text
🐧 vLLM in the guest on four cards, Zephyr: 'The puppet show begins' → [29889, 739, 471, 263, 1407, 4266, 1510, 29889]
'. It was a very special show.', the engine started in 14.6 s and answered in 0.8 s; the guest took 27 s on the wall;
guest: across the link card0 432 writes of 2624448 bytes, card1 432 writes of 2624448 bytes, …
```

The tokens first, and the text they spell. Then how long vLLM's engine took to start, and to answer, as it measures them in the guest, and the guest's whole run, from QEMU's start to its power-off. Last, what each card sent across the scale-up link, as the switch counted it: 8 runs, [the prompt's](vllm-plugin.md#a-prompt-in-one-run) and one for each token after it but the last, from [the cards' key-value cache](vllm-plugin.md#what-crosses-the-link), where the boot with no cache sends its 432 writes with 27,508,416 bytes a card. The test holds both to the byte.

## What runs where

Two programs run on this machine side by side: the simulation, which is the cards and the switch, and QEMU, which is a whole x86-64 computer with Linux on it. Everything in the guest is real software, unchanged, except socpuppet's own pieces, which are the vendor's part of the stack.

| Where | What | Whose |
|---|---|---|
| This machine | the simulation's process: four cards, each with its CPU, firmware and tensor engine, 🎭 the switch, and an `sp.VfioUserHost` in front of each, serving it to QEMU | socpuppet's |
| This machine | or, [placed onto five cores](placement.md#a-qemu-guests-cards-on-cores), a process for the switch and one for each card, each with its own `sp.VfioUserHost` | socpuppet's |
| This machine | QEMU, its `vfio-user-pci` devices the client of each | QEMU's |
| The guest's kernel | Linux 6.18, its PCI core, DRM's compute accelerator subsystem, and `socpuppet_accel`, the card's driver | Linux's, and socpuppet's driver |
| The guest's user space | the init, a short Python program | socpuppet's |
| | the operator: the fabric manager, the cards through their driver and the switch through sysfs (`socpuppet_vllm.accel.the_fabric_up`), or on a grid each card's forwarder (`the_grid_up`) | socpuppet's |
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
3. It writes the IDs down in `/run/socpuppet/fabric.json`, lets the cards go (unless they have [data channels](#cards-with-data-channels)), and keeps the switch, to read its counters and to tend the fabric with while vLLM serves.
4. vLLM starts, told `SOCPUPPET_CARDS=accel:/run/socpuppet`. Each of its four workers opens the card of its rank through the driver, reads the IDs, compiles its share of the model into a program of 40 MB, and loads it into a buffer the driver set aside (`cma=512M` on the kernel's command line gives the driver room for four).

From there it is [vLLM on the cards](vllm-plugin.md#what-happens), through the driver where that page's workers go over vfio-user from this machine's Python.

## When a card or a link fails

Thirteen of the boots ask vLLM the prompt twice, and something goes wrong with card 2, before the second request or in the middle of it: `tools/vllm_guest/serve_a_prompt.py --reset-card 2` or `--link-down 2`, and `--mid-request` for the middle. The card is reset by a write to its own register through sysfs, behind the back of its driver and of the worker that has it open. The link goes down by a write to the switch's register that the operator did not make. The operator and the workers mend it between them, and the second answer has the CPU's tokens as the first did, on both firmwares:

```text
fault: card 2 is reset, in the middle of the second request
did open generation 2
saw card 2's link go down and come up again, on port 2
did mark the fabric not ready
did take card 2 out of the fabric
did route ID 0x12 to port 2
did mark the fabric ready
heard every worker with a step to do say its card is well
did mark generation 2 ready
```

vLLM is never told, and one program at a time has a card of this kind, so the work is shared: the operator mends the link and the switch's routes, card 2's worker enables its card, gives it its ID and loads its program again, and they tell each other through files in `/run/socpuppet`. [vLLM on the cards](vllm-plugin.md#when-a-card-or-a-link-fails) follows one reset step by step, and it is the same code here: only the way to a card differs, the driver in place of vfio-user. 🎓 NVIDIA's Fabric Manager and a serving program are separate in the same way. ⚠️ Without the mend, the second request ends with the reason `error`, and vLLM stays up for the next.

💡 **The middle of a request is by the link's count**: the operator counts the writes of the first request, and plays the fault once an eighth as many have crossed in the second: among the prompt's runs, which come one straight after another, so that the fault cuts a run short. A prompt of six tokens is [one run](vllm-plugin.md#a-prompt-in-one-run), so with `--mid-request` the workers are told two tokens to a run (`SOCPUPPET_PREFILL=2`): the prompt is three runs, and the fault falls in the second. ⚠️ A mend that loads the programs again empties the cards' caches, so every rank runs the request's tokens again from position 0 ([why every rank](vllm-plugin.md#when-a-card-or-a-link-fails)). vLLM's process prints how many runs each rank did a second time, and the test holds the four to one count, and that count to the switch's: as many runs must have crossed the link again.

```text
fault: card 2 is reset, in the middle of the second request
{"prompt": [1, 450, …], "tokens": [29889, 739, …], …, "answered": 1.2, "ran_again": [1, 1, 1, 1]}
across the link card0 1162 writes of 5059880 bytes, card1 1162 writes of 5059880 bytes, …
```

The counters are of both requests. With two tokens to a run a request is 10 runs of 54 writes, three of the prompt and seven after: 540 writes a card for the first, and 622 for the second, which is 11 runs, the one before the fault and the request's ten from position 0, and 28 writes of the run that was cut short. 💡 A link that goes down between two runs and is mended before the next cuts nothing short: then nothing is loaded or run again, and the second request is 540 writes too.

Two of the thirteen reset the card in the middle of a request with the switch and each card in a process of its own. Nothing is different for vLLM or the operator: the write reaches the card through its own socket, and the switch hears the link go down across the process bridge.

### Cards with data channels

The last two of the thirteen, one on each firmware, have cards with three **data channels** each. A data channel is a pair of request and response rings for one user of the card, and the driver gives one to each program that opens it ([several users of one card](models/card-linux-driver.md#several-users-of-one-card), and 🧪 [the channels lab](labs/channels.md), which ends with this). So the operator lets no card go: it has a channel of each, the card's worker has another, and the third is for a program that has nothing to do with vLLM. While vLLM answers the second request that program, `tools/vllm_guest/multiply_beside.py`, multiplies two matrices on card 1 over and over, and in the middle of the request card 2 is reset (`--reset-card 2 --mid-request --beside 1`):

```text
the operator keeps a data channel of each card
beside vLLM, a program multiplies on card 1
fault: card 2 is reset, in the middle of the second request
did open generation 2
saw card 2's link go down, on port 2
did mark the fabric not ready
did take card 2 out of the fabric
did reset port 2, and its link trained again
did give card 2 its ID 0x12
did route ID 0x12 to port 2
did mark the fabric ready
heard every worker with a step to do say its card is well
did mark generation 2 ready
beside vLLM, on card 1, 130 of 130 multiplies were right
```

The line that is new is `did give card 2 its ID`. The operator has asked the card who it is, found it nameless, and named it, where above it could not ask and the worker did it ([who does what](vllm-plugin.md#when-the-operator-keeps-its-cards)). Both of vLLM's answers have the CPU's tokens, and every one of the other program's products is right.

### Two vLLMs on one card

🌱 A server's cards cost too much to be kept for one model. Here two vLLMs, neither knowing of the other, have a card in common. Each card has two [engines](models/card-engines.md), the part that does the arithmetic, and three data channels: the operator's, and one for a worker of each vLLM. **spam** has the model split across the four cards, and **eggs** has it whole on card 0, where a vLLM of one rank goes. `tools/vllm_guest/serve_from_a_shared_card.py` plays four scenes:

1. **No engine to have.** Another program has both engines of card 0, and vLLM is started. It ends as it starts, with the card's own words in what it wrote:

   ```text
   another program has the 2 engines of card 0
   …
   NoEngine: The accelerator card has no idle engine to set aside for the program (NO_ENGINE): …
   …
   vLLM ended 1 as it started
   ```

2. **Both are asked at once.** Each answers with the CPU's tokens, and each of their programs has an engine of card 0 of its own, which vLLM's process says (shortened here):

   ```text
   spam: {…, "tokens": [29889, 739, …], …, "programs": [{…, "engines": [1], "exports": true, …}, …]}
   eggs: {…, "tokens": [29889, 739, …], …, "programs": [{…, "engines": [0], "exports": false, …}]}
   ```

3. **Card 0 is reset under both**, once spam's cards are at work. The operator mends the link and the routes and gives the card its ID, each vLLM's worker loads its own program and has it activated, and both answers have the same tokens as before.
4. **Card 0 is reset again, and spam alone is asked.** eggs has nothing to do, so its worker has not seen to the card yet. spam is answered all the same, and then eggs is asked, and is too. 💡 The operator waits for the word of the workers that are in the middle of a step, and of no others ([how it knows](vllm-plugin.md#when-a-card-or-a-link-fails)): `heard every worker with a step to do say its card is well`.

⚠️ **They share the fabric's generation too.** Whatever goes wrong with either's step opens the next one, and the other's runs are stopped and done again. A card that is reset is a fault of both. But one vLLM whose step fails for a reason of its own, such as being refused an engine after a reset, has the other's runs stopped and done again each time it tries. That costs the other time and no more: a try that was only stopped is not one of the three a step is given, and the step ends only when its `SOCPUPPET_PATIENCE` seconds do.

🎓 The guest has 12 GiB of memory for them, and sets 1 GiB aside for the driver, since eggs's program is 170 MB in one piece.

### Cards with no flash

One more of the thirteen has cards with no flash, on their real programs: the ROM's, the loader and Zephyr. [Their driver boots them](models/card-linux-driver.md#a-card-that-boots-from-its-host), as Linux starts and again after the reset, which comes in the middle of the second request. The worker that has card 2 enables it, as it does any card that was reset, and the driver boots the card before it answers. So the plugin has nothing to do for such cards, and vLLM knows nothing of it. The operator's lines are the ones above, and the second answer has the CPU's tokens. On a 24-core Intel desktop with KVM that boot of the guest takes about 28 seconds, from QEMU's start to its power-off.

💡 The guest's root disk is read-only, so the two images are on the share that has the program, and Linux is told to look there on its command line: `firmware_class.path=/program/firmware`.

## On a grid of sixteen

🧦 The same guest serves from [the grid](grid.md): sixteen chips, 4 by 4, each joined to the three others of its row and the three of its column, with no switch. vLLM is asked for `tensor_parallel_size=16`, and each of its sixteen workers drives the chip of its rank through the card's driver. The model is [smol_llama-220M-GQA](vllm-plugin.md#the-model), whose 32 heads split sixteen ways, and the answer must be plain vLLM's for it on this machine's CPU. It is [vLLM on a grid](vllm-plugin.md#on-a-grid-of-sixteen) with Linux between vLLM and the chips, from the chips' key-value cache, and one more boot serves with no cache.

```sh
uv run pytest tests/python/test_vllm_in_the_guest.py -k Grid -rA
```

```text
🐧 vLLM in the guest on a grid, Zephyr: 'The puppet show begins' → [411, 263, 11473, 18707, 304, 278, 2653, 7988]
' with a brief introduction to the puppet', the engine started in 20.9 s and answered in 6.5 s; the guest took 38 s on the wall;
guest: across the grid's links, 96 ways, 96 of them written to: 33792 accesses of 145135104 bytes, of which passed on 0
```

A way is a link in one of its directions, a chip to a neighbour: sixteen chips with six neighbours each make 96. Every one was written to, and nothing was passed on by a chip between, since the chips add up [along each row and then down each column](grid.md#how-the-chips-add-up). The boot with no cache sends as many accesses, 33,792, and 2,129,418,240 bytes: eight runs each, and nearly fifteen times the bytes. 💡 The seconds here and in the blade's report above are one run of the tests, with 6 to 11 other programs wanting this machine's cores; [the tables](#what-it-found) are older, and say so.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 420}}}%%
flowchart TB
    subgraph guest["🐧 the QEMU guest: Linux, 16 GiB, 16 CPUs"]
        direction TB
        op["the operator, before vLLM starts: the_grid_up<br/>🧵 sp.GridFabricManager gives each card its ID and its table<br/>and marks it READY; then it lets the cards go, and keeps the forwarders"]
        rec[/"/run/socpuppet/fabric.json, the operator's record<br/>the 16 IDs · 4 cards to a row · ready"/]
        workers["vLLM's 16 worker processes, a rank each<br/>CardWorker, around vLLM's Llama: a sixteenth of every layer"]
        drv["socpuppet_accel, the card's driver<br/>/dev/accel/accel0 to accel15: the rings, the buffers, the interrupt"]
        sysfs["sysfs: each card's BAR0, mapped beside the driver<br/>the forwarder's registers: tables, READY, counters"]
        op -- "writes" --> rec
        rec -. "each worker reads it" .-> workers
        workers -- "rank n opens card n alone" --> drv
        op -- "every card, then lets go" --> drv
        op -- "every forwarder, and keeps them" --> sysfs
        workers -. "rank n reads its own card's READY" .-> sysfs
    end
    subgraph grid["the simulation: a 4 by 4 grid, no switch"]
        direction TB
        r0["row 0 · card, card1, card2, card3<br/>each joined to the other three of its row"]
        r1["row 1 · card4 to card7"]
        r2["row 2 · card8 to card11"]
        r3["row 3 · card12 to card15"]
        r0 <== "column links" ==> r1 <== "column links" ==> r2 <== "column links" ==> r3
    end
    drv -- "vfio-user: a socket a card" --> grid
    sysfs -- "the same sockets" --> grid
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef file fill:#fed7aa,stroke:#c2410c,color:#000
    class r0,r1,r2,r3 link
    class workers,op,drv ours
    class rec file
```

How to read it: the green boxes are socpuppet's software in the guest, the orange one is a file, and each purple box is a row of four chips. There are two roads from the guest to a chip, and both end at the chip's one socket. The driver has the chip's rings, its buffers and its interrupt, and one program at a time has a chip open. A chip's forwarder, the small switch inside it, is in the chip's own BAR0, which the driver maps and has no use for, so a program reaches it through sysfs, beside the driver and whoever has the chip open.

What differs from the blade's four cards:

- **The operator keeps the forwarders.** `socpuppet_vllm.accel.the_grid_up` opens every chip through the driver and every forwarder through sysfs, has `sp.GridFabricManager` give each chip its ID and its table and mark it `READY`, writes the record (the IDs, and four chips to a row), and lets the chips go, unless they have data channels. The forwarders it keeps: their counters are what the last line above reports, and it [tends the fabric](#when-a-chip-or-a-link-of-the-grid-fails) with them for as long as vLLM serves. 💡 Over vfio-user from this machine's Python the operator [keeps nothing](vllm-plugin.md#on-a-grid-of-sixteen), since one client at a time has a chip's socket; Linux has the second road.
- **A worker asks its own chip.** `accel.open_card` reads the record, and takes the fabric as ready when the record says so and its own chip's forwarder is marked, which it reads through sysfs. `tools/vllm_guest/bring_up_a_grid_by_the_plugin.py` plays the two parts without vLLM, and a record written about a fabric nobody made leaves all sixteen chips not ready.
- **The guest is bigger.** 16 GiB and 16 CPUs, where the blade's has 8 GiB and 8: vLLM's engine and sixteen workers hold about 12 GB between them. Each worker's program is 56 MB, loaded from a buffer the driver takes in one piece, so the kernel is booted with `cma=1536M`, room for the sixteen at once, 896 MB, with some to spare. Sixteen chips are [all a guest has room for](grid.md#-with-linux-as-the-head-node).
- **numpy's threads are left as they come in the guest.** Telling the guest's processes to keep numpy and OpenMP to one thread each changed neither time (17 s to start and 4 s to answer, either way): the workers' arithmetic is the chips'. ⚠️ On this machine's side it matters a great deal, and the simulation's processes [keep numpy to one](placement.md#does-it-pay).

### What it found on the grid

On this machine, a 24-core x86-64 with 62 GB, under KVM, for "The puppet show begins" and eight tokens. **From the chips' cache, [the prompt in one run](vllm-plugin.md#a-prompt-in-one-run)**, one run of each, with 8 to 10 other programs wanting its cores (the load average):

| The chips' firmware | The chips | The step | Engine started (s) | Answered (s) | The guest, start to power-off (s) |
|---|---|---|---|---|---|
| 🎭 the stand-in | in the test's process | from the cache | 19.1 | 5.8 | 35 |
| 🎭 the stand-in | in the test's process | the whole context | 16.1 | 7.8 | 34 |
| Zephyr | in the test's process | from the cache | 20.1 | 5.2 | 36 |
| 🎭 the stand-in | on four cores, a row each | from the cache | 22.0 | 1.3 | 34 |
| Zephyr | on four cores, a row each | from the cache | 19.9 | 1.5 | 31 |

From the cache an answer is 8 runs, as the whole context's is, the prompt's of eight positions and seven of one. ⚠️ What a run costs this machine is mostly not the chips' arithmetic ([why](vllm-plugin.md#what-it-found)), and in the test's process numpy is as it comes, which is slow with sixteen chips; with a row to a core, where numpy is kept to one thread, the answer takes a quarter of the time. Starting takes 3 to 4 s longer from the cache, the step being compiled twice in each of sixteen workers.

**Before the cache**, so with the whole context, with 5 to 30 other programs wanting its cores and numpy kept to one thread in the simulation (`OPENBLAS_NUM_THREADS=1`):

| The chips' firmware | The chips | Engine started (s) | Answered (s) | The guest, start to power-off (s) |
|---|---|---|---|---|
| 🎭 the stand-in | in the test's process | 16.8 to 17.4 | 4.0 to 4.1 | 31 to 32 |
| Zephyr | in the test's process | 46.5 to 47.7 | 6.4 to 6.7 | 64 to 66 |
| 🎭 the stand-in | in a process of their own, on one core | 19.0 | 4.1 | 35 |
| 🎭 the stand-in | on two cores | 18.8 | 4.3 | 33 |
| 🎭 the stand-in | on four, a row each | 16.0 | 3.1 | 29 |
| 🎭 the stand-in | on eight | 16.2 | 15.7 | 42 |
| 🎭 the stand-in | on sixteen, a chip each | 16.2 | 28.5 | 54 |
| Zephyr | on one core | 45.8 | 6.9 | 63 |
| Zephyr | on two | 31.2 | 5.6 | 47 |
| Zephyr | on four, a row each | 23.9 | 5.9 | 40 |
| Zephyr | on eight | 20.3 | 22.8 | 53 |
| Zephyr | on sixteen, a chip each | 19.0 | 27.2 | 56 |

⚠️ The first two rows are the range of two to four runs, and each of the others is one run, so read them for which is larger. What they say:

- **It answers as fast as with the workers in this machine's Python**, 4 s for the stand-in, where [vLLM on a grid](vllm-plugin.md#what-it-found-on-the-grid) took 4 to 8 s: Linux, the driver and QEMU cost nothing that shows.
- **Cores more than halve Zephyr's start**, where sixteen firmwares each take in a 56 MB program: in one process they take turns on a core, and on several they work side by side.
- **Two and four cores answer quickest** (within a few tenths of a second of each other, which one run cannot tell apart), **and eight and sixteen are several times slower** than one. 🚧 Why is not measured. With a row a process the row's links stay inside a process and only the column links cross; past that every chip's process, the guest's sixteen CPUs and vLLM's workers want more than the machine's 24 threads between them. The test places the chips on four.
- **Memory**: the guest touched 12.0 GB of its 16 GiB with the stand-in and 13.3 GB with Zephyr, as QEMU's resident size says, and with the simulation beside it the machine's free memory fell by 17 GB at the most.

### A register at a time

🎓 The first run answered in 94 s, not 4. A simulation that is working, its chips busy, looked at its sockets every 10 ms ([the pump](pcie.md#how-pciem-lands-on-systemc), `LOOK_EVERY`). A guest's register read waits for its answer, and all sixteen sockets together were answered about a hundred times a second while the chips worked, as a count of the simulation's messages showed: one read at a time, each waiting for the next look. Sixteen workers looking at their chips fill that by themselves, and each token's work waited behind them. With the workers in this machine's Python each has a socket of its own and nobody waits for anybody.

So a run now looks at its far ends every 0.1 ms for the 10 ms after one had something (`LOOK_EVERY_WHILE_TALKING`), and as before otherwise. The blade's four cards gained too: its stand-in answers in 1.5 s where [the blade's table](#what-it-found) has 7.3, which is from before the change. [upstream.md](upstream.md#a-guests-register-accesses-are-answered-one-at-a-time) has what was seen of QEMU.

### When a chip or a link of the grid fails

Eleven of the boots ask twice, and something goes wrong with chip 2, before the second request or in the middle of it, as [on the blade](#when-a-card-or-a-link-fails): `serve_a_prompt.py --columns 4 --link-down 2` or `--reset-card 2`, and `--mid-request` for the middle. The link that goes down is chip 2's to chip 3: chip 2's forwarder holds it down, by a write to its register through sysfs that the operator did not ask for. The chip is reset by a write to its own register, behind the back of its driver and its worker. The operator tends the grid all the while (`TheGridUp.tended`), and each second answer has the CPU's tokens. Ten of the eleven are five faults, each on both firmwares:

```text
fault: card 2's forwarder holds its link to card 3 down, in the middle of the second request
did open generation 2
saw card 2's link to card 3 go down, on port 3
did mark the fabric not ready
did write card 2's table: to card 3 through card 0, to card 7 through card 6, to card 11 through card 10, to card 15 through card 14
did write card 3's table: to card 2 through card 0, to card 6 through card 7, to card 10 through card 11, to card 14 through card 15
did keep the link between cards 2 and 3 down, as the fabric manager holds it
did mark the fabric ready
heard every worker with a step to do say its card is well
did mark generation 2 ready
across the grid's links, 96 ways, 96 of them written to: 93912 accesses of 293145904 bytes, of which passed on 880
```

The operator keeps the link down, as one to be looked at, and everything that went by it goes round: what chips 2 and 3 send each other by way of chip 0, and what either sent down the other's column by its own column first. 💡 The counters, which are of both requests, show it. With `--mid-request` a request is 10 runs, [two tokens to a run](#when-a-card-or-a-link-fails) for the prompt, and a whole request by the detour has 880 accesses passed on by a chip between: 2 for each of a run's 22 collectives, each way, for 10 runs. Here there are those 880, and in another boot 884, with two parts of the run that was cut short. The fault cut the request's third run short, the mend loaded all sixteen programs again, and with their caches gone the ranks ran the request again from its first token, every run of it by the detour: `ran_again` is 2 on each of the sixteen, and the cards' own accesses are two runs' more than two requests', and the part of the third.

```text
fault: card 2 is reset, in the middle of the second request
did open generation 2
saw card 2 with an empty table: it was reset, and has lost its ID too
saw card 0's link to card 2 go down, on port 2
… (its links to cards 1, 3, 6, 10 and 14 too)
did mark the fabric not ready
did write card 0's table: no way to card 2, to card 6 through card 4, to card 10 through card 8, to card 14 through card 12
… (and each of the other fourteen's)
did take card 2 out of the fabric
saw card 0's link to card 2 come up, on port 2
…
did leave card 2's ID 0x12 to the program that has the card
did write card 2's table: to card 0 straight, to card 1 straight, to card 3 straight, …
did write card 0's table: to card 2 straight, to card 6 through card 2, to card 10 through card 2, to card 14 through card 2
…
did mark the fabric ready
heard every worker with a step to do say its card is well
did mark generation 2 ready
```

A chip that is reset has an empty table, which is how the operator knows it at once, and the others go round it while its firmware starts again. Then the operator writes its table, and its ID is its worker's to give, which has the chip open ([step by step](vllm-plugin.md#on-a-grid)). 🎭 The stand-in is back before the operator has looked, so there the links are seen to `go down and come up again`, and nothing is taken out. ⚠️ A Zephyr chip that is reset boots from its ROM, so those boots serve the chips from a process of the simulation's, which gives each its ROM (`serve_in_a_process(..., card_rom=...)`), and the last two of them with [a row of chips on each of four cores](placement.md#a-qemu-guests-cards-on-cores).

The eleventh has chips with two **data channels** each, so the operator keeps one of every chip's, [as it does the blade's](#cards-with-data-channels), and a reset in the middle of a request ends in `did give card 2 its ID 0x12` where the lines above have `did leave`. 🚧 That one is on 🎭 the stand-in alone: a Zephyr chip needs its ROM to come back from a reset, and the process that serves chips with their ROMs does not make them with data channels yet.

What a fault cost, in seconds to answer the request it came to beside the request before it, from the chips' cache, with 8 to 14 other programs wanting this machine's cores. Each is one run, but for a link down in the middle on the stand-in, which is two. ⚠️ Read them for which is larger. A fault in the middle comes an eighth of the way into a request of two tokens to a run and cuts a run short, so its mend has sixteen programs of 56 MB to load again and the two or three runs before it to do again.

| What went wrong | The chips | The request before (s) | The request it came to (s) | Runs done again |
|---|---|---|---|---|
| a chip reset between two requests | 🎭 the stand-in, in a process of their own | 1.6 | 1.7 | 0 |
| | Zephyr, in a process of their own | 2.2 | 3.0 | 0 |
| a chip reset in the middle | 🎭 the stand-in, in a process of their own | 2.0 | 2.7 | 3 |
| | Zephyr, in a process of their own | 3.2 | 3.4 | 3 |
| | 🎭 the stand-in, on four cores | 1.7 | 2.5 | 3 |
| | Zephyr, on four cores | 2.0 | 2.4 | 3 |
| a link down between two requests | 🎭 the stand-in, in the test's process | 6.7 | 7.3 | 0 |
| | Zephyr, in the test's process | 6.1 | 5.9 | 0 |
| a link down in the middle | 🎭 the stand-in, in the test's process | 5.6 | 6.5 to 6.8 | 2 or 3 |
| | Zephyr, in the test's process | 5.8 | 8.2 | 2 |

- **A fault between two requests costs next to nothing**: the mend, and for a reset chip its own program loaded again. No request had a cache to lose.
- **A fault in the middle cost 0.2 to 2.4 s**: the loads, the runs again, and for a reset Zephyr chip its firmware's boot.
- ⚠️ **The table is older than [several requests in a run](vllm-plugin.md#several-requests-in-a-run), and what a link down in the middle costs is a matter of timing.** The operator learns how much the chips have sent once they go quiet, so the link goes down between two steps or inside one, as the machine has it. Between two, the ranks find the next generation when they look at the record, at the start of the next step's runs, all sixteen join it there, and no run is done again. Inside one, the runs going are stopped, and every rank does again the ones before them. 💡 Each rank now meets the others before a step's runs, which gives the operator a moment more to open the next generation before they look, so none done again comes more often than it did. Both are right, and both were seen: with 🎭 the stand-in, seven boots had none done again six times and three once; with Zephyr, four boots had two, three, three and none; and five boots more with the stand-in, at a load of 18, had none, three, three, two and none. The test holds the runs done again to what crossed the links again, whichever came. A reset chip loses its program whenever it comes, so that costs its runs as before.
- **The tending itself did not show**, measured before the cache. A request with nobody tending was no quicker, in one run of each under the same load (33 s against 13 to 15 s, in the test's process): the operator's 112 register reads a look are few beside what sixteen workers ask their chips. 🚧 It is not measured on a quiet machine.
- ⚠️ **The rows with the chips in the test's process are slower than the rest, fault or not**: there numpy is as it comes, where a process the simulation starts keeps it to one thread ([why that matters](placement.md#does-it-pay)).

⚠️ What is not tried: a chip reset again while it is being mended, two faults at once, a chip that never comes back, and letting a kept link up again, which nothing in the plugin does. And with vLLM's workers in this machine's Python, not in a guest, [nobody can tend a grid](vllm-plugin.md#what-the-grid-leaves-out).

## The vLLM guest

The vLLM guest is the QEMU guest of [the guest's page](models/vfio-user-host.md), its kernel and the card's driver as `tools/build_guest.py` builds them, booted with a root disk of its own in place of the initramfs. The small guest's Python is Alpine's, built on musl, and PyTorch has no wheels for musl, so vLLM needs a root built on glibc. `tools/build_vllm_guest.py` makes it, with no root and no container, in about 15 s once its downloads are kept and uv's cache holds the group's packages:

| On the disk | From | Why |
|---|---|---|
| Ubuntu 24.04's base: glibc 2.39, and what a Linux userland needs | Ubuntu's own tarball of it, pinned by SHA-256 | vLLM's wheel asks for glibc 2.39 or later, and Ubuntu's base is the smallest pinned root that has it, 84 MB |
| CPython 3.13, at `/usr/local` | the standalone build uv installs for the checkout, pinned by SHA-256 | the interpreter of the checkout's own environment, so the guest runs what this machine's tests of the plugin run; it is built to be moved |
| PyTorch, vLLM and 151 more packages | the `vllm` dependency group, as `uv.lock` pins each, installed by its hash with nothing resolved | the same versions as [vLLM's tests on this machine](vllm-plugin.md#run-it), file for file |
| libnuma | Ubuntu's package | vLLM's C++ for the CPU links it |
| the init, `tools/vllm_guest/init` | the repo | the guest's first program |

💡 It is an ext4 filesystem, 4.4 GB, made from a folder by `mke2fs -d`, which needs no root, and the guest mounts it **read-only** from a virtio disk. Read-only, because nothing in it changes: what vLLM and PyTorch write goes to memory (`/tmp`, `/run`, `/dev/shm`), so one disk serves every boot and the next boot starts as clean as the first. Its Python's bytecode is compiled while it is made, since a read-only root could keep none the guest compiled, and compiling vLLM's imports again in each of five processes under QEMU's translation costs minutes. The packages' files are hard links into uv's cache while it is made, so the folder it is made from costs little, and is removed after.

What is not on it comes from the checkout at boot, on two 9p shares, so it is never a stale copy:

- `program`: the program to run (`tools/vllm_guest/serve_a_prompt.py`), socpuppet's Python package and its vLLM plugin with the entry point vLLM finds it by, and the card's driver built for the kernel;
- `model`: stories42M, as [vLLM on the cards](vllm-plugin.md#the-model) fetches it, or for a grid smol_llama-220M-GQA, 436 MB.

🎓 **The init is Python.** Ubuntu's base has no shell tools for loading a module or powering a machine off, and a busybox would be a second userland in the root, so the guest's first program is a page of Python: it mounts `/proc`, `/sys` and the memory filesystems, brings the loopback network up (vLLM's processes talk to each other over it, by gloo), mounts the shares, loads the driver with `finit_module`, runs the program with the arguments the kernel's command line gives after `--`, and powers the guest off with `reboot`.

## What it found

On this machine, a 24-core x86-64, for "The puppet show begins" and eight tokens. **From the cards' cache, [the prompt in one run](vllm-plugin.md#a-prompt-in-one-run)**, under KVM, one run of each, with three or four other programs wanting its cores:

| The cards' firmware | The cards | The step | Engine started (s) | Answered (s) | The guest, start to power-off (s) |
|---|---|---|---|---|---|
| 🎭 the stand-in | in the test's process | from the cache | 14.4 | 0.7 | 24 |
| 🎭 the stand-in | in the test's process | the whole context | 12.8 | 4.9 | 27 |
| Zephyr | in the test's process | from the cache | 14.5 | 0.4 | 24 |
| 🎭 the stand-in | on five cores | from the cache | 14.4 | 0.3 | 24 |
| Zephyr | on five cores | from the cache | 14.3 | 0.3 | 23 |

From the cache the answer is 8 runs, as the whole context's is: the prompt's, of eight positions, and seven of one position, where each of the whole context's is of 32. It answers in a seventh of the time or less. Starting takes a second and a half longer, the step being compiled twice in each worker, for eight positions and for one. Each card sent 432 writes of 2,624,448 bytes from the cache, and 432 of 27,508,416 with the whole context.

**The tables below are older than the cache**, so theirs is the whole context. The test takes KVM where `/dev/kvm` opens to its user (🎓 KVM is Linux's way of running a guest's instructions on the machine's own CPU), and QEMU's translation of every instruction where it does not:

| The cards' firmware | How the guest runs | Engine started (s) | Answered (s) | The guest, start to power-off (s) |
|---|---|---|---|---|
| 🎭 the stand-in | KVM | 12.9 | 7.3 | 29 |
| Zephyr | KVM | 15.0 | 8.2 | 32 |
| 🎭 the stand-in | translation | 157 to 177 | 7.2 to 7.8 | 218 to 239 |
| Zephyr | translation | 162 to 192 | 7.1 to 34.8 | 228 to 292 |

⚠️ **This table is older than two changes that made the answers several times quicker**: a simulation that looks sooner at a socket that has just had something to say ([a register at a time](#a-register-at-a-time)), and numpy kept to one thread in each process the simulation starts ([why that matters](placement.md#does-it-pay)). The stand-in under KVM now answers in about 1.5 s where the table has 7.3, and the other rows have not been measured again.

Under KVM each is one run on a quiet machine, and the two boots take about a minute. Under translation each is the range of two runs, the second with much more of the machine's other work running: on a busy machine the same run takes a minute longer.

**With the cards on several cores**, under KVM, on the same machine while it was busy with other simulations (a load average of 11 to 74), and with numpy kept to one thread a process (`OPENBLAS_NUM_THREADS=1`): the median of six runs, with the lowest and the highest. The boots of the test that place the cards use five. ⚠️ This table has the second of those two changes and is older than the first, so its answers may be quicker now too.

| The cards' firmware | The cards | Engine started (s) | Answered (s) | The guest, start to power-off (s) |
|---|---|---|---|---|
| 🎭 the stand-in | on one core | 17.2 (13.2 to 20.2) | 3.3 (2.4 to 4.1) | 35 (26 to 39) |
| 🎭 the stand-in | on three | 19.5 (13.0 to 23.4) | 2.6 (1.8 to 5.7) | 34 (25 to 41) |
| 🎭 the stand-in | on five | 18.2 (13.2 to 34.8) | 2.3 (1.6 to 5.6) | 35 (24 to 56) |
| Zephyr | on one core | 17.0 (15.2 to 46.3) | 2.9 (2.7 to 7.8) | 32 (27 to 80) |
| Zephyr | on three | 15.7 (14.1 to 31.4) | 3.2 (1.9 to 6.3) | 28 (26 to 60) |
| Zephyr | on five | 17.1 (13.4 to 27.7) | 1.8 (1.5 to 6.1) | 31 (24 to 60) |

Answering is about a third quicker on five cores by the medians, and the ranges overlap; the guest's whole run is not quicker, since most of it is the guest's own. 💡 One numpy thread is worth more than four more cores: on a quiet machine the 7 to 8 s of the first table, with numpy as it comes, are more than twice what one thread took on a busy one ([the comparison](placement.md#does-it-pay)).

Under translation, starting is most of it: five processes each import PyTorch and vLLM, every instruction translated, and each worker compiles its rank's model for its card and loads its 40 MB program. The tokens are plain vLLM's on the CPU, and what crossed the link is what crosses it with vLLM in this machine's Python: then, with the whole context, each card 432 writes, 29.8 MB, for the eight tokens. 💡 Answering takes the same seven seconds either way: that part is the simulation's work, the cards' firmware and engines, which KVM does not touch. ⚠️ The cards' arithmetic takes no simulated time, so these are this machine's times, and say nothing of a real card's.

## What it leaves out

- **The image is not released.** It is built here, for x86-64 alone, as the small guest is.
- **The simulated RISC-V host**, the other Linux host, where the driver, the runtime and the fabric manager have the four cards answer a smaller model's prompt in one kernel with their firmware, without vLLM, whose programs are bigger than a buffer there can be: see [the card's Linux driver](models/card-linux-driver.md#on-the-simulated-risc-v-host).
- What [vLLM on the cards](vllm-plugin.md#what-it-leaves-out) leaves out: prefix caching, greedy sampling, a context of 32 tokens. ⚠️ The guest's tests ask one request at a time: [several at once](vllm-plugin.md#several-requests-in-a-run) are held to plain vLLM's tokens on this machine's Python, not yet in the guest.
