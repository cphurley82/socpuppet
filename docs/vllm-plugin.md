# 🧵 vLLM on the cards

This page is socpuppet's platform plugin for vLLM: what a platform plugin is, what the real ones do, how this one serves a model from the [accelerator cards](models/accelerator-card.md), split four ways, through vLLM's own Python API, and what it leaves out.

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
| The API, the engine and its scheduler | ✅ | |
| The model's code and its tensor-parallel layers | ✅ vLLM's Llama | |
| Loading and sharding the weights | ✅ vLLM's loader | |
| Where the work runs | | the cards, through `CardBackend` |
| The all-reduces of tensor parallelism | the operation in the graph | `sp.Communicator` across the link |
| Attention and the KV cache | its backend, built and never run | attention of the whole context, no cache |
| The worker and the model runner | | `CardWorker` |
| Sampling | | greedy, on the host |

## The operator's part, and the plugin's

🎓 On a real blade the fabric manager is a daemon of the machine's: it brings the switch and the links up at boot, before any program runs, and a driver asks it whether the fabric is ready. vLLM never meets it. So here too:

- **The operator**, before vLLM starts: `socpuppet_vllm.vfio_user.the_fabric_up` brings the fabric up with `sp.FabricManager`, giving the cards their accelerator IDs, writes the IDs down beside the sockets (`fabric.json`), lets the cards go and keeps the switch, for its counters and to mend with: `fabric.mend()` mends a link that went down between two requests ([on Linux](vllm-in-the-guest.md#a-link-down-between-two-requests)).
- **The plugin**: each of vLLM's workers opens its own rank's card alone, with memory of its own for the card's DMA, reads the IDs, and takes the fabric as ready while the operator's record is there.

How the cards are reached is in `socpuppet_vllm.cards`, told by `SOCPUPPET_CARDS`, and as this machine's Python reaches them, a vfio-user client, in `socpuppet_vllm.vfio_user` alone: the rest of the plugin knows only an opened card. 🐧 On Linux, where the card's driver has bound the cards, they are reached through it instead, `accel:<directory>`, in `socpuppet_vllm.accel`: its operator opens the switch's management function through sysfs and each card as `/dev/accel/accelN`, and each worker the card of its rank. The record in `socpuppet_vllm.fabric` is the two ways' own. [vLLM on Linux, driving the blade](vllm-in-the-guest.md) is vLLM serving that way, in a QEMU guest.

## Where it lives

`plugins/vllm/` is a distribution of its own, `socpuppet-vllm`, beside the package and not in it: vLLM finds a plugin by an entry point, which only an installed distribution has, and the plugin needs vLLM, which socpuppet's wheel must not. The `vllm` group installs it from the repo, editable. 💡 It can be cut as a second distribution as it is, its version and its dependency on socpuppet stated then.

## No KV cache

🎓 A **KV cache** keeps the keys and values of the tokens seen so far, so that each new token is one position's work; vLLM's is in pages (blocks), which its scheduler hands out. Here each step works out the whole context afresh, as [PyTorch on the cards](torch-backend.md#fixed-shapes-weights-on-the-card) does: the least that gives vLLM's tokens honestly. vLLM's runner allows it because the worker is ours: vLLM's scheduler still counts a cache's blocks (the worker tells it of 64 MiB), and the worker reads none. A cache on the card needs state that outlives a run, and attention that reads it.

## What it found

On this machine, a 24-core x86-64 with other work at low priority, for "The puppet show begins" and eight tokens, stories42M split four ways:

| | Started (s) | Answered (s) |
|---|---|---|
| plain vLLM on the CPU, one way | 7.9 | 1.2 |
| the cards, 🎭 the stand-in | 19.6 | 13.4 |
| the cards, Zephyr | 21.1 | 22.1 |

Starting includes compiling each rank's model for its card (Dynamo, AOT Autograd and the lowering) and loading its 40 MB program. A token sends 18 collectives across the link (an all-reduce after the embedding and two in each of the 8 layers, and the logits' all-gather): every card made 432 writes of 29.8 MB in all for the eight tokens, 3.7 MB a token. ⚠️ The cards' arithmetic takes no simulated time, so how long a token takes on the wall says nothing of a real card.

## The model

[stories42M](https://huggingface.co/karpathy/tinyllamas) is Andrej Karpathy's, from llama2.c, under the MIT licence: a Llama of 42 million weights trained on TinyStories, 8 layers, 8 heads of 64, which vLLM splits four ways. `socpuppet.stories.fetch_stories42m` fetches it into `build/models/` the first time, 167 MB, at the revision pinned in `socpuppet.stories` and checked by its SHA-256, and converts llama2.c's checkpoint into transformers' files, which vLLM loads with no code of the model's own. ⚠️ Its tokenizer is Llama 2's, Meta's, as llama2.c's repository carries it.

## What it leaves out

- **No KV cache**, as above, and so one shape: a prompt and its answer of 32 tokens at most.
- **One request at a time**, and **greedy sampling alone**: a request for another temperature is refused, saying so.
- **32-bit floats only.**
- **A card that is reset, or a fault in the middle of a request**, ends vLLM ([what is missing](vllm-in-the-guest.md#what-it-leaves-out)).
- **Tensor parallelism alone**: no pipeline across the cards through vLLM.
- **The OpenAI-compatible server** is vLLM's, and not tried here.
- **Time**, as above.
