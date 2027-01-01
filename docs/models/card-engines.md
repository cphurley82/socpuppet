# The accelerator card's engines

This page is the contract for an [accelerator card](accelerator-card.md) with several engines, written before the code so that it can be argued with: what a host asks for, what the card promises back, and what the card's hardware and firmware have to do. ✅ It is all built:

- ✅ **[The hardware](#what-the-hardware-has-to-do)**: a card can be made with 1 to 16 engines.
- ✅ **[The words](#the-new-words-and-numbers)** that the two ends say to each other.
- ✅ **The firmware**, the Zephyr application on the card's CPU and 🎭 its stand-in alike, keeps all of the contract, [the errors of each engine](#when-something-goes-wrong) too.
- ✅ **The 🧵 runtime** [activates and deactivates](#-from-python).
- ✅ **The kernel's driver** [passes them on](card-linux-driver.md#an-engine-of-ones-own), and keeps each user's apart.

## What it stands for

An **engine** is the part of a card that does the arithmetic: here 🎭 the [tensor engine](tensor-engine.md), a stand-in (a simplified model) for a neural processing unit. A real card for a data centre has several side by side, and more than one neural network runs on it at once, each on engines of its own. The software on the host decides which network has which engines, for how long, and what happens when there are none left. That software is what a card with several engines lets you try.

🎓 On cards of this kind the host does it in two moves. It loads a network once, which is slow, since the weights are big. Then it activates the network: the card sets idle engines aside for it, and hands back something to send inputs to. Deactivating gives the engines back and leaves the weights where they are. The words on this page are socpuppet's own, and the card claims to be compatible with nobody's.

## The words

- A **program** is what a `LOAD` puts in the card's memory: steps, weights, and room to work in ([a program](accelerator-card.md#a-program)).
- An **activation** is a loaded program with an engine set aside for it. The card gives it a handle, and runs are sent to that.
- A **workload** is what you would call "my model, running on the card": a program and its activation, for as long as it is activated.
- An engine is **idle** when no activation has it and no run is on it.

```mermaid
flowchart LR
    subgraph users["the host"]
        spam["🧵 spam's channel"]
        eggs["🧵 eggs's channel"]
    end
    subgraph card["the card"]
        a["activation 3<br/>of program 1"]
        b["activation 4<br/>of program 2"]
        e0["🎭 engine 0"]
        e1["🎭 engine 1"]
        e2["🎭 engine 2<br/>idle"]
        mem["the card's memory:<br/>programs 1 and 2,<br/>a piece each"]
    end
    spam -- "EXECUTE 3" --> a
    eggs -- "EXECUTE 4" --> b
    a --> e0
    b --> e1
    e0 --> mem
    e1 --> mem
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class e0,e1,e2 standin
    class mem memory
```

How to read it: from left to right, who asks, what they ask, and what does the work. Two users each have an activation on an engine of its own, so neither waits for the other. The third engine is idle, and the next `ACTIVATE` gets it. All the engines share one memory, in which each program has a piece of its own.

## What the host asks for

| Request | What it asks | What it gives back |
|---|---|---|
| `ACTIVATE` | Set an idle engine aside for the program `HANDLE`. | `HANDLE`: the activation's own handle, never 0. `ENGINES`: which engine it has, a bit for each, engine 0 lowest. |
| `DEACTIVATE` | Give back the engine of the activation `HANDLE`. The program stays loaded. | Nothing. |
| `EXECUTE` | As ever, but `HANDLE` may name an activation. | As ever. |

💡 Handles of programs and of activations are counted together, so no number is ever both, and an `EXECUTE` needs no new word to say which it means.

What a host can rely on:

- **An activation has one engine, and does one run at a time.** A program is one list of steps, and one engine carries out one list. An `EXECUTE` sent while the activation is busy waits its turn.
- **A program is activated once at a time.** Its input, its output and what it keeps from run to run are in one piece of memory, and two runs in there at once would write over each other. To run a model twice at once, load it twice.
- **While a program is activated, runs go to its activation.** An `EXECUTE` or an `UNLOAD` that names the program itself is refused with `ACTIVATED`, and so is another `ACTIVATE` of it.
- **Which engine it is, is not promised**, for an activation or for a run that borrows one: any that is idle. The firmware may choose as it likes, and the only way to know which it chose is `ENGINES` in the answer to the `ACTIVATE`.
- **Deactivating loses nothing but the engine.** The program is loaded still, with what it kept, and can be activated again. That is another activation, with another handle, and the old one is `BAD_HANDLE` from then on.
- **An activation belongs to the channel it was asked for on**, as [a program does](accelerator-card.md#several-users-of-one-card), and on any other its handle is `BAD_HANDLE`.

### When the card says no

| Status | When |
|---|---|
| `NO_ENGINE` | An `ACTIVATE` found no idle engine. Or an `EXECUTE` named a program that is not activated, and every engine belongs to an activation. |
| `ACTIVATED` | The program is activated, and the request named the program. |
| `BAD_HANDLE` | An `ACTIVATE` named no program of the channel's, or a `DEACTIVATE` no activation of its. |
| `MEMORY_ERROR` | An `ACTIVATE` named a program whose memory [has gone bad](card-errors.md#what-the-firmware-has-to-do). |

An `EXECUTE` can be wrong in more ways than one, and is refused for the first of these that holds: `ABORTED`, `BAD_HANDLE`, `ACTIVATED`, `MEMORY_ERROR`, [`CRASHED`](card-crashes.md#what-becomes-of-what), `BAD_ENTRY`, `BAD_LENGTH`, `NO_ENGINE`. 💡 So `NO_ENGINE` says that everything else about the run was in order, and that the same request may do another time.

The card never keeps an `ACTIVATE` waiting for an engine: whoever has the last one may never give it back, and only the host knows whom to ask. ⚠️ An engine that is on a run of a program that is not activated is not idle, though it may be a moment later. So `NO_ENGINE` can mean "ask again".

### How many engines there are

`IDENTIFY` says, in a word of the [identity](accelerator-card.md#the-cards-identity) that has been zero until now, so the identity is as long as it was:

| Offset | Name | What it is |
|---|---|---|
| `0x3C` | `ENGINES` | Bits 7 to 0 `COUNT`: how many engines the card has. Bits 15 to 8 `IDLE`: how many of them are idle. |

⚠️ `IDLE` is how it was when the card looked. With several users, the way to find out whether there is an engine is to ask for it.

### The new words and numbers

✅ They are in `regs/`. Each takes a number or a word that nothing uses yet, so no message changes its size.

| Where | Name | Value |
|---|---|---|
| A request's `OPCODE` | `ACTIVATE` | 6 |
| | `DEACTIVATE` | 7 |
| A response's `STATUS` | `NO_ENGINE` | 16 |
| | `ACTIVATED` | 17 |
| A response | `ENGINES` | the word at `0x10`: a bit for each engine an activation has |
| The identity | `ENGINES` | the word at `0x3C`, as above |
| The identity's `INTERFACE_VERSION` | `SEVENTH`, or later | 7 |
| The frontend's `CONTROL`, as the card's CPU reads it | `ENGINES` | bits 20 to 16: how many engines the card has |
| An [error's record](card-errors.md#what-a-record-says) | `ENGINE` | the word at `0x18`. Bits 7 to 0 `NUMBER`: [which engine](#when-something-goes-wrong). Bits 15 to 8 are 0 unless the engine [crashed](card-crashes.md#what-the-card-says). |

## Runs that name no activation

Everything written before there were activations goes on working. An `EXECUTE` that names a program borrows an idle engine for that one run, and gives it back at the end. With none idle, it waits until another borrowed engine is free, and the channels that wait take turns.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Idle
    Idle --> Borrowed: EXECUTE of a program
    Borrowed --> Idle: the run ends
    Idle --> Activated: ACTIVATE
    Activated --> Idle: DEACTIVATE, or its channel is closed
```

How to read it: the life of one engine. Whichever way it is taken, it comes back to idle before anybody else has it. A reset of the card makes every engine idle, from anywhere.

⚠️ If activations have every engine, such a run would wait for something that may never come. It is refused with `NO_ENGINE` instead. So is one that is waiting already when an `ACTIVATE` takes the last engine that no activation had: it is refused then, and does not wait for ever.

## In what order things happen

- **A channel's requests are begun in the order they were sent**, as ever.
- **A run on an activation is answered when it ends**, and the channel's later requests are begun meanwhile: its slot in the request ring is free from when it is begun. So two activations on one channel may be answered in either order: go by the response's `ID`.
- **A request waits if it needs what a run still has**: a second run on the same activation, or its `DEACTIVATE`. What was sent after it on that channel waits too.
- **A run that is to be refused is refused at once**, since a refusal needs no engine: a run of the wrong length is answered `BAD_LENGTH` while the one before it is still under way on the same activation. So the answers to runs on one activation come in the order they were sent only if none of them is refused.
- **A run that names a program holds up its own channel**, and nothing after it is begun until it is answered. That is the order there was before, so software that never activates anything sees no difference.
- **Channels wait for each other only for an engine to borrow.** A run that lasts for ever on one keeps the card from neither answering, opening nor closing another, as on every card.

💡 So two workloads that must never hold each other up want a channel each.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 180}}}%%
sequenceDiagram
    participant spam as 🧵 spam's channel
    participant eggs as 🧵 eggs's channel
    participant fw as the card's firmware
    participant e0 as 🎭 engine 0
    participant e1 as 🎭 engine 1
    spam->>fw: ACTIVATE program 1
    fw-->>spam: activation 3, engine 0
    eggs->>fw: ACTIVATE program 2
    fw-->>eggs: activation 4, engine 1
    spam->>fw: EXECUTE 3
    fw->>e0: RUN
    Note over e0: a step waits for another card
    eggs->>fw: EXECUTE 4
    fw->>e1: RUN
    e1-)fw: DONE
    fw-->>eggs: the output
    e0-)fw: DONE
    fw-->>spam: the output
```

How to read it: time runs down the page. spam's run is under way for the whole of eggs's, which starts later and is answered first.

⚠️ **What you can see of it here.** The 🎭 tensor engine does its arithmetic in no simulated time, and only a step that waits for another card (`WAIT`) takes any. So two runs overlap when one of them waits. Two that only do arithmetic are over at the instant they start, one just before the other.

## When a run is stopped, or a user leaves

| What happens | What becomes of runs and activations |
|---|---|
| `ABORT` on a channel | The run it names ends `ABORTED`, and so does every run sent before it on that channel, whichever activation it is on. The activations stay. |
| The channel is closed, or the program on the host dies and the kernel closes it | Its runs are stopped, its engines are idle, its programs are unloaded. Only then does the card say it has let go. Other channels' runs go on throughout. |
| The card is disabled | The same, for every channel. |
| The card is reset | Every engine is reset with it. Handles from before are stale. |

A `DEACTIVATE` stops nothing: it waits for the runs sent before it. To stop a workload at once, `ABORT` its last run first.

**How long an `ABORT` takes: allow for no bound.** The card promises to stop the run, and not by when. The firmware does its work in rounds, looking at each engine and each channel in turn, and hears an `ABORT` the next time it comes to the engine that the run is on. So it takes up to one round. A round is longer the more runs are under way, and longer still if somebody's big `LOAD` falls in it, since the firmware copies the whole program before it goes on. The engine then stops at once if its step waits, and otherwise [before its next step at the latest](tensor-engine.md#the-contract). ⚠️ An engine that hangs does not heed an `ABORT` at all, so a host that waits for the answer needs a time limit of its own.

🎓 To give an idea, and not as a promise, this is what the Zephyr firmware took in the simulation's time, over 48 `ABORT`s of runs that waited, with nothing else going on:

| Runs under way, each on its own engine | Until the engine had stopped: median, longest | Until the host had the answer: median, longest |
|---|---|---|
| 1 | 187 µs, 302 µs | 515 µs, 630 µs |
| 16 | 164 µs, 396 µs | 592 µs, 824 µs |

Most of that is the firmware asleep between two rounds, for a tick or two of 100 µs, which is why sixteen runs cost so little more than one.

**Several reasons at once.** A run that is under way is also stopped when [something goes wrong](#when-something-goes-wrong) in the card, and there may be two reasons to stop it at the same time. It ends with the first of these that was so before its engine had stopped, whichever the firmware heard of first:

1. `MEMORY_ERROR`: its program's memory has gone bad.
2. `LINK_DOWN`: the card's link has gone down, and its program [uses the link](#when-something-goes-wrong).
3. `ABORTED`: its host has asked, or has closed its channel.

💡 The host is told the worst that is true, because each asks more of it than the next. After `MEMORY_ERROR` the program has to be loaded again. After `LINK_DOWN` somebody has to mend the link. `ABORTED` says only what the host knew already. ⚠️ So a run that you aborted may end with another status, and that one is worth reading.

## When something goes wrong

The rule of [the card's errors](card-errors.md) holds for each engine alone: what one workload lost, no other notices.

✅ Both firmwares do this, and `tests/python/test_accelerator_engine_errors_contract.py` holds them to it. 🐧 [The kernel's driver](card-linux-driver.md#the-cards-errors) says the engine in its log.

**An error's record names the engine**, in a word that was zero before there were several: `ENGINE`, at `0x18`, whose bits 7 to 0 are its number, counted from 0. The bits above them are written as 0, and are [for a crash](card-crashes.md#what-the-card-says). The word says something in two cases, and is to be passed over in any other:

- **`SOURCE` is `ENGINE`**: it is the engine that the error arose in.
- **`REQUEST` is not 0**, whatever the source: it is the engine that this run was on. So a memory error that failed a run names one, and so does the link going down under a run. 💡 Whoever looks after the machine can then see that three runs failed on one engine, though the card blamed its memory each time.

What each kind of error does:

- **A step the engine cannot do**: that run ends `ENGINE_FAULT`, and the activation takes the next.
- **A memory error in a program**: that program's run ends `MEMORY_ERROR`, and so does every later one, on its activation too. To mend it, deactivate it, unload it, load it again and activate that.
- **The card's own link goes down**: the runs of programs that use the link end `LINK_DOWN`, and the others go on. **A program uses the link** if it exports memory, if it has a step that waits (`WAIT`), or if a step reads or writes another card's memory. The firmware decides that once, at the `LOAD`, for the whole program: a run of one of its [entries](accelerator-card.md#a-program-of-several-entries) counts even if the step is in another. It is one error with one record, however many runs it fails. The record names one of them, with its channel and its engine: the one on the engine with the lowest number. The others are told by their answers. It names none if it failed none. That may be so though a run was under way, if the link was up again before the firmware looked: such a run goes on, unless a step of it was refused meanwhile.
- **A `FATAL` error**: the whole card, as ever.

## An old host, or an old card

| | A card from before | A card with this contract |
|---|---|---|
| **A host from before** | As today. | It never activates, so each run borrows an engine. Two of its users may run at once. It meets `NO_ENGINE`, a status it does not know, only if somebody else has activated every engine. |
| **A host that activates** | `INTERFACE_VERSION` is less than `SEVENTH`, and `ENGINES` is 0. An `ACTIVATE` would be `UNKNOWN_OPCODE`. It can still name the program. | This page. |

`SEVENTH` is what the firmware speaks on every card, of one engine or of several, with [errors](card-errors.md) or without. Whether the card reports errors is for `STATUS.ERRORS` to say, as it does now. A card with one engine takes an `ACTIVATE` like any other.

## 🧵 From Python

✅ A user of a card, the `sp.Card` itself or [an `sp.CardChannel`](accelerator-card.md#several-users-of-one-card), activates what it has loaded, and gives the activation wherever a program's handle went before:

```python
import struct
import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

def adding(number):
    """A program that adds `number` to the float it is given."""
    program = sp.Program()
    x = program.input(4)
    more = program.constant(struct.pack("<f", number))
    y = program.scratch(4)
    program.step(ops.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()

answers = []

def host():
    card = yield from bring_up_the_card()
    spam = yield from card.open_channel()
    handle = yield from spam.load(adding(1))
    running = yield from spam.activate(handle)        # sp.NoEngine if none is idle
    print("engine", *running.engines)
    output = yield from spam.run(running, struct.pack("<f", 0.5), 4)
    yield from spam.deactivate(running)               # the program stays loaded
    yield from card.close()
    answers.append(output)

board = accelerator(host=host, firmware=scripted_firmware().script, channels=2, engines=2)
board.platform.build()
board.platform.run_until(lambda: answers, timeout=sp.ms(100))
print(*struct.unpack("<f", answers[0]))
```

It prints `engine 0` and `1.5`. For two workloads that do run at once there is `examples/card_engines.py`, which says when each run starts and ends, and 🧪 [the lab](../labs/card-engines.md) walks through it.

- **An activation is a handle like a program's.** It belongs to the user that asked for it, and to the card's life: another user's is a `ValueError`, and one from before a reset is `sp.StaleHandle`, with nothing sent. On a channel, which goes with the reset, that is `sp.ChannelLost`. `activation.engines` has the numbers of its engines, and today that is one. Which one is the firmware's to choose.
- **Several runs of one user's can be under way at once**, one on each activation. `execute` starts each, and `wait` gives each its own output, in whichever order they end and you ask. A second run on the same activation waits behind the first, unless it is refused, which it hears at once.
- **How many engines there are** is in `card.identify()`, or a channel's: `engines` is how many the card has, and `idle_engines` how many of them were idle when it looked. ⚠️ That is a look and no promise: another user may have the last one a moment later. So do not ask first whether there is one; `activate`, and be ready for `sp.NoEngine`. Both are 0 from firmware that has no activations.
- **`deactivate` stops nothing.** It waits for the runs sent before it, whose outputs are there to `wait` for afterwards. For a run that may never end, `abort` it first. `abort` stops every run of yours sent before that one as well, on any activation.
- **Closing a channel gives everything back**: its runs are stopped, its engines idle and its programs gone, with no `deactivate` needed.

When the card says no, the runtime raises an `sp.AcceleratorError` whose `status` is the card's, and whose message says what to do:

| `status` | When | What to do |
|---|---|---|
| `NO_ENGINE`, which is an `sp.NoEngine` | From `activate`: no engine is idle | Ask again if one was only on a borrowed run, or deactivate something |
| `NO_ENGINE`, again an `sp.NoEngine` | From a run that named a program: activations have every engine | Deactivate something, then run it again or activate it |
| `ACTIVATED` | A run, an `unload` or an `activate` named a program that is activated | Name its activation, or deactivate it first |
| `CRASHED`, which is an `sp.WorkloadCrashed` | The engine crashed under the run, or had before it | `restart(running)`, and [what the page on crashes says](card-crashes.md#-from-python) |
| `BAD_HANDLE` | It is no longer there, or it is the other kind of handle | Use what `load()` or `activate()` gave |
| `UNKNOWN_OPCODE` | From `activate`: the firmware is from before activations, which the runtime finds out before it sends anything | Name the program itself in the run, or give the card newer firmware |

💡 Which version the firmware speaks is asked once in a card's life. Opening a channel asks it already; a `Card` that never opened one asks at its first `activate`, behind whatever it has under way.

All of this is the same on every host: the scripted one, a program that reaches the card through VFIO or vfio-user, and 🐧 one that has it [by the kernel's driver](card-linux-driver.md#an-engine-of-ones-own), for which there is `examples/card_engines_linux.py`.

## What the hardware has to do

✅ This much is built: `accelerator(host=..., engines=4)`, and `tests/python/test_accelerator_engines.py` holds a card to it.

A card is made with 1 to 16 engines, all of one kind.

- **Each is a tensor engine as it is today**, with the same registers and [the same contract](tensor-engine.md#the-contract). Nothing in it knows of the others.
- **Engine n's registers are at `0x1003_0000` plus n times `0x1000`**, so engine 0 is where the one engine is now. Its interrupt stays source 3, and engine n's, from 1 up, is source 6 + n.
- **They share the card's memory through its bus**, each with an input of its own. Nothing keeps one out of another's program but the firmware's check of each step at the `LOAD`.
- **They share the one [scale-up port](scale-up-port.md)**, whose accesses go one at a time, through a router with nothing to choose between. Each access is whole, an atomic is still done in one go, and a refusal is heard by the engine that asked. ⚠️ The turns are not fair: an engine with accesses back to back keeps the port ahead of one that waits, until its list is over or comes to a step that waits. It shows only where an access takes simulated time, as it does between processes that run [in step](../placement.md#free-or-in-step).
- **The port still has one window**, so one program at a time exports memory. 🚧 So one program that uses [collectives](../blade.md#the-collectives) fits on a card, however many engines it has: a second one's `LOAD` is refused, as [on the blade](../blade.md#an-engine-for-each-of-them). Two would take a window for each program.
- **The [frontend](accelerator-frontend.md#the-cards-straps) says how many there are**, in read-only bits of its `CONTROL` for the card's CPU, 20 to 16, beside `ERRORS`. One firmware image runs on every card, and touches no engine that is not there.
- **A reset of the card reaches them all.**

## What the firmware has to do

✅ The Zephyr firmware ([`firmware/accelerator`](../../firmware/accelerator/README.md)) and 🎭 the stand-in both do this, and `tests/python/test_accelerator_engines_contract.py` holds the two to what a host sees of it.

The firmware has one loop already, in which a run is a note it keeps: which request, on which channel, and whether it has been told to stop. With several engines there is a note for each, which says the engine too, and an answer may have to wait for room. Each time round:

1. **Hear the host**: channels and the event ring, enabled and disabled.
2. **Look at the memory's error log and at the link**, and mark the runs they hit.
3. **Look at each engine that has a run.** If it is done, copy the output out, report what went wrong, and answer. If its host has aborted it or closed its channel, or step 2 marked it, tell the engine to `ABORT`, and find it done on a later round.
4. **Take the next request of each channel in turn**, unless the channel is held up.
5. **Feed the watchdog, and sleep** until an interrupt. ⚠️ `ABORT` has no interrupt, so while a run is under way the firmware wakes every so often to look at it.

What has to hold, whichever firmware it is:

- **Nothing waits for an engine.** Stopping a run is asking, and going round again. The card says it has let go of a channel once each of its engines has stopped.
- **An answer that has no room in the ring is kept**, and holds up its own channel alone. Its engine is free for the next run all the same. 💡 A channel is owed 17 such answers at the most, on a card of 16 engines: nothing more of its is begun meanwhile, so they are to the runs that were under way, one on each engine, and to the one request that was answered last. The Zephyr firmware has no heap, and sets that much room aside for each channel.
- **There is one [DMA engine](dma-engine.md)**, and the firmware does one copy at a time. A big `LOAD` holds up everybody's answers until it is done, though not their engines.
- **The watchdog is fed by that one loop.** A run that waits for ever is no hang, and a loop that has stopped is one, whatever the engines do.

## What it leaves out

- **One run spread over several engines.** 🎓 A real compiler cuts a big network into a piece for each of a number of engines, which work on one input together. Here a program is one list of steps. `ENGINES` in the answer to an `ACTIVATE` is a bit for each engine, so that an activation can have more than one some day.
- **Weights shared by two copies of a model.** Each `LOAD` has its own.
- **Who goes first.** No priorities, no queue for engines, and nobody's engine is taken away to give to somebody else.
- **An engine that hangs or crashes.** The firmware counts on `ABORT` being heard. Resetting one engine by itself, and starting its workload again, is [another page's](card-crashes.md).
- **Time**, as [everywhere on the card](accelerator-card.md#what-it-leaves-out).
