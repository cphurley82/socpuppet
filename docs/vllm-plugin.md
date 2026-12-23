# 🧵 vLLM on the cards

This page is socpuppet's platform plugin for vLLM: what a platform plugin is, what the real ones do, how this one serves a model from the [accelerator cards](models/accelerator-card.md), split four ways across the blade's cards or sixteen ways across [a grid's](#on-a-grid-of-sixteen), through vLLM's own Python API, and what it leaves out.

🎓 **vLLM** is an open-source server of language models: give it a model from the Hugging Face Hub and a prompt, and it answers, scheduling many requests together and splitting a model too big for one device across several (tensor parallelism: each device holds a share of every layer, and the devices add their partial results together, an all-reduce, after each). It keeps what differs between devices behind a **platform**: what a device is called, where its tensors are kept, which attention and which collectives it has, and which worker runs a model on it. A **platform plugin** is a Python package that gives vLLM a platform of its own through an entry point, `vllm.platform_plugins`, so that vLLM runs on a device it was never built for as it does on a GPU.

🎓 **The real ones.** The makers of accelerators keep plugins of their own: Huawei's for its Ascend NPUs, Intel's for Gaudi, IBM's for Spyre, among others. Each brings a platform, a worker and a model runner, attention written in the device's own kernels, and the device's collectives library behind vLLM's all-reduce. Spyre's, a PCIe inference card's, is the nearest in kind to this one: it compiles the model once, at warm-up, for fixed shapes, through a `torch.compile` backend, and then talks to the card once a step ([the software spike](history/blade-software-spike.md), shape B). socpuppet's plugin has the same shape, with nothing of any vendor's but the idea.

⚠️ vLLM is not one of socpuppet's own dependencies: `uv sync --group vllm` brings it, with PyTorch, and installs the plugin ([setup](setup.md#9-pytorch-optional)). It runs on Linux alone.

## Run it

The cards are served from a process of their own, as for [PyTorch on the cards](torch-backend.md), and the fabric is brought up before vLLM starts. Then vLLM is told where the cards are, and serves:

```python
import os
import subprocess
import sys
import tempfile

from socpuppet import stories
from socpuppet.boards.blade import CARDS, IDS
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet_vllm.vfio_user import the_fabric_up

model = stories.fetch_stories42m("build/models/stories42M")
with (
    tempfile.TemporaryDirectory(prefix="sp-") as directory,
    serve_in_a_process(directory, cards=CARDS, scale_up=True, memory_size=256 << 20) as served,
    the_fabric_up(served.sockets, IDS) as fabric,  # the operator's part
):
    # vLLM's part, in a process of its own, as vLLM starts processes of its own
    told = {"SOCPUPPET_CARDS": f"vfio-user:{directory}", "SOCPUPPET_CARD_SHARED_MEMORY": str(96 << 20)}
    subprocess.run(
        [sys.executable, "-m", "socpuppet_vllm.generate", str(model),
         "--prompt", "The puppet show begins", "--tensor-parallel", "4"],
        env={**os.environ, **told}, check=True,
    )
    print(fabric.traffic())  # what each card sent across the link
```

`socpuppet_vllm.generate` is vLLM's own API and nothing else, `LLM(model, tensor_parallel_size=4)` and `llm.generate(prompt, SamplingParams(temperature=0))`:

```text
{"prompt": [1, 450, 2653, 7988, 1510, 16410], "tokens": [29889, 739, 471, 263, 1407, 4266, 1510, 29889],
 "text": ". It was a very special show.", ...}
```

Those are the tokens plain vLLM gives on this machine's CPU, with no plugin (`VLLM_TARGET_DEVICE=cpu`), split four ways or not. `tests/python/test_vllm_on_cards.py` checks them on 🎭 the stand-in for the cards' firmware and on their Zephyr firmware, and a seeded tiny Llama's against plain vLLM's; `tests/python/test_vllm_reference.py` checks plain vLLM's. They need vLLM and a build with libvfio-user ([getting it](models/vfio-user-host.md#getting-it)), and skip without either, saying so.

## What happens

```mermaid
flowchart TB
    api["vLLM's API: LLM(model, tensor_parallel_size=4) · llm.generate(prompt)"]
    engine["vLLM's engine and its scheduler: one request at a time"]
    api --> engine
    w0["rank 0's worker process<br/>CardWorker, around vLLM's Llama:<br/>a quarter of every layer"]
    w1["rank 1's worker process<br/>CardWorker: a quarter"]
    w2["rank 2's worker process<br/>CardWorker: a quarter"]
    w3["rank 3's worker process<br/>CardWorker: a quarter"]
    engine -- "a step: the tokens so far" --> w0
    engine --> w1
    engine --> w2
    engine --> w3
    subgraph blade["the simulation's process: the blade"]
        c0["card 0"]
        c1["card 1"]
        c2["card 2"]
        c3["card 3"]
        sw["🎭 the scale-up switch"]
        c0 <==> sw
        c1 <==> sw
        c2 <==> sw
        c3 <==> sw
    end
    w0 -- "vfio-user:<br/>each rank opens its own card" --> c0
    w1 --> c1
    w2 --> c2
    w3 --> c3
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    class sw standin
    class c0,c1,c2,c3 link
    class w0,w1,w2,w3 ours
```

How to read it: vLLM is the top two boxes, the four worker processes and the model inside each; socpuppet's plugin is the `CardWorker` around the model (the green boxes) and the road from it to a card. Each worker opens its own rank's card and no other. The thick lines are the scale-up link, where the all-reduces cross, and no line joins a worker to another rank's card.

What each rank's worker does, at warm-up once and then for every token:

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant e as vLLM's engine
    participant w as CardWorker, a rank
    participant b as CardBackend
    participant c as the rank's card
    participant p as the other ranks' cards
    e->>w: load the model: vLLM's loader shards the weights for this rank
    e->>w: warm up
    w->>b: torch.compile the model, for a context of 32 tokens
    Note over b: vLLM's all-reduce, all-gather, RMSNorm and attention,<br/>put in terms the cards run, then lowered to an sp.Program
    b->>c: LOAD the program: 40 MB, the weights among its constants
    Note over w,p: every rank has loaded before any rank runs
    loop each token
        e->>w: a step: the tokens so far
        w->>c: EXECUTE: the tokens, padded to 32
        c->>p: 18 collectives across the scale-up link
        p->>c: and theirs
        c-->>w: the logits of the last position
        w-->>e: the likeliest token
        Note over w: wait for the other ranks, by gloo
    end
```

How to read it: one rank's column of the picture above, in time. The compiling happens once; after it, a token costs the host one run on each card, and everything the cards say to each other for that token stays on the scale-up link.

- **The platform**, `CardPlatform`: vLLM's tensors are this machine's CPU's (the card's memory is the programs'), its processes speak to each other by gloo, and the worker is the cards'. Where vLLM assumes a GPU it answers as a plugin for a card without CUDA does: no pinned memory, no CUDA graphs, no streams, and vLLM's own compilation off, since the worker compiles for the cards itself. It asks vLLM to put each all-reduce and each attention in the model's graph as one operation of vLLM's, `torch.ops.vllm.all_reduce` and `torch.ops.vllm.unified_attention_with_output`, so that the compiler sees them.
- **Loading** is vLLM's: its own Llama, built for the rank, its weights loaded from the model's files and sharded by vLLM's loader, each layer's share of the heads and of the feed-forward units.
- **Warm-up** compiles the model once through `CardBackend`, for one shape: the context of 32 tokens. First `socpuppet_vllm.operations` puts vLLM's own operations in terms the cards run: vLLM's all-reduce becomes socpuppet's, which the lowering writes with [`sp.Communicator`](blade.md#the-collectives); its all-gather of the logits, each rank's quarter in its place among zeros, all-reduced; its RMSNorm the formula; its attention causal attention of the context. Every rank loads its program before any rank runs one, since a card's run writes into its peers' windows.
- **A step** is one run on each card, together: the tokens so far, padded to the context, go in, and the logits of the last come back, every rank's the whole vocabulary's. The likeliest is the next token. The ranks wait for each other after it, by gloo, so that no card writes into a peer's window what it has not read yet.

## vLLM's, and ours

| | vLLM's own | socpuppet's, standing in |
|---|---|---|
| The API, the engine and its scheduler | ✅ | one method of the scheduler's, which fails a request whose step failed |
| The model's code and its tensor-parallel layers | ✅ vLLM's Llama | |
| Loading and sharding the weights | ✅ vLLM's loader | |
| Where the work runs | | the cards, through `CardBackend` |
| The all-reduces of tensor parallelism | the operation in the graph | `sp.Communicator` across the link |
| Attention and the KV cache | its backend, built and never run | attention of the whole context, no cache |
| The worker and the model runner | | `CardWorker` |
| Sampling | | greedy, on the host |

## The operator's part, and the plugin's

🎓 On a real blade the fabric manager is a daemon of the machine's: it brings the switch and the links up at boot, before any program runs, and a driver asks it whether the fabric is ready. vLLM never meets it. So here too:

- **The operator**, before vLLM starts: `socpuppet_vllm.vfio_user.the_fabric_up` brings the fabric up with `sp.FabricManager`, giving the cards their accelerator IDs, writes the IDs down beside the sockets (`fabric.json`), lets the cards go and keeps the switch, for its counters and to mend with: `with fabric.tended():` watches it for as long as vLLM runs, and mends what goes wrong ([when a card or a link fails](#when-a-card-or-a-link-fails)).
- **The plugin**: each of vLLM's workers opens its own rank's card alone, with memory of its own for the card's DMA, reads the IDs, and takes the fabric as ready when the operator's record says it is.

How the cards are reached is in `socpuppet_vllm.cards`, told by `SOCPUPPET_CARDS`, and as this machine's Python reaches them, a vfio-user client, in `socpuppet_vllm.vfio_user` alone: the rest of the plugin knows only an opened card. 🐧 On Linux, where the card's driver has bound the cards, they are reached through it instead, `accel:<directory>`, in `socpuppet_vllm.accel`: its operator opens the switch's management function through sysfs and each card as `/dev/accel/accelN`, and each worker the card of its rank. The record in `socpuppet_vllm.fabric` is the two ways' own. [vLLM on Linux, driving the blade](vllm-in-the-guest.md) is vLLM serving that way, in a QEMU guest.

## On a grid of sixteen

[The grid](grid.md) is the other way to join cards: in rows and columns, each joined straight to every card of its row and of its column, with no switch. vLLM serves from a 4 by 4 grid as it does from the blade, with `tensor_parallel_size=16`: sixteen workers, each with a sixteenth of every layer on its own card.

```python
import os
import subprocess
import sys
import tempfile

from socpuppet import llama
from socpuppet.boards.grid import FIRST_ID
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet_vllm.vfio_user import the_grid_up

model = llama.fetch_smol_llama_220m("build/models/smol_llama-220M-GQA")
ids = [FIRST_ID + number for number in range(16)]
with (
    tempfile.TemporaryDirectory(prefix="sp-") as directory,
    serve_in_a_process(directory, rows=4, columns=4, memory_size=128 << 20) as served,
    the_grid_up(served.sockets, ids, columns=4) as fabric,  # the operator's part
):
    told = {"SOCPUPPET_CARDS": f"vfio-user:{directory}", "SOCPUPPET_CARD_SHARED_MEMORY": str(64 << 20)}
    subprocess.run(
        [sys.executable, "-m", "socpuppet_vllm.generate", str(model),
         "--prompt", "The puppet show begins", "--tensor-parallel", "16"],
        env={**os.environ, **told}, check=True,
    )
    for sent in fabric.traffic():  # what each card sent each neighbour
        print(sent.card, sent.neighbour, sent.writes, sent.bytes, sent.forwarded)
```

```text
{"prompt": [1, 450, 2653, 7988, 1510, 16410], "tokens": [411, 263, 11473, 18707, 304, 278, 2653, 7988],
 "text": " with a brief introduction to the puppet", ...}
```

Those are plain vLLM's tokens for this model on this machine's CPU. `tests/python/test_vllm_on_a_grid.py` checks them on 🎭 the stand-in for the cards' firmware and on their Zephyr firmware, and that every card sent each of its six neighbours its parts and passed nothing on.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 420}}}%%
flowchart TB
    api["vLLM's API: LLM(model, tensor_parallel_size=16) · llm.generate(prompt)"]
    workers["16 worker processes, a rank each<br/>CardWorker, around vLLM's Llama: a sixteenth of every layer"]
    rec[/"fabric.json, the operator's record<br/>the 16 IDs · 4 cards to a row · ready"/]
    op["the operator, before vLLM starts: the_grid_up<br/>🧵 sp.GridFabricManager gives each card its ID and its table,<br/>marks each card READY, and lets the cards go"]
    api -- "a step: the tokens so far" --> workers
    rec -. "each worker reads it" .-> workers
    op -- "writes" --> rec
    subgraph grid["the simulation's process: a 4 by 4 grid, no switch"]
        direction TB
        r0["row 0 · card, card1, card2, card3<br/>each joined to the other three of its row"]
        r1["row 1 · card4 to card7"]
        r2["row 2 · card8 to card11"]
        r3["row 3 · card12 to card15"]
        r0 <== "column links" ==> r1 <== "column links" ==> r2 <== "column links" ==> r3
    end
    workers -- "vfio-user: rank n opens card n alone,<br/>and reads that card's own READY" --> r0
    op -- "vfio-user, and then hangs up" --> r0
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef file fill:#fed7aa,stroke:#c2410c,color:#000
    class r0,r1,r2,r3 link
    class workers,op ours
    class rec file
```

How to read it: the green boxes are socpuppet's, the orange one is a file, and each purple box is a row of four cards. The two arrows that end at row 0 go to every card of the grid: the operator's to all sixteen, before vLLM starts, and each worker's to the card of its own rank. The thick arrows are the column links; the row links are inside each purple box.

What differs from the blade is three things, and the worker, the compiling and the step are the same code:

- **The cards add up by rows and then columns.** vLLM's all-reduce is still one operation in the graph, and the lowering still writes it with `sp.Communicator`. The operator's record says how many cards are in a row, each worker hands that to its backend (`CardBackend(columns=4)`), and the cards [add up along each row and then down each column](grid.md#how-the-chips-add-up): a card sends to its six neighbours, and no card passes anything on for another.
- **The operator keeps nothing.** A grid has no switch to keep: each card's forwarder is in the card, and one client at a time has a card's socket. So `the_grid_up` brings the fabric up with `sp.GridFabricManager`, writes the record, and hangs up. `fabric.traffic()` connects again to read the forwarders' counters, before vLLM starts or once it has ended. ⚠️ So from this machine's Python nobody tends a grid while vLLM serves, and `fabric.tended()` refuses, saying so. 🐧 On Linux the operator keeps the forwarders and [tends the grid](#on-a-grid).
- **A worker asks its own card too.** It takes the fabric as ready when the operator's record says so *and* its own card's forwarder is marked [`READY`](models/scale-up-forwarder.md#the-registers). 💡 The record is a file, and a file outlives what it was written about, a simulation started again, say. The mark is the card's own: only a fabric manager that wrote the card's table sets it, and the card's reset clears it. A blade's workers have only the record, since the switch's mark is in the switch, which they cannot reach.

### What a model needs to be split sixteen ways

🎓 vLLM's tensor parallelism gives each rank whole attention heads and an even share of everything else, and refuses a model that does not divide (an assertion in its Llama, and in its layers' `divide`):

| What must divide by 16 | [stories42M](#the-model) | smol_llama-220M-GQA |
|---|---|---|
| The attention heads | ❌ 8 | ✅ 32, two a card |
| The heads for the keys and values, or else they must divide 16, and each is then copied to the ranks that share it | ✅ 8, of which 16 is a multiple | ✅ 8, one a card, each on two cards |
| The feed-forward block's units | ✅ 1376 | ✅ 4096, 256 a card |
| The tokens, for the output layer | ✅ 32,000 | ✅ 32,128, 2,008 a card |

So the grid is served a model with more heads, as a real deployment on sixteen accelerators is: real models have dozens. [The model](#the-model) says which, and why not a smaller one.

### What it found on the grid

On this machine, a 24-core x86-64 with 20 to 60 other programs wanting its cores, for "The puppet show begins" and eight tokens, smol_llama-220M-GQA split sixteen ways. ⚠️ **These times are older than two changes that may have made such runs quicker**, as they made a QEMU guest's, and have not been measured again: the simulation now looks sooner at a socket that has just had something to say ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), and each process the simulation starts keeps numpy to one thread ([why that matters](placement.md#does-it-pay)). Read them for which is larger, not for how large.

| | Started (s) | Answered (s) | Memory at its most |
|---|---|---|---|
| plain vLLM on the CPU, one way | 7 to 9 | 0.4 to 9 | |
| the grid's cards, 🎭 the stand-in | 12 to 31 | 4 to 8 | 13.8 GB |
| the grid's cards, Zephyr | 44 to 62 | 6 to 18 | 14.9 GB |

⚠️ Each range is what a handful of runs gave, so read the times for which is larger, not for how large: once, with 40 programs wanting the cores, the stand-in's whole test took three minutes and not one. The memory is what the processes held at once, shared pages counted once: the simulation 2.6 GB, with 128 MiB a card, and vLLM's eighteen processes 11.2 GB, about 0.64 GB a worker. Each card's program is 56 MB, its sixteenth of the weights among its constants.

A token sends 22 collectives across the links (an all-reduce after the embedding and two in each of the 10 layers, and the logits' all-gather), and each is one write and one atomic from every card to each of its six neighbours: 33,792 accesses of 2.2 GB for the eight tokens, 17 MB from each card a token, and none passed on. Without `columns` the same grid answers with the same tokens, every card sending to all fifteen others: 135,168 accesses of 8.9 GB, 50,688 of them passed on by a card between.

### What the grid leaves out

- ⚠️ **Over vfio-user nobody tends a grid's fabric.** The forwarders are in the cards, a card's socket takes one client, and that client is the card's worker. So with the workers in this machine's Python a link that goes down or a card that is reset while vLLM serves is not mended: by the workers' rules its request ends with `error` once its patience is up, as [a fault nobody mends](#when-a-card-or-a-link-fails) does on the blade, and so does each request after it. 🐧 On Linux in the guest the operator reaches each forwarder through sysfs, beside the card's driver, and vLLM comes through a link down and a card's reset, between two requests and in the middle of one ([on a grid](#on-a-grid)).
- **A link that is kept down stays down.** The grid's operator keeps down a link that went down, and nothing in the plugin lets it up again: that is for whoever looked at the link, with the fabric manager's `let_up`, which the operator does not pass on.
- 🐧 **vLLM on Linux in the QEMU guest**, through the card's driver, serves from the same grid with the same tokens: [on a grid of sixteen](vllm-in-the-guest.md#on-a-grid-of-sixteen) has it, its times, and the operator there, which keeps the forwarders (`socpuppet_vllm.accel.the_grid_up`).
- **Sixteen cards, since a guest has room for sixteen** ([why](grid.md#-with-linux-as-the-head-node)), and vLLM needs a model whose shape divides by the number of cards.
- **The simulation is one process**, so the sixteen cards take turns on one core while the sixteen workers each have their own.

## When a card or a link fails

A card is reset, or its scale-up link goes down, and vLLM is not told: between two requests, or in the middle of one, the fault is mended and the request is answered with the tokens it would have had. 🎓 It takes two programs to do it, as on a real blade, because neither has all of it in its hands:

| | Has | Can see | Can mend |
|---|---|---|---|
| **The operator** (`socpuppet_vllm.fabric`) | the switch, and no card | a link that went down, and not whether its card was reset | the links and the switch's routes |
| **A worker** (`socpuppet_vllm.rank`), one for each rank | its rank's card, and no switch | that its own card was reset, or its own run failed, and nothing of the other ranks' | its card: enable it, give it its accelerator ID again, load its program again |

They tell each other through files in the directory of the operator's record, each file written by one side alone, and no socket is opened for it. Whoever may write in that directory is trusted, as with the record itself:

- **`fabric.json`, the operator's**: the cards' IDs, the fabric's **generation**, and whether that generation is ready. The generation is a number that starts at 1 and goes up each time something goes wrong. It is all a worker needs to know: a new generation means whatever it was doing is over.
- **`card2.json`, the word of card 2's worker**: a generation, and that its card is well in it (enabled, with its ID), or what went wrong.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 230, "actorMargin": 120}}}%%
sequenceDiagram
    participant sw as 🎭 the switch
    participant op as the operator<br/>(TheFabric.tended)
    participant w as card 2's worker<br/>(Rank)
    participant c as card 2
    participant p as the other<br/>three workers
    Note over sw,p: the first request is answered · generation 1 is ready
    Note over c: reset: its ID, program<br/>and link are gone
    c-)sw: my link went down, and has trained again
    w->>c: the next request: is my program still there?
    c-->>w: not enabled: it was reset
    w-)op: card2.json: generation 1, the card was reset
    op->>sw: look: port 2 has changed
    op-)w: fabric.json: generation 2, not ready
    op-)p: the same file
    op->>sw: mend: port 2 up, route ID 0x3C to it
    w->>c: enable · IDENTIFY · ASSIGN_ID 0x3C
    w-)op: card2.json: generation 2, well
    p-)op: card0, card1, card3.json: generation 2, well
    op-)w: fabric.json: generation 2, ready
    op-)p: the same file
    Note over w,p: every rank is in generation 2
    w->>c: LOAD the program again
    Note over w,p: every rank's program is loaded: all run
    w->>c: EXECUTE: the second request's first token
```

How to read it: time runs down the page, and the open arrowheads into the operator and out of it are files, written by one side and looked at by the other. The operator does the switch's half and the worker the card's, and neither waits for the other's half to begin its own; what holds them together is the operator's last word, *ready*, which it says only once all four workers have said their cards are well. The operator may as well see the link change before the worker finds the card reset: then the word about generation 1 is not needed, and the rest is the same.

**In the middle of a request**, there is a run on every card to end first. The ranks are separate processes, and a run that waits for a failed peer would wait for ever, so each worker looks at `fabric.json` every few milliseconds while its run is going, and aborts the run when the generation moves on. 🎓 The blade's one runtime, which has all four cards, aborts them itself ([the blade](blade.md#when-things-go-wrong)). Then the ranks agree, by gloo, on whether every one's run finished. If not, each joins the next generation, loads its program again, since a collective stopped halfway leaves its words half counted, and they run **the same token again**. 💡 That is sound because a step has no state: with no key-value cache, each reads the whole context afresh. A cache would have to be made again first.

**When it cannot be mended**, the request fails and vLLM does not. A worker gives a token `SOCPUPPET_PATIENCE` seconds, 120 unless told, its mending with it, and three tries. After that every rank ends its run, and the request ends with the reason `error` and no engine lost: the next one starts by joining the newest generation, so it is answered if the operator has mended the fabric by then. ⚠️ vLLM has no way for a worker to say that: an exception in a worker ends the engine (`MultiprocExecutor.collective_rpc` raises, and `EngineCore` stops on it). So the worker hands back an output that names the failure, and `socpuppet_vllm.scheduler.CardScheduler`, vLLM's own scheduler with one method more, ends that request as vLLM's ends one whose cache could not be fetched. vLLM takes a scheduler by name in its configuration, and warns that the interface may change ([what we would propose](upstream.md#a-worker-cannot-fail-one-request-only-the-engine)).

⚠️ The switch's own `READY` mark says that the links are up and the routes written, and once the operator has let the cards go it cannot say more: the workers go by the record, not by it.

### On a grid

🐧 A grid of sixteen is tended the same way, by the same code, where the operator has a road to each card's forwarder beside the card's worker: on Linux, through sysfs ([vLLM on Linux](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails)). `socpuppet_vllm.fabric.Tended` is the look, the generations and the words, and asks five things of a fabric manager, which `sp.FabricManager` and `sp.GridFabricManager` both do: let the cards go, say whether a link has changed, mend, say whether every card reaches every other, and count the traffic. `TheFabric` is the blade's operator and `TheGridUp` the grid's. What differs is what each has in its hands:

| | A blade's operator | A grid's operator |
|---|---|---|
| Has | the switch | each card's forwarder: its links, its table, its `READY` mark, its counters |
| Sees a card's reset | as its link going down and coming up | as the card's table gone empty, at once, and its six links going down |
| Mends a link that went down | resets the switch's port, which trains it again | **keeps it down**, as one to be looked at, and writes the two cards' tables to go round it ([the detour](grid.md#the-way-round)) |
| Gives a reset card | its route in the switch | its table, and its `READY` mark once every table is written |
| Leaves to the card's worker | the card's accelerator ID, its enabling and its program | the same |

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 230, "actorMargin": 100}}}%%
sequenceDiagram
    participant n as chip 2's six<br/>neighbours' forwarders
    participant f as chip 2's forwarder
    participant op as the operator<br/>(TheGridUp.tended)
    participant w as chip 2's worker<br/>(Rank)
    participant c as chip 2
    participant p as the other<br/>fifteen workers
    Note over n,p: a token's run is on every chip · generation 1 is ready
    Note over c,f: reset: its ID and program are gone,<br/>its table is empty, its links are down
    f-)n: my links went down
    w->>c: is my run done?
    c-->>w: the card was reset
    w-)op: card2.json: generation 1, the card was reset
    op-)w: fabric.json: generation 2, not ready
    op-)p: the same file
    p->>p: abort their runs
    op->>f: look: the table is empty
    op->>n: write: nothing goes by chip 2
    Note over c: its firmware starts again,<br/>and trains its links
    op->>f: write chip 2's table
    op->>n: write: by chip 2 again · READY on all sixteen
    w->>c: enable · IDENTIFY · ASSIGN_ID 0x12
    w-)op: card2.json: generation 2, well
    p-)op: fifteen more: generation 2, well
    op-)w: fabric.json: generation 2, ready
    op-)p: the same file
    Note over w,p: every rank loads its program again,<br/>and all run the same token again
```

How to read it: time runs down, and as [above](#when-a-card-or-a-link-fails) the open arrowheads into the operator and out of it are files. The two columns on the left are registers, which only the operator touches, through sysfs; the worker touches only its chip, through the driver. Nothing goes by a chip that is away, and the others reach each other all the while, but no token is worked out without it: every chip has a share of every layer.

- **Who watches.** The operator, every 20 ms: it reads each forwarder's link status (112 registers for sixteen chips) and the workers' words. 🎓 A real fabric manager is interrupted. 🚧 A forwarder can [interrupt its host](models/scale-up-forwarder.md#each-neighbours-link) here too, and the operator does not take it yet.
- **Who gives a reset chip its ID.** Its own worker, which has it open: the operator's fabric manager has let the chips go (`GridFabricManager.let_the_cards_go`), writes the chip's table when a link of its is up again, and says `did leave card 2's ID 0x12 to the program that has the card`.
- **Why a link is kept down.** A mend alone resets a link it finds down, and the link trains again: what broke once would carry the next token. Kept down (`GridFabricManager.keep_down_what_goes_down`), it is gone round, and the forwarders' counters show it: for a token, the two chips' 44 accesses each way are passed on by a chip between. ⚠️ Nothing in the plugin lets it up again.
- **A worker's two marks.** A worker takes the fabric as ready when the record says so and its own chip's forwarder is marked `READY`. With the chips let go the mark says that the tables are written, and cannot say that a reset chip has its ID yet: the record's generation says that, since the operator calls it ready only once all sixteen workers have said their chips are well.
- **What a fault costs.** A link down or a reset between two requests costs the next request the mend alone, a few looks: no program was cut short, so only a reset chip's own is loaded again. In the middle of a run it costs that run, done again, and all sixteen programs loaded again, 56 MB each. ([what it found](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails))

## Where it lives

`plugins/vllm/` is a distribution of its own, `socpuppet-vllm`, beside the package and not in it: vLLM finds a plugin by an entry point, which only an installed distribution has, and the plugin needs vLLM, which socpuppet's wheel must not. The `vllm` group installs it from the repo, editable. 💡 It can be cut as a second distribution as it is, its version and its dependency on socpuppet stated then.

## No KV cache

🎓 A **KV cache** keeps the keys and values of the tokens seen so far, so that each new token is one position's work; vLLM's is in pages (blocks), which its scheduler hands out. Here each step works out the whole context afresh, as [PyTorch on the cards](torch-backend.md#fixed-shapes-weights-on-the-card) does: the least that gives vLLM's tokens honestly. vLLM's runner allows it because the worker is ours: vLLM's scheduler still counts a cache's blocks (the worker tells it of 64 MiB), and the worker reads none. The cards can keep one now, in a tensor of a program that outlives a run ([PyTorch on the cards](torch-backend.md#a-key-value-cache)); 🚧 the plugin does not use it yet ([what it needs](roadmap.md#a-more-realistic-ai-system-phase-12)).

## What it found

On this machine, a 24-core x86-64 with other work at low priority, for "The puppet show begins" and eight tokens, stories42M split four ways. ⚠️ **These times are older than two changes that may have made such runs quicker**, as they made a QEMU guest's, and have not been measured again: the simulation now looks sooner at a socket that has just had something to say ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), and each process the simulation starts keeps numpy to one thread ([why that matters](placement.md#does-it-pay)). Read them for which is larger, not for how large.

| | Started (s) | Answered (s) |
|---|---|---|
| plain vLLM on the CPU, one way | 7.9 | 1.2 |
| the cards, 🎭 the stand-in | 19.6 | 13.4 |
| the cards, Zephyr | 21.1 | 22.1 |

Starting includes compiling each rank's model for its card (Dynamo, AOT Autograd and the lowering) and loading its 40 MB program. A token sends 18 collectives across the link (an all-reduce after the embedding and two in each of the 8 layers, and the logits' all-gather): every card made 432 writes of 29.8 MB in all for the eight tokens, 3.7 MB a token. ⚠️ The cards' arithmetic takes no simulated time, so how long a token takes on the wall says nothing of a real card.

## The model

**On the blade**, [stories42M](https://huggingface.co/karpathy/tinyllamas) is Andrej Karpathy's, from llama2.c, under the MIT licence: a Llama of 42 million weights trained on TinyStories, 8 layers, 8 heads of 64, which vLLM splits four ways. `socpuppet.stories.fetch_stories42m` fetches it into `build/models/` the first time, 167 MB, at the revision pinned in `socpuppet.stories` and checked by its SHA-256, and converts llama2.c's checkpoint into transformers' files, which vLLM loads with no code of the model's own. ⚠️ Its tokenizer is Llama 2's, Meta's, as llama2.c's repository carries it.

**On the grid**, [smol_llama-220M-GQA](https://huggingface.co/BEE-spoke-data/smol_llama-220M-GQA) is BEE-spoke-data's, under the Apache License 2.0: a Llama of 218 million weights trained from scratch on a few small text collections, 10 layers, 32 heads of 32 with 8 heads for the keys and values (grouped-query attention), which vLLM splits sixteen ways. `socpuppet.llama.fetch_smol_llama_220m` fetches it into `build/models/` the first time, 436 MB, at the revision pinned in `socpuppet.llama`, as transformers' files, with its own SentencePiece tokenizer. Asked to carry on "The puppet show begins", it answers " with a brief introduction to the puppet".

💡 Why this one. The model had to be a real one that vLLM loads with no code of ours, with heads that divide by 16, and small. stories42M has 8 heads. [TinyLLama-v0](https://huggingface.co/Maykeye/TinyLLama-v0), 9 MB, has 16 heads of 4 numbers each, and plain vLLM on the CPU refuses a head that small, so there would be no answer of vLLM's own to compare with ([upstream](upstream.md#the-cpus-attention-refuses-a-head-of-4-numbers)). This is the smallest found whose shape divides and which plain vLLM serves. A card's sixteenth of it, 56 MB, is about what a card's quarter of stories42M is.

## What it leaves out

- **No KV cache**, as above, and so one shape: a prompt and its answer of 32 tokens at most.
- **One request at a time**, and **greedy sampling alone**: a request for another temperature is refused, saying so.
- **32-bit floats only.**
- **A fault as vLLM starts.** From when a worker has joined the fabric until its program is loaded, which is while the model is compiled, a reset or a link down still ends vLLM's start.
- **On a grid over vfio-user, no tending**, and a link kept down is never let up: [what the grid leaves out](#what-the-grid-leaves-out).
- **A card that does not come back.** The tensor parallelism is of four, and nothing serves with three: every request waits out its patience and ends with `error` until the card is there again.
- **Tensor parallelism alone**: no pipeline across the cards through vLLM.
- **The OpenAI-compatible server** is vLLM's, and not tried here.
- **Time**, as above.
