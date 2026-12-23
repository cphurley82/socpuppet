# Lab: the grid, chips joined with no switch 🧪

Join AI accelerator chips to each other in rows and columns, watch one reach another through the chip between, have sixteen of them share a model, take a link down and follow the detour, and reset a chip in the middle of a job. Each step is a command and a few things to look at; the why is a link away. Plan on half an hour.

🌱 Do [the blade's lab](blade.md) first if you can: it has four accelerators joined through a switch, and this lab says what changes when the switch is taken away. The words are defined in [Scale-up, from the start](../scale-up.md#the-words). The few this lab leans on:

- A **chip** here is one accelerator, the blade's *card* with one part more. The code and the output call it `card`.
- A **scale-up link** is the fast link the accelerators share a model across. On the grid each link joins two chips, with nothing in the middle.
- The **head node** is the computer that manages the chips. It reaches each one over PCIe, the link a computer has to its plug-in devices, and carries none of what the chips say to each other.

Every command is run from the top of a checkout. 🎭 Every step runs on stand-ins (simplified models that hold a block's place): the head node is a Python script, and each chip's firmware is a Python script where a real chip runs Zephyr. So the lab needs no firmware built, and each run takes about a second. The last step swaps the real firmware in.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. Six chips, and every one reaches every other

```sh
PYTHONPATH=python uv run python examples/grid_show.py
```

A grid of 2 rows by 3 columns. Each chip has a link to the other two of its row and to the one other of its column, three links in all. The head node brings the fabric up, and then every chip reads a word of every other's memory and writes one there.

| Look at | What you are looking at |
|---|---|
| `card     card1    card2` over `card3    card4    card5` | The six chips, as they are wired. 💡 The first has no number: they are `card`, `card1` … `card5`, row by row |
| `reached 30 of 30 pairs` | Six chips each tried the five others. `card` and `card4` share neither a row nor a column, so they have no link: what one sends the other goes along `card`'s row to `card1`, which is in `card4`'s column, and `card1` **forwards** it, sends it out again down the column. `card1`'s firmware never hears of it: a small switch inside each chip, its [forwarder](../models/scale-up-forwarder.md), does it ([how a chip reaches another](../grid.md#how-a-chip-reaches-another)) |
| `sent card to card1: 4 accesses, 16 bytes, of which forwarded 0 accesses, 0 bytes` | Each forwarder counts what it sent out of each of its links, and how much of that was other chips' traffic passing through. An *access* is one read, one write or one atomic (a read and a write of one word that nothing comes between). Along its row, `card` forwarded nothing |
| `sent card to card3: 6 accesses, 24 bytes, of which forwarded 4 accesses, 16 bytes` | Down its column, four of the six accesses were not `card`'s own: `card1` and `card2` each reach `card3` through `card`. That is the rule at work: **along the row first, then down the column**, for everybody |

Things to try:

- `--rows 4 --columns 4`, and then `--rows 8 --columns 8`: 240 pairs, and then 4,032, and still no pair is more than two links apart. Count the `sent card to` lines: a chip of an 8 by 8 grid has 14 links. That is the bargain of this shape: no switch to buy, and more links on every chip as the grid grows ([how big](../grid.md#how-big)).
- `--rows 16 --columns 16`: refused, and the error says why. One head node has room for 239 chips.
- Before you run `--rows 3 --columns 3`, work out how many of the accesses `card` sends down to `card3` are forwarded.

## 3. The chips share a model

```sh
PYTHONPATH=python uv run python examples/grid_answers.py --rows 4 --columns 4
PYTHONPATH=python uv run python examples/grid_answers.py --rows 4 --columns 4 --every-to-every
```

Sixteen chips share a small transformer (a toy language model of socpuppet's own, with made-up weights) and answer the prompt `the puppet show begins` with eight more letters. Every chip holds a share of every layer, so after each block of each layer the chips add their partial results up: an *all-reduce*, where every chip contributes a tensor and every chip ends with the sum.

| Look at | What you are looking at |
|---|---|
| `tokens em?kkkkk`, both times | The eight letters. They mean nothing, since the weights are random numbers; what matters is that sixteen chips give the eight that one card gives alone, which the example checks against numpy before it ends |
| `sent card to card1: 128 accesses, 262400 bytes, of which forwarded 0 accesses, 0 bytes`, on all six links, the first time | The grid's way to add up: **along each row, and then down each column**. Each chip sends its part to the three others of its row, each adds its row up, and then each sends that sum to the three others of its column. A chip only ever sends to a neighbour, so nothing is forwarded ([how the chips add up](../grid.md#how-the-chips-add-up)) |
| `512 accesses` on every link, and `forwarded 384 accesses` down the column, the second time | `--every-to-every` is the blade's way: each chip sends its part straight to all fifteen others. Nine of the fifteen share neither its row nor its column, so they go through a chip between. The answer is the same, each link carries four times as much, and three quarters of what a column's link carries is somebody else's |

💡 That is why a library of collectives has to know the shape of its fabric. Through a switch every card is as near as the next; on a grid, sending to a chip that is not a neighbour takes room on two links, one of which the chip between wanted for itself.

Things to try:

- `--rows 8 --columns 8`: sixty-four chips, the most this small model can be split across, and the same eight letters.
- `--cache`: each chip keeps a *key-value cache*, its own notes on the tokens it has already seen, so each run is given one new token and not the whole text so far ([what that is](../blade.md#the-key-value-cache)). The same eight letters, and each link now says `464 accesses, 30624 bytes`: more accesses, since every letter of the prompt is a run of its own now, and a little under an eighth of the bytes, since each part sent is one position's numbers.
- `--rows 2 --columns 3`: refused, with an error that says which numbers of chips the model can be shared among, and why.

## 4. A link goes down, and everything goes round it

```sh
PYTHONPATH=python uv run python examples/grid_mend.py
```

Nine chips, 3 by 3, and the link between `card` and `card1` goes down. The script that does it, and the head node's `sp.GridFabricManager` that mends it, are in `examples/grid_mend.py`. The head node's lines read as a story: `fault` is what went wrong, `saw` is what the fabric manager found when it looked, and `did` is what it did about it.

| Look at | What you are looking at |
|---|---|
| `brought up: reached 72 of 72 pairs, and card sent card1 6 accesses` | All is well: nine chips each reach the eight others, and the link that is about to go carries its share |
| `fault: card's forwarder holds its link to card1 down` | The fault, done behind the fabric manager's back by a write to a register of `card`'s forwarder, which is how this model pulls a cable out |
| `saw card 0's link to card 1 go down, on port 1` and `did mark the fabric not ready` | What `fabric.mend()` found. From here until `did mark the fabric ready`, the head node's runtime refuses to load a new program that uses the links |
| `did write card 0's table: to card 1 through card 2, to card 4 through card 3, to card 7 through card 6` | The **detours**. Each forwarder has a table, which says which link leads to each other chip. Three of `card`'s entries used that link: for `card1` itself, and for the two chips beneath `card1`. Now `card1` is reached by the other chip of the row, and the two beneath it by going down `card`'s own column first. Only the two chips at the ends of the link have their tables changed ([the way round](../grid.md#the-way-round)) |
| `did reset the link between cards 0 and 1, and it trained again` and then `to card 1 straight` | A mend also resets a link it finds down. This one comes up again, so the manager puts the plain ways back at once |
| `did keep the link between cards 0 and 1 down, as the fabric manager holds it` | So that the detour can be watched, the script then has the manager hold the link down itself (`fabric.hold_down(0, 1)`), as an operator does with a link that needs looking at. A mend leaves such a link alone |
| `held down: reached 72 of 72 pairs, and card sent card1 0 accesses` | Every chip still reaches every other, and the link carried nothing: it all went round |
| `let up: reached 72 of 72 pairs, and card sent card1 6 accesses` | `fabric.let_up(0, 1)`, another mend, and everything is as it was |

🎓 What the detour costs a real grid is in [the way round](../grid.md#the-way-round): going along the row first, for everybody, is what rules a deadlock out, and a detour goes down a column first.

Things to try:

- `--rows 2 --columns 2`. With only two chips in a row there is no other chip of the row to go by. Read the table that is written: the way from `card` to `card1` is now three links, round by both the other chips.
- `--scenario "late chip"`: `card1`'s links are not up when the fabric is made. The fabric comes up without it, the other eight reach each other (`56 of 56 pairs`), and when its links come up it is given its ID and brought in.

## 5. A chip is reset in the middle of a job

```sh
PYTHONPATH=python uv run python examples/grid_mend.py --scenario "chip reset mid-job" --rows 4 --columns 4
```

Sixteen chips are answering the prompt of step 3 when `card1` is reset. A chip that is reset forgets everything: its address on the links (its *accelerator ID*), its table, and the program it was running.

| Look at | What you are looking at |
|---|---|
| `saw card 1's run was lost to a reset of its card`, and `ABORTED` for the other fifteen | The job breaks. `card1` cannot answer for a run it has forgotten, so the head node's runtime says so itself. The others were waiting for `card1`'s part, which will not come, and the head node aborts their runs. No run hangs: each ends, and says how and at which step of its program |
| `saw card 1 with an empty table: it was reset, and has lost its ID too` | How the manager knows a reset chip from a link that went down: it reads the chip's forwarder, and the table is gone |
| `did write card 4's table: no way to card 1`, for every chip | While `card1` is away the others are told there is no way to it, and go round it to reach each other |
| `did give card 1 its ID 0x101`, then a table for every chip | Its firmware has started again and its links have trained, so it is brought back in: its ID, its own table, and everybody's way to it |
| `did load every card's program again` | Every chip's, not `card1`'s alone: an all-reduce that was cut short leaves each chip's count of what has arrived half done, and a fresh load starts it from nothing ([a job comes through it](../grid.md#a-job-comes-through-it)) |
| `tokens em?kkkkk` | The same eight letters as before anything went wrong |

Things to try:

- `--scenario "chip reset between jobs"`: no job was running, so no count was left half done, and the last lines say `did load card 1's program again`: only the chip that forgot its program needs it.
- `--scenario "link down mid-job"`: the job breaks the same way, and is answered twice more: once by the detour, and once more when the link is let up. The line after each `tokens` line says what the link that went down carried for those letters: `for them card sent card1 0 accesses` by the detour, and `128 accesses` once it is up again.

💡 A fault "mid-job" lands at a moment. The example runs the grid on one core, where the moment is the same every time, so the step numbers in its lines are too.

## 6. Place it onto cores

```sh
PYTHONPATH=python uv run python examples/grid_show.py --rows 4 --columns 4 --cores 1
PYTHONPATH=python uv run python examples/grid_show.py --rows 4 --columns 4 --cores 4
```

SystemC, the simulation kernel under socpuppet, runs on one thread. So to use more of this machine's cores, the grid's seventeen SoCs (sixteen chips and the head node; an SoC, a system on a chip, is one chip's worth of CPU, memory and devices) are shared out among that many processes, and a link between two processes is carried over a socket by a [process bridge](../models/process-bridge.md). `--cores` is the budget ([a board on a budget of cores](../placement.md)).

| Look at | What you are looking at |
|---|---|
| The same `reached 240 of 240 pairs` and the same `sent` lines, at 1 and at 4 | The placement changes how the simulation runs, never what the grid does. The same counts from different placements are a second opinion on the model |

⚠️ Do not expect more cores to be faster here. The head node tries the chips one at a time, so there is hardly any work to do side by side, and each access from one process to another costs a message ([how long it takes](../grid.md#how-long-it-takes)).

## 7. The tests behind all this, and the real firmware

```sh
uv run pytest tests/python/test_grid_fabric_manager.py tests/python/test_grid_mending.py -q
uv run pytest tests/python/test_grid.py tests/python/test_grid_scenarios.py -q -rA
```

- The first plays the fabric manager against a fake grid with no simulator at all, so that each fault comes exactly when the test says: any link, any two links, any chip, any two chips.
- The second is steps 2, 4 and 5 as tests. It does not take the chips' word that they reached each other: it works out what every link should have carried if everything goes along the row and then down the column, or by the detour, and compares every forwarder's counters with it. `-rA` prints its report at the end: for each size and placement, how long this machine took and what crossed the links. The tests that need the chips' real firmware are skipped, and say so.

🎓 To put the chips' real firmware in, a Zephyr application on each chip's own simulated CPU, build the firmware once and run the same tests again:

```sh
uv run firmware/build.py rom zephyr      # the boot ROM and the Zephyr images, the chips' among them: a while, the first time
uv run pytest tests/python/test_grid.py tests/python/test_grid_scenarios.py -q -rA
```

Now each chip boots Zephyr and its firmware trains its links, and the head node's software is the same Python as before. A chip that is reset boots again from its ROM, as a real one does.

## Where next

- [The grid](../grid.md) is the whole story: the wiring, the routes, the all-reduce, every step of a mend, and what the model leaves out.
- [The scale-up forwarder](../models/scale-up-forwarder.md) is the small switch inside each chip, register by register, with three chips in an L as its smallest case.
- 🐧 [With Linux as the head node](../grid.md#-with-linux-as-the-head-node) has the same fabric manager bring a grid up from a real Linux, through the chip's kernel driver.
- 🧵 [vLLM on a grid of sixteen](../vllm-plugin.md#on-a-grid-of-sixteen) serves a real model from a 4 by 4 grid.
