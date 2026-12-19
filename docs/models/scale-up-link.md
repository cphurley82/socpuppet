# Scale-up link

The link that joins accelerator cards to each other, so that one card's tensor engine reads, writes and atomically updates another card's memory: each card's [scale-up port](scale-up-port.md), 🎭 the [switch](scale-up-switch.md) they meet at, and what crosses between them.

## What it stands for

🎓 One server of an AI rack, a blade, has several accelerators, and a model too big for one is split across them. They then have to share their work fast, faster than through the host: a scale-up link lets each accelerator reach the others' memory directly, through switches, by an ID each has. NVIDIA's NVLink is one, and UALink (Ultra Accelerator Link) the open standard. This link is of UALink's kind, written from the consortium's public white paper and overview alone: accelerators known by a 10-bit accelerator ID, a switch that routes by it, and reads, writes and atomics. ⚠️ No specification text, no packet format and no claim of compliance: it is "the scale-up link", its "port" and its "switch".

```text
  card A                                  card B
  engine ─▶ port ═══╗                ╔═══ port ─▶ memory, inside the window B opened
                    ╠══ 🎭 switch ═══╣
  card C ─▶ port ═══╝   ID ─▶ port   ╚═══ port ...
                          ▲
  the host ─ PCIe ─▶ the switch's management function
```

## How a fabric comes up

The roles are UALink's public names, played as NVIDIA's Fabric Manager plays them (`docs/history/blade-software-spike.md` has the comparison):

1. Each card's firmware brings its link up as it starts, telling the far end its serial number, and reads which of the switch's ports it is on.
2. The host's **fabric manager** finds the cards and the switch's management function on PCIe, waits for every link, matches each card to its port by its serial number, gives each card an accelerator ID (a request on the card's rings, which its firmware writes to its port), writes the switch's routes, and marks the fabric ready.
3. A program that uses the link may run only once the fabric is ready: the host's runtime refuses it until then, as CUDA does until NVIDIA's Fabric Manager has finished.

🧵 In Python, on a board from `accelerator(host=..., cards=2, scale_up=True)`:

```python
def host():
    cards = yield from bring_up_the_cards()      # socpuppet.boards.accelerator
    switch = yield from bring_up_the_switch()    # its management function
    fabric = sp.FabricManager(switch, cards)
    yield from fabric.bring_up([0x0A, 0x2B])     # each card's ID, in order
```

`bring_up` waits for every card's link, and raises `TimeoutError`, naming the cards' serial numbers, if one never comes up. Until it has finished, each of its cards' `load` of a program that uses the link raises `sp.FabricNotReady`: the card asks the switch's `READY`, which the fabric manager sets last. `fabric.links()` says whether each of the switch's ports is up, `fabric.ready()` whether the fabric is, and `fabric.traffic()` what each card has sent across the link: its reads, writes and atomics, and their bytes, as the [switch](scale-up-switch.md) counts them.

### When a link changes

A link goes down when the switch holds its port down, and when its card is reset; it comes up again by itself, once the port is let up or the card's firmware trains it. The switch's `PORT_STATUS` says `CHANGED` either way, until the host clears it, so that a link that went down and straight back up is not missed. `fabric.mend()` looks at every port, as a fabric manager does when the switch tells it of a change, and returns what it saw and did, an event each. Each event is a small frozen record from `socpuppet.fabric_manager` (`LinkWentDown(card, port, came_up_again)`, `PortReset(port, trained_again)`, `IdGiven(card, id)`, `Routed(id, port)` and their like), so that a program can act on it, and its `str()` is a line for a person:

```text
saw card 2's link go down, on port 2
did mark the fabric not ready
did take card 2 out of the fabric
did reset port 2, and its link trained again
did route ID 0x3c to port 2
did mark the fabric ready
```

A card whose link changed is taken out of the fabric (its route goes, and `READY` with it), and its port is reset if its link is still down: held down and let up, which trains the link again, and `PortReset` says whether it did within `mend`'s timeout. A card that is not back by then is `LinkStayedDown`, and the fabric stays not ready: `fabric.watch()` waits for the next change, and the next `mend` brings it in, and marks the fabric ready once no card it was taken out for is missing. `fabric.mend_until_whole()` does that over and over, as a fabric manager's daemon would, and gives up with a `TimeoutError` naming the cards still missing after ten looks. Once the link is up the card is given its ID again, if a reset took it, and routed to again. 💡 A reset reaches the manager by two roads, the card (which has lost its ID) and its port (which tells the switch the link went down), and either may come first when the card and the switch are in processes of their own. So `mend` asks every card in the fabric who it is, and a card that has lost its ID is taken out (`IdLost`) and left out until its port has said its link went down (`ResetNotHeard` if not in time): an ID and a route given before that would meet a link that goes down afterwards. A card whose link has come up since the fabric was made is brought in: `bring_up(ids, degraded=True)` makes the fabric of the cards whose links are up within its timeout, 🎓 as NVIDIA's Fabric Manager can run degraded, and returns the ones it left out. `fabric.hold_down(port)` holds a port down on purpose, to keep a card out, and `fabric.let_up(port)` lets it up again: 💡 the manager remembers the ports it holds, and `mend` leaves those down and their cards out (`PortKeptDown`), and makes the fabric ready without them. A port held down by anything else, a write to the switch's register that the manager did not make, is a fault, and `mend` resets it as it would a link that went down by itself. ⚠️ The manager does not reload anyone's programs: a program that was part of an aborted collective is loaded again by its host (see [the card's page](accelerator-card.md#when-a-run-is-stopped)).

## A program that uses the link

A program names another card's memory by that card's accelerator ID and an offset into what that card's program exports, and lays out what it exports itself as one tensor with parts:

```python
shared = program.export(48)                # what other cards may reach
program.step(RELU, [x], program.part(shared, 0, 16))
theirs = program.peer(0x2B, 0, 16)         # card 0x2B's export, from its start
program.step(ADD, [x, theirs], y, parameters=(1, 4))
program.atomic_add(program.peer(0x2B, 32, 4), 5, old)   # old gets the word before
```

A step may name one other card's tensors, beside the program's own. `atomic_add` and `compare_and_swap` are steps of their own: done at the far end in one go, so two cards adding to one word lose neither's add. `wait_for` is the other half: a step that waits until a word of the program's own export is big enough, which is how a card waits for another to say its data has landed ([tensor engine](tensor-engine.md#another-cards-tensors-atomics-and-waiting)). 🧵 `sp.Communicator` writes whole collectives out of them, an all-reduce, a send and a receive, as NCCL's are for GPUs ([the blade](../blade.md#the-collectives)). The image says which tensors are another card's in each step's `REMOTE` word ([tensor engine](tensor-engine.md)), so that the firmware leaves their addresses alone when it places the program, and the runtime knows the program uses the link.

## What crosses it

An access is one TLM transaction, and what it carries beyond address and bytes are TLM extensions (`src/socpuppet/models/scale_up_link.h`):

| Extension | What it says |
|---|---|
| `ScaleUpRoute` | Which accelerator ID it is from, and which it is for. The engine says the second, the sending port the first. |
| `ScaleUpAtomic` | That it is an atomic, done at the far end in one go: add to a 32-bit word, or compare and swap it. It is a read of the word, and its answer is the word's old value. |
| `ScaleUpLinkControl` | The link's own messages: a port asking to bring the link up, and a switch taking it down or letting its port up again. |

`ScaleUpLinkExtensions()` lists them for a [process bridge](process-bridge.md), so that a bridge can stand where a link is when a card is a process of its own. 🧵 On a board of several SoCs ([placement.md](../placement.md)) a card's link is `board.link(name, card, fabric, to_b=..., to_a=..., extensions="scale_up")`, its ports `sp.ScaleUpPort.link_ports()` and `sp.ScaleUpSwitch.link_ports(n)`.

### How an access is refused

A refusal crosses as a TLM response status of its own, since that is all a process bridge carries back:

| Refused because | Status | Where |
|---|---|---|
| It reaches outside the peer's window, or the window is closed | address error | the peer's port |
| No route leads to its ID, or the sending card has no ID yet | command error | the switch, or the sending port |
| A link on its way is down | generic error | the sending port, or the switch |

The tensor engine says which one stopped a step (its `FAULT` register), and the card's firmware answers the host with a status of its own for each, with the step in `DETAIL`.

## What it leaves out

- **The physical and data-link layers.** No lanes, no flits, no credits, no retry, and no time: an access arrives or is refused, at once.
- **Partitions and virtual pods.** Every card with a route reaches every other.
- **More than one switch, and a switch's own processor.**
- **Errors on the link itself.** A link goes down only when the switch holds its port down; let up again, it trains again by itself. No link here fails of its own accord, so a fault is played by holding a port down.

## Under the hood

- `tests/cpp/contracts/scale_up_link_contract.h` is the link's contract: what a port relies on of the switch and its peers. It runs twice, with the ports wired straight to the switch and with one of them across a process bridge.
