# Scale-up link

The link that joins accelerator cards to each other, so that one card's tensor engine reads, writes and atomically updates another card's memory: each card's [scale-up port](scale-up-port.md), 🎭 the [switch](scale-up-switch.md) they meet at, and what crosses between them. 🌱 New to scale-up? [Scale-up, from the start](../scale-up.md) has the words and the reading order, and this page is the third stop, after the lab and the card's page.

## What it stands for

🎓 One server of an AI rack, a blade, has several accelerators, and a model too big for one is split across them. They then have to share their work fast, faster than through the host: a scale-up link lets each accelerator reach the others' memory directly, through switches, by an ID each has. NVIDIA's NVLink is one, and UALink (Ultra Accelerator Link) the open standard. This link is of UALink's kind, written from the consortium's public white paper and overview alone: accelerators known by a 10-bit accelerator ID, a switch that routes by it, and reads, writes and atomics. ⚠️ No specification text, no packet format and no claim of compliance: it is "the scale-up link", its "port" and its "switch".

```mermaid
flowchart TB
    fm["🧵 sp.FabricManager, on the host<br/>gives each card its ID, writes the routes, sets READY"]
    subgraph sw["🎭 the scale-up switch"]
        direction LR
        mgmt["management function<br/>PORT_STATUS · ROUTE · READY"]
        routes["the routes<br/>0x0A → port 0<br/>0x2B → port 1"]
        mgmt -.- routes
    end
    fm -- "PCIe" --> mgmt
    subgraph a["card A · accelerator ID 0x0A"]
        direction TB
        pa["scale-up port"]
        ea["🎭 tensor engine"]
        ma["memory:<br/>the window A opened"]
        ea -- "engine" --> pa
        pa -- "local" --> ma
    end
    subgraph b["card B · accelerator ID 0x2B"]
        direction TB
        pb["scale-up port"]
        eb["🎭 tensor engine"]
        mb["memory:<br/>the window B opened"]
        eb -- "engine" --> pb
        pb -- "local" --> mb
    end
    routes <== "scale-up link<br/>to port 0" ==> pa
    routes <== "scale-up link<br/>to port 1" ==> pb
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class ea,eb,routes,mgmt standin
    class pa,pb link
    class ma,mb memory
```

How to read it: the thick lines are the scale-up link, which only the cards use, each from a card's scale-up port to one port of the switch. The thin line from the host is PCIe, which the host uses to set the fabric up and never to carry a tensor; it has one to each card as well, left out of the picture. Card A's engine names card B by its ID; A's port sends the access to the switch, the switch looks the ID up in its routes and sends it out of port 1, and B's port lets it into B's memory if it lands inside the window B opened.

| The word | What it is |
|---|---|
| **accelerator ID** | The 10-bit number a card is known by on the link. The host gives it; nothing on the card chooses it. |
| **port** | A card's end of its link, and each of the switch's ends. A card has one; the switch has one for each card. (A card joined to its neighbours with no switch has a [forwarder](scale-up-forwarder.md) behind its one port, with a port for each neighbour.) |
| **route** | A row of the switch's table: accesses for this ID go out of that port. |
| **window** | The one piece of a card's memory its peers may reach. The card's firmware opens it; a peer's address counts from its start. |
| **fabric** | The cards and the switch, once they work together: each card in it has its link up, its ID and a route. It is *ready* when its manager says so, which it may with a card left out on purpose. |
| **fabric manager** | The host's software that makes the fabric and mends it: 🧵 `sp.FabricManager`. |
| **atomic** | A read and a write of one word done at the far end in one go, so two cards updating one word lose neither update. |

## How a fabric comes up

The roles are UALink's public names, played as NVIDIA's Fabric Manager plays them ([the blade's software spike](../history/blade-software-spike.md) has the comparison):

1. Each card's firmware brings its link up as it starts, telling the far end its serial number, and reads which of the switch's ports it is on.
2. The host's **fabric manager** finds the cards and the switch's management function on PCIe, waits for every link, matches each card to its port by its serial number, gives each card an accelerator ID (a request on the card's rings, which its firmware writes to its port), writes the switch's routes, and marks the fabric ready.
3. A program that uses the link may run only once the fabric is ready: the host's runtime refuses it until then, as CUDA does until NVIDIA's Fabric Manager has finished.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant fw as a card's firmware
    participant port as the card's scale-up port
    participant sw as 🎭 the switch
    participant fm as 🧵 sp.FabricManager, on the host
    Note over fw,sw: 1 · each card, as its firmware starts
    fw->>port: SERIAL_NUMBER = the card's · CONTROL.TRAIN
    port->>sw: training_ns later: bring the link up, I am serial 2
    sw-->>port: I am port 2
    Note over port: STATUS: UP, CHANGED · FAR_END = 2
    Note over sw: PORT_STATUS[2]: UP, CHANGED · PORT_FAR_END[2] = serial 2
    Note over fw,fm: 2 · the host's fabric manager, over PCIe
    fm->>fw: IDENTIFY, a request on the card's rings
    fw-->>fm: serial number 2, no accelerator ID yet
    loop every 100 µs, until every card's link is up
        fm->>sw: read PORT_STATUS[p] and PORT_FAR_END[p] of every port
    end
    Note over fm: serial 2 is on port 2
    fm->>fw: ASSIGN_ID 0x3C
    fw->>port: ACCELERATOR_ID = 0x3C, ASSIGNED
    fm->>sw: ROUTE_ID = 0x3C · ROUTE = port 2, VALID
    fm->>sw: PORT_STATUS[p]: clear CHANGED, so the next change is news
    fm->>sw: READY = 1
    Note over fw,fm: 3 · a program that uses the link may now be loaded
```

How to read it: time runs down the page, and every name in capitals is a register of the [port](scale-up-port.md#the-registers) or the [switch](scale-up-switch.md#the-management-function), or a request of the [card's](accelerator-card.md#a-request). The picture follows one card, serial number 2 on port 2, given the ID `0x3C`; the manager does the middle part once for every card before it writes `READY`.

🧵 In Python, on a board from `accelerator(host=..., cards=2, scale_up=True)`:

```python
def host():
    cards = yield from bring_up_the_cards()      # socpuppet.boards.accelerator
    switch = yield from bring_up_the_switch()    # its management function
    fabric = sp.FabricManager(switch, cards)
    yield from fabric.bring_up([0x0A, 0x2B])     # each card's ID, in order
```

- **`bring_up` waits for every card's link**, for 100 ms of simulated time unless given another `timeout`, and raises `TimeoutError`, naming the cards' serial numbers, if one never comes up.
- **Until it has finished, a program that uses the link is refused.** The runtime's `load` of one raises `sp.FabricNotReady` before anything is sent to the card: `sp.Card` asks its fabric manager, which reads the switch's `READY`, the mark the manager sets last. ⚠️ A `Card` is told of its manager when `sp.FabricManager(switch, cards)` is made, so a card no manager was given refuses such programs always.
- **What the manager can tell you afterwards**: `fabric.links()` says whether each of the switch's ports is up, `fabric.ready()` whether the fabric is, and `fabric.traffic()` what each card has sent across the link: its reads, writes and atomics, and their bytes, as the [switch](scale-up-switch.md) counts them.

## When a link changes

A fabric that came up once does not stay up for ever, and most of what there is to test in scale-up is what happens next. Two things take a link down here, and each comes back by itself:

| What happens | The link goes down because | It comes up again when |
|---|---|---|
| The switch holds the port down (`PORT_CONTROL`'s `DOWN`) | the switch takes it down, and tells the card's port | the port is let up: the switch tells the card's port, which trains the link again with nothing asked of the firmware |
| The card is reset | its port is as at power-on, and tells the switch | the card's firmware starts again and trains it, as it did the first time |

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Down: power-on
    Down --> Training: the firmware writes TRAIN,<br/>or the switch lets the port up
    Training --> Up: a switch's port answers
    Training --> Down: nothing answers, or<br/>the switch holds the port down
    Up --> Down: the switch holds the port down,<br/>or the card is reset
```

How to read it: a link is in one of three states, and each arrow is something that moves it. Every arrival at **Up** and every departure from it sets `CHANGED` at both ends, in the port's `STATUS` and the switch's `PORT_STATUS`, and it stays set until someone clears it: so a link that went down and straight back up, as a reset card's does, is not missed by a host that was busy at the time. ⚠️ After a reset the port has forgotten that it was ever asked to train, so the second cause of **Down → Training** does not apply until the firmware has written `TRAIN` again.

### Mending: `fabric.mend()`

`fabric.mend()` looks at every port, as a fabric manager does when the switch [tells it of a change](#waiting-for-a-change-fabricwatch), mends what it can, and returns what it saw and did. One call does this, in order:

1. **Look.** Read every port's `PORT_STATUS` and clear its `CHANGED`.
2. **Find the cards that are out.** A card whose link is down, or has changed since the last look, is out. So is a card whose link looks untouched but which no longer has its ID when asked (`IDENTIFY`): it was reset, and the switch has not heard yet.
3. **Say the fabric is not ready**, if any card is out (`READY` = 0), so no new program that uses the link is loaded meanwhile.
4. **Take each such card out**: its route is removed, so the switch refuses accesses for its ID.
5. **Reset its port if its link is still down**: held down and let up, which trains the link again. A port the manager holds down on purpose is left down instead.
   A card that [boots from its host](accelerator-card.md#a-boot-from-the-host) and was reset is booted now. One that will not boot is left out, and the fabric is ready without it.
6. **Wait**, for no longer than `timeout` (100 ms of simulated time unless told), for two things in turn. First, for the switch to hear of each reset it has not heard of yet: a card that had lost its ID while its port still looked untouched (step 2) is left alone until that port says `CHANGED`. Then, for the links of the cards that are out to come up.
7. **Bring in each card whose link is up**: it is given its ID again if a reset took it, and routed to again. That goes for a card this look took out, and equally for one left out before, by a `bring_up` that went ahead without it or by a port held down and since let up: its link has come up, so it is brought in, and bringing it in does not by itself change `READY`.
8. **Say the fabric is ready again** (`READY` = 1), if this `mend` or one before it took a card out and every such card is back. A card still missing leaves `READY` at 0 for the next `mend`, and a `mend` that took nobody out and found nobody missing does not write `READY` at all.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 460}}}%%
flowchart TD
    look["1 · look: read every PORT_STATUS, clear CHANGED"] --> any{"2 · is a card out?"}
    any -- "no: every link is as it was,<br/>and every card has its ID" --> late{"has the link of a card<br/>left out before come up?"}
    late -- "no" --> same(["nothing to mend: no events"])
    late -- "yes · <i>saw card 3's link come up, on port 3</i>" --> bring
    any -- "yes: its link is down or has changed,<br/>or it has lost its ID" --> notready["3 · READY = 0 · <i>did mark the fabric not ready</i>"]
    notready --> out["4 · remove its route · <i>did take card 2 out of the fabric</i>"]
    out --> held{"5 · its port?"}
    held -- "the manager holds it down itself" --> kept["leave it down · <i>did keep port 2 down …</i>"]
    held -- "its link is still down" --> reset["reset the port: hold it down, let it up, and its link trains again"]
    held -- "its link is up again already" --> wait
    reset --> wait["6 · wait, no longer than timeout, for the switch to hear of a reset and for the links to come up"]
    wait --> back{"is its link up?"}
    back -- "yes" --> bring["7 · ASSIGN_ID if it lost its ID, then ROUTE<br/><i>did give card 2 its ID 0x3c</i> · <i>did route ID 0x3c to port 2</i>"]
    back -- "no" --> missing["it stays missing · <i>saw card 2's link stay down …</i>"]
    bring --> whole{"8 · did a mend take a card out,<br/>and is one still missing?"}
    kept --> whole
    missing --> whole
    whole -- "one was taken out,<br/>and none is missing now" --> ready(["READY = 1 · <i>did mark the fabric ready</i>"])
    whole -- "none was taken out" --> asis(["READY is left as it was"])
    whole -- "one is still missing" --> later(["the fabric stays not ready: watch, and mend again"])
```

How to read it: follow one card from the top; the words in italics are the lines the manager says at that point. The branch on the left is a card that was left out before and whose link has now come up: a late card, or one whose port was held down and is let up. A card the manager holds down on purpose does not count as missing, so the fabric is ready without it.

What `mend` returns is a list of events, each a small frozen record from `socpuppet.fabric_manager`, so that a program can act on it, and each event's `str()` is a line for a person:

| Event | It says the manager | Its line |
|---|---|---|
| `LinkWentDown(card, port, came_up_again)` | saw a card's link go down since the last look, and whether it is up again already | `saw card 2's link go down, on port 2` |
| `IdLost(card, port)` | saw a card that has lost its ID, so was reset, before its port said so | `saw card 2 lose its ID, on port 2` |
| `BackInItsRom(card)` | saw a card that boots from its host waiting for it, reset or its CPU started again by itself | `saw card 2 back in its ROM` |
| `LinkCameUp(card, port)` | saw the link of a card that was out of the fabric come up | `saw card 3's link come up, on port 3` |
| `FabricMarked(ready)` | wrote the switch's `READY` | `did mark the fabric not ready` |
| `CardTakenOut(card)` | removed the card's route | `did take card 2 out of the fabric` |
| `CardBooted(card)` | booted a reset card that boots from its host | `did boot card 2 again, from its host` |
| `CardDidNotBoot(card, error)` | tried to, and the card did not boot: `error` is its `sp.CardBootError` | `saw card 2 not boot, and left it out: …` |
| `PortReset(port, trained_again)` | held a port down and let it up, and whether its link trained again in time | `did reset port 2, and its link trained again` |
| `PortKeptDown(port)` | left down a port it holds down itself | `did keep port 2 down, as the fabric manager holds it` |
| `IdGiven(card, id)` | gave a card its accelerator ID again | `did give card 2 its ID 0x3c` |
| `Routed(id, port)` | wrote a route | `did route ID 0x3c to port 2` |
| `LinkStayedDown(card, port)` | did not see a card's link come back within `timeout` | `saw card 2's link stay down, on port 2` |
| `ResetNotHeard(card, port)` | did not hear from the port, within `timeout`, that a reset card's link went down | `saw no word from port 2 that card 2's link went down` |

A link that was held down in the middle of a job, mended, reads like this:

```text
saw card 2's link go down, on port 2
did mark the fabric not ready
did take card 2 out of the fabric
did reset port 2, and its link trained again
did route ID 0x3c to port 2
did mark the fabric ready
```

### Waiting for a change: `fabric.watch()`

`fabric.watch()` waits until a link changes, and says whether one did within its `timeout`. `mend` is what to call next. The manager does not look for the change: the switch **interrupts** it, which is how a device tells its host "look now" without being asked. Until then the manager reads nothing at all.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 220}}}%%
sequenceDiagram
    participant c as cards 1 and 2
    participant sw as 🎭 the switch
    participant h as the host's<br/>interrupt
    participant fm as 🧵 sp.FabricManager
    fm->>sw: watch: INTERRUPT_ENABLE = every port
    Note over fm: waits, and reads nothing
    c-)sw: card 2's link goes down
    Note over sw: PORT_STATUS[2]: CHANGED, and irq0 rises
    sw-)h: one MSI-X message
    c-)sw: card 1's link goes down
    Note over sw: PORT_STATUS[1]: CHANGED.<br/>irq0 is high already:<br/>no second message
    h-)fm: something interrupted
    fm->>sw: read PORT_STATUS, port by port, until one says CHANGED
    fm->>sw: INTERRUPT_ENABLE = 0
    Note over fm: watch says yes
    fm->>sw: mend: read every PORT_STATUS, clear each CHANGED
    Note over fm: cards 1 and 2 are both out,<br/>and both are mended
```

How to read it: time runs down the page, and an open arrowhead is something nobody waits for. Two links change, one message is sent, and the one `mend` after it finds both, because the message only says "look" and `CHANGED` says where.

- **A change is never lost.** The manager has the interrupt on only while it watches. A link that changes in between sets its port's `CHANGED`, which stays, and interrupts at once when the next `watch` enables it.
- **Two changes are one interrupt, and what is left is another.** A manager that clears one port's `CHANGED` while another's is set is interrupted again for the other.
- 🎓 **The real hardware it stands for** is a port event of a PCIe switch: each port has a bit that says its link's state changed, cleared by writing a one, and a bit that enables an interrupt for it, and the port sends its message when the two are first both set. What this leaves out: only a link's change interrupts, where a real switch has errors, temperatures and more to report; there is one vector for every port; and nothing slows a link down that changes thousands of times a second, which a real driver has to guard against.
- ⚠️ **Mending still looks every so often.** While a `mend` or a `bring_up` waits for a link to train, it reads the ports every 100 µs until the link is up. Something is changing then, and it is over in a moment; it is the watching, which goes on for ever, that the interrupt saves.
- ⚠️ **Another device's interrupt starts the `timeout` again.** The host has one wait for all its devices, so a card's answer may wake the manager: it looks once, finds nothing, and waits again.

What it saves, for two cards whose links do not change for a millisecond of simulated time: 33 reads of the switch's registers without the interrupt, and none with it.

A manager is told how its host waits, as a card's driver is, and without that it looks at every port every 100 µs:

```python
fabric = sp.FabricManager(switch, cards, interrupt=wait_for_an_interrupt)
```

| Host | Its fabric manager |
|---|---|
| 🎭 The scripted host, of [the blade](../blade.md) and of [the grid](../grid.md) | waits for the interrupt, with `wait_for_an_interrupt` of `socpuppet.boards.accelerator` |
| 🧵 This machine's Python, [over vfio-user](vfio-user-host.md#a-program-of-this-machines-drives-the-cards) | waits for the interrupt, with `blade.host.interrupt` |
| 🐧 Linux, in the QEMU guest and on the simulated RISC-V host | waits for the interrupt, which the kernel's driver takes and hands on: `host.interrupt`, once the host has the function's `LinkInterrupts` ([how](card-linux-driver.md#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs)) |
| 🐧 A program in a Linux, [by VFIO](vfio-user-host.md) | waits for the interrupt, with `host.interrupt`: a `VfioFunction` has every vector of its card's |
| [vLLM's operator](../vllm-plugin.md#the-operators-part-and-the-plugins), wherever it runs | waits for the interrupt, and reads no register until one comes. It wakes every 20 ms all the same, to read the workers' words, which are files |

### What else the manager does about change

- **`fabric.mend_until_whole()` mends, watches and mends again**, as a fabric manager's daemon would, until no card is missing. A card that is not back within one `mend`, `LinkStayedDown`, leaves the fabric not ready; its link coming up is a change, which the next `mend` brings in. It gives up with a `TimeoutError` naming the cards still missing after fifty looks, which is ten seconds: a card that was reset boots and trains again, and in a process of its own on a busy machine it can be seconds about it.
- **`fabric.bring_up(ids, degraded=True)` makes the fabric without the cards that are late**: of the cards whose links are up within its timeout, 🎓 as NVIDIA's Fabric Manager can run degraded. It returns the ones it left out, and a later `mend` brings each in once its link is up.
- **`fabric.hold_down(port)` holds a port down on purpose**, to keep a card out, and `fabric.let_up(port)` lets it up again. 💡 The manager remembers the ports it holds, and `mend` leaves those down and their cards out (`PortKeptDown`), and makes the fabric ready without them.
- ⚠️ **A port held down by anything else is a fault.** A write to the switch's register that the manager did not make looks to it like a cable pulled out, and `mend` resets the port as it would a link that went down by itself. This is how a test plays a broken link.
- **`fabric.let_the_cards_go()` leaves the cards to other programs**: under Linux a card with no [data channels](accelerator-frontend.md#channels) is open in one program at a time, so a manager that serves other programs makes the fabric, lets the cards go and keeps the switch, as [vLLM's operator](../vllm-plugin.md#the-operators-part-and-the-plugins) does. With data channels it need not, and [keeps them](../vllm-plugin.md#when-the-operator-keeps-its-cards). Over vfio-user a card has one client whatever channels it has. `mend` then goes by the switch alone: it mends a link that went down, and takes the card to have kept its ID. ⚠️ A reset takes the ID too, and a manager that cannot ask the card neither sees that nor gives the ID again.
- **A card that does not answer ends a `mend`**, with the error its driver raised: it may have been reset again, or be in the middle of another user's long run. Nothing the switch said is lost, and the next `mend` goes on from there.
- ⚠️ **The manager does not reload anyone's programs.** A program that was part of an aborted collective is loaded again by its host (see [the card's page](accelerator-card.md#when-a-run-is-stopped)).

💡 **A reset reaches the manager by two roads**, and either may come first when the card and the switch are in processes of their own: the card, which has lost its ID, and its port, which tells the switch the link went down. So `mend` asks every card in the fabric who it is, and a card that has lost its ID is taken out (`IdLost`) and left out until its port has said its link went down (`ResetNotHeard` if not in time). An ID and a route given before that would meet a link that goes down afterwards.

```mermaid
sequenceDiagram
    participant card as card 2
    participant sw as 🎭 the switch
    participant fm as 🧵 sp.FabricManager
    Note over card: reset: its ID is gone, its link goes down,<br/>and its firmware starts again
    fm->>sw: mend: read PORT_STATUS[2]
    sw-->>fm: UP, not CHANGED
    Note over sw: the switch has not heard yet
    fm->>card: IDENTIFY
    card-->>fm: no accelerator ID
    Note over fm: IdLost: take card 2 out, and give it<br/>nothing until port 2 says CHANGED
    card-)sw: my link went down
    Note over sw: PORT_STATUS[2]: CHANGED, and not UP
    card->>sw: the firmware trains the link again
    Note over sw: PORT_STATUS[2]: CHANGED, UP
    fm->>sw: read PORT_STATUS[2]
    sw-->>fm: UP, CHANGED: now the reset is heard
    fm->>card: ASSIGN_ID 0x3C
    fm->>sw: ROUTE for 0x3C, then READY = 1
```

How to read it: this is the order in which the card's word reaches the manager before the switch's does. The arrow with the open head is the news that came late: had the manager given card 2 its ID and route at the moment it first saw the ID gone, the link going down afterwards would have undone both.

## A program that uses the link

A program names another card's memory by that card's accelerator ID and an offset into what that card's program exports, and lays out what it exports itself as one tensor with parts:

```python
shared = program.export(48)                # what other cards may reach
program.step(RELU, [x], program.part(shared, 0, 16))
theirs = program.peer(0x2B, 0, 16)         # card 0x2B's export, from its start
program.step(ADD, [x, theirs], y, parameters=(1, 4))
program.atomic_add(program.peer(0x2B, 32, 4), 5, old)   # old gets the word before
```

- **A step may name one other card's tensors**, beside the program's own.
- **`atomic_add` and `compare_and_swap` are steps of their own**: done at the far end in one go, so two cards adding to one word lose neither's add.
- **`wait_for` is the other half**: a step that waits until a word of the program's own export is big enough, which is how a card waits for another to say its data has landed ([tensor engine](tensor-engine.md#another-cards-tensors-atomics-and-waiting)).
- 🧵 **`sp.Communicator` writes whole collectives out of them**, an all-reduce, an all-gather, a send and a receive, as NCCL's are for GPUs ([the blade](../blade.md#the-collectives)).
- **The image says which tensors are another card's**, in each step's `REMOTE` word ([tensor engine](tensor-engine.md)), so that the firmware leaves their addresses alone when it places the program, and the runtime knows the program uses the link.

## What crosses it

An access is one TLM transaction (🎓 TLM, transaction-level modelling, is how SystemC models talk: one function call carries a whole read or write), and what it carries beyond address and bytes are TLM extensions, typed notes on the transaction (`src/socpuppet/models/scale_up_link.h`):

| Extension | What it says |
|---|---|
| `ScaleUpRoute` | Which accelerator ID it is from, and which it is for. The engine says the second, the sending port the first. And how many times it has been [forwarded](scale-up-forwarder.md#where-an-access-goes), which a switch leaves at 0. |
| `ScaleUpAtomic` | That it is an atomic, done at the far end in one go: add to a 32-bit word, or compare and swap it. It is a read of the word, and its answer is the word's old value. |
| `ScaleUpLinkControl` | The link's own messages: a port asking to bring the link up, which is answered with the far end's port number and serial number (0 for a switch), and a switch or a forwarder taking the link down or letting its port up again. |

`ScaleUpLinkExtensions()` lists them for a [process bridge](process-bridge.md), so that a bridge can stand where a link is when a card is a process of its own. 🧵 On a board of several SoCs ([placement.md](../placement.md)) a card's link is `board.link(name, card, switch, to_b=..., to_a=..., extensions="scale_up")`, with `switch` the name of the switch's SoC, its ports `sp.ScaleUpPort.link_ports()` and `sp.ScaleUpSwitch.link_ports(n)`.

### One access, end to end

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant e as card A's tensor engine
    participant pa as card A's port (ID 0x0A)
    participant sw as 🎭 the switch
    participant pb as card B's port (ID 0x2B)
    participant m as card B's memory
    e->>pa: engine: write 16 bytes at 0, for ID 0x2B
    Note over pa: is my link up? · have I an ID?
    pa->>sw: link → from_port0: from 0x0A, for 0x2B
    Note over sw: is there a route for 0x2B? · is that port's link up?<br/>then count it: PORT_WRITES[0], PORT_BYTES[0]
    sw->>pb: to_port1 → from_link
    Note over pb: is it inside my open window?
    pb->>m: local: write 16 bytes at WINDOW_BASE + 0
    m-->>pb: OK
    pb-->>sw: OK
    sw-->>pa: OK
    pa-->>e: OK: the step goes on
```

How to read it: one write from card A to card B, with the question each stop asks before it passes the access on. A "no" at any stop refuses the access there, and the refusal goes back the way the access came.

### How an access is refused

A refusal crosses as a TLM response status of its own, since that is all a process bridge carries back. The engine says which one stopped a step in its `FAULT` register, and the card's firmware answers the host with a status of its own for each, with the step in `DETAIL`:

| Refused because | Where | TLM status | The engine's `FAULT`, and the card's status |
|---|---|---|---|
| It reaches outside the peer's window, or the window is closed | the peer's port | address error | `OUTSIDE_WINDOW` |
| No route leads to its ID, or the sending card has no ID yet | the switch, or the sending port | command error | `NO_ROUTE` |
| A link on its way is down | the sending port, or the switch | generic error | `LINK_DOWN` |

## Test it

| To see | Run | It needs |
|---|---|---|
| What a port relies on of the switch and its peers, wired straight and across a process bridge | `uv run ctest --preset fast -R ScaleUpLinkContract` | the build |
| A fabric brought up, refusals, atomics and waits, from Python | `uv run pytest tests/python/test_scale_up_link.py` | the build, numpy |
| A manager that reads nothing until the switch interrupts it | `uv run pytest tests/python/test_scale_up_link.py -k Interrupt` | the build, numpy |
| 🐧 The same of a manager under Linux, on the blade and on a grid | `uv run pytest tests/python/test_qemu_guest.py -k WatchesTheLinks` | a build with libvfio-user, QEMU 10.1 or later, and the guest ([setup.md](../setup.md#8-vfio-user-optional)) |
| `mend`, event by event, against a fake switch and fake cards, with no simulator | `uv run pytest tests/python/test_fabric_manager.py` | the build |
| The whole of it under a model, with five things going wrong | `uv run pytest tests/python/test_blade.py` | the build, numpy; the Zephyr firmware for its Zephyr half |

🧪 [The blade's lab](../labs/blade.md) does these by hand, a step at a time.

## What it leaves out

- **The physical and data-link layers.** No lanes, no flits, no credits, no retry, and no time: an access arrives or is refused, at once.
- **Partitions and virtual pods.** Every card with a route reaches every other.
- **More than one switch, and a switch's own processor.** A fabric with no switch is another matter: [the forwarder](scale-up-forwarder.md) has it.
- **Errors on the link itself.** A link goes down only when the switch holds its port down, or its card is reset; let up again, it trains again by itself. No link here fails of its own accord, so a fault is played by holding a port down.

## Under the hood

- `tests/cpp/contracts/scale_up_link_contract.h` is the link's contract: what a port relies on of the switch and its peers. It runs twice, with the ports wired straight to the switch and with one of them across a process bridge.
- `python/socpuppet/fabric_manager.py` is the fabric manager, and `tests/python/test_fabric_manager.py` drives it against fakes, so each of `mend`'s branches has a test that does not depend on the moment.
