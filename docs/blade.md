# The blade 🧦

This page is the blade: a host and four AI accelerator cards that share a small transformer between them, how the model is split across the cards, the collectives that join the parts back up, what happens when something breaks, and how to run it and read what it reports. 🌱 New to scale-up? Start with [Scale-up, from the start](scale-up.md), and come back; 🧪 [the blade's lab](labs/blade.md) runs what this page describes, a step at a time.

🎓 A **blade** is one server of an AI rack: a host CPU, a few accelerators beneath it on PCIe, and a switch that joins the accelerators' own fast link, the **scale-up link**, so that one card reads and writes another's memory without the host in the way. NVIDIA's HGX boards are the best known, eight GPUs and their NVSwitches beside a host. A model too big for one accelerator, or too slow on one, is split across them, and the cards trade their parts across the link many times for every token.

## The board

```mermaid
flowchart TB
    subgraph hostg["host · 🎭 a scripted host"]
        direction TB
        script["the host's script:<br/>🧵 sp.FabricManager<br/>🧵 the runtime, sp.Card × 4"]
        rc["PCIe root complex<br/>root ports 0 to 4"]
        uart["console: host"]
        script --> rc
        script --> uart
    end
    subgraph cards["card, card1, card2, card3 · four accelerator cards"]
        direction LR
        c0["card<br/>serial 0 · ID 0x0A<br/>firmware<br/>🎭 tensor engine<br/>scale-up port"]
        c1["card1<br/>serial 1 · ID 0x2B<br/>firmware<br/>🎭 tensor engine<br/>scale-up port"]
        c2["card2<br/>serial 2 · ID 0x3C<br/>firmware<br/>🎭 tensor engine<br/>scale-up port"]
        c3["card3<br/>serial 3 · ID 0x4D<br/>firmware<br/>🎭 tensor engine<br/>scale-up port"]
    end
    subgraph swg["switch"]
        direction TB
        sw["🎭 sp.ScaleUpSwitch<br/>ports 0 to 3"]
        swep["its PCIe function<br/>(management)"]
        swep --> sw
    end
    rc -- "pcie" --> c0
    rc -- "pcie1" --> c1
    rc -- "pcie2" --> c2
    rc -- "pcie3" --> c3
    c0 <== "scale_up" ==> sw
    c1 <== "scale_up1" ==> sw
    c2 <== "scale_up2" ==> sw
    c3 <== "scale_up3" ==> sw
    rc -- "switch_management" --> swep
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class sw standin
    class rc,swep pcie
    class c0,c1,c2,c3 link
```

How to read it: three boxes of SoCs, and two kinds of line between them. The thin lines that cross from one box to another are PCIe, by which the host loads programs onto the cards, starts their runs and manages the switch. The thick lines are the scale-up links, by which the cards reach each other's memory, and the host is on none of them. Each of those lines' labels is the link's name on the board. A thin arrow with no label, inside a box, is one part of an SoC driving another.

`socpuppet.boards.blade` describes the board once, as six SoCs and the links between them ([placement.md](placement.md)):

- **host**: a 🎭 scripted host, which is a simplified model: a Python script with PCIe root ports and a console, in place of a CPU and its firmware. It is the fabric manager, and it asks the cards the questions.
- **switch**: 🎭 the [scale-up switch](models/scale-up-switch.md), and the PCIe function the host manages it through. A real scale-up switch is a chip of its own, so it is a SoC of its own here. It is listed second, after the host, so that on fewer cores than SoCs it shares a process with the host: the host is at the other end of its management link, and the switch is at the end of every scale-up link, so it belongs with neither card more than another.
- **card** to **card3**: four [accelerator cards](models/accelerator-card.md), each beneath a root port of the host's, card n on the switch's port n. Each runs the Zephyr firmware, or 🎭 the Python stand-in for it.

The PCIe links carry `extensions="pcie"` and the scale-up links `extensions="scale_up"`. A link's *extensions* are what each access on it carries beyond an address and bytes (on the scale-up link, which card it is for), and naming them is what lets a link be cut in two between processes. So the same board runs in one process or as a process for each place ([placement](placement.md)).

## The model

`socpuppet.transformer` is a small transformer of ours, in numpy. 🎓 A transformer is the kind of network a large language model is: it reads a run of tokens and gives, for each position, how likely each token is to come next. This one has Llama's shape, made as small as a test can bear:

```mermaid
flowchart LR
    tokens(["32 tokens:<br/>the prompt and the answer so far"]) --> embed["embedding + positions<br/>32 numbers a token"]
    subgraph layer["a layer, four times over"]
        direction LR
        att["x += attention(norm(x))<br/>4 heads, 8 numbers each"] --> ff["x += feed_forward(norm(x))<br/>64 units"]
    end
    embed --> att
    ff --> norm["norm"] --> logits(["logits:<br/>how likely each of the<br/>32 tokens is to come next"])
```

How to read it: numbers flow left to right. `x` is the model's working copy, 32 numbers for each of the 32 positions, and each block adds its result to it; the two blocks of a layer are what the cards split between them below.

🎓 The picture's words, which the splits below lean on:

- The **embedding** is a table that turns each token into 32 numbers, and **positions** is a second table that adds 32 more for the token's place in the run.
- **norm** scales a position's 32 numbers to a steady size before a block reads them (a *root mean square normalization*).
- The **attention** block lets each position look at the ones before it and no later one (that is what *causal* means). It is made of **heads**, four here: each head looks in its own way, with *query*, *key* and *value* weights of its own (what it looks for, what each position offers, and what is taken from it) and *output* weights that turn what it took back into 32 numbers. The heads' contributions are added up.
- The **feed-forward** block is a wide layer of **units**, 64 here: one multiply makes 64 numbers of a position's 32, a unit each, anything below zero is made zero (a *ReLU*), and a second multiply makes 32 of them again. The units' contributions are added up too.
- The **activations** are `x` on its way: the numbers one layer hands the next.

💡 Both blocks being sums of separate parts is what lets cards share them.

- **Its tokens are letters**: a space, `a` to `z` and a little punctuation, 32 in all. Its context is 32 tokens, and 32 numbers stand for each.
- **Its weights come from a seed**, not from training, so what it says is nonsense. It says the same nonsense every time, which is what a test needs. Asked to carry on "the puppet show begins", it answers `em?kkkkk`, which is no worse than some opening nights.
- **The tensor engine has an operation for each piece**: a matrix multiply, an add, a ReLU, a copy, a *gather* (which looks rows up in a table, here the tokens' in the embedding), a root mean square normalization, and causal attention ([tensor engine](models/tensor-engine.md)).

It is here three ways, and each must answer a prompt with the same tokens: plain numpy with no simulator at all (`Transformer.generate`), one card alone (`Transformer.one_card`), and the four cards split one way or the other.

💡 **Each of the cards' programs is written two ways**, as a real model is run two ways. The plain way works each token out from the whole context again, the prompt and the tokens so far padded to 32, and only the next position's logits are read: nothing is kept between runs, and most of the work is done over. The other way keeps a [key-value cache](#the-key-value-cache) on the cards, and a run is one token's: what every real stack does, and what `cache=True` asks for. The answer is the same tokens either way.

## Split layer by layer

🎓 **Tensor parallelism**, as Megatron-LM and vLLM do it: every card holds a share of every layer, and works out its part of each block.

```mermaid
flowchart LR
    x(["x, the same<br/>on every card"]) --> n["norm(x),<br/>on every card"]
    n --> a0["card: head 0<br/>units 0–15"]
    n --> a1["card1: head 1<br/>units 16–31"]
    n --> a2["card2: head 2<br/>units 32–47"]
    n --> a3["card3: head 3<br/>units 48–63"]
    a0 --> ar{{"all-reduce<br/>across the scale-up link"}}
    a1 --> ar
    a2 --> ar
    a3 --> ar
    ar --> sum(["x += the sum,<br/>on every card"])
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class ar link
```

How to read it: one block of one layer. Each card works out a quarter of the block from the weights it holds, a head of the attention block or 16 units of the feed-forward block, and the all-reduce leaves the sum of the four quarters on every card. Then every card has the same `x` again, and the next block starts.

- **Attention**: each card has one of the four heads, the columns of the query, key and value weights for it and the rows of the output weights. Its output is a part that the other three's add up to.
- **Feed-forward**: each card has 16 of the 64 units, the columns of the first multiply and the rows of the second.
- **After each block** the cards add their parts up with an all-reduce, so every card has the whole sum before the next block: two all-reduces a layer, eight a token.
- **The rest is done on every card**: the embedding, the norms, the logits. The host reads the last card's logits.

## Split as a pipeline

🎓 **Pipeline parallelism**: each card holds some of the layers, and hands its activations on to the next.

```mermaid
flowchart TB
    tokens(["tokens"]) --> p0["card:<br/>embedding, layer 0"]
    p0 == "send x" ==> p1["card1:<br/>layer 1"]
    p1 == "send x" ==> p2["card2:<br/>layer 2"]
    p2 == "send x" ==> p3["card3:<br/>layer 3, norm, logits"]
    p3 --> logits(["the host reads<br/>card3's logits"])
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class p0,p1,p2,p3 link
```

How to read it: top to bottom, each thick arrow is one send across the scale-up link, 4 KiB of activations, and one receive at the card it points to.

Each card but the first waits for the activations from the card before it, runs its layer, and sends them on: one send a card a token, and the logits come from the last. ⚠️ With one prompt at a time, only one card works at a time while the others wait, the pipeline's bubble. A real pipeline fills it with several requests in flight at once, a micro-batch on each card; this one has one request.

## The key-value cache

🎓 An attention block ([the model](#the-model)) works three things out for each token, with its query, key and value weights:

- its **query**: what this token is looking for;
- its **key**: what it has to offer;
- its **value**: what it hands over when it is picked.

It then mixes the values of the tokens so far by how well the new token's query matches each one's key. A token's key and value never change once they are worked out, and yet the plain way works every one of them out again for every new token. So a real accelerator keeps them in its own memory, a row for each token of the request and a set for each layer: the **key-value cache** (KV cache). Each new token is then one position's work, where without the cache it is the whole context's.

`blade(..., cache=True)` has the cards keep one, and `transformer.programs(..., cache=True)` writes the programs that do:

```mermaid
flowchart TB
    input(["a token and<br/>its position"]) --> embed["embedding + the<br/>position's row:<br/>32 numbers"]
    subgraph block["an attention block, with a cache"]
        direction TB
        qkv["the token's query,<br/>key and value"]
        cache[("the cache:<br/>a row a position,<br/>kept from<br/>run to run")]
        mix["CACHED_ATTENTION:<br/>the values mixed<br/>by the query"]
        qkv -- "SCATTER: the key and value,<br/>into the position's row" --> cache
        cache -- "the rows up to<br/>the position's" --> mix
        qkv -- "the query" --> mix
    end
    embed --> qkv
    mix --> rest["x += the mix; the<br/>feed-forward block;<br/>the next layer"] --> logits(["the logits of<br/>that one position"])
    classDef kept fill:#fde68a,stroke:#b45309,color:#000
    class cache kept
```

How to read it: one run of a card's program, top to bottom. The yellow drum is the only thing that outlasts the run: everything else is worked out afresh from the one token that came in. `SCATTER` and `CACHED_ATTENTION` are the tensor engine's two operations for it: the first writes rows into a table at the places it is told, and the second is attention over the table's rows up to one position.

- **What state is where.** The cache is a tensor of the card's program, in the card's memory, one for each layer: 32 rows, a position's keys and then its values. Split layer by layer, each card keeps the rows of **its own heads** and no other card's. As a pipeline, each card keeps the caches of **its own layers**. The host keeps only the tokens.
- **What a run is given**: one token and its position, 8 bytes, where the plain way gives the whole context. The host runs the programs once for each token of the prompt, in order from position 0, which fills the caches, and then once for each token of the answer but the last (`transformer.answer_with`).
- **What crosses the link**: one position's numbers. An all-reduce carries 128 bytes where it carried 4 KiB, and a pipeline hands on 128 bytes ([the figures](#reading-the-report)).
- **Its size is the context's**, 32 positions, and a token at a position past the last fails its run: the card says `ENGINE_FAULT`, and the host's `answer_with` refuses first, with a `ValueError`.
- **Nothing clears it for the next request**, which starts at position 0 and writes each row before any run reads it; the rows after a position are never read.
- ⚠️ **A reset loses it**, and so does loading a program again: [a fault then costs the cache](#with-a-cache-a-fault-costs-the-cache).

[The tensor engine's page](models/tensor-engine.md#a-key-value-cache) has the two operations, and why the engine itself needed no change.

🎭 **What this leaves out.** Real serving software works a whole prompt out in one run (*prefill*) and only then goes a token at a time; here the prompt's tokens go in a run each, so the first token of an answer takes 22 runs. vLLM, the open inference server that [serves from these cards](vllm-plugin.md), keeps its cache in pages (blocks) shared out among the requests of a batch; this is one request's cache, at a fixed place. vLLM's plugin keeps [vLLM's blocks](vllm-plugin.md#the-key-value-cache) on these cards for vLLM's own model, takes its prompt [in one run](vllm-plugin.md#a-prompt-in-one-run) and runs [several requests together](vllm-plugin.md#several-requests-in-a-run).

## The collectives

When a model is split, the cards have to combine their parts. A **collective** is an operation the cards of a group do together: an all-reduce adds up a tensor that every card has a part of, and leaves the sum on every card; an all-gather puts every card's tensor side by side, and leaves them all on every card; a send and a receive hand a tensor from one card to another. 🎓 NCCL is NVIDIA's library of them, and PyTorch's `torch.distributed` calls it, and vLLM calls that.

`socpuppet.collectives` is socpuppet's, and it knows nothing of transformers: [vLLM's plugin](vllm-plugin.md) calls the same library. A `sp.Communicator` writes one card's share of the collectives into its program, told its rank, which is its place in the group, and the group's accelerator IDs:

```python
program = sp.Program()
part = program.input(length)
communicator = sp.Communicator(program, rank=rank, ids=[0x0A, 0x2B, 0x3C, 0x4D])
program.output(communicator.all_reduce(part))
```

Every card's program makes the same calls in the same order, as NCCL asks of its ranks, and the host loads the four programs together and runs them together:

- **`load_together` sends every card its program before it waits for any**, so the cards load at the same time: a card checks its program and clears what it exports with its own CPU, and a host that waited for each before it sent the next would leave the rest idle. A card that will not load its program does not stop the others being waited for; its `sp.AcceleratorError` is raised once all have answered. `load_together` asks each fabric once whether it is ready, for the whole group: 🎓 a grid's fabric manager answers by looking at every chip, so asking once for each chip's load on an 8 by 8 grid would be 64 × 64 looks where 64 do. ⚠️ A card reset while the programs are being sent is not seen here.
- **`run_together` starts every run before it waits for any**, since each card's run waits for its peers': it is `start_together` and then `finish_together`. With `entries=` each card's program is run from the [entry](models/accelerator-card.md#a-program-of-several-entries) it is given: the same piece of the model on every card, since what one card's entry sends another's must receive.
- **`activate_together` sets an engine of each card aside for the group's programs**, on cards of [several engines](models/card-engines.md), and the group then runs the activations it gives in the programs' place. It is all of them or none: 💡 a group that had an engine of three cards and waited for the fourth's could not run, and would keep the three from a workload that could. So if one card has no idle engine, the others' are given back, and `sp.NoEngine` says which card it was. Nothing waits: whether to ask again is the workload's to decide. `deactivate_together` gives them all back, once the group's runs have ended.
- **If one card's run fails, or its card is reset under it, `finish_together` aborts the others**, which may be waiting for it, and raises `sp.CollectiveError` with how each card's run ended.
- **If a card has been reset since its program was loaded, `start_together` starts none** and raises `sp.StaleHandle`, naming the card.

The cards carry the collectives out themselves, with their tensor engines, across the link. Every program of the group exports the same window, laid out so:

```mermaid
flowchart TB
    subgraph window["what each card exports: its window, as its peers see it"]
        direction TB
        subgraph words["first, a word for each rank: 16 bytes"]
            direction LR
            w0["word<br/>from rank 0<br/>offset 0"] --- w1["word<br/>from rank 1<br/>offset 4"] --- w2["word<br/>from rank 2<br/>offset 8"] --- w3["word<br/>from rank 3<br/>offset 12"]
        end
        subgraph rooms["then, a room for each rank"]
            direction LR
            r0["room from rank 0<br/>64 KiB<br/>offset 16"] --- r1["room from rank 1<br/>64 KiB"] --- r2["room from rank 2<br/>64 KiB"] --- r3["room from rank 3<br/>64 KiB"]
        end
        words --- rooms
    end
    classDef flag fill:#bfdbfe,stroke:#1d4ed8,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class w0,w1,w2,w3 flag
    class r0,r1,r2,r3 memory
```

How to read it: one card's window, in the order of its bytes: the top row from the left, and then the bottom row. Each peer has a **flag word** of its own here, 4 bytes, and a **room** of its own, where it writes what it sends. A card never writes its own window across the link: it writes its peers', each in the room that is for it.

A send and a receive are a few steps each, one on each side:

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant s as rank 0's tensor engine (the sender)
    participant link as the scale-up link
    participant w as rank 1's window
    participant r as rank 1's tensor engine (the receiver)
    r->>w: WAIT until my word from rank 0 is at least 1
    Note left of r: the step waits:<br/>nothing has come yet
    s->>link: COPY the tensor into rank 1's room from rank 0
    link->>w: a write: the bytes land in the room
    s->>link: ATOMIC_ADD 1 to rank 1's word from rank 0
    link->>w: an atomic: the word is now 1
    w-->>r: the word is 1: the wait is over
    r->>w: ATOMIC_ADD −1 to my word from rank 0
    r->>w: read the tensor from my room from rank 0
```

How to read it: the write and the atomic are the two accesses that cross the link, and they are what the switch counts. The receiver's three steps are all on its own memory. The order of the first two lines does not matter: if the sender gets there first, the receiver's wait finds the word already 1 and goes straight on.

- **An all-reduce** sends the card's part to each of the other three, receives theirs, and adds the four up in the order of their ranks. Every card adds the same numbers in the same order, so every card's sum is the same to the last bit, and the layers after it agree on every card. 🎓 It is the one-shot all-reduce vLLM uses for small tensors, which pulls every peer's part where this one pushes.
- **An all-gather** sends the card's tensor to each of the other three, receives theirs, and puts the four one after another in the order of their ranks: `communicator.all_gather(tensor)`. It is the same twelve writes and twelve atomics as an all-reduce, with nothing added up. A model calls it where each card has worked out a share of a result, and an all-reduce where each has a part of every number: [vLLM's plugin](vllm-plugin.md#what-crosses-the-link) gathers the logits with it, each card's being those of its share of the vocabulary. 🎓 It is NCCL's `ncclAllGather`, which PyTorch calls for `torch.distributed.all_gather_into_tensor`.
- **The flag word** is the scale-up link's way of saying "your data is there": an atomic add at the far end, which the far card's engine waits for with a `WAIT` step ([tensor engine](models/tensor-engine.md#another-cards-tensors-atomics-and-waiting)). 🎓 GPUs' collectives use flags in each other's memory the same way, and Tenstorrent's chips have semaphores in the same shape.
- **Every call has room of its own** in the receiver's window, 64 KiB from each peer in a run unless the communicator is told otherwise (`sp.Communicator(..., capacity=...)`), so nothing is written over before it is read. The host starts the next runs only when all four have finished, so a run starts with empty rooms. A program of several entries has the whole of it for each, as a run is of one entry.

```mermaid
sequenceDiagram
    participant r0 as rank 0
    participant r1 as rank 1
    participant r2 as rank 2
    participant r3 as rank 3
    Note over r0,r3: every rank has its own part of the tensor
    r0-)r1: send my part
    r0-)r2: send my part
    r0-)r3: send my part
    Note over r1,r3: ranks 1, 2 and 3 do the same, each to the other three:<br/>12 writes and 12 atomics cross the link
    Note right of r0: receive from 1, 2 and 3<br/>(wait for each flag)
    Note over r0,r3: every rank adds: part 0 + part 1 + part 2 + part 3, in that order
    Note over r0,r3: every rank now holds the same sum, to the last bit
```

How to read it: one all-reduce on four cards, drawn from rank 0's side; the other three ranks send and receive in the same way at the same time.

💡 On [the grid](grid.md#how-the-chips-add-up) there is no switch to make every card as near as the next, and the same `Communicator`, told how many cards are in a row, adds up along each row and then down each column, and gathers the same way.

## The fabric, and its refusals

The host brings the fabric up before the cards trade anything: `sp.FabricManager` waits for every card's link, gives each card its accelerator ID, writes the switch's routes and marks the fabric ready ([how a fabric comes up](models/scale-up-link.md#how-a-fabric-comes-up)). Two things are refused. Every run shows the first, and a run that asks for it shows the second:

- **A program that uses the link, loaded before the fabric is ready**: the host tries it first, and the runtime refuses with `sp.FabricNotReady`. The host prints `refused` and the reason.
- **A card whose link is down**: with `held_down=n` the host holds the switch's port n down first, and the fabric manager's `TimeoutError` names the card by its serial number. Nothing is answered.

## Two users of one card

The host on this page has been one program with four cards to itself. On a real server several programs share a card, and one that uses the scale-up link has neighbours that do not. With `channels=2` each card has two **data channels**, which are a pair of request and response rings for one user of the card, beside the **control channel** that every card has ([several users of one card](models/accelerator-card.md#several-users-of-one-card)). The host then has three parts, and card 2, `SHARED`, works for all of them:

```mermaid
flowchart LR
    subgraph hostg["the host"]
        direction TB
        fm["🧵 sp.FabricManager<br/>keeps the cards:<br/>their control channels"]
        spam["spam: the split model,<br/>one data channel of each card"]
        eggs["eggs: the whole model,<br/>one data channel of card2"]
    end
    subgraph cards["the cards"]
        direction TB
        c0["card"]
        c1["card1"]
        c2["card2"]
        c3["card3"]
    end
    fm --> c0 & c1 & c2 & c3
    spam ==> c0 & c1 & c2 & c3
    eggs --> c2
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class c0,c1,c2,c3 link
```

How to read it: an arrow is a channel of a card, and whose it is. The thick ones are the user whose programs cross the scale-up link, and `card2` is the one card with an arrow from each of the three.

- **Both are answered**, with the same tokens. For each token eggs's run on card 2 is started, then spam's on all four, and only then is either waited for. A card has one tensor engine unless it is given more, so card 2 does the two runs one after the other, and spam's other three cards wait at their next all-reduce meanwhile: eggs costs spam time, and nothing else.
- ⚠️ **One of them can have a program that other cards reach.** A card's scale-up port has one window, for one program at a time, and every program of a group of two cards or more exports into it. So if eggs loads a program of the split model on card 2 while spam's is there, the card refuses it, and the runtime's `sp.AcceleratorError` says that the card has one export window and another program has it. eggs waits until spam's is unloaded, or takes other cards. A program that exports nothing, as the whole model on one card does not, is never refused for it.
- **The fabric manager has let nothing go.** It has each card's control channel all along, so it can ask a card who it is, and give it its ID again, while both users are at work.

`transformer.answer`, `load_together`, `run_together` and the rest take a user's channels where they take the cards.

To see it: `PYTHONPATH=python uv run python examples/blade_show.py --two-users`, which 🧪 [the channels lab](labs/channels.md#6-a-blade-its-fabric-manager-and-two-users) walks through.

### An engine for each of them

A card may have several [engines](models/card-engines.md), and then its users need not take turns: `blade(..., channels=2, engines=2)` gives every card two. spam activates its four programs (`activate_together`) and eggs its one, which sets an engine of each card they are on aside for them. Card 2 then has none idle, and the others one each.

The host shows what that buys with a run that waits. It starts spam's run on cards 1, 2 and 3, and not on card 0, which the others wait for, each of them or through the card before it: so spam's run holds an engine of card 2 and gets nowhere. Meanwhile eggs asks card 2 for its whole answer, a token at a time, and has it. Only then does the host start spam's run on card 0, and spam is answered too.

- **On cards with one engine eggs would wait for spam**: there would be none to set aside for each, and a run of eggs's would be behind spam's in card 2's queue, however long that took. `tests/python/test_blade.py` starts the same runs with nothing activated, on cards of one engine and of two, and finds eggs's waiting on the one and answered on the other.
- **The fabric manager goes on with its own work meanwhile**: while spam waits it has card 2 say who it is, and reads from the switch that card 0 has sent nothing yet.
- **eggs can be on more cards than one.** With `instances=3` it has the whole model on cards 2, 3 and 0, each an instance with an engine of its own, and each answers while spam waits (`socpuppet.workloads.Instances`).
- **A third user finds card 2 full.** With `channels=3` and `instances=2` another, ham, asks card 2 for an engine once spam has been answered. Both are activations' already, so the card refuses it, and the runtime raises `sp.NoEngine`. Nothing in the library waits for an engine or takes one from anybody: that is for whoever runs the server to decide, and this host has eggs leave card 2. eggs closes its channel there, which gives its engine back, ham is answered, and eggs goes on with the instances it has left. With `engines=3` nobody has to leave.
- 🚧 **Several engines do not make room for a second spam.** A card's scale-up port still has its one export window, so one program that other cards reach fits on a card, however many engines are idle. The workload beside it has to be one that keeps to its own card, as eggs does. A group of one card does too: its `sp.Communicator` exports nothing. Two split models on the same cards would take a window for each program: more of them in the [port](models/scale-up-port.md), and a program's exports placed in the one it is given.

To see it: `PYTHONPATH=python uv run python examples/blade_show.py --two-users --engines 2`, and with `--scenario "card reset mid-job"` what a fault costs each of them. 🧪 [The channels lab](labs/channels.md#an-engine-for-each-of-them) reads both. The same two workloads as PyTorch has them are in [the backend's page](torch-backend.md#beside-another-model), and what vLLM does on such cards in [its plugin's](vllm-plugin.md#an-engine-of-its-own).

## When things go wrong

`blade(..., scenario=...)` has something go wrong, and the host's software mend it: five scenarios, each a short sketch with a small cast. Three hosts play them, with the same steps (`socpuppet.blade_scenarios`): the blade's scripted host in the simulation, [this machine's Python](#-from-this-machines-python), and 🐧 [Linux in a QEMU guest](#-with-linux-as-the-host). The host's own script plays the part that goes wrong, as a person at the blade's console would, and says so with `fault`; then the host's software, which is told nothing, says what it `saw` and what it `did`, and the cards answer the prompt again with numpy's tokens.

| Scenario | What goes wrong | How the host's software finds out | What is loaded again |
|---|---|---|---|
| [`"link down"`](#link-down-mid-job) | The switch holds card 2's port down, once the runs of cards 0, 1 and 2 have started. | Every card's run ends, `LINK_DOWN` or `ABORTED`. | Every card's program. |
| [`"card reset"`](#a-card-reset-between-jobs) | Card 2 is reset through its own register, between two jobs. | The runtime refuses to start the next run: card 2's handle is stale. | Card 2's program alone. |
| [`"card reset mid-job"`](#a-card-reset-mid-job) | Card 2 is reset through its own register, once the runs of cards 0, 1 and 2 have started. | Card 2's run is lost (`sp.CardWasReset`), and the others fail or are aborted. | Every card's program. |
| [`"route to nobody"`](#a-route-to-nobody) | Card 2's program names an accelerator ID with no route. | Card 2's run ends `NO_ROUTE`, and the others are aborted. | Every card's program, the right ones. |
| [`"late card"`](#a-late-card) | Card 3's link is not in as the fabric comes up. | The fabric manager leaves card 3 out, and later sees its link change. | Nothing, to mend it: the three keep their programs while card 3 is brought in. Only then is the model loaded for four. |

The three that fail in the middle of a job (a link down, a card reset mid-job, a route to nobody) are mended the same way, 🎓 which is NCCL's and NVIDIA's Fabric Manager's way in miniature: abort the communicator, mend the fabric, make the communicators again. (With a route to nobody the fabric is whole, so its `mend` finds nothing to do; the fault is in a program, and loading the right ones is the mend.) A card reset between jobs aborts nothing, and a late card is no failure at all.

```mermaid
flowchart LR
    fail(["a card's run fails,<br/>or its card is reset"]) --> abort["the runtime aborts<br/>the other cards' runs<br/>sp.CollectiveError"]
    abort --> mend["the fabric manager mends:<br/>fabric.mend_until_whole()"]
    mend --> load["the host loads the programs again:<br/>an aborted collective leaves<br/>its flags half counted"]
    load --> again(["the cards answer the prompt:<br/>numpy's tokens"])
```

How to read it: three pieces of the host's software take a turn each. The **runtime** (`sp.Card`, and `finish_together` over it) knows how runs ended; the **fabric manager** knows the links, the IDs and the routes; and the host's own script, the only one that knows what the programs are for, loads them again.

**With a second user of the cards**, in the first three scenarios, the host shows what a fault costs a neighbour. `blade(..., scenario="card reset mid-job", channels=2, engines=2, instances=2)` puts [eggs](#an-engine-for-each-of-them), the whole model, on cards 2 and 3 beside spam's split one, each user with a channel and an engine of its own on every card it is on (`beside=` of `socpuppet.blade_scenarios.play`):

| Scenario | What spam loses | What eggs loses |
|---|---|---|
| `"link down"` | Its runs. | Nothing: its model needs no link, so it answers on both cards while card 2's is down. |
| `"card reset"` | Card 2's program, and its channel and engine there. | Its instance on card 2, the same way. The one on card 3 goes on answering. |
| `"card reset mid-job"` | Its runs, and what it had on card 2. | The same instance, and no more. |

💡 A reset is the whole card's: it ends every user's channel, whoever asked for it, and nobody's comes back with the card. So once the fabric manager has mended the fabric each user opens another channel of card 2, loads its program there and activates it. The host says `saw card 2's other user lose its channel, …` and `did start card 2's other user again`, and eggs's answers are on the `beside …` lines, before the mend and after.

### With a cache, a fault costs the cache

Without a cache a card holds nothing between runs, so the cards answer again from the top and nobody can tell. With `cache=True` they hold the request's keys and values, and the scenarios are played harder: the fault comes **part way through a request**, after four of its eight tokens. The tests hold three of the five so: `"link down"`, `"card reset"` and `"card reset mid-job"`.

```mermaid
flowchart TB
    before(["the cards have answered<br/>with 4 tokens of 8"]) --> fail["a fault:<br/>a link down, or a card reset"]
    fail --> mend["the runs are aborted,<br/>the fabric mended,<br/>the programs loaded again"]
    mend --> lost{{"the caches are gone<br/>with the programs"}}
    lost --> again["the host runs the 25 tokens<br/>before the last through<br/>the cards again"]
    again --> rest(["the cards answer with<br/>the other 4 tokens"])
    classDef kept fill:#fde68a,stroke:#b45309,color:#000
    class lost kept
```

How to read it: top to bottom, the first three boxes are the scenarios as they were. The yellow box and the one beneath it are new: running the last token again would attend to rows that are not there, so the host puts the rows back first.

- **The host has the tokens**, the prompt's 22 and the 4 answered, and nothing else is needed: it runs the first 25 through the cards again, from position 0, and then carries on with the 26th, whose logits say the fifth token of the answer (`blade_scenarios.take_up_again`). It says `did run 25 tokens through the cards again, for their caches`.
- **What it costs** is those 25 runs, each a run the cards had done once already: on the blade a card sends 24 writes a run, so 25 × 24 = 600 writes and 79,200 bytes from each card that a request with no fault never sends. The answer is the same eight tokens.
- **`"card reset"` is the telling one.** With a cache the reset comes between two tokens of one request. No run was cut short and only card 2's program is loaded again, as before, and still the request cannot go on: card 2's cache went with its program. 🎓 And one card's cache cannot be put back alone. Split layer by layer, what a layer is given is the sum of every card's part of the layer before, so all four cards run all 25 tokens again, and the three that lost nothing write the same rows over.
- 💡 **A wrong answer is the risk a cache brings.** A host that loaded the program again and ran only the next token would get logits, from a cache with nothing in it, and no error. Here the runtime's stale handle is what says the card was reset, and the host's own rule, that a program loaded again has lost its cache, is what makes it run the tokens again.

```bash
uv run pytest tests/python/test_blade.py -k WithACache
```

### Link down, mid-job

The switch holds card 2's port down in the middle of the job: the runs of cards 0, 1 and 2 have started and wait for card 3's part, and card 3's is started after. The fault is a write to the switch's register, not the fabric manager's own hold, which `mend` would leave down ([why](models/scale-up-link.md#what-else-the-manager-does-about-change)).

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant f as the fault
    participant rt as 🧵 the runtime
    participant fm as 🧵 sp.FabricManager
    participant sw as 🎭 the switch
    participant c2 as card 2
    participant co as cards 0, 1 and 3
    rt->>c2: EXECUTE
    rt->>co: EXECUTE on cards 0 and 1
    f->>sw: PORT_CONTROL[2] = DOWN
    sw-)c2: your link is down
    Note over c2: its firmware stops its engine
    rt->>co: EXECUTE on card 3
    c2-->>rt: LINK_DOWN
    Note left of co: a step that sends to card 2<br/>is refused: LINK_DOWN
    rt->>co: ABORT, for those still waiting
    co-->>rt: LINK_DOWN or ABORTED
    Note over rt: sp.CollectiveError, with how each run ended
    fm->>sw: mend: port 2 is down → READY = 0, no route for 0x3C
    fm->>sw: reset port 2: hold it down, let it up
    sw-)c2: port 2 is let up
    c2->>sw: its port trains the link again, by itself
    fm->>sw: ROUTE 0x3C → port 2 · READY = 1
    rt->>c2: UNLOAD, LOAD
    rt->>co: UNLOAD, LOAD
    Note over rt,co: the four answer the prompt
```

How to read it: card 2 kept its ID, since only its link went down, so the manager gives it no ID again and only routes to it. Which card says `LINK_DOWN` and which `ABORTED` depends on where each run was at the moment the link went down. Card 2's own ends `LINK_DOWN` if its firmware sees the link go before its engine has stopped, though the host has asked for an abort by then ([several reasons at once](models/card-engines.md#when-a-run-is-stopped-or-a-user-leaves)). 🎭 The stand-in for the firmware looks less often than Zephyr does, so there card 2 may still say `ABORTED`.

### A card reset, between jobs

Card 2 is reset through its own register, behind the runtime's back, after the blade has answered once.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant f as the fault
    participant rt as 🧵 the runtime
    participant fm as 🧵 sp.FabricManager
    participant sw as 🎭 the switch
    participant c2 as card 2
    f->>c2: RESET, a write to its register
    Note left of c2: forgets its programs and its ID,<br/>its link goes down,<br/>its firmware starts again
    c2->>sw: its firmware trains the link again
    rt->>c2: start_together: is the card still enabled?
    c2-->>rt: no
    Note over rt: sp.StaleHandle: no run is started on any card
    fm->>sw: mend: port 2 went down and came up again → READY = 0, no route for 0x3C
    fm->>c2: ASSIGN_ID 0x3C
    fm->>sw: ROUTE 0x3C → port 2 · READY = 1
    rt->>c2: LOAD card 2's program
    Note over rt,c2: the four answer the prompt, the other three with the programs they kept
```

How to read it: nothing was running, so nothing is aborted, and only the card that was reset has anything to load. The runtime notices as it starts the next run, because the card is no longer enabled. 💡 If the manager looks before card 2's firmware has trained the link again, it sees the link still down and resets the port as well, which does no harm: the report then says `did reset port 2, and its link trained again`.

### A card reset, mid-job

Card 2 is reset through its own register while the four are in the middle of a collective: as in the link's scenario, card 3's run, which the others wait for, starts after the fault.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant f as the fault
    participant rt as 🧵 the runtime
    participant fm as 🧵 sp.FabricManager
    participant sw as 🎭 the switch
    participant c2 as card 2
    participant co as cards 0, 1 and 3
    rt->>c2: EXECUTE
    rt->>co: EXECUTE on cards 0 and 1
    f->>c2: RESET, a write to its register
    Note over c2: it has forgotten its run, and will never answer
    rt->>co: EXECUTE on card 3
    Note left of co: each waits for<br/>card 2's part
    loop every 10 ms of simulated time, while it waits
        rt->>c2: is the card still enabled?
    end
    Note over rt: no: card 2's run is lost, sp.CardWasReset
    rt->>co: ABORT
    co-->>rt: ABORTED
    Note over rt: sp.CollectiveError, with how each run ended
    fm->>c2: mend: ASSIGN_ID 0x3C, once port 2 has said its link went down
    fm->>sw: ROUTE 0x3C → port 2 · READY = 1
    rt->>c2: LOAD
    rt->>co: UNLOAD, LOAD
    Note over rt,co: the four answer the prompt
```

How to read it: a reset card says nothing, and nor do the cards waiting for it, so no interrupt need ever come. The runtime finds out because it never waits for an interrupt longer than 10 ms of simulated time before it looks at the cards again ([a reset](models/accelerator-card.md#a-reset)). 💡 A card that sends to card 2 at that moment hears sooner: its run ends `LINK_DOWN` while card 2's link is down, or `OUTSIDE_WINDOW` once the link is back, since the card has no program loaded for the write to land in.

### A route to nobody

Card 2's program names the accelerator ID `0x3FF` for card 3, and no route leads there.

```mermaid
sequenceDiagram
    participant rt as 🧵 the runtime
    participant sw as 🎭 the switch
    participant c2 as card 2
    participant co as cards 0, 1 and 3
    rt->>c2: LOAD the mistaken program, EXECUTE
    rt->>co: LOAD, EXECUTE
    c2->>sw: a write for ID 0x3FF
    sw-->>c2: refused: no route
    c2-->>rt: NO_ROUTE, at the step that sends there
    Note left of co: card 3 waits for a part<br/>that will never come
    rt->>co: ABORT
    co-->>rt: ABORTED
    Note right of rt: sp.CollectiveError,<br/>with how each run ended
    Note right of rt: the fabric is whole:<br/>mend finds nothing to do
    rt->>c2: UNLOAD, LOAD the right program
    rt->>co: UNLOAD, LOAD
    Note over rt,co: the four answer the prompt
```

How to read it: the fabric did nothing wrong here, the program did, so the fabric manager has nothing to mend. The status and the step tell the host where the mistake is.

### A late card

Card 3's link is not in as the fabric comes up.

```mermaid
sequenceDiagram
    participant f as the fault
    participant rt as 🧵 the runtime
    participant fm as 🧵 sp.FabricManager
    participant sw as 🎭 the switch
    participant c3 as card 3
    participant co as cards 0, 1 and 2
    f->>sw: PORT_CONTROL[3] = DOWN
    fm->>sw: bring_up(ids, degraded=True)
    Note over fm: card 3's link is not up in time: it is left out
    fm->>co: ASSIGN_ID to each
    fm->>sw: three routes · READY = 1
    rt->>co: LOAD, and all-reduce on three cards
    f->>sw: PORT_CONTROL[3] = 0
    sw-)c3: port 3 is let up
    c3->>sw: its port trains the link
    sw-)fm: an interrupt: a link has changed, and watch says yes
    fm->>c3: mend: ASSIGN_ID 0x4D
    fm->>sw: ROUTE 0x4D → port 3
    rt->>co: all-reduce again, with the programs they kept
    rt->>c3: LOAD
    rt->>co: UNLOAD, LOAD
    Note over rt,co: the four answer the prompt
```

How to read it: the fabric is ready with three cards, and stays ready while the fourth is brought in, so the three's programs are not disturbed. They are loaded again at the end only because the four-card model is a different program from the three-card sum.

What the host said goes into the test report, so a reader sees the mending line by line:

```text
🧦 the blade, tensor parallel, link down, on 1 core, cards on Zephyr: …
   fault: the switch holds port 2 down, mid-job
   saw card 0's run ended LINK_DOWN at step 10
   saw card 1's run ended LINK_DOWN at step 10
   saw card 2's run ended LINK_DOWN at step 8
   saw card 3's run ended ABORTED at step 0
   saw card 2's link go down, on port 2
   did mark the fabric not ready
   did take card 2 out of the fabric
   did reset port 2, and its link trained again
   did route ID 0x3c to port 2
   did mark the fabric ready
   did load every card's program again
   tokens em?kkkkk
```

- 💡 **No run is over when a mid-job fault comes**, on any host: the last card's run, which the other three wait for, is started after it. Where each run is by then does depend on the moment, so in the simulation `"link down"` and `"card reset mid-job"` run in one process, under one SystemC kernel, where it is the same every time; which card says `LINK_DOWN` and which `ABORTED`, and at which step, may differ elsewhere. The other three scenarios do not depend on the moment, and run placed onto five cores as well.
- ⚠️ **A Zephyr card that is reset has to boot again**: from its own flash, `card_rom="…/rom_rv32.elf"` ([why](models/accelerator-card.md#a-reset)), or [from its host](#cards-that-boot-from-the-host).

### Cards that boot from the host

A card can be made with no flash, the memory that keeps its firmware with the power off. Its host then hands it its programs, at the start and after every reset ([how a card boots so](models/accelerator-card.md#a-boot-from-the-host), and 🧪 [a lab with one such card](labs/card-boot.md)). Ask for a blade of them with `boots_from_host=True`:

```python
run = sp.run_on_cores(
    blade, cores=1, split="tensor parallel", scenario="card reset", boots_from_host=True,
    until=lambda transcript: any(line.text == "done" for line in transcript.lines),
)
```

That is on 🎭 the stand-in for the cards' firmware. With `card_image="…/accelerator_socpuppet_accelerator.elf"` too, the host hands that image to cards with real CPUs, and the board finds the ROM's program and the loader beside it. The blade does what it did, with one thing more for the fabric manager to do: such a card waits in its ROM after a reset, and its link stays down until somebody boots it. So `mend` boots it once it has taken it out of the fabric, and says `did boot card 2 again, from its host`. It does the same for a card whose CPU has started again by itself, bitten by its watchdog, though that card's link never went down.

⚠️ **A card may refuse to boot**, because the host's file is damaged or not there, say. Then the blade goes on without it:

- **The other cards are mended first.** The manager leaves the card out and marks the fabric ready, so a program that uses the other three alone can run. `mend` returns a `CardDidNotBoot` for it, whose line starts `saw card 2 not boot, and left it out:`.
- **Whoever wants all four is told.** `mend_until_whole` raises `sp.CardsDidNotBoot` once the others are mended. Its `errors` has each card's own error by the card's number, with the `boot_log` of what the card said, and its message has both. `events` is what the manager saw and did meanwhile.
- **A card that refuses at the very start** is no fault to mend: `bring_up_the_cards`, or `connect_to_the_blade`, raises the card's own error, such as `sp.CardBootRefused`. Its `card` is the card's number, and its message starts with it: `Card 2: The accelerator card refused the firmware …`.
- **Each `mend` tries the card again.** Give the host's driver a function for its images, such as `socpuppet.accelerator_boot.images_in(directory)`, which reads the files at each boot: mend the file, mend the fabric, and the card is back.

🎓 A real server does much the same. A fabric manager can be told to run *degraded*, without an accelerator whose links are down. The accelerator is taken out of service, the cluster's scheduler sends jobs that need the whole server elsewhere, and a person looks at why. 🚧 The blade has no scheduler: a job written for four cards is not split afresh for three, and its host's script ends with the error.

🧪 `examples/blade_boot.py` plays all of it, and [the lab](labs/blade.md#7-cards-that-boot-from-the-host) walks through it.

### 🐧 With Linux as the host

The same five run in a QEMU guest, where Linux is the cards' host: `tools/guest/mend_the_blade.py` carries out the same steps, the cards reached through [their kernel driver](models/card-linux-driver.md) and the switch's registers through sysfs. 🎓 **sysfs** is the files under `/sys` in which Linux shows a program its devices; a PCI device's `resource0` there is its registers, which a program may map into its own memory and write. What is new is that the fault has Linux's kernel to get around, and that the kernel has something to say about it.

```mermaid
flowchart TB
    subgraph user["a program in the guest"]
        direction TB
        fault["the fault:<br/>Faults"]
        rt["🧵 the runtime:<br/>sp.Card × 4"]
        fm["🧵 sp.FabricManager"]
        fm --> rt
    end
    subgraph kernel["🐧 the kernel"]
        direction TB
        drv["socpuppet_accel<br/>/dev/accel/accel2"]
        sysfs["the PCI core's sysfs:<br/>…/resource0"]
    end
    rt -- "ioctl" --> drv
    fault -. "maps the registers" .-> sysfs
    fm -- "maps the registers" --> sysfs
    drv --> card["card 2"]
    sysfs -. "RESET" .-> card
    sysfs -. "PORT_CONTROL[2] = DOWN" .-> sw["🎭 the switch"]
    sysfs --> sw
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class sw standin
```

How to read it: the solid arrows are the software doing its work, and the dotted ones are the fault. The fabric manager reaches the cards through the runtime, to give each its ID, and the switch through sysfs. A reset goes from the program to card 2 through sysfs too, the box on the right, and not through the driver on the left: so neither the driver nor the runtime is told, as neither is when a real card crashes. The switch's driver, which the picture leaves out, has only the switch's interrupt.

| Scenario | How it is made from Linux | What Linux adds to the story |
|---|---|---|
| `"link down"` | A write to the switch's `PORT_CONTROL`, through sysfs | The driver knows nothing of the link: each run's response comes back through it as any does, and says `LINK_DOWN` in its own status. No `errno` is involved |
| `"card reset"` | A write to the card's `RESET`, through sysfs | The driver's `STATE` ioctl says the card is no longer enabled, which is how the runtime knows the handle is stale. `ENABLE` sets the card's rings up again |
| `"card reset mid-job"` | The same, with runs going | The run's buffers stay allocated until the card is enabled again, in case the card still writes to them. A program that asks the driver for the lost response gets [`EIO`, or nothing](models/card-linux-driver.md#a-card-reset-behind-its-back) |
| `"route to nobody"` | A wrong ID in the program, as on any host | Nothing: the driver checks a request's buffers, not what a program for the card says |
| `"late card"` | The switch holds the port down before `bring_up`, through sysfs | The driver binds the card and enables it all the same: a card is on PCIe whether or not its scale-up link is up |

💡 The fabric manager learns that a link changed as on the other hosts: it [waits for the switch's interrupt](models/scale-up-link.md#waiting-for-a-change-fabricwatch). Here the interrupt is the kernel's to take, since sysfs gives a program the switch's registers and not that, so the switch has a driver of its own, which [takes it and wakes the manager](models/card-linux-driver.md#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs).

**Cards with no flash** are booted by [their driver](models/card-linux-driver.md#a-card-that-boots-from-its-host), from two files in the guest's `/lib/firmware`, and everything [said of them above](#cards-that-boot-from-the-host) holds. The driver is not told of a reset, so the fabric manager asks it to boot the card, by enabling it. `tools/guest/lose_a_cards_firmware.py` has a card reset, and then another reset with the firmware's file damaged. The manager's line for the first, and then the kernel's and the program's for the second:

```text
guest: blade: did boot card 2 again, from its host
...
socpuppet_accel 0000:00:03.0: cannot boot the card: it refused its firmware, socpuppet/accelerator_firmware.img: BAD_CRC
guest: no flash: card 2 left out: CardBootRefused: firmware BAD_CRC
guest: no flash: card 2's last words: loader: accelerator_socpuppet_accelerato: bad CRC: its header says 0xcb335cc4, and its bytes come to 0xbc346c52
guest: no flash: without it: 0 of 6 pairs do not reach
guest: no flash: with its file mended: 0 of 12 pairs do not reach
```

A *pair* is one card and another whose memory it writes and reads: the three cards left have 6, and all four have 12. In Python the board is `guest_accelerator(cards=4, scale_up=True, boot=from_host)`, with `from_host` from `socpuppet.boards.boot`.

`tests/python/test_qemu_guest.py` boots a guest for each scenario, with the cards on 🎭 the stand-in and on Zephyr, and every one ends with numpy's tokens, and `tests/python/test_qemu_guest_boots_cards.py` one for the cards with no flash. ⚠️ Linux lets a program map the registers of a card that a driver has only if the kernel was built without `CONFIG_IO_STRICT_DEVMEM`, as the guest's is.

vLLM comes through a link down and a card's reset, each between two requests and in the middle of one, in the guest and from this machine's Python ([how](vllm-plugin.md#when-a-card-or-a-link-fails)).

## Run it

```python
import socpuppet as sp
from socpuppet.boards.blade import blade

run = sp.run_on_cores(
    blade, cores=5, split="tensor parallel",
    until=lambda transcript: any(line.text == "done" for line in transcript.lines),
)
for line in run.transcript.lines:
    print(line.text)
```

- **`split`** is `"tensor parallel"` or `"pipeline parallel"`.
- **`cache=True`** has the cards keep a [key-value cache](#the-key-value-cache): a run a token.
- **`held_down=n`** holds the switch's port n down before the fabric comes up, to see [the fabric manager refuse](#the-fabric-and-its-refusals), and **`scenario="…"`** has [something go wrong](#when-things-go-wrong) for the host to mend.
- **`card_image="…/accelerator_socpuppet_accelerator.elf"`** runs the Zephyr firmware on the cards instead of 🎭 the stand-in.
- **`channels=2`** gives each card two data channels, and the host [two users](#two-users-of-one-card) at once, whose second is answered on a line of its own, `beside card 2's other user: em?kkkkk`. A line before it, `in use …`, says which data channels of each card are enabled. With a `scenario` the cards have the channels, and the host is one program still, except in [the first three](#when-things-go-wrong) with `engines=2` too.
- **`engines=2`** gives each card two engines, and each user [an engine of its own](#an-engine-for-each-of-them) on every card it is on; with `channels=2` too, `beside …` then comes before `tokens …`. `engines idle: …` says how many of each card's are left. With those two, **`instances=n`** puts the second user's model on n of the cards, a `beside …` line for each, and `channels=3` brings a third user: `refused …` and `did …` say how it came by an engine, and `then …` what it and the second are answered with. `engines idle again: …` comes once all have gone. With a `scenario` nothing is activated, unless there are two channels too: then [the first three](#when-things-go-wrong) have the second user in them.
- **`errors=True`** has each card [report its errors](models/card-errors.md) to the host, and save a [crash dump](models/card-crashes.md) of a workload that crashes. With **`telemetry=True`** besides, each has [sensors](models/card-telemetry.md), and says how hot it is.
- **`script=…`**, in place of `split`, has the host do something of your own, [as on the grid](grid.md#run-it): steps that are given the cards, the switch's fabric manager and the IDs to give. That is how to ask a card for what the last two give it.
- **`boots_from_host=True`** makes them [cards with no flash](#cards-that-boot-from-the-host), on either, which the host boots.
- **`cores`** is any budget, and says how many processes the six SoCs are shared out among ([the rule](placement.md#the-rule)):

```mermaid
flowchart TB
    subgraph one["cores=1 · one process, one SystemC kernel"]
        direction LR
        a1["host"] ~~~ a2["switch"] ~~~ a3["card"] ~~~ a4["card1"] ~~~ a5["card2"] ~~~ a6["card3"]
    end
    subgraph two["cores=2 · two processes"]
        direction LR
        subgraph t1["this process"]
            direction LR
            b1["host"] ~~~ b2["switch"] ~~~ b3["card"]
        end
        subgraph t2["a far process"]
            direction LR
            b4["card1"] ~~~ b5["card2"] ~~~ b6["card3"]
        end
        t1 ~~~ t2
    end
    subgraph five["cores=5 · five processes"]
        direction LR
        subgraph f1["this process"]
            direction LR
            c1["host"] ~~~ c2["switch"]
        end
        subgraph f2["a far process"]
            c3["card"]
        end
        subgraph f3["a far process"]
            c4["card1"]
        end
        subgraph f4["a far process"]
            c5["card2"]
        end
        subgraph f5["a far process"]
            c6["card3"]
        end
        f1 ~~~ f2 ~~~ f3 ~~~ f4 ~~~ f5
    end
    one ~~~ two ~~~ five
```

How to read it: the same six SoCs three times, grouped by the process each runs in. A link between two SoCs in one box is a direct connection; a link between two boxes is carried by a [process bridge](models/process-bridge.md). The tokens and the traffic on the link are the same in all three.

- **`other_machines=[sp.Machine(...)]`** puts the cards on another machine: with `cores=2` here and `cores=4` there, the host and the switch are here and a card is on each core there, every link crossing the network over SIL Kit, an open library for joining simulations over a network ([across machines](placement.md#across-machines)). The tokens are the same again.

The host says:

```text
refused This program reaches other cards across the scale-up link, and the fabric is not ready: …
tokens em?kkkkk
sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes
…
done
```

`tests/python/test_blade.py` runs both splits on one core, five and two, on the stand-in and on Zephyr, and checks each answer against numpy's, with [two users](#two-users-of-one-card) on card 2 too. Each run's wall time and what each card sent go into the test report, printed after the results:

```bash
uv run pytest tests/python/test_blade.py
```

### Reading the report

```text
🧦 the blade, tensor parallel, on 5 cores, cards on Zephyr: 0.70 s by the wall clock
   tokens em?kkkkk
   sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes
   …
```

- **The wall time** is the whole run's, from describing the board to the last process's end, on this machine as it was then. No test asserts on it: it says how this machine did, for a reader to compare placements.
- **What crossed the link** is the switch's count of what each card sent ([its counters](models/scale-up-switch.md)), the same at every placement. Split layer by layer, each card sends its part to three others after both blocks of four layers, for eight tokens: 8 × 4 × 2 × 3 = 192 writes of 4 KiB, and an atomic after each to say it has landed. As a pipeline, each card but the last sends its activations on once a token: 8 writes, and 8 atomics.
- 💡 So each card of the pipeline sends 24 times fewer bytes, and the layer-by-layer split keeps all four cards busy at once: the trade a real deployment weighs, with tensor parallelism inside a server, where the link is fast, and pipelines between servers.

With `cache=True` the report's first line says `with a cache`, and the link carries far less:

```text
🧦 the blade, tensor parallel, with a cache, on 1 core, cards on the stand-in: …
   tokens em?kkkkk
   sent card: 696 writes, 696 atomics, 0 reads, 91872 bytes
```

| What each card sends, split layer by layer | Without a cache | With a cache |
|---|---|---|
| A run of the programs | 24 writes of 4 KiB: 98,400 bytes | 24 writes of 128 bytes: 3,168 bytes |
| Runs for the first token of the answer | 1 | 22, one for each token of the prompt: 69,696 bytes |
| Runs for each token after it | 1: 98,400 bytes | 1: 3,168 bytes |
| The whole answer, 8 tokens | 8 runs, 192 writes, 787,200 bytes | 29 runs, 696 writes, 91,872 bytes |

How to read it: a write is one card's part of one block sent to one other card, and each has an atomic of 4 bytes after it, counted in the bytes. With a cache every token after the first costs the link a thirty-first of what it did, and the whole answer a little under an eighth: the prompt's tokens are a run each, where a real stack's prefill would take them in one. As a pipeline, each card but the last sends 29 writes and 3,828 bytes, where it sent 8 and 32,800.

## 🧵 From this machine's Python

The host's script is steps, and they need not run in the simulation. Here a plain Python process is the host, and the four cards and the switch are served to it from the simulation in a process of its own, by vfio-user, as they are to a QEMU guest ([how](models/vfio-user-host.md#a-program-of-this-machines-drives-the-cards)):

```mermaid
flowchart TB
    subgraph here["this process: plain Python, no simulator"]
        direction TB
        prog["the host's steps:<br/>🧵 sp.FabricManager, transformer.answer, play"]
        ush["🧵 UserSpaceHost<br/>carries each step out"]
        prog --> ush
    end
    subgraph sim["the simulation's process"]
        direction TB
        v["sp.VfioUserHost × 5<br/>one in front of each card, one in front of the switch"]
        cards["four accelerator cards"]
        sw["🎭 the scale-up switch"]
        v --> cards
        v --> sw
        cards <==> sw
    end
    ush -- "card0.sock … card3.sock, switch.sock:<br/>a register access is a message" --> v
    ush <-. "a memfd both map:<br/>the memory the cards' DMA reaches" .-> v
    v -. "an eventfd for each card and the switch:<br/>its interrupt" .-> ush
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class sw standin
    class cards link
```

How to read it: the top box is an ordinary Python program, and the bottom one is the simulator. Three things join them: sockets for register accesses, shared memory for the cards' rings and buffers (a memfd, which is memory with a file descriptor, so that two programs can map the same bytes), and an eventfd for each card's interrupt, and the switch's (a descriptor that one program writes to wake another). The scale-up link is wholly inside the bottom box, as it is wholly inside a real blade.

- **The same steps, another host.** The program finds the cards and the switch by who each says it is, brings the fabric up with the same `sp.FabricManager`, and has the cards answer with the same `transformer.answer`, every step carried out by `UserSpaceHost`.
- **What each step becomes**: a register access is a message on a socket, the cards' memory is a memfd they share, a wait is a sleep, and a wait for an interrupt is a select on every card's eventfd and the switch's at once, as the scripted host's is for any device's.
- **The test** is `tests/python/test_blade_from_this_machine.py`, which runs both splits, on the stand-in and on Zephyr, and checks each answer against numpy's, in a build with libvfio-user ([getting it](models/vfio-user-host.md#getting-it)).

Its report says the same tokens, and the same traffic on the link, as the blade's:

```text
🧦 the blade from this machine's Python, tensor parallel, cards on Zephyr: 0.76 s by the wall clock, tokens em?kkkkk
   card: 192 writes, 192 atomics, 0 reads, 787200 bytes
```

The five scenarios run from here too, all five on both firmwares, with the very steps the blade's scripted host carries out: `play(scenario, cards, fabric, faults, ids=..., split=..., say=...)` from `socpuppet.blade_scenarios`, where `Faults` writes the cards' and the switch's registers, behind the runtime's and the fabric manager's backs, and `say` keeps each line. Zephyr's cards are served booting from their ROMs (`serve_in_a_process(..., card_rom=...)`), as a card that is reset needs. Or serve [cards with no flash](#cards-that-boot-from-the-host), `serve_in_a_process(..., boots_from_host=True)`, and this process boots them: `connect_to_the_blade(..., images=scripted_images())`, or `images=real_images()` for cards served with a `card_image`.

💡 Here the cards' clocks run free of the host's, and the host is slow beside them, so where each run is when a fault comes is a matter of the moment. The tests assert only what is so whatever the moment (every run ended, the port reset, the ID given again, how the runs of a route to nobody end, numpy's tokens), and what the host said goes into the report:

```text
🧦 the blade from this machine's Python, card reset mid-job, cards on Zephyr: 1.54 s by the wall clock
   fault: card 2 is reset through its register, mid-job
   saw card 0's run ended ABORTED at step 16
   saw card 1's run ended ABORTED at step 16
   saw card 2's run was lost to a reset of its card
   saw card 3's run ended LINK_DOWN at step 12
   saw card 2's link go down and come up again, on port 2
   …
```

The cards take a PyTorch model too: `torch.compile` with socpuppet's backend turns the model into their programs, on one card or split across the four as here, and SmolLM2-135M, a real language model from the Hugging Face Hub, answers with the tokens PyTorch gives ([PyTorch on the cards](torch-backend.md)). And vLLM serves a model from the four, through a platform plugin of ours and vLLM's own Python API, its all-reduces carried out by these collectives ([vLLM on the cards](vllm-plugin.md)).

## Free, or in step

On more than one core each process runs *free* unless told otherwise, as fast as it can and on a clock of its own; *in step*, every process stops at the same simulated moments and waits for the others ([placement.md](placement.md#free-or-in-step)). Every run in `test_blade.py` is free-running: the test asks for the same tokens, not the same nanoseconds, and the tokens are the same whatever the clocks do, since each card waits for its peers' data before it reads it. In step is for a run that must repeat line for line, a trace of the link compared with the last run's say. Across machines the blade runs both ways (`test_across_machines.py`, `test_on_two_machines.py`), and in step its host says the same lines at the same simulated times on two machines as on six processes of one.

## Floating point

The cards work in 32-bit floats, and adding floats in another order gives other last bits. So:

- **The pipeline is one card, to the last bit.** Each card carries out the very steps one card alone would for its layers, in the same order, so the last card's logits are one card's.
- **Every card of the layer-by-layer split agrees with every other to the last bit**, because every all-reduce adds the four parts in rank order on every card.
- **The layer-by-layer split, one card and numpy agree within a tolerance**, not to the bit: one card's multiply over 32 numbers adds them in another order than four cards' parts of 8 added up afterwards, and numpy works attention out in another order again. They differ by about 10⁻⁶. The tests compare tokens, and the split's logits with numpy's within a relative 10⁻⁴; the model's seed leaves at least 0.07 between the likeliest token and the next at every step, far more than the last bits move.

## What it leaves out

- ⚠️ **A wait has no timeout of its own.** A card's engine waits for its peers' flags for as long as they take. It is stopped by its firmware when the card's link goes down, or when the host aborts the run: nothing on the blade gives up after a while, so nothing depends on how far each card's clock has run ahead of the others'.
- **One request at a time**, with no micro-batches; and of a [key-value cache](#the-key-value-cache), one request's, with no prefill and no pages. [vLLM's plugin](vllm-plugin.md#the-key-value-cache) has all three, for vLLM's model.
- **On this page the blade's host is a script**, in the simulation or in a plain process of this machine's. The other hosts have pages of their own, and run the same transformer, runtime and collectives:
  - vLLM's workers, in this machine's Python: [vLLM on the cards](vllm-plugin.md).
  - 🐧 Linux in a QEMU guest, through the card's driver: it brings the fabric up, has the four cards answer the prompt, split both ways, and mends the five scenarios ([the card's Linux driver](models/card-linux-driver.md), [the guest's test](models/vfio-user-host.md#what-it-does)). vLLM on Linux in that guest serves a model from the four ([vLLM on Linux, driving the blade](vllm-in-the-guest.md)).
  - 🐧 Linux on the simulated RISC-V host, in one kernel with the cards' firmware: the driver, the fabric, and the prompt answered both ways ([how](models/card-linux-driver.md#on-the-simulated-risc-v-host)).
- **Time on the link.** An access crosses at once, as the [scale-up link](models/scale-up-link.md#what-it-leaves-out) does.
