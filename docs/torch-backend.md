# 🧵 PyTorch on the cards

This page is socpuppet's backend for `torch.compile`: how a PyTorch model becomes a program for the [accelerator cards](models/accelerator-card.md), how to run one on a card or split across four, how near its answers come to PyTorch's own, and what it leaves out.

🎓 **The real thing.** A vendor's AI accelerator comes with a compiler and a runtime under PyTorch. IBM's Spyre, a PCIe inference card, is the nearest in kind: its vLLM plugin compiles the model once, at warm-up, through a `torch.compile` backend, for fixed shapes, into a program the card keeps with the weights, and then talks to the card once a step ([the software spike](history/blade-software-spike.md), shape B). `socpuppet.torch_backend` is 🎭 a stand-in for that compiler and runtime, a simplified one: the same shape, with the [tensor engine](models/tensor-engine.md)'s operations as its instruction set, and nothing of any vendor's but the idea.

⚠️ PyTorch is not one of socpuppet's own dependencies: `uv sync --group pytorch` brings it, with transformers and what fetches a model from the Hugging Face Hub ([setup](setup.md#9-pytorch-optional)).

## Run it

The cards are served from a process of their own, and this process is their host, a vfio-user client, as on [the blade](blade.md#-from-this-machines-python). It needs a build with libvfio-user ([getting it](models/vfio-user-host.md#getting-it)):

```python
import tempfile

import torch

from socpuppet import llama
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.torch_backend import CardBackend
from socpuppet.vfio_user import connect_to_the_blade

model = llama.tiny()  # a Llama of SmolLM2's shape, small, weights from a seed
with (
    tempfile.TemporaryDirectory(prefix="sp-") as directory,
    serve_in_a_process(directory, cards=1, scale_up=True) as served,
    connect_to_the_blade(served.sockets, memory_per_card=4 << 20) as blade,
    torch.no_grad(),
):
    backend = CardBackend(blade.host, blade.cards[0])
    compiled = torch.compile(model, backend=backend, dynamic=False, fullgraph=True)
    prompt = llama.encode(llama.PROMPT)
    answer = llama.answer(lambda tokens: compiled(tokens).logits, prompt, 8)
print(answer)  # [118, 60, 23, 129, 174, 194, 101, 10], as PyTorch's own
```

The first call hands PyTorch's graph of the model to the backend, which lowers it to the card's steps and loads it, the weights as the program's constants: once. Each call after is one run on the card, the tokens in and the logits out. `llama.answer` asks for one token a call, greedily. `tests/python/test_torch_on_cards.py` runs it on 🎭 the stand-in for the cards' firmware and on their Zephyr firmware, for the tiny model and for SmolLM2-135M.

## From a model to steps

```mermaid
flowchart TB
    model(["a PyTorch model:<br/>an nn.Module"]) --> dynamo["Dynamo<br/>reads the model's Python"]
    dynamo -- "an FX graph,<br/>the weights among its inputs" --> aot["AOT Autograd<br/>breaks it down"]
    aot -- "core ATen operations<br/>(SmolLM2: 1569)" --> fold["socpuppet.lowering:<br/>fold what depends on no input"]
    fold -- "constants, and the<br/>operations that are left" --> rules["a rule for each operation<br/>mm → LINEAR · bmm → BATCH_MATMUL<br/>permute → REARRANGE · …"]
    rules -- "steps and constants" --> program["sp.Program"]
    program -- "LOAD, once" --> card(["the card"])
    classDef torch fill:#bfdbfe,stroke:#1d4ed8,color:#000
    classDef ours fill:#bbf7d0,stroke:#15803d,color:#000
    class dynamo,aot torch
    class fold,rules,program ours
```

How to read it: top to bottom, what the first call of the compiled model sets off. The blue boxes are PyTorch's own, and the green ones socpuppet's. Each arrow's label is what is handed on.

- **Dynamo**, `torch.compile`'s front, reads the model's Python and hands a backend a graph of it (an FX graph), with the weights among its inputs.
- **AOT Autograd** breaks the graph down into PyTorch's core ATen operations, about 180 of them, which every backend of PyTorch's own understands. SmolLM2's 30 layers come to 1569 of them.
- **Folding.** What depends on no input (the positions, the rotary tables, the causal mask, a weight's transpose) is worked out once, by PyTorch on this machine's CPU, and carried as a constant.
- **A rule for each operation** that is left turns it into a few of the engine's general operations: a view is the same bytes, `mm` against a weight is `LINEAR`, `bmm` is `BATCH_MATMUL`, a permute, a slice or a broadcast is `REARRANGE`, `cat` is `CONCATENATE`, `rsqrt`, `neg` and `sigmoid` are `UNARY`, and `add`, `mul`, `mean` and `_softmax` are what they say. A weight tied to another (SmolLM2's embedding is its output's too) is carried once.
- **A refusal** names the operation and what to do. Transformers' default attention, `sdpa`, is one operation the card has not, so the refusal says to load the model with `attn_implementation="eager"`, which spells attention out in multiplies and a softmax.

💡 The engine's operations are Python (`socpuppet.tensor_operations`), numbered in [its table](models/tensor-engine.md), and a new one is a function and a row there: the C++ engine reads the operands and hands them over, whatever the number.

The choice of AOT Autograd's graph over `torch.export` and ONNX was settled by a short experiment, `spikes/torch-lowering/`: all three capture SmolLM2 whole, and this one is what a `torch.compile` backend is handed, which is what vLLM's model runner calls ([vLLM on the cards](vllm-plugin.md)).

## Split across four cards

A model split across cards is a part for each card, each of which calls the collectives where it meets the others: four operations of socpuppet's own in the graph, `socpuppet.lowering.all_reduce`, `all_gather`, `send` and `receive`, which the lowering writes with [`sp.Communicator`](blade.md#the-collectives). 🎓 vLLM does the same: when its platform asks, it puts each all-reduce in the graph as one operation, `torch.ops.vllm.all_reduce`, for the backend to see.

```python
parts = [llama.tensor_parallel(model, rank=rank, ranks=4) for rank in range(4)]
group = CardGroup(blade.host, blade.cards, ids)  # the fabric is up, and these are its IDs
group.compile(parts, tokens)                     # each card's part, loaded
logits = group(tokens)[-1]                       # every card run together
```

Here `blade` is connected to four cards and the switch (the example above, with `cards=4`), `tokens` is the prompt, and the fabric is brought up before anything is compiled: `fabric = sp.FabricManager(blade.switch, blade.cards)`, then `blade.host.carry_out(fabric.bring_up(ids))` ([the whole of it](models/vfio-user-host.md#a-program-of-this-machines-drives-the-cards)).

```mermaid
flowchart TB
    model(["one model"]) --> split["llama.tensor_parallel(model, rank=n, ranks=4), or llama.pipeline_stage"]
    split --> p0["rank 0's part"]
    split --> p1["rank 1's part"]
    split --> p2["rank 2's part"]
    split --> p3["rank 3's part"]
    subgraph group["CardGroup: compile each part, then run the four together"]
        g0["card 0's<br/>program"]
        g1["card 1's<br/>program"]
        g2["card 2's<br/>program"]
        g3["card 3's<br/>program"]
        link{{"the scale-up link:<br/>all_reduce · all_gather · send · receive"}}
        g0 <==> link
        g1 <==> link
        g2 <==> link
        g3 <==> link
    end
    p0 --> g0
    p1 --> g1
    p2 --> g2
    p3 --> g3
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class g0,g1,g2,g3,link link
```

How to read it: the model is cut into a part for each card before anything is compiled, and each part is an ordinary PyTorch model that happens to call a collective where it needs the others. The thick lines are those collectives, on the scale-up link; the host reads the logits from the last card.

- **`llama.tensor_parallel`** shares every layer out, as [the blade's split layer by layer](blade.md#split-layer-by-layer) does: each card has some of the attention heads and some of the feed-forward block's units, and the cards all-reduce after each block (after attention's output projection and after the feed-forward block's down projection). 🎓 These Llamas have fewer key and value heads than query heads, each shared by several query heads (*grouped-query attention*), so a card takes whole key and value heads, each with the query heads that use it. ⚠️ SmolLM2 has 3 key and value heads, so among four cards the fourth has no heads, only feed-forward units, and adds zeros. vLLM would refuse to split it four ways.
- **`llama.pipeline_stage`** shares the layers out in order: the first card looks the tokens up, each card receives the activations from the card before and sends its own on, and the last works out the logits.
- **`CardGroup`** compiles each card's part in turn, then runs the four together. It refuses parts whose collectives would cut the cards' windows differently.

**On a grid**, the cards have no switch: each is joined to the cards of its row and of its column ([the grid](grid.md)). `CardGroup(host, cards, ids, columns=fabric.columns)` is told how many cards are in a row, and every all-reduce then [goes by rows and then columns](grid.md#how-the-chips-add-up), so that no card passes anything on for another. The tiny Llama split layer by layer across the sixteen cards of a 4 by 4 grid answers with PyTorch's tokens (`tests/python/test_torch_on_a_grid.py`). ⚠️ A pipeline's `send` to a card that is no neighbour is refused with `columns`: leave it out, and the cards between pass it on. 💡 Dynamo, `torch.compile`'s front, keeps what it compiled of one piece of code for 8 models unless it is told, and a group's parts are one model's code: `CardGroup` gives it room for one a card.

## Beside another model

A split model has a neighbour, often: a small one that one card holds whole. On cards with several [engines](models/card-engines.md) neither waits for the other. Each is a user with a data channel of every card it is on, and has its programs **activated**, which sets an engine aside for them:

```python
spam = [blade.host.carry_out(card.open_channel()) for card in blade.cards]
group = CardGroup(blade.host, spam, ids, activates=True)

eggs = blade.host.carry_out(blade.cards[2].open_channel())
backend = CardBackend(blade.host, eggs, activates=True)
```

The cards need the channels and the engines to give: `serve_in_a_process(directory, cards=4, scale_up=True, channels=2, engines=2)`.

- **It is off unless you ask.** A library that took engines unasked could keep them from a workload that needs them. Without it a program borrows an idle engine for each run, and waits its turn if there is none.
- **A backend that has no engine to take says so, and keeps nothing on the card.** Compiling fails with `sp.NoEngine`, which `torch.compile` wraps as it does whatever a backend raises: it is the `inner_exception` of its `BackendCompilerFailed`. A `CardGroup` raises the `NoEngine` itself, which names the card, and gives the other cards' engines back: it has an engine of every card or of none.
- **Nothing waits for one.** Whether to ask again is the workload's to decide: call the model, or compile the group, once a neighbour has gone (`unload` gives the engine back).
- ⚠️ **A new shape gives the engine back and asks for one again**, since it loads the program again, and a neighbour may be quicker. One more reason to warm the model up with every shape first.
- ⚠️ **One split model fits on a card**, however many engines it has: a card's port has [one window](models/card-engines.md) for the others to write to.

`tests/python/test_torch_beside_another.py` has a whole model answer while a split one's run waits on the same card, and `test_torch_on_cards.py` has two of the tiny Llama, one split and one whole, answer the prompt a token each in turn.

## When a card fails

A card contains a [crash](models/card-crashes.md), and [does no runs while it is too hot](models/card-telemetry.md). Neither is a reset, so the card's other users go on, and your model can too. The call that it happens to raises, and the next one is answered as if nothing had been:

```python
try:
    outputs = group(tokens)
except sp.CollectiveError as failed:
    print(failed)            # ... card 1's run ended CRASHED at step 7; card 2's run ended ABORTED at step 9 ...
    outputs = group(tokens)  # every card's program is loaded again first
```

- **The error says which card, and why.** For a split model it is `sp.CollectiveError`, whose `outcomes` has each card's own ending by rank, such as `sp.WorkloadCrashed` or `sp.CardTooHot`. For a whole model on one card, the call raises that error itself.
- **Every card's program is loaded again, not the failed card's alone.** 🎓 The cards add up by counting each other's parts, and the ones that did not fail have counted parts that never came. Run again as they are, they can answer with a wrong sum and no error ([what was seen](models/card-telemetry.md#a-model-split-over-several-cards)). 💡 It happens at the next call and not as the error is raised, so the programs keep their engines in between.
- ⚠️ **What the program kept is lost**, [a key-value cache](#a-key-value-cache) for one, as with any load. A sealed backend does not lose it behind your back: the next call raises a RuntimeError, until you call `load_again()` on it, or on each of `group.backends`.
- **An engine that is past mending is done without**, if the card has another. If it has none, the next call raises `sp.NoEngine`, which names the card. Or, where the cards report their errors, the card has [died of it](models/card-crashes.md), and the call raises `sp.ChannelLost`: once the card is reset, open another channel there and make the group again.
- **A hot card is not waited for.** Call again once it has cooled. Until then each call fails with the same error.

`tests/python/test_torch_outlives_a_fault.py` crashes an engine in the middle of an all-reduce, and has a card too hot, and holds the next answer to the bytes of the one before.

## How near PyTorch

The tokens are PyTorch's, every one: the tests compare them with what transformers' own greedy search gives on the CPU. The logits are not PyTorch's to the bit:

| Model | One card | Tensor parallel | Pipeline |
|---|---|---|---|
| the tiny Llama (logits about ±7) | within 2.5×10⁻⁵ | within 3×10⁻⁵ | within 2.5×10⁻⁵ |
| SmolLM2-135M (logits about ±30) | within 8×10⁻⁴ | within 7×10⁻⁴ | within 8×10⁻⁴ |

🎓 The card's arithmetic is numpy's, whose matrix multiplies are OpenBLAS's, and PyTorch's on the CPU are Intel's MKL: each adds a row's products in an order of its own, and floats added in another order differ in their last bits. `1/sqrt` and `x*x` agree to the bit; `exp`, and so the softmax and SiLU, differ in the last bit or two. The smallest gap between the likeliest token and the next in the tiny model's answer is 0.10, thousands of times what the bits move.

## Fixed shapes, weights on the card

- **A model is compiled for the shapes it is called with**, and each program's shapes are fixed: here a batch of one and a context of 32 tokens (`llama.CONTEXT`), which `llama.answer` pads its inputs to.
- **A call with other shapes compiles the model for them too, as another entry of the one program.** 🎓 An **entry** is one way into a card's program, with an input and an output of its own ([the card's page](models/accelerator-card.md#a-program-of-several-entries)); the entries share the weights, which the card still carries once, and what the model keeps from call to call. Each call then runs the entry of its shapes. It is how a real runtime serves a language model, which takes a prompt's tokens together and then one at a time.
- ⚠️ **A new shape loads the program again**, with the new entry, and what the program kept on the card starts again. So call the model once with every shape it will be given before the runs that matter: a warm-up, as vLLM's is. A `CardGroup` does the same on every card of its group, and runs the cards' entries for the shapes together.
- ⚠️ **Anything else PyTorch compiles for does the same.** 🎓 `torch.compile` compiles a model again whenever a call does not fit what it assumed when it compiled (its **guards**): other shapes, and also an attribute of the model that has changed, or one tensor given as two inputs. Each time is another entry and another load, and nothing says so. A program that keeps something it cannot lose is warmed up with every shape, and then its backend is sealed, `backend.seal()`: from then on, being asked to compile is an error that says why, and the program on the card stays as it is. [vLLM's worker](vllm-plugin.md) seals its own after its warm-up.
- ⚠️ **The first shape cuts the window.** A model split across cards has room in each card's window for what its first shape passes, so compile first the shape that passes the most, the longest; and a buffer that only some shapes write to is compiled first for one that writes to it. Either mistake is refused, and says which to compile first.
- **The weights stay on the card** from the first call: change the model's, and compile it again.
- **The host talks to a card once a token**: one run, the tokens in and the logits out.
- 💡 **Compiled as it is, a model works each token out from the whole context again**, the prompt and the tokens so far padded to 32, as [the blade's numpy model](blade.md#the-model) does without its cache. With [a key-value cache](#a-key-value-cache) the one shape is one token.

## A key-value cache

🎓 A **key-value cache** (KV cache) keeps the keys and values of the tokens seen so far, so each new token is one position's work ([what that means, on the blade's small model](blade.md#the-key-value-cache)). `llama.WithACache(model)` is a model that keeps one, and it compiles for a card as any other does:

```python
a_token_a_call = llama.WithACache(model)  # or of a card's part: WithACache(llama.tensor_parallel(...))
compiled = torch.compile(a_token_a_call, backend=backend, dynamic=False, fullgraph=True)
answer = llama.answer_from_a_cache(compiled, prompt, 8)  # PyTorch's own tokens
```

- **The cache is transformers' own**, `StaticCache`: tensors of a fixed size, a row for each of the context's 32 positions, written in place. It is the cache transformers has for compilers, and nothing of it is ours but where it lives.
- **It lives on the card.** In PyTorch's graph the cache's tensors are *buffers*: tensors that the model owns and the graph writes to. The lowering, the step that turns PyTorch's graph into a card's program, makes each a tensor of the program, in the card's memory. It starts as the buffer was when the model was compiled, all zeros, and stays from run to run. The host's copy of the buffers is never written.
- **Two kinds of write are lowered.** A `copy_` into a buffer is a `COPY` into that tensor, the last thing a run does. An `index_put`, how a position's keys and values go in, is a [`SCATTER`](models/tensor-engine.md#a-key-value-cache). ⚠️ A model that writes to one of its inputs is refused: an input is given afresh each run, and only a buffer is kept.
- **A call is one token and its position**, 8 bytes, and answers with that position's logits. `llama.answer_from_a_cache` calls it once for each token of the prompt, from position 0, and then once for each token of the answer but the last.
- **The caller says the position.** transformers' cache counts the tokens it has taken, in a counter of its own; `WithACache` sets the counter from the position it is given, each call. So a new request starts at position 0 with nothing to reset on the card, and a request can be taken up again from any position.
- **The rotary positions are a table.** transformers works a position's rotations out with a cosine and a sine of its number, which the card has no step for. A model of one shape knows every position it will be given, so `WithACache` works the 32 rows out once and a run looks its row up.
- ⚠️ **`backend.load_again()` loses the cache**, as a card's reset does: the caller runs the tokens so far through the cards again, `llama.answer_from_a_cache(compiled, so_far, 0)`, and then goes on from them, with `cached=len(so_far) - 1`.

The tiny Llama with a cache answers with PyTorch's tokens on one card, and its logits at each position of the prompt are within 1.7×10⁻⁵ of PyTorch's for the whole prompt (`tests/python/test_llama.py`, on 🎭 a card in numpy). Split layer by layer across the blade's four cards, each card keeps the cache of its own heads, and the four answer with PyTorch's tokens on 🎭 the stand-in for the cards' firmware and on Zephyr (`tests/python/test_torch_cache_on_the_blade.py`). Each part sent is one position's, 288 bytes where the whole context's is 9,216.

🚧 **Not built**: a pipeline's stages with a cache, a cache on the grid's sixteen cards and SmolLM2 with one have not been tried. 💡 [vLLM's plugin](vllm-plugin.md#the-key-value-cache) keeps a cache on the cards too, on the blade and on the grid, and it is not this one: vLLM calls its model without transformers' cache, and its attention is vLLM's own, so the plugin keeps the keys and values in buffers of its own, laid out in the blocks vLLM's scheduler hands out, which the same lowering leaves on the card. ⚠️ Every run copies each cache whole a few times (the `SCATTER`, the rearranging around it and the `COPY` back), since the engine writes a result whole; a real card writes one row.

## Big tensors

SmolLM2-135M's program is 538 MB on one card, its weights as 32-bit floats, and takes 640 MB of the card's memory with its scratch; split four ways, a card's is 100 to 230 MB. Its limits, found by running it:

- **The card's memory** is 16 MiB unless it is given more: `serve_in_a_process(memory_size=...)`. A card has at most 3 GiB.
- **The tensor engine takes an operand of up to 256 MiB.** SmolLM2's table of embeddings is 113 MB.
- **The host's shared memory holds the whole program**: a load copies it to the card in one DMA, from one buffer (`connect_to_the_blade(memory_per_card=...)`). The memory is a memfd the simulation maps, so the copy is no message on the socket, however big.

## SmolLM2-135M

[SmolLM2-135M](https://huggingface.co/HuggingFaceTB/SmolLM2-135M) is Hugging Face's, under the Apache License 2.0: a Llama of 135 million weights, 30 layers, 9 heads, the smallest model that is honestly a language model. `llama.fetch_smollm2` fetches it into `build/models/` the first time, at the revision pinned in `socpuppet.llama`, and `llama.smollm2` loads it as the cards take it. Its tokenizer runs on the host. Asked to carry on "The puppet show begins", it answers `.\n\nThe puppet show begins.`, on the CPU and on every arrangement of the cards.

⚠️ **These times are older than two changes that may have made such runs quicker**, as they made a QEMU guest's, and have not been measured again: the simulation now looks sooner at a socket that has just had something to say ([a register at a time](vllm-in-the-guest.md#a-register-at-a-time)), and each process the simulation starts keeps numpy to one thread ([why that matters](placement.md#does-it-pay)). Read them for which is larger, not for how large.

On this machine, a 24-core x86-64 with other work at low priority, its test took 28 s on the wall for eight tokens on one card, about 6 s of it compiling (Dynamo, AOT Autograd and the lowering, 4.5 s) and loading, and a token 0.3 to 2 s after; 25 s on a pipeline of four, and 49 s split layer by layer. A token split layer by layer sends 60 all-reduces across the link, 13 MB from each card; a pipeline's sends 74 KB from each card but the last.

## What it leaves out

- **Inference only**: no gradients, no training.
- **32-bit floats only.** SmolLM2's bf16 weights are made 32-bit when it is loaded.
- **One output**: the logits, with no hidden states beside them.
- **Shapes that change**: each shape a model is called with is compiled, and a card keeps 16 at most. PyTorch's Dynamo stops sooner, at 8 of one model, unless `torch._dynamo.config.recompile_limit` is raised, which `CardGroup` does itself. Nothing pads a call to a shape it has.
- **Of a [key-value cache](#a-key-value-cache)** compiled from transformers' own: one request's, and a token a run. 💡 [vLLM's plugin](vllm-plugin.md#the-key-value-cache), which lowers its step with this backend, has a prompt in one run and several requests' caches in the blocks vLLM hands out.
- **Time.** The cards' arithmetic takes no simulated time, so how long a token takes on the wall says nothing of a real card.
