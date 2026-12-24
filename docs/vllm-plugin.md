# 🧵 vLLM on the cards

This page is socpuppet's platform plugin for vLLM: what a platform plugin is, what the real ones do, how this one serves a model from the [accelerator cards](models/accelerator-card.md), split four ways across the blade's cards or sixteen ways across [a grid's](#on-a-grid-of-sixteen), through vLLM's own Python API, [a prompt in one run](#a-prompt-in-one-run) and then each token one position's work from [a key-value cache the cards keep](#the-key-value-cache), and what it leaves out.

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
 "text": ". It was a very special show.", "ran_again": [0, 0, 0, 0], ...}
```

Those are the tokens plain vLLM gives on this machine's CPU, with no plugin (`VLLM_TARGET_DEVICE=cpu`), split four ways or not. `ran_again` is how many runs each rank did a second time, which is none unless [something went wrong](#when-a-card-or-a-link-fails). `tests/python/test_vllm_on_cards.py` checks the tokens on 🎭 the stand-in for the cards' firmware and on their Zephyr firmware, from the cache and [without it](#the-whole-context-behind-an-option), and a seeded tiny Llama's against plain vLLM's; `tests/python/test_vllm_reference.py` checks plain vLLM's. They need vLLM and a build with libvfio-user ([getting it](models/vfio-user-host.md#getting-it)), and skip without either, saying so.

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
    w->>b: torch.compile a step, for 8 positions and for 1, and a cache of 32
    Note over b: vLLM's all-reduce, all-gather, RMSNorm and attention,<br/>put in terms the cards run, then lowered to an sp.Program:<br/>an entry for 8 positions, and one for 1
    b->>c: LOAD the program: 40 MB, the weights among its constants
    Note over w,p: every rank has loaded before any rank runs
    e->>w: a request's first step: the prompt's 6 tokens
    w->>c: EXECUTE the entry for 8: the six tokens and their positions,<br/>and the last twice more to fill it, 64 bytes
    Note over c: each layer writes the positions' keys and values<br/>into their rows of the cache, and each position attends to the rows up to its own
    c->>p: 18 collectives across the scale-up link:<br/>17 of eight positions' numbers, and the last position's logits
    p->>c: and theirs
    Note over w: wait for the other ranks, by gloo
    c-->>w: the logits after the prompt's last token
    w-->>e: the likeliest token
    loop each token after it
        e->>w: a step: the tokens so far
        w->>c: EXECUTE the entry for 1: the newest token and its position, 8 bytes
        c->>p: 18 collectives, one position's numbers each
        p->>c: and theirs
        c-->>w: the logits after it
        w-->>e: the likeliest token
    end
```

How to read it: one rank's column of the picture above, in time. The compiling happens once. After it a **run** is one entry of the program run once on each card, together: the host gives each card the run's tokens and their positions, 8 bytes a token, and everything the cards say to each other for them stays on the scale-up link. The prompt's tokens take one run together, and each token of the answer a run of its own.

- **The platform**, `CardPlatform`: vLLM's tensors are this machine's CPU's (the card's memory is the programs'), its processes speak to each other by gloo, and the worker is the cards'. Where vLLM assumes a GPU it answers as a plugin for a card without CUDA does: no pinned memory, no CUDA graphs, no streams, and vLLM's own compilation off, since the worker compiles for the cards itself. It asks vLLM to put each all-reduce and each attention in the model's graph as one operation of vLLM's, `torch.ops.vllm.all_reduce` and `torch.ops.vllm.unified_attention_with_output`, so that the compiler sees them.
- **Loading** is vLLM's: its own Llama, built for the rank, its weights loaded from the model's files and sharded by vLLM's loader, each layer's share of the heads and of the feed-forward units.
- **Warm-up** compiles a step of the model through `CardBackend`, once for each number of positions a run may be of, 8 and 1 ([its buckets](#a-prompt-in-one-run)), with room on the card for the keys and values of a context of 32 (`socpuppet_vllm.step.FromACache`). Each is an [entry](models/accelerator-card.md#a-program-of-several-entries) of the rank's one program, and once they are compiled the backend is sealed, so that nothing compiles in the middle of a request. First `socpuppet_vllm.operations` puts vLLM's own operations in terms the cards run: vLLM's all-reduce becomes socpuppet's, which the lowering writes with [`sp.Communicator`](blade.md#the-collectives); its all-gather of the logits becomes socpuppet's too, each rank sending its own quarter and no more; its RMSNorm the formula; its attention [attention of the run's positions, from the card's cache](#the-key-value-cache). Every rank loads its program before any rank runs one, since a card's run writes into its peers' windows.
- **A step** is vLLM's word for the work of one token of an answer, and here it is the runs that token rests on and the cards have not done. A request's first step is the prompt's tokens in one run, from position 0, or in several if the prompt is longer than the largest bucket; each step after it is one run, of the newest token. Tokens and their positions go in, and the logits after the last come back, every rank's the whole vocabulary's. The likeliest after the step's last run is the next token. The ranks wait for each other after every run, by gloo, so that no card writes into a peer's window what it has not read yet.

## vLLM's, and ours

| | vLLM's own | socpuppet's, standing in |
|---|---|---|
| The API, the engine and its scheduler | ✅ | one method of the scheduler's, which fails a request whose step failed |
| The model's code and its tensor-parallel layers | ✅ vLLM's Llama | |
| Loading and sharding the weights | ✅ vLLM's loader | |
| Where the work runs | | the cards, through `CardBackend` |
| The all-reduces of tensor parallelism | the operation in the graph | `sp.Communicator` across the link |
| Attention | its layers, which put one operation a layer in the graph | that operation rewritten: attention of one position, in plain PyTorch |
| The key-value cache | its pages, which its scheduler counts and nobody reads | two tensors a layer in each card's memory, which the worker's step names |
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

Those are plain vLLM's tokens for this model on this machine's CPU. `tests/python/test_vllm_on_a_grid.py` checks them on 🎭 the stand-in for the cards' firmware and on their Zephyr firmware, from the cache and without it, and that every card sent each of its six neighbours exactly the parts its runs make and passed nothing on.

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

On this machine, a 24-core x86-64 with 20 to 60 other programs wanting its cores, for "The puppet show begins" and eight tokens, smol_llama-220M-GQA split sixteen ways. ⚠️ **These times are older than the cache, so they are the whole context's, and older than two changes that made such runs quicker**, as they made a QEMU guest's: the simulation now looks sooner at a socket that has just had something to say ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), and each process the simulation starts keeps numpy to one thread ([why that matters](placement.md#does-it-pay)). Read them for which is larger, not for how large, and the second table for what a run takes now.

| | Started (s) | Answered (s) | Memory at its most |
|---|---|---|---|
| plain vLLM on the CPU, one way | 7 to 9 | 0.4 to 9 | |
| the grid's cards, 🎭 the stand-in | 12 to 31 | 4 to 8 | 13.8 GB |
| the grid's cards, Zephyr | 44 to 62 | 6 to 18 | 14.9 GB |

**With the cache and the prompt in one run, and newer than both changes** and than a third, an operation lent its operands where they lie ([the tensor engine](models/tensor-engine.md)): one run of each, with about eight other programs wanting the cores. The row of plain vLLM is older, and is there to be set beside.

| | The step | Started (s) | Answered (s) |
|---|---|---|---|
| plain vLLM on the CPU, one way | its own | 7.0 | 0.3 |
| the grid's cards, 🎭 the stand-in | from the cache | 14.3 | 1.0 |
| the grid's cards, 🎭 the stand-in | the whole context | 11.8 | 2.4 |
| the grid's cards, Zephyr | from the cache | 15.6 | 1.1 |
| the grid's cards, Zephyr | the whole context | 14.7 | 2.4 |

From the cache the answer is 8 runs, the prompt's and one for each token after but the last, as the whole context's is 8, and it takes under half the time: a run of the context is 32 positions' arithmetic on sixteen cards. Starting takes 1 to 3 s longer from the cache, which compiles the step twice in each of sixteen workers, for 8 positions and for 1.

⚠️ In the first table each range is what a handful of runs gave, so read the times for which is larger, not for how large: once, with 40 programs wanting the cores, the stand-in's whole test took three minutes and not one. The memory is what the processes held at once, shared pages counted once: the simulation 2.6 GB, with 128 MiB a card, and vLLM's eighteen processes 11.2 GB, about 0.64 GB a worker. Each card's program is 56 MB, its sixteenth of the weights among its constants.

A run sends 22 collectives across the links (an all-reduce after the embedding and two in each of the 10 layers, and the logits' all-gather), and each is one write and one atomic from every card to each of its six neighbours. From the cache the request is 8 runs, the prompt's of eight positions and seven of one: 33,792 accesses of 139 MB, and none passed on. [Without the cache](#the-whole-context-behind-an-option) it is 8 runs of the whole context: 33,792 accesses of 2.1 GB, fifteen times the bytes. ⚠️ The next figures are from before the cache, with the whole context: without `columns` the same grid answers with the same tokens, every card sending to all fifteen others, 135,168 accesses of 8.9 GB, 50,688 of them passed on by a card between.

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
    sw-)op: an interrupt: a link has changed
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

How to read it: time runs down the page, and the open arrowheads between the operator and the workers are files, written by one side and looked at by the other. The one from the switch to the operator is its interrupt. The operator does the switch's half and the worker the card's, and neither waits for the other's half to begin its own; what holds them together is the operator's last word, *ready*, which it says only once all four workers have said their cards are well. The operator may as well see the link change before the worker finds the card reset: then the word about generation 1 is not needed, and the rest is the same.

**In the middle of a request**, there is a run on every card to end first. The ranks are separate processes, and a run that waits for a failed peer would wait for ever, so each worker looks at `fabric.json` every few milliseconds while its run is going, and aborts the run when the generation moves on. 🎓 The blade's one runtime, which has all four cards, aborts them itself ([the blade](blade.md#when-things-go-wrong)). Then the ranks agree, by gloo, on whether every one's run finished. If not, each joins the next generation and loads its program again, since a collective stopped halfway leaves its words half counted.

⚠️ **A program loaded again has an empty cache**: the keys and values of the request's earlier tokens were in the memory of the program that is gone. So the ranks run **the request's tokens again, from position 0**, every rank and not the reset card's alone, since what a layer is given is the sum of every card's part of the layer before. Each worker keeps which entry every run of its request was of and what it was given, 8 bytes a token, and nothing else: the runs are done again as they were, the prompt's and then a run for each token since. Before a step's runs the ranks tell each other, by gloo, whether any of them loaded its program again, and if one did, all start from the request's first run. Each rank counts the runs it did a second time (`Rank.ran_again`), and `socpuppet_vllm.generate` prints the counts beside the answer.

The tests play the fault among a prompt's runs, which come one straight after another, so that it cuts a run short. A prompt of six tokens is one run, so for these tests the workers are told a largest bucket of 2 (`SOCPUPPET_PREFILL=2`): the prompt is three runs, and the fault comes an eighth of the way through the request, in the second. They hold every rank to the same count, which is 1 or more and was 1 in their runs, and the count to the link's counters: as many runs must have crossed the link a second time as the ranks say they ran again. 💡 A link that goes down between two runs and is mended before the next has cut nothing short: no program is loaded again, no cache is lost, and the count is 0. That is the same rule, and it happened once while this was built, with the fault halfway through a request.

**When it cannot be mended**, the request fails and vLLM does not. A worker gives a step `SOCPUPPET_PATIENCE` seconds, 120 unless told, its mending and the runs it does again with it, and three tries. After that every rank ends its run, and the request ends with the reason `error` and no engine lost: the next one starts by joining the newest generation, so it is answered if the operator has mended the fabric by then. ⚠️ vLLM has no way for a worker to say that: an exception in a worker ends the engine (`MultiprocExecutor.collective_rpc` raises, and `EngineCore` stops on it). So the worker hands back an output that names the failure, and `socpuppet_vllm.scheduler.CardScheduler`, vLLM's own scheduler with one method more, ends that request as vLLM's ends one whose cache could not be fetched. vLLM takes a scheduler by name in its configuration, and warns that the interface may change ([what we would propose](upstream.md#a-worker-cannot-fail-one-request-only-the-engine)).

⚠️ The switch's own `READY` mark says that the links are up and the routes written, and once the operator has let the cards go it cannot say more: the workers go by the record, not by it.

### On a grid

🐧 A grid of sixteen is tended the same way, by the same code, where the operator has a road to each card's forwarder beside the card's worker: on Linux, through sysfs ([vLLM on Linux](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails)). `socpuppet_vllm.fabric.Tended` is the look, the generations and the words, and asks six things of a fabric manager, which `sp.FabricManager` and `sp.GridFabricManager` both do: let the cards go, have a link that changes interrupt, say whether one has changed, mend, say whether every card reaches every other, and count the traffic. `TheFabric` is the blade's operator and `TheGridUp` the grid's. What differs is what each has in its hands:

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
    n-)op: an interrupt: a link has changed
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
    Note over w,p: every rank loads its program again,<br/>and all run the request's tokens again, from the first
```

How to read it: time runs down, and as [above](#when-a-card-or-a-link-fails) the open arrowheads between the operator and the workers are files. The two columns on the left are registers, which only the operator touches, through sysfs, and the interrupt that a neighbour of the reset chip sends; the worker touches only its chip, through the driver. Nothing goes by a chip that is away, and the others reach each other all the while, but no token is worked out without it: every chip has a share of every layer.

- **Who watches.** The operator, and it is told: a forwarder whose link changes [interrupts its host](models/scale-up-forwarder.md#each-neighbours-link), as a real fabric manager is interrupted, and until one does the operator reads no register, where a look at the links is 112 of them for sixteen chips. ⚠️ It wakes every 20 ms all the same, for the workers' words: those are files, which interrupt nobody. While a generation is not ready it reads the links at each look too, since a worker's word can overtake an interrupt. ⚠️ A reset chip's forwarder forgets to interrupt, and its neighbours' say what became of it. If every chip were reset at once nobody would, and the operator would hear of it from the workers.
- **Who gives a reset chip its ID.** Its own worker, which has it open: the operator's fabric manager has let the chips go (`GridFabricManager.let_the_cards_go`), writes the chip's table when a link of its is up again, and says `did leave card 2's ID 0x12 to the program that has the card`.
- **Why a link is kept down.** A mend alone resets a link it finds down, and the link trains again: what broke once would carry the next token. Kept down (`GridFabricManager.keep_down_what_goes_down`), it is gone round, and the forwarders' counters show it: for a token, the two chips' 44 accesses each way are passed on by a chip between. ⚠️ Nothing in the plugin lets it up again.
- **A worker's two marks.** A worker takes the fabric as ready when the record says so and its own chip's forwarder is marked `READY`. With the chips let go the mark says that the tables are written, and cannot say that a reset chip has its ID yet: the record's generation says that, since the operator calls it ready only once all sixteen workers have said their chips are well.
- **What a fault costs.** A link down or a reset between two requests costs the next request the mend alone, a few looks: no program was cut short, so only a reset chip's own is loaded again. In the middle of a run it costs all sixteen programs loaded again, 56 MB each, and with them the caches: the request's runs so far, done again. ([what it found](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails))

## Where it lives

`plugins/vllm/` is a distribution of its own, `socpuppet-vllm`, beside the package and not in it: vLLM finds a plugin by an entry point, which only an installed distribution has, and the plugin needs vLLM, which socpuppet's wheel must not. The `vllm` group installs it from the repo, editable. 💡 It can be cut as a second distribution as it is, its version and its dependency on socpuppet stated then.

## The key-value cache

🎓 A **key-value cache** (a KV cache) keeps, for each attention layer, the keys and values of the tokens seen so far. A new token then works out its own query, key and value and reads the rest, where without a cache every token works out the whole context afresh. Every real serving stack decodes from one, kept on its accelerators.

Each card keeps one for vLLM, as it does for [PyTorch on the cards](torch-backend.md#a-key-value-cache): two tensors for each of the model's layers, the keys and the values of the card's own share of the heads, a row for each of the context's 32 positions. They are tensors of the card's program, in the card's memory from the program's load to its next ([the card's side](blade.md#the-key-value-cache)). A run is given tokens and their positions, one of each or several, writes each position's row and has each attend to the rows up to its own.

How vLLM's model comes to use it, top to bottom:

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 520}}}%%
flowchart TB
    step["the step a worker compiles: step.FromACache<br/>vLLM's model, and two buffers a layer of 32 rows, keys and values"]
    traced["torch.compile's graph of one run, of tokens and their positions<br/>vLLM's attention: one operation a layer, handed the layer's name<br/>socpuppet::attention_cache: one a layer, naming that layer's two buffers"]
    terms["operations.in_socpuppets_terms<br/>each layer's attention becomes attention_from_a_cache:<br/>write the positions' rows of the keys and of the values,<br/>then each position attends to rows 0 to its own"]
    lowered["the cards' backend lowers it: a buffer the graph writes<br/>is a tensor of the program, and stays on the card"]
    card["the rank's card: the program and its cache,<br/>from one LOAD to the next"]
    step --> traced --> terms --> lowered --> card
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class step,terms,lowered ours
    class card link
```

How to read it: the green boxes are socpuppet's code, the white one is what PyTorch's compiler makes of the first, and the purple one is the card. Nothing of vLLM's is changed on the way: its model is the one it loaded, and its operations are rewritten in the graph, as its all-reduce is.

- **The step says where the cache is.** vLLM's attention is one operation in the graph, `vllm.unified_attention_with_output`, handed the query, the key, the value and its layer's name: a GPU's kernel finds vLLM's cache outside the graph, by that name. The cards' cache has to be in the graph, where the lowering can see it written. So the step calls an operation of the plugin's for each layer, `socpuppet::attention_cache(keys, values, position, layer)`, which computes nothing and says whose the two buffers are. `in_socpuppets_terms` takes those out of the graph and hands each layer's attention its own.
- **Attention from the cache** is `socpuppet_vllm.operations.attention_from_a_cache`, plain PyTorch: it copies each position's key and value into their row, masks for each position the rows after it, and attends. One position or eight, it is the same function, compiled for each number. Where a model has fewer heads of keys and values than of queries (grouped-query attention, as the grid's model has), each is shared by its queries' heads.
- **The positions are a table.** 🎓 A Llama turns each query and key by an angle that depends on its position (rotary positions), which transformers works out with a cosine and a sine. The position is now a run's input, and the cards have no cosine, so the step puts the angles' cosines and sines for the 32 positions in a table and looks the run's up (`socpuppet.llama.RotaryTable`, as PyTorch's cache on the cards does).
- **Nothing is cleared for a new request.** A request starts at position 0, each run writes its rows before it reads the rows up to them, and the rows after are never read: an earlier request's are harmless.
- **The worker keeps the request's runs**, which entry each was of and what it was given, 8 bytes a token, so that the ranks can [do them again](#when-a-card-or-a-link-fails) when a card has lost its cache. vLLM's scheduler says when a request is new, and the worker forgets the last one's then.

🎓 **Where vLLM's own cache is.** vLLM keeps its cache in pages (blocks) that its scheduler hands out to the requests of a batch, and a real plugin gives vLLM an attention backend whose kernels read those pages. Here vLLM's scheduler still counts its pages (the worker tells it of 64 MiB), and nobody reads one: with one request at a time the cards' two tensors a layer hold what the pages would. 🚧 vLLM's pages on the cards, with several requests in a run, are [the next milestone](roadmap.md#a-more-realistic-ai-system-phase-12).

### A prompt in one run

🎓 **Prefill** is a serving stack's word for working a prompt out before the answer's first token: the prompt's tokens go through the model together, which leaves their keys and values in the cache, and only the logits after the last are wanted. **Decode** is what follows, a token at a time. A GPU takes a prompt of any length in one pass. A card's program is of fixed shapes ([why](torch-backend.md#fixed-shapes-weights-on-the-card)), so the step is compiled for a few numbers of positions, its **buckets**: 8 and 1, unless a worker is told others. Each is an [entry](models/accelerator-card.md#a-program-of-several-entries) of the rank's one program, and the entries share the weights and the cache.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 560}}}%%
flowchart TB
    prompt["a request's prompt: 6 tokens<br/>The puppet show begins"]
    fill["the bucket of 8 holds it: the last token fills the two slots left<br/>tokens: t0 t1 t2 t3 t4 t5 t5 t5<br/>positions: 0 1 2 3 4 5 5 5"]
    prefill["one run of the entry for 8 positions, on every card<br/>rows 0 to 5 of each layer's cache written, row 5 three times alike<br/>the logits after the last slot gathered: the answer's first token"]
    decode["then a run of the entry for 1 position for each token after:<br/>the newest token and its position in, its row written, its logits out"]
    prompt --> fill --> prefill --> decode
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class fill ours
    class prefill,decode link
```

How to read it: top to bottom is time. The green box is the worker's, on this machine, and the purple ones are runs on the cards.

- **A prompt goes in as few runs as the buckets allow.** While more tokens are left than the largest bucket holds, they go in a run of the largest; the rest go in the smallest bucket that holds them. Six tokens are one run of the bucket of 8. Twenty would be three runs: 8, 8, and the last 4 in a bucket of 8. So a prompt longer than the largest bucket is served, in several runs, not refused.
- **A run of fewer tokens than its bucket is filled with its last token again**, at that token's own position. A fixed shape has no empty slots, so something goes in them, and this changes nothing: the slot writes the same row of the cache with the same keys and values, and works out the same logits. So a run answers with its last slot's logits whatever it holds, and no row is left with numbers a later run must keep away from. ⚠️ A filled slot is still worked out, and its numbers still cross the link: two positions of the eight, here.
- **Each token after the prompt is a run of the bucket of 1**: 8 bytes in, the logits out.
- **Every bucket is compiled at warm-up, the largest first, and the backend is then sealed.** A shape compiled in the middle of a request would load the program again and empty the cache ([the backend's page](torch-backend.md#fixed-shapes-weights-on-the-card)); sealed, the backend refuses, and says why. The largest goes first because the first shape cuts each card's window on the link.
- **`SOCPUPPET_PREFILL` names other buckets**, in vLLM's environment: numbers of positions with commas between, each no more than the context's 32, as in `SOCPUPPET_PREFILL=8,32`. The bucket of 1 is always among them. `SOCPUPPET_PREFILL=1` is a run for each of a prompt's tokens, which is how this plugin took a prompt before it had buckets.

**Why 8, and one bucket.** They were chosen by measuring, on this machine, a 24-core x86-64: stories42M on the blade's four cards with 🎭 the stand-in for their firmware, eight tokens of answer to a prompt of 6, of 12 and of 24 tokens, each figure the middle one of three, with 3 to 17 other programs wanting the cores:

| Buckets | vLLM started (s) | Answered a prompt of 6 (s) | of 12 (s) | of 24 (s) | A card sent, for 6 (bytes) | for 24 (bytes) |
|---|---|---|---|---|---|---|
| 1 | 8.3 to 9.7 | 0.38 | 0.54 | 0.80 | 2,608,632 | 6,220,584 |
| 1, 8 | 9.8 to 10.5 | 0.27 | 0.31 | 0.34 | 2,336,448 | 4,200,048 |
| 1, 16 | 9.8 to 11.6 | 0.29 | 0.29 | 0.32 | 3,172,032 | 4,939,416 |
| 1, 32 | 9.8 to 10.8 | 0.30 | 0.43 | 0.37 | 4,843,200 | 4,843,200 |
| 1, 8, 32 | 12.1 to 13.3 | 0.28 | 0.29 | 0.29 | 2,336,448 | 4,843,200 |
| 1, 4, 16 | 12.3 to 13.5 | 0.30 | 0.29 | 0.33 | 3,172,032 | 4,939,416 |
| 1, 2, 4, 8, 16, 32 | 17.9 to 18.7 | 0.29 | 0.28 | 0.35 | 2,336,448 | 4,843,200 |

- **What a prompt costs is its runs.** A run takes about 0.02 s whatever it is of, and each position in it about a thousandth of a second. So one bucket besides 1 takes nearly all there is to take, 0.80 s to 0.34 s for 24 tokens, and which bucket, or how many, hardly shows.
- **A bucket more is the model compiled once more**, in every worker: 1.5 to 2 s of vLLM's start for each, here. It is PyTorch tracing the step and the lowering writing it; loading the program again with the new entry is 0.1 s of it.
- **8 sends the fewest bytes** for this page's prompt, and takes any prompt the context holds in four runs at most.
- ⚠️ **The times are this machine's, not a card's.** The cards' arithmetic takes no simulated time, so a filled slot looks nearly free here, and on a real card it is an eighth of the run. What carries over is the direction: a run is a round trip to the host and 18 collectives, each a wait for every card, whatever it works out. With Zephyr on the cards the figures were alike, to within 0.07 s, since the arithmetic is this machine's either way.

🎓 **What real runtimes do** with a prompt and a program of fixed shapes, as their public sources have it:

| Runtime | How a prompt fits | Where this plugin differs |
|---|---|---|
| Google's [LiteRT-LM](https://github.com/google-ai-edge/LiteRT-LM), for a model converted with several `prefill_<N>` signatures and a `decode` | Fills with the largest signature while it can, and puts the rest in a smaller one, or a larger one padded (`GetOptimizedPrefillWorkGroups`). The pad slots get a pad token. Prefill has no logits: the prompt's last token is held back and goes through `decode`. | The rest goes in the smallest bucket that holds it, filled with the last token again; and the prompt's run works out the logits itself, which saves a run. |
| Qualcomm's [AI Hub Models](https://github.com/qualcomm/ai-hub-models), the generator that drives its exported language models | Picks the smallest sequence length that holds the prompt, else the largest, and takes a long prompt in several passes of it. The pad slots get a token that an attention mask hides. The graph answers with every slot's logits. | No mask is an input: the filled slots repeat a real one. |
| vLLM on a GPU | The prompt at its own length, in a batch with other requests' tokens, and a long one in chunks if asked. | One request at a time, here. |

### What crosses the link

A run all-reduces the hidden states 17 times for stories42M (after the embedding, whose table vLLM shares out among the cards, and after each of the 8 layers' attention and feed-forward block) and all-gathers the logits once: 18 parts from each card to each of the other three. With the cache each part of hidden states is of the run's positions, eight for the prompt and then one, where it was the context's 32. For "The puppet show begins", six tokens, and eight tokens of answer, by the switch's counters, which `tests/python/test_vllm_on_cards.py` holds to these numbers exactly:

| What a card sends | From the cache | The whole context |
|---|---|---|
| Runs in the request | 8: one of the prompt, seven after | 8: one a token of the answer |
| A part of hidden states, to one peer | 16,388 bytes in the prompt's run, 2,052 after | 65,540 bytes |
| The logits' all-gather, to one peer | 32,004 bytes | 32,004 bytes |
| A run, to one peer | 310,600 bytes the prompt's, 66,888 after | 1,146,184 bytes |
| The request, to all three: writes | 432 | 432 |
| The request, to all three: bytes | 2,336,448 | 27,508,416 |

- **A token's parts of hidden states are a thirty-second**, as [the small transformer's](blade.md#the-key-value-cache) are: 512 numbers of 4 bytes and a word that says they are there, where the context's were 32 times 512. The prompt's run sends eight positions' in each part, a quarter of the context's.
- **The logits are nearly half of a run**, 32,004 bytes beside 34,884 of hidden states: every card works out the logits of its quarter of the 32,000 tokens and sends those 8,000 numbers to each of the others, whatever the step, with [the collectives' all-gather](blade.md#the-collectives). 💡 A card used to send its quarter in its place among zeros, for an all-reduce to add up: 128,004 bytes, four fifths of a run.
- **The prompt is one run, where it was six.** A run for each of its tokens worked out and gathered logits five times that nobody read: what follows each of a prompt's tokens but the last is the prompt's next token. That was 13 runs, 702 writes and 2,608,632 bytes a card, and `SOCPUPPET_PREFILL=1` still does it. One run saves the five gathers and the five round trips, and pays for the two filled slots: a tenth fewer bytes, and two fifths fewer writes. A prompt in several runs is held to its counters too, with `SOCPUPPET_PREFILL=2`: three runs of two tokens, 540 writes and 2,319,984 bytes.
- **On the grid**, for smol_llama-220M-GQA: 33,792 accesses of 139,352,064 bytes from the cache, against 33,792 of 2,129,418,240 with the whole context, 15 times fewer bytes ([what it found on the grid](#what-it-found-on-the-grid)). A token a run it was 54,912 accesses of 132,517,632 bytes: there the prompt in one run sends a twentieth more, since a card's share of the logits is small beside two filled slots of hidden states 1,024 wide, and saves two fifths of the accesses. There a card's share of the logits is a sixteenth, 8,036 bytes to each card of its row, and it sends its row's four shares down its column, 32,132 bytes ([an all-gather on a grid](grid.md#how-the-chips-add-up)).

### The whole context, behind an option

`SOCPUPPET_WHOLE_CONTEXT=1` in vLLM's environment has every worker compile the step this plugin began with (`socpuppet_vllm.step.WholeContext`): no cache, and one run a token, given the request's tokens so far padded to 32, whose attention is causal attention of them all. A fault in the middle of a request then costs the run it cut short and no more, since a card holds nothing between two, and `ran_again` stays 0. The tests ask every question of both steps and hold both to plain vLLM's tokens, so each checks the other: two ways to the same numbers, of which the old one has no state to get wrong.

## What it found

On this machine, a 24-core x86-64, for "The puppet show begins" and eight tokens, stories42M split four ways, the cards in one simulator. Each is the middle one of three runs, with 3 to 25 other programs wanting its cores (the load average):

| | The step | Started (s) | Answered (s) |
|---|---|---|---|
| plain vLLM on the CPU, one way | its own | 7.1 | 0.3 |
| the cards, 🎭 the stand-in | from the cache | 9.8 | 0.27 |
| the cards, 🎭 the stand-in | the whole context | 9.8 | 0.47 |
| the cards, Zephyr | from the cache | 10.6 | 0.29 |
| the cards, Zephyr | the whole context | 10.9 | 0.55 |

- **Starting** includes compiling each rank's step for its card (Dynamo, AOT Autograd and the lowering) and loading its 40 MB program. From the cache the step is compiled twice, for 8 positions and for 1, which is 1.5 s of it; a token a run it starts in 8.3 s.
- **From the cache the answer is 8 runs of 0.03 s, and with the whole context 8 runs of 0.06 s.** The rows from the cache are newer than the others, measured with [the buckets](#a-prompt-in-one-run); a token a run, the prompt took six runs and the answer 0.38 s. The cards' arithmetic is this machine's numpy, kept to one thread: with the whole context it is two thirds of a run. From the cache a token's run is mostly its number of steps: each card's engine hands Python about 690, and a step costs a few microseconds whatever it works out, 2,750 of them a run on four cards, beside numpy reading each card's weights once. The arithmetic takes no simulated time, so how long a token takes on the wall says nothing of a real card, where 32 times the arithmetic and the bytes would show.
- 💡 **A run was 0.15 s from the cache and 0.18 s with the whole context** while each card's 40 MB of weights were copied out of its memory and into Python for every run, whatever the run worked out: the answer took 1.9 s from the cache and 1.5 s with the whole context, so the cache looked slower. An operation is now lent its operands where they lie ([the tensor engine](models/tensor-engine.md), and [how it was found](../spikes/faster-simulations/README.md#a-tensor-operation-is-lent-its-operands)).
- ⚠️ **This table is newer than three changes that made such runs many times quicker**, so it is not to be set beside an older one: that one, and before it the simulation looks sooner at a socket that has just had something to say ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), and each process the simulation starts keeps numpy to one thread ([why that matters](placement.md#does-it-pay)). Before all three the stand-in answered in 13.4 s and Zephyr in 22.1 s, with the whole context.

## The model

**On the blade**, [stories42M](https://huggingface.co/karpathy/tinyllamas) is Andrej Karpathy's, from llama2.c, under the MIT licence: a Llama of 42 million weights trained on TinyStories, 8 layers, 8 heads of 64, which vLLM splits four ways. `socpuppet.stories.fetch_stories42m` fetches it into `build/models/` the first time, 167 MB, at the revision pinned in `socpuppet.stories` and checked by its SHA-256, and converts llama2.c's checkpoint into transformers' files, which vLLM loads with no code of the model's own. ⚠️ Its tokenizer is Llama 2's, Meta's, as llama2.c's repository carries it.

**On the grid**, [smol_llama-220M-GQA](https://huggingface.co/BEE-spoke-data/smol_llama-220M-GQA) is BEE-spoke-data's, under the Apache License 2.0: a Llama of 218 million weights trained from scratch on a few small text collections, 10 layers, 32 heads of 32 with 8 heads for the keys and values (grouped-query attention), which vLLM splits sixteen ways. `socpuppet.llama.fetch_smol_llama_220m` fetches it into `build/models/` the first time, 436 MB, at the revision pinned in `socpuppet.llama`, as transformers' files, with its own SentencePiece tokenizer. Asked to carry on "The puppet show begins", it answers " with a brief introduction to the puppet".

💡 Why this one. The model had to be a real one that vLLM loads with no code of ours, with heads that divide by 16, and small. stories42M has 8 heads. [TinyLLama-v0](https://huggingface.co/Maykeye/TinyLLama-v0), 9 MB, has 16 heads of 4 numbers each, and plain vLLM on the CPU refuses a head that small, so there would be no answer of vLLM's own to compare with ([upstream](upstream.md#the-cpus-attention-refuses-a-head-of-4-numbers)). This is the smallest found whose shape divides and which plain vLLM serves. A card's sixteenth of it, 56 MB, is about what a card's quarter of stories42M is.

## What it leaves out

- **vLLM's own pages of cache**, and with them an attention backend of the cards': the cache is [the plugin's own](#the-key-value-cache), two tensors a layer, for one request.
- **One context**: a prompt and its answer of 32 tokens at most, the cache's rows.
- **A mask for the slots a prompt leaves empty**, and a run that stops before the logits: a short prompt fills its bucket with its last token, which is worked out again, and each run of a long prompt gathers logits though only the last run's are read ([a prompt in one run](#a-prompt-in-one-run)).
- **One request at a time**, and **greedy sampling alone**: a request for another temperature is refused, saying so.
- **32-bit floats only.**
- **A fault as vLLM starts.** From when a worker has joined the fabric until its program is loaded, which is while the model is compiled, a reset or a link down still ends vLLM's start.
- **On a grid over vfio-user, no tending**, and a link kept down is never let up: [what the grid leaves out](#what-the-grid-leaves-out).
- **A card that does not come back.** The tensor parallelism is of four, and nothing serves with three: every request waits out its patience and ends with `error` until the card is there again.
- **Tensor parallelism alone**: no pipeline across the cards through vLLM.
- **The OpenAI-compatible server** is vLLM's, and not tried here.
- **Time**, as above.
