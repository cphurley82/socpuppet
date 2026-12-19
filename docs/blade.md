# The blade 🧦

This page is the blade: a host and four AI accelerator cards that share a small transformer between them, how the model is split across the cards, the collectives that join the parts back up, and how to run it and read what it reports.

🎓 A **blade** is one server of an AI rack: a host CPU, a few accelerators beneath it on PCIe, and a switch that joins the accelerators' own fast link, the **scale-up link**, so that one card reads and writes another's memory without the host in the way. NVIDIA's HGX boards are the best known, eight GPUs and their NVSwitches beside a host. A model too big for one accelerator, or too slow on one, is split across them, and the cards trade their parts across the link many times for every token.

## The board

```text
host ══ pcie  ══ card  ─ port ══ scale_up  ══╗
 ║   ══ pcie1 ══ card1 ─ port ══ scale_up1 ══╣
 ║   ══ pcie2 ══ card2 ─ port ══ scale_up2 ══╬═ 🎭 switch
 ║   ══ pcie3 ══ card3 ─ port ══ scale_up3 ══╝     ║
 ╚══════════════ pcie_switch ══ endpoint ──────────╝
```

`socpuppet.boards.blade` describes the board once, as six SoCs and the links between them ([placement.md](placement.md)):

- **host**: a 🎭 scripted host, which is a simplified model: a Python script with PCIe root ports and a console, in place of a CPU and its firmware. It is the fabric manager, and it asks the cards the questions.
- **switch**: 🎭 the [scale-up switch](models/scale-up-switch.md), and the PCIe function the host manages it through. A real scale-up switch is a chip of its own, so it is a SoC of its own here. It is listed second, after the host, so that on fewer cores than SoCs it shares a process with the host: the host is at the other end of its management link, and the switch is at the end of every scale-up link, so it belongs with neither card more than another.
- **card** to **card3**: four [accelerator cards](models/accelerator-card.md), each beneath a root port of the host's, card n on the switch's port n. Each runs the Zephyr firmware, or 🎭 the Python stand-in for it.

The PCIe links carry `extensions="pcie"` and the scale-up links `extensions="scale_up"`, so the same board runs as one kernel or as a process for each place.

## The model

`socpuppet.transformer` is a small transformer of ours, in numpy. 🎓 A transformer is the kind of network a large language model is: it reads a run of tokens and gives, for each position, how likely each token is to come next. This one has Llama's shape, made as small as a test can bear:

```text
tokens ─▶ embedding + positions ─▶ ┌─ layer ×4 ─────────────────────────────┐ ─▶ norm ─▶ logits
                                   │ x += attention(norm(x))   4 heads of 8 │
                                   │ x += feed_forward(norm(x)) 64 units    │
                                   └────────────────────────────────────────┘
```

- **Its tokens are letters**: a space, `a` to `z` and a little punctuation, 32 in all. Its context is 32 tokens, and 32 numbers stand for each.
- **Its weights come from a seed**, not from training, so what it says is nonsense. It says the same nonsense every time, which is what a test needs. Asked to carry on "the puppet show begins", it answers `em?kkkkk`, which is no worse than some opening nights.
- **The tensor engine has an operation for each piece**: a matrix multiply, an add, a ReLU, a copy, a gather to look the tokens up, a root mean square normalization, and causal attention ([tensor engine](models/tensor-engine.md)).

It is here three ways, and each must answer a prompt with the same tokens: plain numpy with no simulator at all (`Transformer.generate`), one card alone (`Transformer.one_card`), and the four cards split one way or the other.

💡 **Each token is worked out from the whole context again**, the prompt and the tokens so far padded to 32, and only the next position's logits are read. A real stack keeps a **KV cache**: the keys and values of the tokens it has seen, so that each new token is one position's work. vLLM keeps one in pages of the accelerators' memory and decodes a token at a time. Here a program is a fixed list of steps on tensors of fixed shapes, and recomputing costs only simulated arithmetic, so the model recomputes: the answer is the same, and a program has no state between runs to get wrong. A KV cache, and the paging that goes with it, waits for M50.

## Split layer by layer

🎓 **Tensor parallelism**, as Megatron-LM and vLLM do it: every card holds a share of every layer, and works out its part of each block.

```text
                 ┌ card:  head 0, units  0–15 ┐
x ─▶ norm ─▶ ────┼ card1: head 1, units 16–31 ┼─▶ all-reduce ─▶ x += sum
                 ├ card2: head 2, units 32–47 ┤   (across the
                 └ card3: head 3, units 48–63 ┘    scale-up link)
```

- **Attention**: each card has one of the four heads, the columns of the query, key and value weights for it and the rows of the output weights. Its output is a part that the other three's add up to.
- **Feed-forward**: each card has 16 of the 64 units, the columns of the first multiply and the rows of the second.
- **After each block** the cards add their parts up with an all-reduce, so every card has the whole sum before the next block: two all-reduces a layer, eight a token.
- **The rest is done on every card**: the embedding, the norms, the logits. The host reads the last card's logits.

## Split as a pipeline

🎓 **Pipeline parallelism**: each card holds some of the layers, and hands its activations on to the next.

```text
tokens ─▶ card: embed, layer 0 ─▶ card1: layer 1 ─▶ card2: layer 2 ─▶ card3: layer 3, logits
                              send ──▶       send ──▶          send ──▶
```

Each card but the first waits for the activations from the card before it, runs its layer, and sends them on: one send a card a token, and the logits come from the last. ⚠️ With one prompt at a time, only one card works at a time while the others wait, the pipeline's bubble. A real pipeline fills it with several requests in flight at once, a micro-batch on each card; this one has one request.

## The collectives

When a model is split, the cards have to combine their parts. A **collective** is an operation the cards of a group do together: an all-reduce adds up a tensor that every card has a part of, and leaves the sum on every card; a send and a receive hand a tensor from one card to another. 🎓 NCCL is NVIDIA's library of them, and PyTorch's `torch.distributed` calls it, and vLLM calls that.

`socpuppet.collectives` is socpuppet's, and it knows nothing of transformers: [vLLM's plugin](vllm-plugin.md) calls the same library. A `sp.Communicator` writes one card's share of the collectives into its program, told its rank, which is its place in the group, and the group's accelerator IDs:

```python
program = sp.Program()
part = program.input(length)
communicator = sp.Communicator(program, rank=rank, ids=[0x0A, 0x2B, 0x3C, 0x4D])
program.output(communicator.all_reduce(part))
```

Every card's program makes the same calls in the same order, as NCCL asks of its ranks, and the host runs the four programs together (`run_together`, which starts every run before it waits for any: it is `start_together` and then `finish_together`). If one card's run fails, or its card is reset under it, `finish_together` aborts the others, which may be waiting for it, and raises `sp.CollectiveError` with how each card's run ended; and if a card has been reset since its program was loaded, `start_together` starts none and raises `sp.StaleHandle`, naming the card. The cards carry the collectives out themselves, with their tensor engines, across the link:

```text
each card's export:  ┌ word from rank 0 │ word from 1 │ word from 2 │ word from 3 ┐ room from 0 │ room from 1 │ …
send to a peer:      COPY the tensor into the peer's room for me, then ATOMIC_ADD 1 to the peer's word for me
receive from a peer: WAIT until my word for the peer is 1, ATOMIC_ADD −1 to it, and read the room
```

- **An all-reduce** sends the card's part to each of the other three, receives theirs, and adds the four up in the order of their ranks. Every card adds the same numbers in the same order, so every card's sum is the same to the last bit, and the layers after it agree on every card. 🎓 It is the one-shot all-reduce vLLM uses for small tensors, which pulls every peer's part where this one pushes.
- **The flag word** is the scale-up link's way of saying "your data is there": an atomic add at the far end, which the far card's engine waits for with a `WAIT` step ([tensor engine](models/tensor-engine.md#another-cards-tensors-atomics-and-waiting)). 🎓 GPUs' collectives use flags in each other's memory the same way, and Tenstorrent's chips have semaphores in the same shape.
- **Every call has room of its own** in the receiver's window, 64 KiB from each peer in a run unless the communicator is told otherwise, so nothing is written over before it is read. The host starts the next runs only when all four have finished, so a run starts with empty rooms.

## The fabric, and its refusals

The host brings the fabric up before the cards trade anything: `sp.FabricManager` waits for every card's link, gives each card its accelerator ID, writes the switch's routes and marks the fabric ready ([how a fabric comes up](models/scale-up-link.md#how-a-fabric-comes-up)). Two things are refused, and the run shows both:

- **A program that uses the link, loaded before the fabric is ready**: the host tries it first, and the runtime refuses with `sp.FabricNotReady`. The host prints `refused` and the reason.
- **A card whose link is down**: with `held_down=n` the host holds the switch's port n down first, and the fabric manager's `TimeoutError` names the card by its serial number. Nothing is answered.

## When things go wrong

`blade(..., scenario=...)` has something go wrong, and the host's software mend it: five scenarios, each a short sketch with a small cast. The host's own script plays the part that goes wrong, as a person at the blade's console would, and says so with `fault`; then the host's software, which is told nothing, says what it `saw` and what it `did`, and the cards answer the prompt again with numpy's tokens.

| Scenario | What goes wrong | What the host's software does |
|---|---|---|
| `"link down"` | The switch holds card 2's port down, straight after the cards' runs have started: a write to the switch's register, not the fabric manager's own hold, which `mend` would leave down ([why](models/scale-up-link.md#when-a-link-changes)). | Every card's run ends, each saying why: card 2's firmware stops its engine as its link goes down (`LINK_DOWN`), and the runtime aborts the others, which were waiting for it (`ABORTED`). The fabric manager's `mend` takes card 2 out, resets its port, whose link trains again by itself, and routes to it again; every program is loaded again, and the blade answers. |
| `"card reset"` | Card 2 is reset through its own register, behind the runtime's back. | The runtime notices as it starts the next run (the card is no longer enabled), and starts nothing: the card's handle is stale. `mend` sees card 2's link went down and came up, gives the card its ID again and routes to it; card 2's program is loaded again, and the other three keep theirs. |
| `"card reset mid-job"` | Card 2 is reset through its own register while the four are in the middle of a collective. | Card 2 has forgotten its run, which never ends: the runtime sees the card is no longer enabled, as it looks again every 10 ms of simulated time while it waits, and the run is lost (`sp.CardWasReset`). The others, waiting for card 2's part, are aborted. `mend` gives card 2 its ID again, every program is loaded again, and the blade answers. |
| `"route to nobody"` | Card 2's program names an accelerator ID with no route. | Card 2's run ends `NO_ROUTE` at the step that sends there, the others are aborted, and the right programs, loaded again, answer. |
| `"late card"` | Card 3's link is not in as the fabric comes up. | The fabric manager brings the fabric up `degraded`, without card 3, and the three all-reduce. Once card 3's link is in, `watch` sees it change and `mend` brings card 3 in, with its ID and route, while the three's programs stay loaded: they all-reduce again, and then the four answer. |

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

💡 Where each run is when the link goes down depends on the moment, so `"link down"` and `"card reset mid-job"` run in one kernel, where it is the same every time; which card says `LINK_DOWN` and which `ABORTED`, and at which step, may differ elsewhere, and every card says one or the other. The other three scenarios do not depend on the moment, and run placed onto five cores as well. ⚠️ A Zephyr card that is reset boots from its ROM, `card_rom="…/rom_rv32.elf"`, with its firmware in its flash ([why](models/accelerator-card.md#a-reset)). 🎓 The recovery is NCCL's and NVIDIA's Fabric Manager's in miniature: abort the communicator, mend the fabric, make the communicators again.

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

`split` is `"tensor parallel"` or `"pipeline parallel"`, and `card_image="…/accelerator_socpuppet_accelerator.elf"` runs the Zephyr firmware on the cards instead of 🎭 the stand-in. `cores` is any budget: on five, the host and the switch share a process and each card has one; on two, the host, the switch and the first card are in this one, and the other three cards in another ([the rule](placement.md#the-rule)). The host says:

```text
refused This program reaches other cards across the scale-up link, and the fabric is not ready: …
tokens em?kkkkk
sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes
…
done
```

`tests/python/test_blade.py` runs both splits on one core, five and two, on the stand-in and on Zephyr, and checks each answer against numpy's. Each run's wall time and what each card sent go into the test report, printed after the results:

```bash
uv run pytest tests/python/test_blade.py
```

### Reading the report

```text
🧦 the blade, tensor parallel, on 5 cores, cards on Zephyr: 0.70 s by the wall clock
   card: 192 writes, 192 atomics, 0 reads, 787200 bytes
```

- **The wall time** is the whole run's, from describing the board to the last process's end, on this machine as it was then. No test asserts on it: it says how this machine did, for a reader to compare placements.
- **What crossed the link** is the switch's count of what each card sent ([its counters](models/scale-up-switch.md)), the same at every placement. Split layer by layer, each card sends its part to three others after both blocks of four layers, for eight tokens: 8 × 4 × 2 × 3 = 192 writes of 4 KiB, and an atomic after each to say it has landed. As a pipeline, each card but the last sends its activations on once a token: 8 writes, and 8 atomics.
- 💡 So each card of the pipeline sends 24 times fewer bytes, and the layer-by-layer split keeps all four cards busy at once: the trade a real deployment weighs, with tensor parallelism inside a server, where the link is fast, and pipelines between servers.

## 🧵 From this machine's Python

The host's script is steps, and they need not run in the simulation. Here a plain Python process is the host, and the four cards and the switch are served to it from the simulation in a process of its own, by vfio-user, as they are to a QEMU guest ([how](models/vfio-user-host.md#a-program-of-this-machines-drives-the-cards)):

```text
 this process ══ card0.sock … card3.sock ══ the simulation's process:
  (UserSpaceHost)    ══ switch.sock ═══════  four cards, 🎭 the switch
```

The program finds the cards and the switch by who each says it is, brings the fabric up with the same `sp.FabricManager`, and has the cards answer with the same `transformer.answer`, every step carried out by `UserSpaceHost`: a register access is a message on a socket, the cards' memory is a memfd they share, a wait is a sleep, and a wait for an interrupt is a select on every card's eventfd at once, as the scripted host's is for any device's. `tests/python/test_blade_from_this_machine.py` runs both splits, on the stand-in and on Zephyr, and checks each answer against numpy's, in a build with libvfio-user ([getting it](models/vfio-user-host.md#getting-it)). Its report says the same tokens, and the same traffic on the link, as the blade's:

```text
🧦 the blade from this machine's Python, tensor parallel, cards on Zephyr: 0.76 s by the wall clock, tokens em?kkkkk
   card: 192 writes, 192 atomics, 0 reads, 787200 bytes
```

The five scenarios run from here too, all five on both firmwares, with the very steps the blade's scripted host carries out: `play(scenario, cards, switch, faults, split=..., say=...)` from `socpuppet.boards.blade`, where `Faults` writes the cards' and the switch's registers, behind the runtime's and the fabric manager's backs, and `say` keeps each line. Zephyr's cards are served booting from their ROMs (`serve_in_a_process(..., card_rom=...)`), as a card that is reset needs. 💡 Here the cards' clocks run free of the host's, and the host is slow beside them, so where each run is when a fault comes is a matter of the moment: a link held down "mid-job" usually finds every run already finished, and the fabric manager mends it all the same. The tests assert only what is so whatever the moment (the port reset, the ID given again, how the runs of a route to nobody end, numpy's tokens), and what the host said goes into the report:

```text
🧦 the blade from this machine's Python, card reset mid-job, cards on Zephyr: 1.10 s by the wall clock
   fault: card 2 is reset through its register, mid-job
   saw card 0's run finished
   saw card 1's run finished
   saw card 2's run was lost to a reset of its card
   saw card 3's run finished
   saw card 2's link go down and come up again, on port 2
   …
```

The cards take a PyTorch model too: `torch.compile` with socpuppet's backend turns the model into their programs, on one card or split across the four as here, and SmolLM2-135M, a real language model from the Hugging Face Hub, answers with the tokens PyTorch gives ([PyTorch on the cards](torch-backend.md)). And vLLM serves a model from the four, through a platform plugin of ours and vLLM's own Python API, its all-reduces carried out by these collectives ([vLLM on the cards](vllm-plugin.md)).

## Free, or in step

Every run here is free-running ([placement.md](placement.md#free-or-in-step)): the test asks for the same tokens, not the same nanoseconds, and the tokens are the same whatever the clocks do, since each card waits for its peers' data before it reads it. In step would be for a run that must repeat line for line, a trace of the link compared with the last run's say, and nothing here asks that.

## Floating point

The cards work in 32-bit floats, and adding floats in another order gives other last bits. So:

- **The pipeline is one card, to the last bit.** Each card carries out the very steps one card alone would for its layers, in the same order, so the last card's logits are one card's.
- **Every card of the layer-by-layer split agrees with every other to the last bit**, because every all-reduce adds the four parts in rank order on every card.
- **The layer-by-layer split, one card and numpy agree within a tolerance**, not to the bit: one card's multiply over 32 numbers adds them in another order than four cards' parts of 8 added up afterwards, and numpy works attention out in another order again. They differ by about 10⁻⁶. The tests compare tokens, and the split's logits with numpy's within a relative 10⁻⁴; the model's seed leaves at least 0.07 between the likeliest token and the next at every step, far more than the last bits move.

## What it leaves out

- ⚠️ **A wait has no timeout of its own.** A card's engine waits for its peers' flags for as long as they take. It is stopped by its firmware when the card's link goes down, or when the host aborts the run: nothing on the blade gives up after a while, so nothing depends on how far each card's clock has run ahead of the others'.
- **One request at a time**, with no KV cache and no micro-batches.
- **The host is a script**, in the simulation or in a plain process of this machine's, vLLM's among them ([vLLM on the cards](vllm-plugin.md)). 🚧 Linux and vLLM on the host, through a driver and a runtime, are milestone M50's, and they call the same collectives.
- **Time on the link.** An access crosses at once, as the [scale-up link](models/scale-up-link.md#what-it-leaves-out) does.
