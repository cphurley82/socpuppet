# The grid 🧦

This page is the grid: AI accelerator chips in rows and columns, each joined straight to every other chip of its row and of its column, and one computer that manages them all. It says how such a fabric is wired, how a chip reaches one it has no link to, how the chips share a model between them, how to run a grid of any size and how to test the software that brings one up.

🌱 New to this? [Scale-up, from the start](scale-up.md) says what accelerators send each other and why, and defines the words. The other way to join them, through a switch, is [the blade](blade.md). 🧪 [The grid's lab](labs/grid.md) is this page by hand, a command at a time.

## What it is

A chip of the grid is an [accelerator card](models/accelerator-card.md), the blade's with a [forwarder](models/scale-up-forwarder.md) in it, and the code calls it `card`. A **row link** or a **column link** is a [scale-up link](models/scale-up-link.md) between two chips, with nothing in the middle. The **head node** is the computer that manages the chips: it reaches each one by PCIe, the link a computer has to its plug-in devices, and does not carry what the chips say to each other.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 330}}}%%
flowchart TB
    subgraph head["head · the head node"]
        direction LR
        script["🎭 a script, with<br/>🧵 sp.GridFabricManager"] --> rp["root port"] --> sw["sp.PcieSwitch<br/>a port for each chip"]
    end
    subgraph row0["row 0"]
        direction LR
        c0["card<br/>column 0"] <== "row link" ==> c1["card1<br/>column 1"] <== "row link" ==> c2["card2<br/>column 2"]
        c0 <== "row link" ==> c2
    end
    subgraph row1["row 1"]
        direction LR
        c3["card3<br/>column 0"] <== "row link" ==> c4["card4<br/>column 1"] <== "row link" ==> c5["card5<br/>column 2"]
        c3 <== "row link" ==> c5
    end
    head -- "PCIe: to each chip" --> row0
    head -- "PCIe: to each chip" --> row1
    row0 <== "three column links:<br/>card to card3<br/>card1 to card4<br/>card2 to card5" ==> row1
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class script standin
    class rp,sw pcie
    class c0,c1,c2,c3,c4,c5 link
```

How to read it: a grid of 2 rows by 3 columns. Thick arrows are scale-up links, and each chip has three: two along its row and one down its column. The thick arrow between the rows is three links, one for each column. The two thin arrows are PCIe, drawn once for each row to keep the picture clear: there is a PCIe link to each of the six chips, from the switch in the head node.

🎓 The shape is a known one. Public papers call it a *flattened butterfly* (Kim, Dally and Abts, *Flattened Butterfly: A Cost-Efficient Topology for High-Radix Networks*, 2007) and, in any number of dimensions, *HyperX* (Ahn and others, *HyperX: Topology, Routing, and Packaging of Efficient Large-Scale Networks*, 2009). Its bargain: no switch chips to buy, and never more than two links between any two chips, for more links on every chip as the grid grows. ⚠️ The grid is written from public material alone, and claims no compliance with UALink, PCIe or anything else.

## How big

Rows and columns are two numbers you give the board. A grid need not be square.

| Rows by columns | Chips | Links a chip | Scale-up links in all | PCIe switches |
|---|---|---|---|---|
| 2 by 2 | 4 | 2 | 4 | 1 |
| 2 by 3 | 6 | 3 | 9 | 1 |
| 4 by 4 | 16 | 6 | 48 | 1 |
| 8 by 8 | 64 | 14 | 448 | 2 |
| 15 by 15 | 225 | 28 | 3,150 | 8 |

A chip has `rows + columns - 2` links. Two things set the largest grid, and `grid` refuses a bigger one, saying which:

- **239 chips.** The head node numbers its PCIe buses, and there are 256: one is its own, each PCIe switch takes two and each chip one. 15 by 15 is the largest square.
- **31 links a chip**, the ports a forwarder has for neighbours.

**The PCIe switches' rule**: there is one [PCIe switch](models/pcie-switch.md) for every 32 chips, which is all the ports one has, and each PCIe switch is on a root port (a place where a PCIe link starts) of its own.

**The port rule**: a forwarder's port 0 is its own chip's, and from port 1 come the other chips of its row, left to right, then the others of its column, top to bottom.

## How a chip reaches another

Each chip has an **accelerator ID**, its address on the scale-up links, and each forwarder has a **table**: which of its ports each ID leaves by. A chip of the same row or column is one link away. Any other is two: along the row first, then the column.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 400}}}%%
flowchart TB
    ea["card's 🎭 tensor engine<br/>writes to the chip with ID 0x105"]
    fa["card's forwarder · row 0, column 0<br/>0x100 → port 0, itself<br/>0x101 → port 1, card1<br/>0x102 → port 2, card2<br/>0x103 → port 3, card3<br/>0x104 → port 1, card1<br/><b>0x105 → port 2, card2</b>"]
    fb["card2's forwarder · row 0, column 2<br/><b>0x105 → port 3, card5</b>"]
    fc["card5's forwarder · row 1, column 2<br/><b>0x105 → port 0, itself</b>"]
    mc["card5's memory<br/>the window it opened"]
    idle["card2's firmware and engine<br/>never hear of it"]
    ea ==> fa
    fa == "1 · along the row" ==> fb
    fb == "2 · down the column" ==> fc
    fb ~~~ idle
    fc ==> mc
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class ea standin
    class fa,fb,fc link
    class mc memory
```

How to read it: from the top, `card` writes to the memory of `card5`, on the grid drawn above, and shares neither a row nor a column with it. Each purple box is a forwarder, with the entry it follows in bold. `card2` shares a row with one and a column with the other, so the write goes in at one of its ports and out at another, in hardware: its processor and its tensor engine take no part.

🎓 Going along the row first, always, is called *dimension-order routing*. If some traffic went the other way round, a ring of chips could each be holding what the next has no room for, and wait for ever: a deadlock. One order for everybody makes such a ring impossible. The model's links hold nothing, so it could not deadlock here, but the tables are the ones a real grid would want.

## How the fabric comes up

🧵 `sp.GridFabricManager` is the head node's software that turns wired chips into a fabric. It does it in this order:

1. **Who is who.** It asks each chip for its serial number, over PCIe.
2. **Which link goes where.** It waits for every link to come up, and reads from each forwarder the serial number of the chip at the far end of each port. ⚠️ It does not know the port rule: it finds the wiring out, and refuses links that are not a grid's, naming the two chips.
3. **IDs and tables.** It gives each chip its ID and writes each forwarder's table, through that chip's own PCIe function, as there is no switch to hold the routes for everybody.
4. **Ready.** Once every chip has its table, it marks every chip's forwarder, in its [`READY` register](models/scale-up-forwarder.md#the-registers). The manager itself remembers that it is done, and until then the head node's runtime refuses to load a program that uses the links (`sp.FabricNotReady`): the chip is sent nothing. The marks are for everybody else: any program on the head node can ask `cards_ready(forwarders)`.

```python
fabric = sp.GridFabricManager(forwarders, cards, columns=3)   # the cards row by row
yield from fabric.bring_up([0x100, 0x101, 0x102, 0x103, 0x104, 0x105])
for sent in (yield from fabric.traffic()):                    # each way of each link
    print(sent.card, sent.neighbour, sent.bytes, sent.forwarded_bytes)
```

`forwarders` has each card's forwarder, found with `forwarder_of(registers)` of `socpuppet.grid_fabric_manager`. A link that stays down is a `TimeoutError` that names it, unless the manager is told to [do without](#when-things-go-wrong).

💡 The manager has to be told where each chip is, by the order of `cards` and by `columns`. The links cannot say: turn a grid on its side and every chip has the neighbours it had before. 🎓 On a real machine that is the slot a chip is in.

## How the chips add up

A model split across chips has them add their parts of its work up many times for every token. That is an **all-reduce**: every chip has a tensor of its own, and every chip ends with the sum of them all. On the blade each card sends its part to every other, since through a switch every card is as near as the next ([the collectives](blade.md#the-collectives)). On a grid most chips are not neighbours, so the chips go another way about it: they add up along each row, and then down each column.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 150}}}%%
sequenceDiagram
    box rgb(254, 215, 170) row 0
        participant c0 as card<br/>column 0
        participant c1 as card1<br/>column 1
        participant c2 as card2<br/>column 2
    end
    box rgb(233, 213, 255) row 1
        participant c3 as card3<br/>column 0
        participant c4 as card4<br/>column 1
        participant c5 as card5<br/>column 2
    end
    Note over c0,c5: each chip has a part of its own: a, b, c, d, e and f
    c1-)c0: b
    c1-)c2: b
    c4-)c3: e
    c4-)c5: e
    Note over c0,c2: card and card2 send theirs along the row too
    Note over c3,c5: and so do card3 and card5
    Note over c0,c2: each adds up a + b + c
    Note over c3,c5: each adds up d + e + f
    c0-)c3: a + b + c
    c3-)c0: d + e + f
    Note over c1,c5: card1 and card4 trade theirs down column 1,<br/>and card2 and card5 down column 2
    Note over c0,c5: every chip adds up (a + b + c) + (d + e + f), in that order
```

How to read it: one all-reduce on the grid of 2 rows by 3 columns drawn above, time running down. The orange chips are row 0 and the purple ones row 1. Each arrow is one part sent across one link, straight into the other chip's memory. First each row adds up its own three parts, both rows at once. Then each chip trades its row's sum with the chip in the other row of its column, and has the sum of all six. No arrow joins two chips that are not neighbours.

🎓 Count what each chip sends in one all-reduce:

| Grid | By rows and then columns: `rows + columns - 2` parts | Every chip to every other: `rows * columns - 1` parts | Of those, through a third chip |
|---|---|---|---|
| 2 by 2 | 2 | 3 | 1 |
| 4 by 4 | 6 | 15 | 9 |
| 8 by 8 | 14 | 63 | 49 |

A part that goes through a third chip crosses two links, and takes room on one that the chip between wanted for its own.

🧵 `sp.Communicator` writes the all-reduce into a chip's program, and is told the grid's shape by one number, how many chips are in a row, which the fabric manager has. The chips' IDs are row by row, as the manager was given them:

```python
communicator = sp.Communicator(program, rank=rank, ids=ids, columns=fabric.columns)
program.output(communicator.all_reduce(part))
```

- **Without `columns`** it does as on the blade, on a grid too: the forwarders pass on what they must, and the sum is there all the same.
- **With it**, a chip has room in its memory for what its neighbours send and for nobody else's, and a `send` to any other chip is refused. 💡 That room is zeroed by the chip's firmware each time a program is loaded, and on an 8 by 8 grid it is 15 rooms and not 64: one for each of the chip's 14 neighbours, and a fifteenth at the chip's own place in the order, which stays empty since nothing is sent to it.
- **An all-gather goes the same two ways**: `communicator.all_gather(tensor)` leaves every chip with every chip's tensor, one after another in the order of their ranks. Each chip sends its own along its row, and then sends its row's, side by side, down its column. So a part down a column is a row's worth, `columns` times one chip's, where an all-reduce's is one sum of the same size as a chip's part; and still nothing is passed on.
- ⚠️ **The last bits differ from the blade's sum.** Adding floats in another order rounds differently: `(a + b + c) + (d + e + f)` is not always `a + b + c + d + e + f` to the last bit. What a model split across chips needs is that every chip has the *same* bits, and they do: every row adds in one order, and so does every column. The tests check it.

## A model on the grid

The board `socpuppet.boards.grid_model` is the grid with the blade's work. Its chips share [the blade's small transformer](blade.md#the-model), and answer the same prompt with the same eight letters, `em?kkkkk`, that one card gives alone.

**Split layer by layer** (tensor parallel), every chip has a share of every layer, and they all-reduce after each block, eight times a token. That is how the model goes across a whole grid:

- **Up to 4 chips**, each has whole heads of the attention blocks and an even share of the feed-forward blocks' 64 units.
- **From 8 chips to 64** there are more chips than the model's 4 heads, so several chips share one. Each works the whole head out, and keeps its own few columns of what the head adds, with zeros for the rest, so that the sum counts each column once. ⚠️ So the attention's work is repeated, not shared, and only the feed-forward blocks get smaller. 🎓 vLLM refuses more accelerators than heads, and real models have dozens of heads.
- **8 by 8 is the largest grid that answers.** Its 64 chips have one feed-forward unit each, and there is no half of a unit to give a 65th. The number of chips has to be 2, 4, 8, 16, 32 or 64, so a 2 by 3 grid is refused, with an error that says why.

**Split as a pipeline**, each chip has some of the 4 layers and hands its activations to the next chip, so it is for grids of 2 or 4 chips. 💡 On a 2 by 2 grid this is where forwarding earns its keep: `card1` ends row 0 and `card2` starts row 1, they are no neighbours, and what one hands the other goes through `card`.

The logits, the scores a token is chosen by, are the same on every chip to the last bit. On a 4 by 4 grid they are within 9.5 × 10⁻⁷ of plain numpy's by rows and then columns, and within 1.1 × 10⁻⁶ when every chip sends to every other, for scores of up to 2.7. Neither way is the more exact: both are rounding.

What crossed the links, both ways together, for the eight letters:

| Grid | How | Accesses | Bytes | Of which forwarded |
|---|---|---|---|---|
| 2 by 2 | by rows and then columns | 1,024 | 2,099,200 | none |
| 2 by 2 | as a pipeline | 64 | 131,200 | 16 accesses, 32,800 bytes |
| 4 by 4 | by rows and then columns | 12,288 | 25,190,400 | none |
| 4 by 4 | every chip to every other | 49,152 | 100,761,600 | 18,432 accesses, 37,785,600 bytes |
| 8 by 8 | by rows and then columns | 114,688 | 235,110,400 | none |

How to read it: an access is counted on each link it crosses, so a forwarded one is counted twice. Each part sent is two accesses, a write of 4 KiB and an atomic that says it is there. On 16 chips, going by rows and then columns puts a quarter as much on the links as every chip sending to every other does: 12,288 accesses where that has 49,152.

### With a key-value cache on the chips

Those figures are for a model that works every token out from the whole context again. With `cache=True` the chips keep a [key-value cache](blade.md#the-key-value-cache): each keeps the keys and values of the tokens so far, for its own share of the model, in its own memory, so a run is given one token and its position and every part sent is one position's, 128 bytes where it was 4 KiB. The answer is the same eight letters, on 🎭 the stand-in and on Zephyr.

| Grid | How | Accesses | Bytes | Of which forwarded |
|---|---|---|---|---|
| 2 by 2 | by rows and then columns | 3,712 | 244,992 | none |
| 2 by 2 | as a pipeline | 232 | 15,312 | 58 accesses, 3,828 bytes |
| 4 by 4 | by rows and then columns | 44,544 | 2,939,904 | none |
| 8 by 8 | by rows and then columns | 415,744 | 27,439,104 | none |

How to read it: against the table above, more accesses and far fewer bytes. The prompt's 22 tokens are a run each now, so the eight letters take 29 runs where they took 8, and each run's parts are a thirty-second the size. Each link of a 4 by 4 grid carries 30,624 bytes each way where it carried 262,400: for a token after the first, 1,056 bytes where it was 32,800.

- ⚠️ **Chips that share a head each keep that head's whole cache.** From 8 chips up the attention's work is repeated, as above, and so is its cache.
- **A chip that is reset has lost its cache**, and [a fault costs it](#a-job-comes-through-it).
- ⚠️ **The simulation is not quicker for it.** A cache saves a real chip arithmetic and a real link bytes, and here neither takes any time: what the simulation pays for is each run and each access, and there are 29 runs where there were 8. On this machine, busy with other work, one run of a 4 by 4 grid took 1.1 s by the wall clock with a cache and 0.5 s without on 🎭 the stand-in, and 2.0 s and 2.9 s on Zephyr, whose firmware has fewer bytes to move.

### A real model, from PyTorch and from vLLM

The small transformer above is numpy's, written for the cards. Real models reach a grid the way they reach the blade, compiled by [PyTorch's backend](torch-backend.md) and served by [vLLM's plugin](vllm-plugin.md), and both are told the grid's one number, how many chips are in a row:

- 🧵 **PyTorch**: `CardGroup(host, cards, ids, columns=fabric.columns)` compiles a part of the model for each chip, and every all-reduce in it goes by rows and then columns. A tiny Llama split across a 4 by 4 grid answers with PyTorch's tokens, its logits within 2.8 × 10⁻⁵ of PyTorch's, with 12,288 accesses on the links and none passed on; without `columns`, 49,152, of which 18,432 passed on (`tests/python/test_torch_on_a_grid.py`).
- 🧵 **vLLM**: `LLM(model, tensor_parallel_size=16)` serves [smol_llama-220M-GQA](vllm-plugin.md#the-model), a Llama of 218 million weights whose 32 heads split sixteen ways, from the sixteen chips of a 4 by 4 grid, with the tokens plain vLLM gives on this machine's CPU ([how](vllm-plugin.md#on-a-grid-of-sixteen), `tests/python/test_vllm_on_a_grid.py`). vLLM's sixteen workers are this machine's own processes, each a vfio-user client of its own chip; or 🐧 they are Linux's, in the QEMU guest, each driving its chip through the card's driver, with the same tokens ([vLLM on Linux, on a grid of sixteen](vllm-in-the-guest.md#on-a-grid-of-sixteen), `tests/python/test_vllm_in_the_guest.py`). There the plugin's operator tends the grid's fabric while vLLM serves, so a link down or a chip's reset costs a request a mend and not its answer ([how](vllm-plugin.md#on-a-grid)).

Both run against a grid served from a process of its own, as [the hosts](#the-hosts-that-bring-a-grid-up) below have it:

```python
import tempfile

import socpuppet as sp
from socpuppet.boards.grid import FIRST_ID
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.vfio_user import connect_to_the_grid

with (
    tempfile.TemporaryDirectory(prefix="sp-") as directory,
    serve_in_a_process(directory, rows=4, columns=4) as served,
    connect_to_the_grid(served.sockets, memory_per_card=4 << 20) as grid,
):
    fabric = sp.GridFabricManager(grid.forwarders, grid.cards, columns=4)
    grid.host.carry_out(fabric.bring_up([FIRST_ID + n for n in range(16)]))
    print(grid.host.carry_out(fabric.ready()))  # True
```

It needs a build with libvfio-user ([getting it](models/vfio-user-host.md#getting-it)).

## When things go wrong

A link goes down, a chip is reset, a chip is late: the fabric manager has everything go another way, brings back what went, and says what it saw and did. The verbs are [the blade's](models/scale-up-link.md#when-a-link-changes): `mend` looks at every link and mends what changed, `watch` waits for a change, which [a chip's forwarder interrupts the head node](models/scale-up-forwarder.md#each-neighbours-link) to say, and `mend_until_whole` does both in turn until no chip is missing.

### The way round

**The rule**: take the shortest way there is. Of ways as short as each other, go along the row before the column, and then by the chip that comes first. With every link up that is the way above, along the row and then down the column. With a link down, the same rule gives the **detour**, the way that is left. The table's examples are on a grid of 3 by 3, where `card`, `card1` and `card2` are row 0, and `card4` and `card7` are beneath `card1` in its column:

| The link that is down | What went by it | Goes instead |
|---|---|---|
| Along a row, `card` to `card1` | From `card` to `card1` | By the first other chip of the row: `card2`. Two links. |
| | From `card` to a chip further down `card1`'s column | Down its own column first, and then along the row. Two links. |
| Down a column, `card1` to `card4` | From `card1` to `card4` | By the first other chip of the column: `card7`. Two links. |
| | From `card` or `card2` to `card4`, along the row to `card1` and then down | Down their own column first, and then along the row. Two links. |
| In a row or a column of only two chips | From one of the two to the other | Round by the row or column beside it. Three links: at 2 by 2, by both the other chips. |

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 420}}}%%
flowchart TB
    c0["<b>card</b> · row 0, column 0<br/>its table now says<br/>for card1 → <b>card2</b>, was card1<br/>for card4 → <b>card3</b>, was card1<br/>for card7 → <b>card6</b>, was card1"]
    c2["<b>card2</b> · row 0, column 2<br/>for card1 → card1, as before"]
    c3["<b>card3</b> · row 1, column 0<br/>for card4 → card4, as before"]
    c6["<b>card6</b> · row 2, column 0<br/>for card7 → card7, as before"]
    c1["<b>card1</b> · row 0, column 1<br/>its table now says<br/>for card → <b>card2</b>, was card<br/>for card3 → <b>card4</b>, was card<br/>for card6 → <b>card7</b>, was card"]
    c4["<b>card4</b> · row 1, column 1"]
    c7["<b>card7</b> · row 2, column 1"]
    c0 -. "✂️ the link that is down" .- c1
    c0 == "along the row" ==> c2 == "along the row" ==> c1
    c0 == "down the column" ==> c3 == "along the row" ==> c4
    c0 == "down the column" ==> c6 == "along the row" ==> c7
    classDef changed fill:#fed7aa,stroke:#c2410c,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class c0,c1 changed
    class c2,c3,c4,c6,c7 link
```

How to read it: the grid is 3 by 3, and the dotted line is the link between `card` and `card1`, which is down. From the top, the thick arrows are the three detours from `card`: to `card1` by the other chip of the row, and to the two chips beneath `card1` down `card`'s own column first. The two orange chips are the only ones whose tables change, by three entries each: the chips between send on as they always did. `card5` and `card8`, and `card1`'s own detours, are not drawn.

🎓 **What the detour costs is the promise that nothing can deadlock.** Along the row first, for everybody, is what made a ring of waiting chips impossible, and a detour goes down a column first. A few detours need not make a ring, but the rule no longer rules one out. The model's links hold nothing, so nothing can wait here. A real grid needs something more: HyperX's own adaptive routing (DAL, in the paper above) lets a packet leave the plain way once in each dimension, and keeps a virtual channel, a separate queue on the same link, in which packets go in dimension order alone, as the last resort that prevents deadlock.

### What a mend does

`fabric.mend()`, in order:

1. **Look.** It reads each forwarder: is its table still there, and which of its links are up, or have changed? A link counts as up when both its ends say so. ⚠️ A chip whose table is empty was reset, and has lost its ID too. The forwarder says so at once, where the chip's firmware might not answer until it has started.
2. **Say the fabric is not ready**, if a link went down or a chip was reset, and take every chip's `READY` mark back. A new program that uses the links is refused meanwhile; one the chips have already goes on.
3. **Write the detours**: only the entries that change, those nearest to where they lead first, so that no way that still works is broken while the tables are written.
4. **Reset each link that is down**, at both ends, which trains it again. A reset chip's links train by themselves, once its firmware has started, which for [a chip with no flash](#chips-that-boot-from-the-head-node) is once the manager has booted it. One the manager holds down itself, with `fabric.hold_down(card, neighbour)`, is left so until `fabric.let_up(card, neighbour)`. 💡 A link that broke once may break again, so a head node that would sooner look at it first says `fabric.keep_down_what_goes_down()`: from then on a mend holds such a link down itself in place of resetting it, says `LinkKeptDown`, and waits for nobody. A reset chip's links are not kept, and come up with the chip.
5. **Wait** for those links, for no longer than `timeout` (100 ms of simulated time unless told).
6. **Look again**, give a chip that is back its ID and its table, and have everything go the plain way again where it can.
7. **Say the fabric is ready**, by a detour or not, once every chip can be reached, and mark every chip again. A chip that is late or held out has no mark until it is brought in, and the others keep theirs.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 220, "actorMargin": 90}}}%%
sequenceDiagram
    participant m as 🧵 sp.GridFabricManager,<br/>on the head node
    participant e as the forwarders of<br/>card and card1
    participant o as every other chip's<br/>forwarder
    m->>e: watch: INTERRUPT_ENABLE, every port but the chip's own
    m->>o: watch: the same
    Note over m: waits, and reads nothing
    Note over e: ✂️ the link between<br/>card and card1 goes down
    e-)m: an MSI-X message from each: look
    m->>e: watch is over: INTERRUPT_ENABLE = 0
    m->>o: the same
    m->>e: 1 · look: PORT_STATUS
    e-->>m: our link is down
    m->>o: 1 · look
    o-->>m: nothing has changed
    m->>e: 2 · READY: not ready
    m->>o: 2 · the same
    m->>e: 3 · ROUTE: the detours
    Note over e,o: every chip reaches every other again,<br/>by the detours
    m->>e: 4 · PORT_CONTROL: down, then let up
    Note over e: 5 · the link trains again
    m->>e: 6 · look again: PORT_STATUS
    e-->>m: our link is up
    m->>e: 6 · ROUTE: the plain ways
    m->>e: 7 · READY: ready
    m->>o: 7 · the same
```

How to read it: the manager waits to be told, and then come the seven steps for one link that went down, time running down the page, with the name of the forwarder's register each step reads or writes ([the registers](models/scale-up-forwarder.md#the-registers)). The solid arrows are the manager's reads and writes, over PCIe, the dashed ones are what it reads back, and the open arrowhead is the interrupt, which nobody asked for. Before it looks, `watch` also reads the links until it finds one that changed, which the picture leaves out. The middle column is the two chips at the ends of the link, whose tables are the only ones that change.

| What happens | While it lasts | Afterwards |
|---|---|---|
| A link is down | Every chip still reaches every other, by the detours. The fabric is ready with them in place. | The plain ways, once the link is up. If it does not come up, each `mend` tries it again. |
| A chip is reset | The others go round it, and have no route to it. The fabric is not ready. | It has its ID and its table again, and the others' are as they were. Its programs are its host's to load again. |
| A chip is late | `bring_up(ids, degraded=True)` makes the fabric without it and returns the chips it left out. The fabric is ready without them. | `mend` brings it in, once its links are up. The others' ways are never broken meanwhile. |
| Two links or two chips at once | The same rule over what is left: every chip that a way still leads to is reached. | As each comes back. |
| Every link of a chip is down | No way leads to it: the manager says `CardCutOff`, an access for it is refused with `NO_ROUTE`, and the fabric is not ready. | `mend_until_whole` waits for it, and gives up with a `TimeoutError` that names it. |

What it says is a list of events, each a small record whose `str()` is a line for a person. Those the blade's manager has too are [on the link's page](models/scale-up-link.md#mending-fabricmend), and a link's says which neighbour it is to. The grid's own are in `socpuppet.grid_fabric_manager`:

| Event | Its line |
|---|---|
| `TableLost(card)` | `saw card 4 with an empty table: it was reset, and has lost its ID too` |
| `TableChanged(card, ways)` | `did write card 0's table: to card 1 through card 2, to card 4 through card 3, to card 7 through card 6` |
| `LinkReset(card, neighbour, trained_again)` | `did reset the link between cards 0 and 1, and it trained again` |
| `LinkKeptDown(card, neighbour)` | `did keep the link between cards 0 and 1 down, as the fabric manager holds it` |
| `CardCutOff(card)` | `saw card 4 cut off: no way leads to it` |
| `IdLeft(card, id)` | `did leave card 4's ID 0x4e to the program that has the card` |

💡 **When other programs have the chips.** One program at a time has a chip open, unless it has [data channels](models/accelerator-card.md#several-users-of-one-card), so a head node whose fabric manager has made the fabric and then closed the chips, for the programs that use them, says so: `fabric.let_the_cards_go()`. From then on a mend goes by the forwarders alone. A chip that was reset gets its table again, and `IdLeft` in place of `IdGiven`: its ID is for the program that has the chip open to give, as [vLLM's workers](vllm-plugin.md#on-a-grid) do. A head node that keeps its chips, as [vLLM's operator can](vllm-plugin.md#when-the-operator-keeps-its-cards) under Linux, gives the ID itself. ⚠️ Until it has, the chip's `READY` mark says only that its table is written.

### A job comes through it

The chips of a 4 by 4 grid are answering [the prompt](#a-model-on-the-grid), and something goes wrong. Each time they end with the same eight letters, `em?kkkkk`:

| What happens | The job | What the head node does | Which programs are loaded again |
|---|---|---|---|
| The link between `card` and `card1` goes down in the middle | It breaks: the two cannot send each other their parts | Keeps the link down and mends. The chips answer by the detour, and again once the link is let up | Every chip's |
| `card1` is reset in the middle | It breaks: its run is lost, and the others wait for its part, or have no way to it | Mends until `card1` is back in | Every chip's |
| `card1` is reset between two jobs | None was running | Mends until `card1` is back in | `card1`'s alone |
| `card1` is late, and there is a job to do | It waits | Watches for `card1`, mends to bring it in, and then starts the job | None: they are loaded once it is in |

- **A job that breaks** ends in a `CollectiveError`. The head node aborts the runs that would wait for ever, and the error says how each chip's ended.
- **Why every program is loaded again** after that: an all-reduce that was cut short leaves its count of what has arrived half done, and a fresh load starts it from nothing. Between two jobs every count is back at nothing, so the others keep theirs.
- ⚠️ **No job goes on without a chip.** The others go round a chip that is away and reach each other's memory all the while, but every chip has a share of every layer, and nobody else has that share. Start the job without `card1`, and it ends at once with `NO_ROUTE`. 🎓 Going on with 15 chips would mean splitting the model afresh for 15, which this one cannot be.

**With a cache on the chips** (`cache=True`) the first three come part way through one request, after four of its eight letters, and every program that is loaded again has lost its cache. So the head node runs the 25 tokens before the last through every chip again, as [the blade's host does](blade.md#with-a-cache-a-fault-costs-the-cache), and only then goes on to the other four letters. It says `did run 25 tokens through the cards again, for their caches`, and the counters say what that costs: 25 runs' parts on every link, 26,400 bytes each way, on top of the 4 runs' that finish the answer. After a reset of `card1` between two tokens only `card1`'s program is loaded again, and still all sixteen run the 25 tokens, for what a chip works out at each layer is the sum of every chip's part of the layer before.

💡 Adding up by rows and then columns needs every link of every row and column, and a chip's program does not know that one is down. It does not have to: `card` still sends its part to `card1`, and the tables take it by `card2`. The counters show it: by the detour, for the whole answer, the down link carries nothing, and `card2` passes on 128 accesses each way between the two, as many as the link would have carried. Every other link that is not on that detour carries what it always did. After each of the other three, every link carries its 128 again and nothing is forwarded.

### Make something go wrong

🧪 `GridFaults`, from `socpuppet.grid_scenarios`, does it behind the manager's back, as a person at the head node would. This is a head node's script, for `grid(board, ..., script=...)`:

```python
def script(cards, fabric, ids):
    registers = [card_registers(n, window=WINDOWS_FOR_EVERY_BUS.memory) for n in range(len(cards))]
    forwarders = []
    for each in registers:
        forwarders.append((yield from forwarder_of(each)))
    faults = GridFaults(registers, forwarders)

    yield from fabric.bring_up(ids)
    yield from faults.hold_down(0, 1)             # card's port 1, which card1 is on
    for event in (yield from fabric.mend(timeout=0)):
        yield from say(str(event))                # the detours are in the tables now
    yield from fabric.mend()                      # and now the plain ways again
```

⚠️ The two `hold_down`s name a link differently. `faults.hold_down(0, 1)` is the fault's, and takes a card and one of *its ports*: one end's register is written, behind the manager's back, as a cable pulled out would look. `fabric.hold_down(card, neighbour)` is the manager's own, and takes *two cards*: it holds both ends, remembers that it did, and `mend` leaves the link down.

💡 With `timeout=0` a mend writes the detours, resets the link and does not wait for it, so what the chips do next goes by the detours. `tests/python/test_grid_scenarios.py` does this, and has every import.

**A whole scenario.** `play(scenario, cards, fabric, ids, faults=..., say=...)`, from the same module, is the head node's part from bringing the fabric up to the chips at work again, and `say` is told each line of what it saw and did. The same steps run on any head node, the script in the simulation or Linux:

| Scenarios | The chips |
|---|---|
| `link down`, `chip reset`, `late chip` | read and write each other's memory, on a grid of 2 by 2 or bigger |
| `link down mid-job`, `chip reset mid-job`, `chip reset between jobs`, `chip late for a job` | answer the prompt, on a grid of 2, 4, 8, 16, 32 or 64 chips |

In `link down mid-job` and `chip reset mid-job` the chips may have a second user, with the whole model on each chip of `play`'s `beside=`, on a `grid(..., channels=2, engines=2)`. It is [the blade's second user](blade.md#when-things-go-wrong): a link down is nothing to it, and a reset takes what it had on that chip and no more.

⚠️ A chip on Zephyr that is reset has to boot again: from its own flash, `grid(..., card_image=..., card_rom="…/rom_rv32.elf")` ([why](models/accelerator-card.md#a-reset)), or from the head node.

### Chips that boot from the head node

`grid(..., boots_from_host=True)` gives the chips no flash, and the head node hands each its programs ([how a card boots so](models/accelerator-card.md#a-boot-from-the-host)): 🎭 the stand-ins' or, with a `card_image`, the real ones, the ROM's program and the loader found beside that file. From this machine's Python it is `serve_in_a_process(..., rows=2, columns=2, boots_from_host=True)`, and `connect_to_the_grid(..., images=scripted_images())`, or `images=real_images()` for chips served with a `card_image`.

A mend has one step more. Between writing the detours and waiting for the links, it boots each chip that waits for it, and says `did boot card 1 again, from its host`. The others go round the chip meanwhile. ⚠️ A chip whose CPU started again by itself still has its table, and its forwarder still passes everybody's traffic on: nothing in the fabric says there is no firmware behind it. So for these chips the manager looks at the chip as well, and says `saw card 1 back in its ROM: its CPU started again by itself`.

**A chip that will not boot** is gone round, as a late one is. The fabric is ready for the others, `mend` returns a `CardDidNotBoot`, `mend_until_whole` raises `sp.CardsDidNotBoot` with the chip's boot log, and each `mend` tries the chip again. It is [the blade's rule](blade.md#cards-that-boot-from-the-host), which says what a real server does.

## The hosts that bring a grid up

The head node's software is the same steps on every host, a [script](#run-it) that `run_script` of `socpuppet.boards.grid` runs, and the manager is one class. What differs is how a read or a write reaches a chip's registers, and how a chip's word that a link changed reaches the manager ([who waits for what](models/scale-up-link.md#waiting-for-a-change-fabricwatch)).

| Host | The chips | The grid's board |
|---|---|---|
| 🎭 A script in the simulation | beneath the head node's PCIe switches | `grid`, up to 239 chips |
| A Python program of this machine's, outside the simulation | each at a socket ([vfio-user](models/vfio-user-host.md#a-program-of-this-machines-drives-the-cards)) | `guest_grid`, up to 16, served by `serve_in_a_process(rows=..., columns=...)` or `python -m socpuppet.boards.guest_accelerator --rows 4 --columns 4`, on one core or with `cores=` [on several](placement.md#a-qemu-guests-cards-on-cores) |
| 🐧 Linux in a QEMU guest | each in a slot of the guest's PCI bus, with the [card's driver](models/card-linux-driver.md) bound to it | `guest_grid`, up to 16: 4 by 4 |

### 🐧 With Linux as the head node

`tools/guest/bring_up_the_grid.py` is the program Linux runs. The same `sp.GridFabricManager` reaches a chip by two roads:

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 330}}}%%
flowchart TB
    subgraph guest["🐧 Linux in the QEMU guest: the head node"]
        direction TB
        fm["🧵 sp.GridFabricManager"]
        other["another program<br/>cards_ready: is the fabric up?"]
        drv["socpuppet_accel<br/>the card's driver"]
        sys["Linux's PCI core<br/>resource0, for root to map"]
        drv -. "a link has changed<br/>/dev/uioN" .-> fm
        fm -- "the chip's ID, its programs<br/>/dev/accel/accelN" --> drv
        fm -- "its table, its READY" --> sys
        other -- "READY" --> sys
    end
    subgraph chip["each chip"]
        direction TB
        fe["0x0000 · the frontend<br/>rings and a doorbell"]
        fw["0x1000 · the forwarder<br/>table, links, counters, READY"]
    end
    drv -- "BAR0" --> fe
    fw -. "MSI-X" .-> drv
    sys -- "the same BAR0" --> fw
    fw <== "row and column links<br/>to the other chips" ==> rest["the other chips"]
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class drv,sys,fe pcie
    class fw,rest link
```

How to read it: from the top, two programs in Linux, the two parts of the kernel they go through, and the two halves of one chip's registers. What needs the chip's rings goes through its driver, on the left. What needs only a register of the forwarder goes through a file of Linux's own, on the right. The dotted arrows are the forwarder's interrupt, which the driver takes and wakes the manager with. [The card's Linux driver](models/card-linux-driver.md#the-forwarder-is-shared-the-same-way) says why, and what a production driver would do.

Linux is told how many chips are in a row (`GRID_COLUMNS=4` on its command line), as a real fabric manager's configuration says which slot is where. Then it finds the wiring out and brings the fabric up as [above](#how-the-fabric-comes-up), and every chip reads and writes a word of every other's memory:

```text
guest: grid: before, another program finds ready: 0 of 16 cards
guest: grid: reached 240 of 240 pairs
guest: grid: sent card to card1: 8 accesses, 32 bytes, of which forwarded 0 accesses, 0 bytes
...
guest: grid: sent card to card4: 8 accesses, 32 bytes, of which forwarded 6 accesses, 24 bytes
...
guest: grid: after, another program finds ready: 16 of 16 cards
```

**Something goes wrong under Linux.** `tools/guest/mend_the_grid.py` plays [a scenario](#make-something-go-wrong), the one Linux is booted with (`SCENARIO="link down"` on its command line): the same steps as in the simulation, with the faults written through sysfs, behind the driver's back and the manager's. In `link down` one chip's forwarder holds a link down, and the manager mends it. A mend resets the link too, so the detour may be gone before a chip has used it. So the manager then holds the link down itself, and the chips go round it until it is let up:

```text
guest: grid: fault: card's forwarder holds its link to card1 down
guest: grid: saw card 0's link to card 1 go down, on port 1
guest: grid: did mark the fabric not ready
guest: grid: did write card 0's table: to card 1 through card 2, to card 4 through card 3
...
guest: grid: held down: reached 30 of 30 pairs, and card sent card1 0 accesses
...
guest: grid: let up: reached 30 of 30 pairs, and card sent card1 4 accesses
```

In `chip reset mid-job` a 4 by 4 grid is answering the prompt for Linux:

```text
guest: grid: fault: card1 is reset through its register, mid-job
guest: grid: saw card 0's run ended NO_ROUTE at step 43
guest: grid: saw card 1's run was lost to a reset of its card
...
guest: grid: saw card 1 with an empty table: it was reset, and has lost its ID too
...
guest: grid: did give card 1 its ID 0x101
...
guest: grid: did load every card's program again
guest: grid: tokens em?kkkkk
```

💡 The chips' clocks run free of Linux's, so a chip that is reset may be back before the manager looks. Then there is nothing to go round: it is given its ID and its table at once. In `chip reset` the manager keeps the chip out by holding its links down, so that the others are seen to do without it.

**Chips with no flash** are `guest_grid(rows=2, columns=2, boot=from_host)`, with `from_host` from `socpuppet.boards.boot`, and the driver boots them from [its two files](models/card-linux-driver.md#a-card-that-boots-from-its-host). A reset chip is gone round until the manager has had it booted:

```text
guest: grid: did write card 0's table: no way to card 1, to card 3 through card 2
...
guest: grid: did boot card 1 again, from its host
...
guest: grid: did write card 0's table: to card 1 straight, to card 3 through card 1
```

One whose firmware's file is damaged stays out, and the other three still reach each other, [as on the blade](blade.md#-with-linux-as-the-host).

**Why 16.** Each chip takes a slot of the guest's one PCI bus. The bus has 32, the machine QEMU plays (`q35`) takes two, and a guest wants some for its disks and shares, so `guest_grid` stops at 16. 💡 With nothing else in the guest, 30 were tried and worked (5 by 6), and QEMU refused the 31st: no slot. 🚧 More would need PCI bridges in the guest's machine, as the head node in the simulation has PCIe switches.

## Run it

```bash
PYTHONPATH=python uv run python examples/grid_answers.py
PYTHONPATH=python uv run python examples/grid_answers.py --rows 4 --columns 4
PYTHONPATH=python uv run python examples/grid_answers.py --rows 4 --columns 4 --every-to-every
PYTHONPATH=python uv run python examples/grid_answers.py --rows 4 --columns 4 --cache
```

It needs the build and numpy (`uv sync` brings it). A grid of 2 by 4 chips answers the prompt:

```text
The prompt: the puppet show begins
What the head node said, and of the links the first chip's alone:
  tokens em?kkkkk
  sent card to card1: 128 accesses, 262400 bytes, of which forwarded 0 accesses, 0 bytes
  sent card to card2: 128 accesses, 262400 bytes, of which forwarded 0 accesses, 0 bytes
  sent card to card3: 128 accesses, 262400 bytes, of which forwarded 0 accesses, 0 bytes
  sent card to card4: 128 accesses, 262400 bytes, of which forwarded 0 accesses, 0 bytes
  done
```

Every link carries the same. With `--cache` each carries 464 accesses and 30,624 bytes: [a key-value cache](#with-a-key-value-cache-on-the-chips). With `--every-to-every`, `card`'s link down its column to `card4` carries four times as much, three quarters of it for other chips.

To see the routes with no model in the way, have every pair of chips try each other:

```bash
PYTHONPATH=python uv run python examples/grid_show.py
PYTHONPATH=python uv run python examples/grid_show.py --rows 4 --columns 4 --cores 4
```

Every chip reads a word of every other's memory and writes one there, and the head node says how it went:

```text
The chips, each joined to all of its row and all of its column:
  card     card1    card2
  card3    card4    card5
What the head node said, and of the links the first chip's alone:
  reached 30 of 30 pairs
  sent card to card1: 4 accesses, 16 bytes, of which forwarded 0 accesses, 0 bytes
  sent card to card2: 4 accesses, 16 bytes, of which forwarded 0 accesses, 0 bytes
  sent card to card3: 6 accesses, 24 bytes, of which forwarded 4 accesses, 16 bytes
  done
```

💡 The counts show the rule at work. What `card` sent down its column to `card3` is mostly other chips' traffic: `card1` and `card2` reach `card3` through it. Along the row it forwards nothing, since every access goes along the row first, from the chip that made it.

In Python, `card_image` is the Zephyr firmware for the chips, and without it each chip runs 🎭 a stand-in, a simplified model of that firmware:

```python
import socpuppet as sp
from socpuppet.boards.grid import grid

run = sp.run_on_cores(
    grid, cores=1, rows=4, columns=4,
    until=lambda transcript: any(line.text == "done" for line in transcript.lines),
)
for line in run.transcript.lines:
    print(line.text)
```

**A script of your own for the head node.** `grid(..., script=...)` is what the head node does once it has found the chips: a function that is given the chips, the fabric manager, which has not brought the fabric up yet, and the IDs to give. 💡 `sp.run_on_cores` calls a board by its name in every process and hands it only what JSON can carry, so a script comes with a board of its own, at the top of a module:

```python
def my_grid(board, **arguments):
    grid(board, script=my_script, **arguments)


def my_script(cards, fabric, ids):
    yield from fabric.bring_up(ids)
    ...                                  # work for the chips
```

With `channels=2` each chip has two data channels, one for each of [two users of it](blade.md#two-users-of-one-card), and a script can open them: `tests/python/test_grid.py` has one user try every pair of chips while another has the last chip run a program of its own. With `engines=2` as well, neither waits for the other ([how, on the blade](blade.md#an-engine-for-each-of-them)): in the same file one user's model is split across the chips, and while a run of it waits on every chip but the first, another has the last chip answer the whole prompt.

**A chip that goes wrong.** With `errors=True` each chip [reports its errors](models/card-errors.md) to the head node, and saves a [crash dump](models/card-crashes.md) of a workload that crashes. With `telemetry=True` besides, each has [sensors](models/card-telemetry.md), and says how hot it is. 🧵 `grid` returns the chips themselves, by number, for Python to do to them what no host can, and [the blade](blade.md#run-it) does the same with its cards:

```python
def a_hot_grid(board, **arguments):
    def script(cards, fabric, ids):
        placed[1].sensors.engines.celsius = 91.5
        yield sp.wait(sp.ms(300))        # the chip looks ten times a second
        print((yield from cards[1].telemetry()).engines)

    placed = grid(board, script=script, errors=True, telemetry=True, **arguments)
```

⚠️ A chip is among them once it is placed, and only in the process it is placed in: so run such a board on one core (`cores=1`).

What crossed each link is said after the script, and then `done`, whatever the script does. `socpuppet.boards.grid_model` is one of these.

## How long it takes

**Bringing a grid up and trying every pair**, by the wall clock, on a quiet PC with 6 cores, each two threads (a Ryzen 5 7600X3D, with GCC 13). Each is the middle one of five runs, three for 15 by 15, from describing the board to the head node's `done`. On one core the whole grid is one simulator; on more, the chips are shared out among that many processes ([placement](placement.md)).

| Grid | Firmware | 1 core | 8 cores | A core for each chip and the head node, or 12 |
|---|---|---|---|---|
| 2 by 2 | 🎭 stand-in | 0.02 s | | 0.10 s (5) |
| 4 by 4 | 🎭 stand-in | 0.07 s | 0.18 s | 0.27 s (17) |
| 8 by 8 | 🎭 stand-in | 0.47 s | 0.63 s | 1.0 s (12) |
| 15 by 15 | 🎭 stand-in | 3.5 s | 4.8 s | |
| 2 by 2 | Zephyr | 0.04 s | | 0.10 s (5) |
| 4 by 4 | Zephyr | 0.15 s | 0.20 s | 0.28 s (17) |
| 8 by 8 | Zephyr | 0.78 s | 0.99 s | 1.1 s (12) |

⚠️ **More cores do not make this faster.** The head node tries the chips one at a time, so there is hardly any work to share out, and each access from one process to another costs a message: about 10 µs for a word, where an access within one kernel costs 1 µs ([what a crossing costs](../spikes/faster-simulations/README.md#what-a-crossing-costs)). The 15 by 15 grid shows it most: a try from one corner to the other is forwarded through 28 chips, each hop between two processes a message, and all its pairs take a third longer on eight cores than on one. 💡 It was ten times: a process of that grid has some 800 links to other processes, and it asked each of them something every time it looked for what had come, and handed the operating system all 800 to wait on every time it slept ([how that was found](../spikes/faster-simulations/README.md#a-crossing-part-by-part)). In one process an 8 by 8 grid takes 1.1 GB of memory with the stand-in and 2.2 GB with Zephyr, and 15 by 15 takes 3.8 GB with the stand-in, as measured on another machine.

**Answering the prompt**, measured the same way:

| Grid | Firmware | 1 core | 2 cores | 8 cores | A core for each chip and the head node, or 12 |
|---|---|---|---|---|---|
| 2 by 2 | 🎭 stand-in | 0.09 s | | | 0.20 s (5) |
| 4 by 4 | 🎭 stand-in | 0.27 s | 0.37 s | 0.52 s | 0.61 s (17) |
| 8 by 8 | 🎭 stand-in | 1.5 s | 1.6 s | 1.4 s | 1.5 s (12) |
| 2 by 2 | Zephyr | 0.13 s | | | 0.21 s (5) |
| 4 by 4 | Zephyr | 0.47 s | 0.53 s | 0.43 s | 0.61 s (17) |
| 8 by 8 | Zephyr | 2.9 s | 3.2 s | 1.8 s | 2.2 s (12) |

⚠️ **More cores make little of this faster**, though here the chips do compute at once. This model is tiny: a chip's share of a block is a few small multiplies, and then it has to hear from every neighbour before the next, so the processes mostly wait for each other. The 8 by 8 grid on the stand-in took 2.2 s of processor time on one core and 6.1 s spread over eight. 🎓 It is the bargain of any parallel program: cores pay when each has more to work out than to say. A bigger model may tip it, and that has not been measured.

💡 **What cores do speed up is loading the programs on Zephyr**, which is why its 8 by 8 grid answers in 1.8 s on eight cores and 2.9 s on one. The head node sends every chip its program before it waits for any ([`load_together`](blade.md#the-collectives)), and each chip's firmware checks its program and clears what it exports with its own CPU: on one core the 64 take turns, and on eight they work side by side. Each token then takes the 0.08 s it takes on the stand-in.

- **Loading was once nearly all of it**: 10 s of 11.7 s for the 8 by 8 grid, when the chips' firmware was built for size, whose C library clears the megabyte a program exports a byte at a time, on a CPU that is itself simulated. Built for speed it clears by words, and the grid answered in 3.1 s in one kernel.
- **With 17 processes on 12 threads, a process that waits for a reply no longer holds a core the one answering needs.** A wait spins for a moment before it sleeps, which pays while every process has a core; a process whose spins bring nothing while the system keeps taking its core for others stops spinning ([how](models/process-bridge.md#what-it-does)). That column of the 4 by 4 grid was 0.75 s on the stand-in and is 0.61 s.
- ⚠️ **Two builds of the same code differ by a twentieth or so**, by where the compiler happens to put things, so read a difference of that size between two rows for nothing. [The spike](../spikes/faster-simulations/README.md) has each of these changes measured against what it changed.

### On two machines

🧵 `other_machines=` puts rows of the grid on another machine ([placement.md](placement.md#across-machines)). The board lists the head node and then the chips row by row, so eight cores in all hold the head node with row 0, and then a row each. With four cores here and four there, rows 0 to 3 are here and rows 4 to 7 are there:

```python
run = sp.run_on_cores(
    grid_model, cores=4, rows=8, columns=8, until=the_head_node_is_done,
    other_machines=[sp.Machine("other.local", cores=4,
                               python=".venv/bin/python",
                               directory="code/socpuppet")],
)
```

The 64 chips answer with the same eight letters, `em?kkkkk`, each sends each of its 14 neighbours its parts, 114,688 accesses in all, and none passes anything on: where a chip runs changes nothing that the head node can count.

**What crosses.** A row's links stay inside its process. Every link of a column joins two processes, 224 of the 448, and so does the PCIe link of each of the 56 chips outside the head node's process: 280 process bridges. Between the two machines there are 160 of them: each of the 32 chips here has a link to each of the 4 chips of its column there, which is 128, and the head node has a PCIe link to each of the 32 chips there. For one answer this machine's network card counted about 47 MB each way.

The seconds an 8 by 8 grid took to answer, the middle one of three runs with the quickest in brackets. It was run from two machines in turn, a desktop and a Mac, each with the same other machine. ⚠️ The whole table is older than the changes [above](#how-long-it-takes), and has not been measured again. Every column is from before a process looked at its pipes, and slept on them, for less, and before a wait stopped spinning on a core its answer needed, which is what its rows of several processes pay for. The Zephyr columns are also from when the chips' firmware was built for size and the head node loaded one chip at a time:

| Where the chips are | 🎭 stand-in, from the desktop | Zephyr, from the desktop | 🎭 stand-in, from the Mac | Zephyr, from the Mac |
|---|---|---|---|---|
| in one kernel | 1.6 (1.5) | 10.4 (8.7) | 3.6 (3.6) | 22.9 (22.8) |
| a row to a process, eight here, over sockets | 2.7 (2.6) | 13.2 (11.7) | 9.9 (9.7) | 40.1 (40.0) |
| the same over SIL Kit | 6.1 (5.2) | 21.6 (15.4) | 12.2 (12.2) | 42.0 (41.7) |
| four rows here, four on the other machine | 41.5 (40.3) | 60.1 (55.7) | 13.1 (13.1) | 36.9 (36.6) |
| seven rows here, one on the other machine | 26.4 (23.7) | | 13.2 (12.9) | |

How to read it: the desktop has 24 cores, and its other machine is 2 ms away as `ping` counts a round trip, through a third machine. The Mac is an Intel Mac Pro with 8 cores, each two threads, and its other machine is on a cable of its own, 0.3 ms away. The other machine is the same in both, a PC with 6 cores, each two threads, running Linux. With the Mac as the desktop's other machine, further off and less steadily (2.5 to 64 ms), four rows there took 47.7 s (42.6) on the stand-in and 62.4 s (61.9) on Zephyr. ⚠️ The desktop was busy with other work, 3 to 18 programs wanting its cores, and the other machine was shared for some of the Mac's last runs, so read these for which is the larger. The Mac's own load was 1.6 to 4.2.

- **A second machine is slower than one kernel, as more cores are**, and for the same reason: a chip's share of this model is a few small multiplies, and then it waits to hear from its 14 neighbours. One kernel answers in 1.6 s, bringing the fabric up included, and the answer is 64 all-reduces: so all 64 chips' work for one block of a layer is 25 ms at most and a chip's share under half a millisecond, and for that share a chip sends 14 parts and 14 marks, half of them to other processes.
- **How far away the other machine is matters more than how much crosses.** With seven rows here and one there, less than half as much crosses the network (20 MB each way), and it takes two thirds as long from the desktop and as long from the Mac. 💡 That fits each all-reduce waiting for its slowest part, a round trip on the network paid once a part and not once a byte; it has not been traced.
- **On a cable of its own, another machine costs little more than SIL Kit does on one**: 13.1 s against 12.2 s from the Mac. For Zephyr there, two machines beat eight processes on the Mac alone, 36.9 s against 40.1 s, and still lose to one kernel's 22.9 s.
- **What would make a second machine pay**: more to work out between two crossings, or less room on one machine than the board needs. A chip would need many times this model's arithmetic in a block before a round trip of a millisecond or two stopped showing, and then every core of both machines would have work. 💡 Memory is the plainer reason: 64 Zephyr chips take 2.2 GB in one kernel here, and chips with a model of real size each could pass what one machine has. Neither has been measured.

⚠️ **A process may have only so many descriptors open**, the numbers it knows its sockets and files by: 256 on macOS, until it asks for more. This grid on eight cores has 280 links between processes, 112 of them the first process's, and on the Mac it ended with "Too many open files" until `sp.run_on_cores` and each far process asked for as many as they may ([placement.md](placement.md#place-it-and-run-it)).

## Test it

| To see | Run | It needs |
|---|---|---|
| Every chip reaching every other, and each link's counts being the rule's: 2 by 2, 2 by 3, 4 by 4 and 8 by 8, in one kernel and placed onto cores | `uv run pytest tests/python/test_grid.py -rA` | the build; the Zephyr firmware for its Zephyr part |
| The chips answering the prompt with one card's tokens: 2 by 2 to 8 by 8, on the stand-in and on Zephyr, in one kernel and placed onto cores; every chip's logits being the same; and what crossed the links, each way of adding up | `uv run pytest tests/python/test_grid_model.py -rA` | the build and numpy; the Zephyr firmware for its Zephyr part |
| An 8 by 8 grid with four of its rows on another machine: the same tokens, and each chip sending each neighbour its parts and passing nothing on. On a 🎭 stand-in for the machine, and on a real one reached by ssh | `uv run pytest tests/python/test_across_machines.py tests/python/test_on_two_machines.py -k Grid -rA` | SIL Kit ([setup](setup.md#7-sil-kit-optional)) and numpy; for the second, the machine the environment names ([how](placement.md#setting-up-the-other-machine)); the Zephyr firmware for its Zephyr part |
| The all-reduce and the all-gather by rows and then columns alone, on 2 by 3 chips, and the all-reduce on one row and one column | `uv run pytest tests/python/test_collectives.py -k Grid` | the build and numpy; the Zephyr firmware for its Zephyr part |
| A link down, a chip reset, a chip late: every chip that can be reached reaches every other by the detours, and then the plain ways, at 2 by 2, 2 by 3, 3 by 3 and 4 by 4; and at 4 by 4 the chips answering the prompt after each, on the stand-in and on Zephyr | `uv run pytest tests/python/test_grid_scenarios.py` | the build and numpy; the Zephyr firmware for its Zephyr part |
| 🐧 Linux bringing up a 2 by 2 and a 4 by 4 grid through the card's driver, held to the same counts, and a second program asking whether the fabric is ready | `uv run pytest tests/python/test_qemu_guest.py -k GridUp -rA` | libvfio-user, QEMU 10.1, the guest ([setup](setup.md#8-vfio-user-optional)); the Zephyr firmware for its Zephyr half |
| 🐧 Linux mending a link, a chip reset and a chip late: at 2 by 3 every chip reaching every other by the detours and after them, and at 4 by 4 the chips answering the prompt | `uv run pytest tests/python/test_qemu_guest.py -k GridGoes -rA` | libvfio-user, QEMU 10.1, the guest |
| The same grid from this machine's Python, with no guest, and served from a process of its own | `uv run pytest tests/python/test_guest_accelerator.py tests/python/test_served_grid.py` | libvfio-user; the Zephyr firmware for its Zephyr part |
| 🧵 A tiny Llama compiled by PyTorch's backend and split across a 4 by 4 grid, by rows and then columns, with PyTorch's tokens and nothing passed on | `uv run pytest tests/python/test_torch_on_a_grid.py -rA` | libvfio-user, PyTorch; the Zephyr firmware for its Zephyr part |
| 🧵 vLLM serving a model split sixteen ways from a 4 by 4 grid, with plain vLLM's tokens | `uv run pytest tests/python/test_vllm_on_a_grid.py -rA` | libvfio-user, vLLM, 16 GB of memory free; the Zephyr firmware for its Zephyr part |
| 🐧 The same with vLLM on Linux in the QEMU guest, through the card's driver: in one process and with a row of chips to a core; and a link down or a chip's reset, between two requests and in the middle of one | `uv run pytest tests/python/test_vllm_in_the_guest.py -k Grid -rA` | libvfio-user, QEMU 10.1, the guest, the vLLM guest, vLLM, 20 GB of memory free; the Zephyr firmware for its Zephyr part |
| The fabric manager alone: tables, wiring it was not told, links that are not a grid's, the ready marks | `uv run pytest tests/python/test_grid_fabric_manager.py` | the build |
| Its mending, with each fault coming exactly when the test says: any link, any two links, any chip, any two chips | `uv run pytest tests/python/test_grid_mending.py` | the build |

🎓 The words arriving would not show which way they went. So the first test works out what each link should have carried if everything goes along the row and then down the column, and compares every forwarder's counters with it.

## What it leaves out

- **Both splits at once.** 🎓 A deployment with more accelerators than heads splits a model layer by layer along each row, say, and as a pipeline down the columns. A program has one communicator, for one group, so this is not built.
- **All-reduces for big tensors.** Each chip sends whole parts, which suits the 4 KiB ones here. For big ones real libraries send pieces around a ring, along each row and then each column.
- **A job on fewer chips.** A chip that is away is waited for, and one that will not boot is an error. A model split afresh for the chips that are left would go on without it.
- **A chip on Zephyr that is reset under Linux and boots from its own flash.** `guest_grid` has no flash to give its chips, so under Linux the scenarios are on 🎭 the stand-in, and one, `chip reset between jobs`, on Zephyr's chips [with no flash](#chips-that-boot-from-the-head-node) too; in the simulation they are on both. Under vLLM a Zephyr chip is reset in the guest too, its chips served from a process of the simulation's, which gives each its ROM ([vLLM on Linux](vllm-in-the-guest.md#when-a-chip-or-a-link-of-the-grid-fails)).
- **A chip that is not there at all.** A late chip is one whose links are late: the head node asks every chip its serial number, so each has to answer over PCIe.
- **A chip that is reset again while it answers the manager.** The manager then waits for an answer that will not come, whatever its `timeout`, as the blade's does.
- 🚧 **Tending the grid under vLLM from this machine's Python.** 🐧 On Linux in the QEMU guest the plugin's operator tends a grid's fabric while vLLM serves, and vLLM comes through a link down and a chip's reset ([how](vllm-plugin.md#on-a-grid)). With vLLM's workers in this machine's Python nobody can tend it: each forwarder is in its chip, and a chip's socket takes one client, the chip's worker ([what the grid leaves out](vllm-plugin.md#what-the-grid-leaves-out)). Linux on the simulated RISC-V host has not brought a grid up either.
- **Both ways at once.** Two chips that share neither a row nor a column have two shortest ways between them. The second is only a detour here; a real grid may use both, to spread its traffic.
- **Time.** An access crosses at once however many links it takes, so a grid here says whether the software is right, not how fast a real one would be.
- **A third dimension.** Grids joined to each other would be *scale-out*, a network between servers, which is another fabric with other software.

## Under the hood

- `python/socpuppet/boards/grid.py` is the board, one SoC for each chip and one for the head node. The PCIe switches are in the head node's SoC: on a real machine they are chips of their own, and here that leaves one process to cross on the way to a chip and not two.
- `python/socpuppet/grid_fabric_manager.py` is the fabric manager, and `python/socpuppet/grid_routing.py` the rule its tables are made by.
- `python/socpuppet/boards/grid_model.py` is the grid with a model to answer with, `python/socpuppet/transformer.py` the model and its splits, and `python/socpuppet/collectives.py` the all-reduce.
- The head node's PCIe windows are bigger than the other boards', with room for all 256 buses (`WINDOWS_FOR_EVERY_BUS`), at the addresses QEMU's `virt` machine has its own. Its [MSI receiver](models/msi-receiver.md), which takes the chips' interrupts, has 32 numbers and keeps two for each chip, so past 16 chips they share them, and the driver of each looks at its own chip before it waits.
