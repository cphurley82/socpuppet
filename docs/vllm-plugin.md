# 🧵 vLLM on the cards

This page is socpuppet's platform plugin for vLLM: what a platform plugin is, what the real ones do, how this one serves a model from the [accelerator cards](models/accelerator-card.md), split four ways across the blade's cards or sixteen ways across [a grid's](#on-a-grid-of-sixteen), through vLLM's own Python API, [several requests at a time](#several-requests-in-a-run), [a prompt in one run](#a-prompt-in-one-run) and then each token one position's work from [a key-value cache the cards keep](#the-key-value-cache) in the blocks vLLM's scheduler hands out, and what it leaves out.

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
    engine["vLLM's engine and its scheduler: four requests at a time"]
    api --> engine
    w0["rank 0's worker process<br/>CardWorker, around vLLM's Llama:<br/>a quarter of every layer"]
    w1["rank 1's worker process<br/>CardWorker: a quarter"]
    w2["rank 2's worker process<br/>CardWorker: a quarter"]
    w3["rank 3's worker process<br/>CardWorker: a quarter"]
    engine -- "a step: the requests' tokens to run,<br/>and each request's blocks of the cache" --> w0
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
    w->>b: torch.compile a step, for 8 tokens and for 1, and a cache of 17 blocks
    Note over b: vLLM's all-reduce, all-gather, RMSNorm and attention,<br/>put in terms the cards run, then lowered to an sp.Program:<br/>an entry for 8 tokens, and one for 1
    b->>c: LOAD the program: 40 MB, the weights among its constants
    Note over w,p: every rank has loaded before any rank runs
    e->>w: a request's first step: the prompt's 6 tokens, and its block
    w->>c: EXECUTE the entry for 8: the six tokens, each with its position,<br/>its row of the cache and its request's blocks,<br/>and the last twice more to fill it, 240 bytes
    Note over c: each layer writes the tokens' keys and values<br/>into their rows of the cache, and each token attends<br/>to its request's rows up to its own
    c->>p: 18 collectives across the scale-up link:<br/>17 of eight tokens' numbers, and the logits after the last
    p->>c: and theirs
    Note over w: wait for the other ranks, by gloo
    c-->>w: the logits after the prompt's last token
    w-->>e: the likeliest token
    loop each token after it
        e->>w: a step: one more token of the request
        w->>c: EXECUTE the entry for 1: the newest token, its position,<br/>its row and its request's blocks, 32 bytes
        c->>p: 18 collectives, one position's numbers each
        p->>c: and theirs
        c-->>w: the logits after it
        w-->>e: the likeliest token
    end
```

How to read it: one rank's column of the picture above, in time. The compiling happens once. After it a **run** is one entry of the program run once on each card, together: the host gives each card the run's tokens, and for each its position, where its key and value go and where its request's are, 28 bytes a token, and everything the cards say to each other for them stays on the scale-up link. The prompt's tokens take one run together, and each token of the answer a run of its own. The picture is of one request: [several share their runs](#several-requests-in-a-run).

- **The platform**, `CardPlatform`: vLLM's tensors are this machine's CPU's (the card's memory is the programs'), its processes speak to each other by gloo, and the worker is the cards'. Where vLLM assumes a GPU it answers as a plugin for a card without CUDA does: no pinned memory, no CUDA graphs, no streams, and vLLM's own compilation off, since the worker compiles for the cards itself. It asks vLLM to put each all-reduce and each attention in the model's graph as one operation of vLLM's, `torch.ops.vllm.all_reduce` and `torch.ops.vllm.unified_attention_with_output`, so that the compiler sees them.
- **Loading** is vLLM's: its own Llama, built for the rank, its weights loaded from the model's files and sharded by vLLM's loader, each layer's share of the heads and of the feed-forward units.
- **Warm-up** compiles a step of the model through `CardBackend`, once for each number of tokens a run may be of, 8 and 1 ([its buckets](#a-prompt-in-one-run)), with room on the card for the keys and values of four requests of a context of 32 (`socpuppet_vllm.step.FromPages`). Each is an [entry](models/accelerator-card.md#a-program-of-several-entries) of the rank's one program, and once they are compiled the backend is sealed, so that nothing compiles in the middle of a request. First `socpuppet_vllm.operations` puts vLLM's own operations in terms the cards run: vLLM's all-reduce becomes socpuppet's, which the lowering writes with [`sp.Communicator`](blade.md#the-collectives); its all-gather of the logits becomes socpuppet's too, each rank sending its own quarter and no more; its RMSNorm the formula; its attention [attention of the run's tokens, from the card's cache](#the-key-value-cache). The ranks then check that every one of them was told the same of what shapes a run (the buckets, the context, how many requests at a time, the blocks and their size), and refuse to serve if not: each worker reads those for itself, and a card's run writes into its peers' windows. Every rank loads its program before any rank runs one, for the same reason.
- **A step** is what vLLM's scheduler hands the workers at once: tokens to run, of one request or of several, and for each request its blocks of the cache. Here it is as many runs as those tokens take. A request's first step is the prompt's tokens in one run, from position 0, or in several if the prompt is longer than the largest bucket; each step after it is one run, of the newest token of each request being served. The tokens go in, each with its position and where its request's blocks are, and the logits come back after the last token so far of each request, every rank's the whole vocabulary's. The likeliest is that request's next token. The ranks wait for each other after every run, by gloo, so that no card writes into a peer's window what it has not read yet.

## vLLM's, and ours

| | vLLM's own | socpuppet's, standing in |
|---|---|---|
| The API, the engine and its scheduler | ✅ which requests run, which tokens of each in a step, and which blocks of the cache each has | one method of the scheduler's, which fails the requests whose step failed |
| The model's code and its tensor-parallel layers | ✅ vLLM's Llama | |
| Loading and sharding the weights | ✅ vLLM's loader | |
| Where the work runs | | the cards, through `CardBackend` |
| The all-reduces of tensor parallelism | the operation in the graph | `sp.Communicator` across the link |
| Attention | its layers, which put one operation a layer in the graph | an attention backend that says how the cache is laid out, and that operation rewritten: attention through a block table, in plain PyTorch |
| The key-value cache | its blocks: which request has which, and when | the blocks themselves: two tensors a layer in each card's memory, which the worker's step names |
| The worker and the model runner | | `CardWorker` |
| Sampling | | greedy, on the host |

## The operator's part, and the plugin's

🎓 On a real blade the fabric manager is a daemon of the machine's: it brings the switch and the links up at boot, before any program runs, and a driver asks it whether the fabric is ready. vLLM never meets it. So here too:

- **The operator**, before vLLM starts: `socpuppet_vllm.vfio_user.the_fabric_up` brings the fabric up with `sp.FabricManager`, giving the cards their accelerator IDs, writes the IDs down beside the sockets (`fabric.json`), lets the cards go and keeps the switch, for its counters and to mend with: `with fabric.tended():` watches it for as long as vLLM runs, and mends what goes wrong ([when a card or a link fails](#when-a-card-or-a-link-fails)).
- **The plugin**: each of vLLM's workers opens its own rank's card alone, with memory of its own for the card's DMA, reads the IDs, and takes the fabric as ready when the operator's record says it is.

How the cards are reached is in `socpuppet_vllm.cards`, told by `SOCPUPPET_CARDS`, and as this machine's Python reaches them, a vfio-user client, in `socpuppet_vllm.vfio_user` alone: the rest of the plugin knows only an opened card. 🐧 On Linux, where the card's driver has bound the cards, they are reached through it instead, `accel:<directory>`, in `socpuppet_vllm.accel`: its operator opens the switch's management function through sysfs and each card as `/dev/accel/accelN`, and each worker the card of its rank. The record in `socpuppet_vllm.fabric` is what the two ways share. [vLLM on Linux, driving the blade](vllm-in-the-guest.md) is vLLM serving that way, in a QEMU guest.

**Why the operator lets the cards go, and when it need not.** A card reached over vfio-user is a socket that takes one client, and the worker has to be it, so here the operator keeps the switch alone. That is so however many **data channels** the cards have, which are a pair of rings each for one user of a card ([several users of one card](models/accelerator-card.md#several-users-of-one-card)): the channels are in the card, and the socket in front of it is still one client's. 🐧 On Linux the card's driver gives a channel to each program that opens the card, and there an operator [keeps the cards](#when-the-operator-keeps-its-cards), beside the workers.

## An engine of its own

A card may have several [engines](models/card-engines.md), for several programs at once, and vLLM is seldom a server's only tenant. On such a card the plugin **activates** its program: the card sets an engine aside for it, from vLLM's start to its end, and other programs share the rest. You ask for nothing. A program without an engine of its own borrows an idle one for each run, and waits, with the request it is answering, whenever a neighbour has them all.

On a card with one engine nothing changes: vLLM borrows it for each run, since to keep the only one would shut every other program out.

- **A card with no idle engine refuses the program, as vLLM starts.** Every rank needs one, so one card without is enough. The worker compiles its model as it warms up, and `torch.compile` wraps what the card said:

  ```text
  torch._dynamo.exc.BackendCompilerFailed: backend='<socpuppet.torch_backend.CardBackend object at 0x…>' raised:
  NoEngine: The accelerator card has no idle engine to set aside for the program (NO_ENGINE): …
  ```

  Nothing waits for one. Start vLLM again once a neighbour has let its engine go, or give the cards more. Linux in the QEMU guest is where [a test starts vLLM on such a card](vllm-in-the-guest.md#two-vllms-on-one-card).
- **A mended program asks again.** A card that is reset forgets the activation with the program, and the rank activates it as it loads it. If a neighbour was quicker, the step is tried again as after any fault, and in the end its requests fail with `NO_ENGINE`. The next request asks anew.
- **vLLM of one rank passes nothing to other cards.** With `tensor_parallel_size=1` its graph has no collective in it, and its program exports none of the card's memory. So it leaves the card's [one window](models/card-engines.md) to a split model's program beside it.

`socpuppet_vllm.generate` says what each rank's program is, as `programs`: its entries, the numbers of its engines, whether it exports memory, and the room its collectives want for a peer. The tests are in `tests/python/test_vllm_on_cards.py` and `test_vllm_program.py`. **[Two vLLMs on one card](vllm-in-the-guest.md#two-vllms-on-one-card)** need two programs to have it open, which 🐧 the card's driver lets them, in the QEMU guest. Over vfio-user a card's socket takes one client at a time.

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

A run sends 22 collectives across the links (an all-reduce after the embedding and two in each of the 10 layers, and the logits' all-gather), and each is one write and one atomic from every card to each of its six neighbours. From the cache the request is 8 runs, the prompt's of eight positions and seven of one: 33,792 accesses of 145 MB, and none passed on. [Without the cache](#the-whole-context-behind-an-option) it is 8 runs of the whole context: 33,792 accesses of 2.1 GB, fifteen times the bytes. ⚠️ The next figures are from before the cache, with the whole context: without `columns` the same grid answers with the same tokens, every card sending to all fifteen others, 135,168 accesses of 8.9 GB, 50,688 of them passed on by a card between.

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
| **The operator** (`socpuppet_vllm.fabric`) | the switch, and no card, [unless it keeps them](#when-the-operator-keeps-its-cards) | a link that went down, and not whether its card was reset | the links and the switch's routes |
| **A worker** (`socpuppet_vllm.rank`), one for each rank | its rank's card, and no switch | that its own card was reset, or its own run failed, and nothing of the other ranks' | its card: enable it, give it its accelerator ID again, load its program again |

They tell each other through files in the directory of the operator's record, each file written by one side alone, and no socket is opened for it. Whoever may write in that directory is trusted, as with the record itself:

- **`fabric.json`, the operator's**: the cards' IDs, the fabric's **generation**, and whether that generation is ready. The generation is a number that starts at 1 and goes up each time something goes wrong. It is all a worker needs to know: a new generation means whatever it was doing is over.
- **`card2.1f3a9c04.json`, the word of a worker of card 2's**: a generation, and that its card is well in it (enabled, with its ID), or what went wrong. The middle is the worker's own, and new for each step, so that two vLLMs on one card do not write over each other's word. It is there from the start of a step to its end, with a `.lock` beside it that is let go however the worker ends. So the operator waits for the workers that have a step to do, and for no others: a card may have no worker, when vLLM has fewer ranks than there are cards; a worker may have been killed; and a vLLM that nobody asks anything sees to its cards when somebody does, and does not keep its neighbour waiting until then. ⚠️ A worker that hangs in the middle of a step is waited for.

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
    w-)op: card2's word: generation 1, the card was reset
    sw-)op: an interrupt: a link has changed
    op->>sw: look: port 2 has changed
    op-)w: fabric.json: generation 2, not ready
    op-)p: the same file
    op->>sw: mend: port 2 up, route ID 0x3C to it
    w->>c: enable · IDENTIFY · ASSIGN_ID 0x3C
    w-)op: card2's word: generation 2, well
    p-)op: card0's, card1's and card3's: generation 2, well
    op-)w: fabric.json: generation 2, ready
    op-)p: the same file
    Note over w,p: every rank is in generation 2
    w->>c: LOAD the program again
    Note over w,p: every rank's program is loaded: all run
    w->>c: EXECUTE: the second request's first token
```

How to read it: time runs down the page, and the open arrowheads between the operator and the workers are files, written by one side and looked at by the other. The one from the switch to the operator is its interrupt. The operator does the switch's half and the worker the card's, and neither waits for the other's half to begin its own; what holds them together is the operator's last word, *ready*, which it says only once all four workers, each with a step to do, have said their cards are well. The operator may as well see the link change before the worker finds the card reset: then the word about generation 1 is not needed, and the rest is the same.

**In the middle of a request**, there is a run on every card to end first. The ranks are separate processes, and a run that waits for a failed peer would wait for ever, so each worker looks at `fabric.json` every few milliseconds while its run is going, and aborts the run when the generation moves on. 🎓 The blade's one runtime, which has all four cards, aborts them itself ([the blade](blade.md#when-things-go-wrong)). Then the ranks agree, by gloo, on whether every one's run finished. If not, each joins the next generation and loads its program again, since a collective stopped halfway leaves its words half counted. 💡 What a link going down costs is a matter of timing. Each rank looks at the record at the start of a step's runs, so when the link falls between two steps and the operator has opened the next generation by then, every rank joins it there: no run is stopped and no program is loaded again. When it falls inside a step, the runs going are stopped and the ones before them are done again. Which of the two it is depends on the machine, and both are right. A card that was reset has lost its program whenever it happened.

⚠️ **A program loaded again has empty pools**: the keys and values of the requests' earlier tokens were in the memory of the program that is gone. So the ranks run **the tokens of the requests they serve again, from each one's position 0**, every rank and not the reset card's alone, since what a layer is given is the sum of every card's part of the layer before. Each worker keeps which entry every run was of and what it was given, 28 bytes a slot, and nothing else: the runs are done again as they were, in their order. Before a step's runs the ranks tell each other, by gloo, whether any of them loaded its program again, and if one did, all start from the first run they keep. Each rank counts the runs it did a second time (`Rank.ran_again`), and `socpuppet_vllm.generate` prints the counts beside the answer.

💡 **A run is forgotten once none of the requests of its step is still served**, so what a worker keeps is bounded by the requests in flight. Forgetting one is safe: vLLM gives a block to one request at a time, so whatever an ended request wrote in a block, its next owner wrote over before reading, in a run that is kept. Doing the kept runs again in their order therefore leaves every row a request reads as that request wrote it.

**With several requests** the same holds, and the tests play it at two levels. On the blade's four cards a card is reset half way through four requests asked at once, late in a request asked alone, when the runs done again are of both entries, and after vLLM has [started a request over](#several-requests-in-a-run): each request then has the tokens plain vLLM gives it alone, and every rank counts the runs it did again. ⚠️ From outside, a test cannot see the moment vLLM hands a block from one request to another, so that is held a step at a time on a card in numpy (`tests/python/test_vllm_step.py`): a request ends, another is given its blocks, the card forgets, and the runs done again are both owners', the later one's rows over the earlier one's. The same there for a request started over. A step that fails with nobody to mend it fails every request in it, and the next ones are answered. 🚧 Only a card's reset is played among several requests, on the blade and with 🎭 the stand-in for the cards' firmware: not a link going down, not the grid, and not the QEMU guest. The pool too small for its requests is played with the stand-in alone too, with a fault and without one.

The tests play the fault among a prompt's runs, which come one straight after another, so that it cuts a run short. A prompt of six tokens is one run, so for these tests the workers are told a largest bucket of 2 (`SOCPUPPET_PREFILL=2`): the prompt is three runs, and the fault comes an eighth of the way through the request, in the second. They hold every rank to the same count, and the count to the link's counters: as many runs must have crossed the link a second time as the ranks say they ran again. 💡 A link that goes down between two runs and is mended before the next has cut nothing short: no program is loaded again, no cache is lost, and the count is 0. That is the same rule, and a busy machine does it now and then, so a link's count may be 0 there, and a reset card's is 1 or more. A link that goes down in a run for certain is played by two ranks with no vLLM, in `tests/python/test_vllm_rank.py`.

**A crash and a hot card** are faults of the card's own, with its link up and nothing reset. Where one comes in the middle of a step:

| What happened | What the ranks do | The request |
|---|---|---|
| [A card's engine crashed](models/card-crashes.md) | They load their programs again, on every card, and do the runs again. The card is not reset, and an engine that is past mending is used no more | Answered, with the same tokens, if the card has an engine that works |
| [A card is too hot](models/card-telemetry.md) | They try three times, which takes far less time than a card needs to cool | Fails with the reason `error`, and the log says `card 1: The accelerator card refused run 7, and did none of it: it is too hot (TOO_HOT)`. Those after it fail too until the card has cooled, and then they are answered |

Both are played by two ranks with no vLLM (`tests/python/test_vllm_rank.py`).

**When it cannot be mended**, the request fails and vLLM does not. A worker gives a step `SOCPUPPET_PATIENCE` seconds, 120 unless told, its mending and the runs it does again with it, and three tries. A try that was only stopped because the fabric changed, as when [another vLLM with a card in common](vllm-in-the-guest.md#two-vllms-on-one-card) fails, is not one of the three. Once the tries or the seconds are used up, every rank ends its run, and the request ends with the reason `error` and no engine lost: the next one starts by joining the newest generation, so it is answered if the operator has mended the fabric by then. ⚠️ vLLM has no way for a worker to say that: an exception in a worker ends the engine (`MultiprocExecutor.collective_rpc` raises, and `EngineCore` stops on it). So the worker hands back an output that names the failure, and `socpuppet_vllm.scheduler.CardScheduler`, vLLM's own scheduler with one method more, ends that request as vLLM's ends one whose cache could not be fetched. vLLM takes a scheduler by name in its configuration, and warns that the interface may change ([what we would propose](upstream.md#a-worker-cannot-fail-one-request-only-the-engine)).

**Cards with no flash** are served too: whoever has a card boots it ([how a card boots so](models/accelerator-card.md#a-boot-from-the-host)). Serve them with `serve_in_a_process(..., boots_from_host=True)`, and put the two images in a directory for the operator and the workers to read:

```python
from socpuppet.accelerator_boot import images_in
from socpuppet.boards.accelerator import scripted_images  # or real_images, for cards served with a card_image

scripted_images().write_to(where)
fabric = the_fabric_up(served.sockets, IDS, images=images_in(where))  # used as a `with`, as above
told["SOCPUPPET_CARD_IMAGES"] = str(where)                            # and for vLLM's workers
```

The operator boots the cards to bring the fabric up. After a reset it is the card's worker that boots it, as it enables it, and the request is answered. ⚠️ If the card refuses its image, the worker's word to the operator is the refusal, with the card's boot log in it, and `tended()` says it: `heard card 2's worker say: The accelerator card refused the firmware …`. Every request needs every card, so the request fails when its patience runs out, as above, and so do those after it. The files are read at each boot: put a good one back, and the next request is answered. 🐧 Through the Linux driver, `accel:`, the driver has files of its own and the setting is not read.

⚠️ The switch's own `READY` mark says that the links are up and the routes written, and once the operator has let the cards go it cannot say more: the workers go by the record, not by it.

### When the operator keeps its cards

🐧 On Linux, when every card has at least two data channels, the operator lets nothing go. `socpuppet_vllm.accel.the_fabric_up` opens each card as any program does, which takes one of its channels, and leaves the others to the card's worker and to whoever else comes. So does `the_grid_up`, a grid's. A card with fewer has no room for both, and then the operator lets every card go, as above. `fabric.json` says which it was (`cards_are_kept`), because it decides who gives a reset card its accelerator ID:

| A card was reset | The operator let the cards go | The operator keeps the cards |
|---|---|---|
| Who sees that its ID is gone | the card's worker | the operator: `sp.FabricManager` asks the card who it is |
| Who gives it the ID again | the card's worker | the operator, by the driver's [file for it](models/card-linux-driver.md#the-cards-id-beside-its-users) |
| Who enables its own channel and loads the program again | the card's worker | the card's worker |
| What "the fabric is ready" says, before any worker's word | the links are up and the routes written | that, and every card has its ID |

So one program has the whole of the fabric in its hands, as a real fabric manager does, and a worker does no more than any user of a card whose card was reset. The words and the generations are the same.

- **How a reset is seen** depends on whose word comes first, the switch's or the card's ([two roads](models/scale-up-link.md#what-else-the-manager-does-about-change)). Mostly it is the link, `saw card 2's link go down`, and as the link comes back the operator finds the ID gone. If the card is asked first it is `saw card 2 lose its ID`. Either way `did give card 2 its ID 0x12` follows.
- **A card answers the operator whatever runs on it.** The operator opens the next generation before it asks the cards anything, so the workers have stopped their runs by then. Another program's long run on a card is not theirs to stop, and is not in the mend's way: only the worker's next run waits for it, as there is one engine.
- **A card that does not answer** does not stop the operator. It says so, `saw a card not answer, and will ask again`, and mends again at its next look, in the same generation. What a grid's mend had seen by then is not said again. ⚠️ A card reset at the very moment it is asked is such a card, and a slow one to notice: nothing wakes the program that waits for its answer, which gives up after a minute.
- **Another program can have a card meanwhile**, with a third channel. In the guest's test one multiplies matrices on card 1 all through a request, and through the mend. ⚠️ Its programs may not be ones that other cards reach: a card has [one export window](blade.md#two-users-of-one-card), and vLLM's program has it.

### On a grid

🐧 A grid of sixteen is tended the same way, by the same code, where the operator has a road to each card's forwarder beside the card's worker: on Linux, through sysfs ([vLLM on Linux](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails)). `socpuppet_vllm.fabric.Tended` is the look, the generations and the words, and asks five things of a fabric manager, which `sp.FabricManager` and `sp.GridFabricManager` both do: have a link that changes interrupt, say whether one has changed, mend, say whether every card reaches every other, and count the traffic. `TheFabric` is the blade's operator and `TheGridUp` the grid's. What differs is what each has in its hands:

| | A blade's operator | A grid's operator |
|---|---|---|
| Has | the switch | each card's forwarder: its links, its table, its `READY` mark, its counters |
| Sees a card's reset | as its link going down and coming up | as the card's table gone empty, at once, and its six links going down |
| Mends a link that went down | resets the switch's port, which trains it again | **keeps it down**, as one to be looked at, and writes the two cards' tables to go round it ([the detour](grid.md#the-way-round)) |
| Gives a reset card | its route in the switch | its table, and its `READY` mark once every table is written |
| Leaves to the card's worker | the card's enabling and its program, and its accelerator ID unless [the operator keeps the cards](#when-the-operator-keeps-its-cards) | the same |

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
    w-)op: card2's word: generation 1, the card was reset
    op-)w: fabric.json: generation 2, not ready
    op-)p: the same file
    p->>p: abort their runs
    op->>f: look: the table is empty
    op->>n: write: nothing goes by chip 2
    Note over c: its firmware starts again,<br/>and trains its links
    op->>f: write chip 2's table
    op->>n: write: by chip 2 again · READY on all sixteen
    w->>c: enable · IDENTIFY · ASSIGN_ID 0x12
    w-)op: card2's word: generation 2, well
    p-)op: fifteen more: generation 2, well
    op-)w: fabric.json: generation 2, ready
    op-)p: the same file
    Note over w,p: every rank loads its program again,<br/>and all run the request's tokens again, from the first
```

How to read it: time runs down, and as [above](#when-a-card-or-a-link-fails) the open arrowheads between the operator and the workers are files. The two columns on the left are registers, which only the operator touches, through sysfs, and the interrupt that a neighbour of the reset chip sends; the worker touches only its chip, through the driver. Nothing goes by a chip that is away, and the others reach each other all the while, but no token is worked out without it: every chip has a share of every layer.

- **Who watches.** The operator, and it is told: a forwarder whose link changes [interrupts its host](models/scale-up-forwarder.md#each-neighbours-link), as a real fabric manager is interrupted, and until one does the operator reads no register, where a look at the links is 112 of them for sixteen chips. ⚠️ It wakes every 20 ms all the same, for the workers' words: those are files, which interrupt nobody. While a generation is not ready it reads the links at each look too, since a worker's word can overtake an interrupt. ⚠️ A reset chip's forwarder forgets to interrupt, and its neighbours' say what became of it. If every chip were reset at once nobody would, and the operator would hear of it from the workers.
- **Who gives a reset chip its ID.** The operator, if the chips have data channels and it [keeps them](#when-the-operator-keeps-its-cards): `did give card 2 its ID 0x12`. Otherwise, as in the picture, its own worker, which has it open: the operator's fabric manager has let the chips go (`GridFabricManager.let_the_cards_go`), writes the chip's table when a link of its is up again, and says `did leave card 2's ID 0x12 to the program that has the card`.
- **Why a link is kept down.** A mend alone resets a link it finds down, and the link trains again: what broke once would carry the next token. Kept down (`GridFabricManager.keep_down_what_goes_down`), it is gone round, and the forwarders' counters show it: for a token, the two chips' 44 accesses each way are passed on by a chip between. ⚠️ Nothing in the plugin lets it up again.
- **A worker's two marks.** A worker takes the fabric as ready when the record says so and its own chip's forwarder is marked `READY`. With the chips let go, the mark says that the tables are written, and cannot say that a reset chip has its ID yet: the record's generation says that, since the operator calls it ready only once all sixteen workers have said their chips are well.
- **What a fault costs.** A link down or a reset between two requests costs the next request the mend alone, a few looks: no program was cut short, so only a reset chip's own is loaded again. In the middle of a run it costs all sixteen programs loaded again, 56 MB each, and with them the caches: the request's runs so far, done again. ([what it found](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails))

## Where it lives

`plugins/vllm/` is a distribution of its own, `socpuppet-vllm`, beside the package and not in it: vLLM finds a plugin by an entry point, which only an installed distribution has, and the plugin needs vLLM, which socpuppet's wheel must not. The `vllm` group installs it from the repo, editable. 💡 It can be cut as a second distribution as it is, its version and its dependency on socpuppet stated then.

## The key-value cache

🎓 A **key-value cache** (a KV cache) keeps, for each attention layer, the keys and values of the tokens seen so far. A new token then works out its own query, key and value and reads the rest, where without a cache every token works out the whole context afresh. Every real serving stack decodes from one, kept on its accelerators.

🎓 **vLLM keeps its cache in blocks.** A **block** (vLLM also says a page) holds the keys and values of a few positions in a row: 8 here, 64 by vLLM's own default. vLLM's scheduler owns the blocks. It gives a request a block when its tokens reach one, takes its blocks back when the request ends, and hands them to the next request. So a request's cache is wherever its blocks are, in any order, and what says where is its **block table**: the numbers of its blocks, in the order of its positions. On a GPU the blocks are one large tensor a layer in the GPU's memory, and an attention kernel reads a request's keys and values through its block table (paged attention). On the cards they are the same thing.

Each card keeps, for each of the model's layers, two tensors: the keys and the values of the card's own share of the heads, a row for each position of each block. Those two are the layer's **pool**. Told nothing, a pool is 17 blocks, 136 rows: four blocks for each of the four requests the cards run at a time, which is a context of 32 positions each, and vLLM's **null block**, block 0, which no request is ever given and which stands in a block table for a block the request has not been given yet. For stories42M that is 1.1 MB in each card's memory, beside 40 MB of weights. The pools are tensors of the card's program, in the card's memory from the program's load to its next ([the card's side](blade.md#the-key-value-cache)), as [PyTorch's cache on the cards](torch-backend.md#a-key-value-cache) is.

A run is of some tokens, each in a **slot**. For each slot the run is given four things, by the names vLLM's own model runner gives them:

| A slot's | Is | Bytes |
|---|---|---|
| token | the token | 4 |
| position | where the token is in its request, from 0 | 4 |
| `slot_mapping` | the row of the pool its key and value are written to: its block's number times 8, plus its place in the block | 4 |
| `block_table` | its request's blocks, in the order of its positions, four numbers, 0 for a block not given yet | 16 |

And, for the run, which slots the logits are wanted after (`logits_indices`), 4 bytes each. So a run of one token is 32 bytes, and a run of eight that answers four requests 240.

How vLLM's model comes to use the pool, top to bottom:

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 560}}}%%
flowchart TB
    sched["vLLM's scheduler hands out a step<br/>spam: its next token, at position 9, blocks 3 and 6<br/>eggs: its prompt, 5 tokens, block 1"]
    laid["the worker lays the tokens out as the slots of a run: step.FromPages.runs<br/>slot 0, the token of spam: position 9, writes row 6×8+1, reads through blocks 3, 6, 0, 0<br/>slots 1 to 5, the prompt of eggs: positions 0 to 4, write rows 8 to 12,<br/>read through blocks 1, 0, 0, 0"]
    traced["torch.compile's graph of one run, compiled at warm-up<br/>vLLM's attention: one operation a layer, handed the layer's name<br/>socpuppet::attention_pages: one a layer, naming that layer's pool"]
    terms["operations.in_socpuppets_terms<br/>each layer's attention becomes attention_from_pages:<br/>write each slot's key and value into its row of the pool,<br/>gather each slot's request's rows through its block table,<br/>then each slot attends to those rows up to its own position"]
    lowered["the cards' backend lowers it: a buffer the graph writes<br/>is a tensor of the program, and stays on the card"]
    card["the rank's card: the program and its pools,<br/>from one LOAD to the next"]
    sched --> laid --> traced --> terms --> lowered --> card
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class laid,terms,lowered ours
    class card link
```

How to read it: the green boxes are socpuppet's code, the white ones are vLLM's scheduler and what PyTorch's compiler makes of the step, and the purple one is the card. Nothing of vLLM's is changed on the way: its scheduler decides, its model is the one it loaded, and its operations are rewritten in the graph, as its all-reduce is.

- **vLLM's layers are built with an attention backend of the cards'**, `socpuppet_vllm.attention.CardAttentionBackend`, which the plugin registers as vLLM's custom backend. 🎓 An attention backend is how a device tells vLLM the way its cache is laid out and gives it the kernels that read it. The cards' says a block is 8 positions and the numbers are 32-bit floats, and it has no kernel to call: attention stays one operation in the graph, which the plugin rewrites.
- **The step says where the pools are.** vLLM's attention is one operation in the graph, `vllm.unified_attention_with_output`, handed the query, the key, the value and its layer's name: a GPU's kernel finds vLLM's cache outside the graph, by that name. The cards' pools have to be in the graph, where the lowering can see them written. So the step calls an operation of the plugin's for each layer, `socpuppet::attention_pages`, which computes nothing and says whose the two tensors are, with the run's positions and rows. `in_socpuppets_terms` takes those out of the graph and hands each layer's attention its own.
- **Attention from pages** is `socpuppet_vllm.operations.attention_from_pages`, plain PyTorch. It copies each slot's key and value into their row of the pool. It reads, for each slot, the 32 rows its request's block table names: the table is made rows once a run, each block's number times 8 and the eight rows after, with whole-number arithmetic, and each layer gathers the pool's rows by them. Then it hides from each slot the rows after its own position, and attends. On a card the gathering is one `GATHER` a pool, an operation the cards' [tensor engine](models/tensor-engine.md) had already, so the firmware and the engine are as they were. Where a model has fewer heads of keys and values than of queries (grouped-query attention, as the grid's model has), each is shared by its queries' heads.
- **The positions are a table.** 🎓 A Llama turns each query and key by an angle that depends on its position (rotary positions), which transformers works out with a cosine and a sine. The position is a run's input, and the cards have no cosine, so the step puts the angles' cosines and sines for the 32 positions in a table and looks each slot's up (`socpuppet.llama.RotaryTable`, as PyTorch's cache on the cards does).
- **Nothing is cleared, for a new request or a block handed on.** A block comes to a request with whatever its last owner left in it, and the null block's rows are never written at all. Neither is ever read: a request starts at position 0, each run writes its rows before it reads, and a slot sees only its request's rows up to its own position, every one of which that request wrote. The tests fill the pool with random numbers first, and a request must then be answered exactly as it is alone.
- **Nothing more crosses the link.** The block table is the host's word to each card, 16 bytes a slot. What the cards say to each other is hidden states and logits, as before.
- **What vLLM's scheduler says is read in one place**, `socpuppet_vllm.scheduled`: the new requests with their tokens and blocks, the blocks a running request is given besides, how many tokens of each to run, and which requests ended. ⚠️ Those are names inside vLLM, not an interface it promises ([the list](upstream.md#the-plugin-leans-on-names-vllm-does-not-call-public)).
- **The worker keeps the requests from step to step** (`socpuppet_vllm.requests`): each one's tokens, its blocks and how far the cards have run it. And it keeps the runs of the requests it still serves, which entry each was of and what it was given, 28 bytes a slot, so that the ranks can [do them again](#when-a-card-or-a-link-fails) when a card has lost its pools.

⚠️ **No request starts from blocks another filled.** vLLM can give a new request the blocks of an earlier one whose prompt started alike, so that the shared start is not worked out twice (prefix caching). The platform turns that off, with a warning that names the setting (`enable_prefix_caching`, which vLLM has on unless told otherwise, so the warning comes to whoever did not turn it off themselves), and a worker handed such a request refuses it by name. The cards could read those blocks. But after a fault the worker does again the runs of the requests it still serves, and the request that filled those blocks is gone, so nothing would write them again.

### A prompt in one run

🎓 **Prefill** is a serving stack's word for working a prompt out before the answer's first token: the prompt's tokens go through the model together, which leaves their keys and values in the cache, and only the logits after the last are wanted. **Decode** is what follows, a token at a time. A GPU takes a prompt of any length in one pass. A card's program is of fixed shapes ([why](torch-backend.md#fixed-shapes-weights-on-the-card)), so the step is compiled for a few numbers of tokens, its **buckets**: 8 and 1, unless a worker is told others. Each is an [entry](models/accelerator-card.md#a-program-of-several-entries) of the rank's one program, and the entries share the weights and the cache.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 560}}}%%
flowchart TB
    prompt["a request's prompt: 6 tokens<br/>The puppet show begins"]
    fill["the bucket of 8 holds it: the last token fills the two slots left<br/>tokens: t0 t1 t2 t3 t4 t5 t5 t5<br/>positions: 0 1 2 3 4 5 5 5"]
    prefill["one run of the entry for 8 tokens, on every card<br/>rows 0 to 5 of the request's first block written, row 5 three times alike<br/>the logits after the last slot gathered: the answer's first token"]
    decode["then a run of the entry for 1 token for each token after:<br/>the newest token and its position in, its row written, its logits out"]
    prompt --> fill --> prefill --> decode
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class fill ours
    class prefill,decode link
```

How to read it: top to bottom is time. The green box is the worker's, on this machine, and the purple ones are runs on the cards.

- **A prompt goes in as few runs as the buckets allow.** While more tokens are left than the largest bucket holds, they go in a run of the largest; the rest go in the smallest bucket that holds them. Six tokens are one run of the bucket of 8. Twenty would be three runs: 8, 8, and the last 4 in a bucket of 8. So a prompt longer than the largest bucket is served, in several runs, not refused.
- **A run of fewer tokens than its bucket is filled with its last slot again**: that token, at its own position, with its own row and blocks. A fixed shape has no empty slots, so something goes in them, and this changes nothing: the slot writes the same row of the cache with the same keys and values, and works out the same logits. So no row is left with numbers a later run must keep away from. ⚠️ A filled slot is still worked out, and its numbers still cross the link: two positions of the eight, here.
- **Each token after the prompt is a run of the bucket of 1**, while the request is the only one served: 32 bytes in, the logits out.
- **Every bucket is compiled at warm-up, the largest first, and the backend is then sealed.** A shape compiled in the middle of a request would load the program again and empty the cache ([the backend's page](torch-backend.md#fixed-shapes-weights-on-the-card)); sealed, the backend refuses, and says why. The largest goes first because the first shape cuts each card's window on the link.
- **`SOCPUPPET_PREFILL` names other buckets**, in vLLM's environment: numbers of tokens with commas between, each no more than the context's 32, as in `SOCPUPPET_PREFILL=8,32`. The bucket of 1 is always among them. `SOCPUPPET_PREFILL=1` is a run for each of a prompt's tokens, which is how this plugin took a prompt before it had buckets.

**Why 8, and one bucket.** They were chosen by measuring, on this machine, a 24-core x86-64: stories42M on the blade's four cards with 🎭 the stand-in for their firmware, eight tokens of answer to a prompt of 6, of 12 and of 24 tokens, each figure the middle one of three, with 3 to 17 other programs wanting the cores. ⚠️ The table is older than [several requests in a run](#several-requests-in-a-run): the cards then ran one request at a time, a slot was 8 bytes of input, and a run gathered one row of logits, where the prompt's now gathers four, so today's bytes for a prompt of 6 are 2,624,448 where the table's second row says 2,336,448.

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
| vLLM on a GPU | The prompt at its own length, in a batch with other requests' tokens, and a long one in chunks if asked. | The same batch, cut into runs of a bucket: [several requests in a run](#several-requests-in-a-run). |

### Several requests in a run

🎓 A serving stack runs several requests' tokens through the model together (a **batch**): a pass costs about the same whether it holds one request's token or several's, so the answers come sooner than one after another. vLLM's scheduler makes the batch. Each step it hands the workers the tokens to run, of every request it is serving: a new request's prompt, and the next token of each request already under way. The cards run up to four requests at a time, and vLLM is told so.

The worker's part is to fit a step's tokens into runs of the buckets, as it fits [a prompt](#a-prompt-in-one-run). What five prompts asked at once make, of 6, 5, 4, 8 and 4 tokens, each answered with 8:

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 560}}}%%
flowchart TB
    asked["five requests asked at once: vLLM's scheduler serves four, and the fifth waits"]
    first["step 1: the four prompts, 6 + 5 + 4 + 8 tokens, 23 slots in the scheduler's order<br/>three runs of the entry for 8: 8 slots, 8 slots, and 7 filled to 8<br/>each run gives the logits after the last token of every prompt that ends in it"]
    decode["steps 2 to 8: one more token of each of the four, 4 slots<br/>one run of the entry for 8 each, the fourth's slot again to fill it<br/>four rows of logits out: a token for each request"]
    handed["step 9: the four have ended, and their blocks are vLLM's to hand out again<br/>the fifth's prompt, 4 tokens: one run of the entry for 8"]
    alone["steps 10 to 16: one more token of the fifth<br/>one run of the entry for 1 each"]
    asked --> first --> decode --> handed --> alone
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class first,decode,handed,alone link
```

How to read it: top to bottom is time, and each purple box is runs on the cards. That is 18 runs, 11 of the entry for 8 and 7 of the entry for 1, where the five one after another take 40. ⚠️ Which tokens share a step is the scheduler's to say, and depends on when it hears of each request: five asked at once came out this way in every run of the tests, which hold the cards to plain vLLM's tokens for each prompt and the link's counters to exactly what the runs the cards say they did would send.

- **The slots are the step's tokens in the scheduler's order**, each request's in the order of its positions. In a run every slot's key and value are written before any slot reads, so a request's tokens may share a run with each other and with other requests'.
- **A run takes slots until the largest bucket is full**, or until one more would have it answer more requests than its entry can. It goes in the smallest bucket that holds it, filled with its last slot again.
- **A run answers every request whose last token so far is in it.** The entry for 8 gives four rows of logits, and the run says after which slots (`logits_indices`); the rows nobody asked for repeat the last one asked for. A request whose prompt is not all run yet has no token from that step, as with vLLM's own workers. ⚠️ So the run of a lone prompt gathers four rows where it reads one, and a run in the middle of a long prompt gathers logits nobody reads.
- **A shape is how many slots a run has and how many it answers**, and each bucket has one: the entry for 1 answers one request, and the entry for 8 answers four, or as many as the cards run at a time if that is fewer.
- **`SOCPUPPET_REQUESTS` says how many requests the cards run at a time**, in vLLM's environment: 4, told nothing. vLLM serves no more at a time, and fewer if it is itself asked for fewer (`max_num_seqs`). The pool has four blocks for each and the null block, so 17, and vLLM's scheduler is told that many (`num_gpu_blocks_override`) unless whoever starts vLLM names a number. With `SOCPUPPET_REQUESTS=1` the cards serve as they did before they took several: a pool of five blocks, and one row of logits a run.
- **A pool with fewer blocks than its requests can fill** has vLLM stop a request for want of blocks and start it over later (preemption): it takes the blocks of the request it started last, gives them to another, and hands the stopped one out again as a new request, with what it was answered so far among its tokens. The worker takes a request that comes again under its old name as that request from its first token, in its new blocks, so those tokens are run a second time. `python -m socpuppet_vllm.generate --cache-blocks 5` asks for it: four prompts at once in a cache of five blocks, four that requests can have where they want eight, had two requests started over (`started_over` in the line it prints), 18 to 20 runs where 11 would do, and each the tokens of being asked alone. ⚠️ A pool of fewer blocks than one context fills, four and the null block, is refused by vLLM at its start.

**Why one shape a bucket.** A run that answers one request where the entry gives four rows wastes three rows of logits, and four tokens in an entry for 8 waste four slots. More entries would fit closer, so they were measured: stories42M on the blade's four cards with 🎭 the stand-in for their firmware, 8 tokens of answer, each figure the middle one of three, on this machine with 14 to 24 other programs wanting its 24 cores:

| The entries, as slots and answers | vLLM started (s) | One prompt answered (s) | Four at once (s) | A card sent, for one (bytes) | for four at once (bytes) |
|---|---|---|---|---|---|
| (1, 1) and (8, 4): one a bucket | 12.1 to 12.5 | 0.37 | 0.75 | 2,624,448 | 13,417,800 |
| and (8, 1) | 14.8 to 15.8 | 0.38 | 0.80 | 2,336,448 | 11,622,000 |
| and (4, 4) | 14.9 to 18.4 | 0.32 | 0.96 | 2,624,448 | 10,075,464 |
| and (8, 1) and (4, 4) | 18.5 to 18.8 | 0.36 | 0.83 | 2,336,448 | 9,499,464 |
| and (8, 1), (4, 4) and (4, 1) | 21.0 to 22.5 | 0.37 | 0.73 | 2,336,448 | 9,211,464 |

- **The answers come no sooner with more entries.** The three runs of a figure differed by 0.2 s and more with that many programs wanting the cores, which is more than any row differs from another. With Zephyr on the cards and 9 to 15 other programs, four at once took 0.61 s with the first row's entries and with the fourth's alike.
- **An entry more is 2 to 3.5 s of vLLM's start**, the step compiled once more in every worker.
- **The bytes do fall**, by up to a third for four at once: fewer filled slots and fewer rows of logits nobody reads. ⚠️ The second row's four at once came out as 10 runs where the others were 11, the scheduler having heard of the requests at another moment, so its bytes are not quite like for like.
- So the entries stay one a bucket. 💡 `SOCPUPPET_PREFILL=4,8` adds the entry of 4 slots that answers four, the third row.

### What crosses the link

A run all-reduces the hidden states 17 times for stories42M (after the embedding, whose table vLLM shares out among the cards, and after each of the 8 layers' attention and feed-forward block) and all-gathers the logits once: 18 parts from each card to each of the other three. With the cache each part of hidden states is of the run's slots, eight for the prompt and then one, where it was the context's 32. For "The puppet show begins" asked alone, six tokens, and eight tokens of answer, by the switch's counters, which `tests/python/test_vllm_on_cards.py` holds to these numbers exactly:

| What a card sends | From the cache | The whole context |
|---|---|---|
| Runs in the request | 8: one of the prompt, seven after | 8: one a token of the answer |
| A part of hidden states, to one peer | 16,388 bytes in the prompt's run, 2,052 after | 65,540 bytes |
| The logits' all-gather, to one peer | 128,004 bytes in the prompt's run, four rows, and 32,004 after | 32,004 bytes |
| A run, to one peer | 406,600 bytes the prompt's, 66,888 after | 1,146,184 bytes |
| The request, to all three: writes | 432 | 432 |
| The request, to all three: bytes | 2,624,448 | 27,508,416 |

- **A token's parts of hidden states are a thirty-second**, as [the small transformer's](blade.md#the-key-value-cache) are: 512 numbers of 4 bytes and a word that says they are there, where the context's were 32 times 512. The prompt's run sends eight positions' in each part, a quarter of the context's.
- **The logits are nearly half of a token's run**, 32,004 bytes beside 34,884 of hidden states: every card works out the logits of its quarter of the 32,000 tokens and sends those 8,000 numbers to each of the others, whatever the step, with [the collectives' all-gather](blade.md#the-collectives). The prompt's run gathers four such rows, the entry for 8 being [one that answers four requests](#several-requests-in-a-run), and a request asked alone reads one of them. 💡 A card used to send its quarter in its place among zeros, for an all-reduce to add up: 128,004 bytes, four fifths of a run.
- **The prompt is one run, where it was six.** A run for each of its tokens worked out and gathered logits five times that nobody read: what follows each of a prompt's tokens but the last is the prompt's next token. That was 13 runs, 702 writes and 2,608,632 bytes a card, and `SOCPUPPET_PREFILL=1` still does it. One run saves the five gathers and the five round trips, two fifths of the writes, and pays for the two filled slots and the three rows of logits nobody reads: 2,624,448 bytes, a hundredth more. With one request at a time (`SOCPUPPET_REQUESTS=1`) the prompt's run gathers one row, and the request is 2,336,448 bytes, a tenth fewer. A prompt in several runs is held to its counters too, with `SOCPUPPET_PREFILL=2`: three runs of two tokens, 540 writes and 2,607,984 bytes.
- **On the grid**, for smol_llama-220M-GQA: 33,792 accesses of 145,135,104 bytes from the cache, against 33,792 of 2,129,418,240 with the whole context, 15 times fewer bytes ([what it found on the grid](#what-it-found-on-the-grid)). A token a run it was 54,912 accesses of 132,517,632 bytes: there the prompt in one run sends a tenth more, for two filled slots of hidden states 1,024 wide and three rows of logits nobody reads, and saves two fifths of the accesses. There a card's share of the logits is a sixteenth, 8,036 bytes to each card of its row, and it sends its row's four shares down its column, 32,132 bytes ([an all-gather on a grid](grid.md#how-the-chips-add-up)).

### The whole context, behind an option

`SOCPUPPET_WHOLE_CONTEXT=1` in vLLM's environment has every worker compile the step this plugin began with (`socpuppet_vllm.step.WholeContext`): no cache, and one run a token, given the request's tokens so far padded to 32, whose attention is causal attention of them all. A fault in the middle of a request then costs the run it cut short and no more, since a card holds nothing between two, and `ran_again` stays 0. The tests ask every question of both steps and hold both to plain vLLM's tokens, so each checks the other: two ways to the same numbers, of which the old one has no state to get wrong.

## What it found

On this machine, a 24-core x86-64, for "The puppet show begins" and eight tokens, and for four prompts asked at once, stories42M split four ways, the cards in one simulator. Each is the middle one of three runs. The rows from the cache were measured with 2 to 8 other programs wanting its cores (the load average), and the whole context's earlier, with 3 to 25:

| | The step | Started (s) | Answered one prompt (s) | Four at once (s) |
|---|---|---|---|---|
| plain vLLM on the CPU, one way | its own | 6.6 | 0.27 | 0.26 |
| the cards, 🎭 the stand-in | from the cache, four requests at a time | 10.8 | 0.31 | 0.59 |
| the cards, 🎭 the stand-in | from the cache, one request at a time | 10.3 | | 1.10 |
| the cards, 🎭 the stand-in | the whole context | 9.8 | 0.47 | |
| the cards, Zephyr | from the cache, four requests at a time | 10.6 | 0.32 | 0.58 |
| the cards, Zephyr | from the cache, one request at a time | 10.6 | | 1.10 |
| the cards, Zephyr | the whole context | 10.9 | 0.55 | |

- **Starting** includes compiling each rank's step for its card (Dynamo, AOT Autograd and the lowering) and loading its 40 MB program. From the cache the step is compiled twice, for 8 tokens and for 1, which is 1.5 s of it; a token a run it starts in 8.3 s.
- **Four requests at once take about half the time of one after another**, 0.59 s against 1.10 s (`SOCPUPPET_REQUESTS=1`, which has vLLM serve them in turn): 11 runs where there were 32. A run of eight slots took 0.05 s and a run of one 0.04 s, so what an answer costs here is still its runs, and sharing them is what pays. ⚠️ It costs bytes: the four at once sent 13,417,800 bytes a card where one after another sent 9,345,792, for the slots filled and the logits nobody read ([why one shape a bucket](#several-requests-in-a-run)).
- **Plain vLLM on the CPU answers four in the time of one**, since its pass over four requests' tokens is one pass. The cards' four were 11 runs where one request is 8: the four prompts' 23 tokens are three runs of the bucket of 8, each step after is a run, and vLLM's scheduler had not heard of all four by its first step, which made one run more.
- **From the cache the answer is 8 runs of 0.04 s, and with the whole context 8 runs of 0.06 s.** A request asked alone takes 0.31 s, and 0.28 s when the cards run one request at a time, going by the four in turn. Two things differ, and which of them it is was not measured: the pool has four requests' rows, which the cards' engine copies whole when it writes one ([what the engine leaves out](models/tensor-engine.md#a-key-value-cache)), and the prompt's run gathers three rows of logits more. The cards' arithmetic is this machine's numpy, kept to one thread: with the whole context it is two thirds of a run. From the cache a token's run is mostly its number of steps: each card's engine hands Python about 690, and a step costs a few microseconds whatever it works out, 2,750 of them a run on four cards, beside numpy reading each card's weights once. The arithmetic takes no simulated time, so how long a token takes on the wall says nothing of a real card, where 32 times the arithmetic and the bytes would show.
- 💡 **A run was 0.15 s from the cache and 0.18 s with the whole context** while each card's 40 MB of weights were copied out of its memory and into Python for every run, whatever the run worked out: the answer took 1.9 s from the cache and 1.5 s with the whole context, so the cache looked slower. An operation is now lent its operands where they lie ([the tensor engine](models/tensor-engine.md), and [how it was found](../spikes/faster-simulations/README.md#a-tensor-operation-is-lent-its-operands)).
- ⚠️ **This table is newer than three changes that made such runs many times quicker**, so it is not to be set beside an older one: that one, and before it the simulation looks sooner at a socket that has just had something to say ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), and each process the simulation starts keeps numpy to one thread ([why that matters](placement.md#does-it-pay)). Before all three the stand-in answered in 13.4 s and Zephyr in 22.1 s, with the whole context.

## The model

**On the blade**, [stories42M](https://huggingface.co/karpathy/tinyllamas) is Andrej Karpathy's, from llama2.c, under the MIT licence: a Llama of 42 million weights trained on TinyStories, 8 layers, 8 heads of 64, which vLLM splits four ways. `socpuppet.stories.fetch_stories42m` fetches it into `build/models/` the first time, 167 MB, at the revision pinned in `socpuppet.stories` and checked by its SHA-256, and converts llama2.c's checkpoint into transformers' files, which vLLM loads with no code of the model's own. ⚠️ Its tokenizer is Llama 2's, Meta's, as llama2.c's repository carries it.

**On the grid**, [smol_llama-220M-GQA](https://huggingface.co/BEE-spoke-data/smol_llama-220M-GQA) is BEE-spoke-data's, under the Apache License 2.0: a Llama of 218 million weights trained from scratch on a few small text collections, 10 layers, 32 heads of 32 with 8 heads for the keys and values (grouped-query attention), which vLLM splits sixteen ways. `socpuppet.llama.fetch_smol_llama_220m` fetches it into `build/models/` the first time, 436 MB, at the revision pinned in `socpuppet.llama`, as transformers' files, with its own SentencePiece tokenizer. Asked to carry on "The puppet show begins", it answers " with a brief introduction to the puppet".

💡 Why this one. The model had to be a real one that vLLM loads with no code of ours, with heads that divide by 16, and small. stories42M has 8 heads. [TinyLLama-v0](https://huggingface.co/Maykeye/TinyLLama-v0), 9 MB, has 16 heads of 4 numbers each, and plain vLLM on the CPU refuses a head that small, so there would be no answer of vLLM's own to compare with ([upstream](upstream.md#the-cpus-attention-refuses-a-head-of-4-numbers)). This is the smallest found whose shape divides and which plain vLLM serves. A card's sixteenth of it, 56 MB, is about what a card's quarter of stories42M is.

## What it leaves out

- **Prefix caching**: no request starts from blocks another filled, so two prompts that start alike are each worked out whole ([why](#the-key-value-cache)).
- **A step's size is not the scheduler's to fit**: vLLM hands out as many tokens as its own budget allows and the worker cuts them into runs of a bucket, where vLLM could be told the largest bucket and cut a long prompt itself (its chunked prefill). 🚧 Not built.
- **One context**: a prompt and its answer of 32 tokens at most, four blocks.
- **Blocks of 8 positions, and one pool a card**: vLLM asked for blocks of another size (`--block-size`) is refused as it starts, since no other was tried on the cards. A request whose blocks are of several groups of layers, which is what vLLM hands out for a model whose layers keep caches of several kinds, is refused by the worker it is handed to.
- **A mask for the slots a run leaves empty**, and a run that stops before the logits: a run of fewer tokens than its bucket is filled with its last, which is worked out again; a run gathers as many rows of logits as its entry answers, though fewer requests end in it; and each run of a long prompt gathers logits though only the last run's are read ([a prompt in one run](#a-prompt-in-one-run), [several requests in a run](#several-requests-in-a-run)).
- **Four requests at a time**, unless told more, and **greedy sampling alone**: a request for another temperature is refused, saying so.
- **32-bit floats only.**
- **A fault as vLLM starts.** From when a worker has joined the fabric until its program is loaded, which is while the model is compiled, a reset or a link down still ends vLLM's start.
- **On a grid over vfio-user, no tending**, and a link kept down is never let up: [what the grid leaves out](#what-the-grid-leaves-out).
- **A card that does not come back.** The tensor parallelism is of four, and nothing serves with three: every request waits out its patience and ends with `error` until the card is there again.
- **Tensor parallelism alone**: no pipeline across the cards through vLLM.
- **The OpenAI-compatible server** is vLLM's, and not tried here.
- **Time**, as above.
