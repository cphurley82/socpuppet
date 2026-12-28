# Lab: the blade and its scale-up link 🧪

Bring four AI accelerator cards up on a scale-up link, have them add a tensor up between them, break a link and watch the host's software mend it, then have the whole blade answer a prompt, split two ways, on one core and on five. Each step is a command and a few things to look at; the why is a link away. Plan on half an hour, and read [Scale-up, from the start](../scale-up.md) first if the words are new: a *blade* is one server of an AI rack, its *cards* are the accelerators in it, and the *scale-up link* is the fast link the cards share a model across.

Every command is run from the top of a checkout. 🎭 Every step runs on stand-ins (simplified models that hold a block's place): the host is a Python script, each card's firmware is a Python script where a real card runs Zephyr, and the switch passes every access straight on. So the lab needs no firmware built, and each run takes about a second. The last step swaps the real firmware in.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. Bring the fabric up, and add a tensor across it

```sh
PYTHONPATH=python uv run python examples/blade_fabric.py
```

A *fabric* is the cards and the switch that joins them, once each card has an address and the switch knows the way to each. The script, `examples/blade_fabric.py`, is the host. It prints four acts:

| Look at | What you are looking at |
|---|---|
| `1. Before the fabric is up, the runtime refuses the program` | A program that uses the link is refused until the fabric is ready: a card with no address could not say who it is to the others. The host's runtime asks the fabric manager before it sends the card anything, and the refusal says what to do about it |
| `card 2: serial number 2, on the switch's port 2, accelerator ID 0x3c` | What `fabric.bring_up(IDS)` did. Each card's firmware trained its own link as it started, and told the switch its serial number. The fabric manager, software on the host, matched each serial number to a port of the switch, gave each card an *accelerator ID* (its address on the link), and wrote the switch a *route* for each ID ([how a fabric comes up](../models/scale-up-link.md#how-a-fabric-comes-up)) |
| `card 0: [1111. 2222. 3333. 4444.]`, four times | An *all-reduce*: each card started with a part of its own (`PARTS` in the file), sent it to the other three, and added the four up. Every card has the same sum, and the host carried none of it ([the collectives](../blade.md#the-collectives)) |
| `card 0: 3 writes, 3 atomics, 0 reads, 60 bytes` | The switch counts what each card sends. A card sent its 16 bytes to three others, 3 writes, and after each added one to a word in the other card's memory to say "it has landed", 3 *atomics* (an atomic is a read and a write of one word that nothing can come between) of 4 bytes: 3 × (16 + 4) = 60 |

Things to try, in the file:

- Change an ID in `IDS` to another number below 1024 (an ID is ten bits), and run it again: the sum is the same, since a program names its peers by whatever IDs it was written with. Give two cards one ID and the fabric manager refuses before it touches a card, saying which two: the switch routes an ID to one port only.
- Make each part eight floats instead of four, and work out the bytes before you run it.

## 3. Break a link, and watch the host mend it

```sh
PYTHONPATH=python uv run python examples/blade_mend.py
```

The same four cards, and this time card 2's link goes down, twice, in two different ways ([when a link changes](../models/scale-up-link.md#when-a-link-changes)).

| Look at | What you are looking at |
|---|---|
| `2. Card 2's link goes down, behind the manager's back` | A fault: the script writes the switch's register itself, which is how this model knocks a cable loose |
| `saw card 2's link go down, on port 2` … `did mark the fabric ready` | What `fabric.mend()` saw and did, a line each: `saw` is what it found when it looked at the switch, `did` is what it did about it. It marked the fabric not ready, took the card out of the fabric (its route is removed), reset the port so the link trained again, put the route back and marked the fabric ready ([mending](../models/scale-up-link.md#mending-fabricmend)) |
| No `did give card 2 its ID` | The card itself was never reset, so it still has its ID. Only the route needed putting back |
| `did keep port 2 down, as the fabric manager holds it` | The second way: `fabric.hold_down(2)` is the manager taking a card out on purpose, as an operator does for service. `mend()` leaves such a port alone, and marks the fabric ready without the card |
| `card 0's run ended NO_ROUTE at step 2` … `card 2's run ended LINK_DOWN at step 0` | The four try to add up anyway. Cards 0, 1 and 3 are refused by the switch, which has no route to card 2's ID; card 2 is refused by its own port, whose link is down. No run hangs: each ends, and says why and at which step of its program ([how an access is refused](../models/scale-up-link.md#how-an-access-is-refused)) |
| `4. The port is let up. A link changed: True.` | `fabric.watch()` waits until the switch interrupts the host to say a link has changed, which is the manager's cue to `mend()` again |
| `saw card 2's link come up, on port 2` and `did route ID 0x3c to port 2` | The card is brought back in, and the four add up again |

Things to try, in the file:

- Take out the first `fabric.mend()` in the file: change the line `found["mend a fault"] = yield from fabric.mend()` to `found["mend a fault"] = []`. That is the mend of the fault in the output's line 2, the link held down. The next sum fails, and the error says how each card's run ended: `LINK_DOWN` this time, not `NO_ROUTE`, since the route to card 2 is still there and its link is not.
- Change `UNLUCKY` to 0 or 3, and read the step numbers again: which card is refused where depends on the order each sends in.

## 4. The whole blade answers a prompt, split two ways

```sh
PYTHONPATH=python uv run python examples/blade_show.py
PYTHONPATH=python uv run python examples/blade_show.py --split "pipeline parallel"
```

Now [the blade](../blade.md): a host, the switch and four cards, six SoCs in all, and a small transformer (a toy language model of socpuppet's own, with made-up weights) shared out among the four cards. The host brings the fabric up, has the cards answer the prompt `the puppet show begins` with eight more letters, and prints what it did. With no `--cores`, the example shares the six out between two processes; step 5 changes that.

| Look at | What you are looking at |
|---|---|
| `process 0: host, switch, card` and `process 1: card1, card2, card3` | Where the six SoCs ran: in two processes of this machine, the example's default, which step 5 changes. An SoC (system on a chip) is one chip's worth: its CPU, memory and devices |
| `tokens em?kkkkk`, both times | The eight letters. They mean nothing, since the weights are random numbers; what matters is that both splits give the same eight, the ones numpy gives on its own, which `tests/python/test_blade.py` checks |
| `sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes` | 💡 The blade names its four cards `card`, `card1`, `card2` and `card3`: the first has no number. *Tensor parallel*, the default: every card holds a quarter of every layer, and the four all-reduce twice a layer. Each card sends 787 KB for eight letters ([split layer by layer](../blade.md#split-layer-by-layer)) |
| `sent card: 8 writes, 8 atomics, 0 reads, 32800 bytes` and `sent card3: 0 writes` | *Pipeline parallel*: each card holds whole layers and passes its result on to the next, once a letter. 24 times fewer bytes, and the last card sends nothing: its result goes to the host, over PCIe ([split as a pipeline](../blade.md#split-as-a-pipeline)) |
| `refused This program reaches other cards` … | The host tries a program before the fabric is up, as in step 2, to show the refusal |

💡 That is the trade a real deployment weighs: tensor parallel keeps all four cards busy at once and needs a fast link; a pipeline needs very little link, and each card waits for the one before ([reading the report](../blade.md#reading-the-report)).

## 5. Place it onto cores

```sh
PYTHONPATH=python uv run python examples/blade_show.py --cores 1
PYTHONPATH=python uv run python examples/blade_show.py --cores 5
```

SystemC, the simulation kernel under socpuppet, runs on one thread. So to use more of this machine's cores, the blade's six SoCs are shared out among that many processes, each with a kernel of its own, and a link between two processes is carried over a socket by a [process bridge](../models/process-bridge.md). `--cores` is the budget ([a board on a budget of cores](../placement.md)).

| Look at | What you are looking at |
|---|---|
| The same `tokens` and the same `sent` lines at 1, 2 and 5 | The placement changes how the simulation runs, never what the blade does. The same answer from different placements is a second opinion on the model |
| The `process` lines, for each budget | The placement. With 1, all six SoCs are in one process. With 2 (step 4), the host, the switch and the first card share one, and the other three cards the second. With 5, the host and the switch share one and each card has its own ([the picture](../blade.md#run-it), [the rule](../placement.md#the-rule)) |

⚠️ Do not expect more cores to be faster here. On the stand-in firmware the job is a fraction of a second, less than four more processes cost to start. Cores pay once each card has a CPU of its own to simulate, running Zephyr: step 8's report gives each run's time.

## 6. Things go wrong

```sh
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --scenario "link down"
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --scenario "card reset"
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --scenario "card reset mid-job"
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --scenario "route to nobody"
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --scenario "late card"
```

Five scenarios, each a fault and the host's software recovering from it, with the model's answer at the end to show the blade is whole again. The host's lines read as a story: `fault` is what went wrong, `saw` what the host's software noticed, `did` what it did. [When things go wrong](../blade.md#when-things-go-wrong) has a diagram for each.

| Scenario | Look at |
|---|---|
| `link down` | Every run ends rather than hangs: with `LINK_DOWN`, or `ABORTED` by the host because the group had failed. Then a `mend`, as in step 3, and `did load every card's program again` |
| `card reset` | `did give card 2 its ID 0x3c`: this time the card was reset, so it forgot its ID and its program. Only card 2's program is loaded again; the other three kept theirs |
| `card reset mid-job` | `saw card 2's run was lost to a reset of its card`: the card cannot answer for a run it has forgotten, so the host's runtime says so itself |
| `route to nobody` | `NO_ROUTE at step 12`, and not one `saw` or `did` line about a link: the fabric manager looked and found nothing to mend. The fabric was fine, and the program was wrong; the fix is the right program |
| `late card` | The fabric comes up with three cards, which add up without the fourth; the fourth's link comes up, the manager brings it in, and the three's programs are not disturbed |

💡 The two mid-job scenarios do their fault once three of the four runs have started, waiting for the fourth's part, so no run is over when it comes. Which step each had reached, and whether it says `LINK_DOWN` or `ABORTED`, depends on the moment. On one core the moment is always the same; on more, those vary from run to run, and the story does not.

🐧 The same five are mended by Linux too, in a QEMU guest that reaches the cards through their kernel driver, if this machine has one built ([setup, step 8](../setup.md#8-vfio-user-optional)):

```sh
uv run pytest tests/python/test_qemu_guest.py -k "GoesWrong and stand-in" -q -rA
```

Look for the same `fault`, `saw` and `did` lines, said this time on the guest's console; [with Linux as the host](../blade.md#-with-linux-as-the-host) says what the kernel adds.

## 7. Cards that boot from the host

```sh
PYTHONPATH=python uv run python examples/blade_boot.py
```

These four cards have no flash, so the host hands each its firmware, at the start and after every reset ([how](../models/accelerator-card.md#a-boot-from-the-host)). Card 2 is reset twice, and the second time the host's copy of the firmware is damaged.

| Look at | What you are looking at |
|---|---|
| `rom: stand-in loader: 25 bytes …` and `loader: stand-in firmware: 27 bytes …` | The card's *boot log*. Its ROM took a small program, the loader, from the host, and the loader took the firmware |
| `did boot card 2 again, from its host` | After a reset the card waits in its ROM, and its link stays down until the fabric manager boots it. The rest is step 3's mend, with the ID given again because the reset took it |
| `card 2 refused the firmware` and `bad CRC` | The loader adds up the bytes it was given, and they do not come to the sum in the image's header. It will not run them |
| `3 cards add up: [ 3.  6.  9. 12.]` | The fabric is ready without card 2, so the other three can work: three parts in the sum, not four ([what a card that will not boot does to a blade](../blade.md#cards-that-boot-from-the-host)) |
| The last `did boot card 2 again, from its host` | The host has a good copy again, and each mend tries a card that did not boot |

A thing to try, in the file: leave out act 4's `on_the_host["images"] = good`. The last mend then raises `sp.CardsDidNotBoot`, and its message has the card's number and its boot log.

## 8. The tests behind all this, and the real firmware

```sh
uv run pytest tests/python/test_fabric_manager.py -q
uv run pytest tests/python/test_blade.py -k "stand-in" -q -rA
```

- The first plays the fabric manager against a fake switch and fake cards with no simulator at all, so that each piece of news arrives exactly when the test says: it is where the races are pinned down.
- The second is steps 4 to 6 as tests: both splits at three placements and every scenario. `-rA` prints its report at the end, with each run's time and traffic.

🎓 To put the cards' real firmware in, a Zephyr application on each card's own simulated CPU, build the firmware once and run the same tests without the filter:

```sh
uv run firmware/build.py rom zephyr      # the boot ROM and the Zephyr images, the cards' among them: a while, the first time
uv run pytest tests/python/test_blade.py -q -rA
```

Now each card boots Zephyr, its firmware trains the link and answers the host's requests, and the host's software is the same Python as before. The answers and the traffic are the same too, which is the point of a stand-in: it holds the place, and the real thing is checked against it.

## Where next

- 🧪 [A card boots from its host](card-boot.md) is step 7's boot with one card and time to look: its boot log, and the boot broken on purpose, one way after another.
- [Scale-up, from the start](../scale-up.md#what-you-can-test) has the whole list of what can be tested, with the command for each and what it needs.
- [The scale-up link](../models/scale-up-link.md) is the mechanism, with every step of `bring_up` and `mend` drawn.
- [The blade](../blade.md#-from-this-machines-python) drives the same cards from a plain Python program outside the simulation, and [PyTorch](../torch-backend.md) and [vLLM](../vllm-plugin.md) run real models on them.
