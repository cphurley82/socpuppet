# Scale-up forwarder

The part of an accelerator card that joins it to its neighbours with no switch between them, and sends on what arrives for another card: with it, cards in rows and columns reach each other across the card between.

`sp.ScaleUpForwarder(neighbours=n)` · C++ `socpuppet::ScaleUpForwarder` · registry name `scale_up_forwarder`

## What it stands for

🎓 Some accelerators are joined to each other directly, and not through a switch chip as the [blade's](../blade.md) are. Such a chip has several scale-up links and a small switch of its own inside, so that an access for another chip, which this one only lies on the way to, goes straight through it, in hardware. This is that small switch. To **forward** an access is to take it in from one neighbour and send it out to another; the card's firmware and tensor engine never hear of it.

The shape it is for is a grid: each chip has a link to every other chip of its row and of its column, so any two chips are two links apart at most. Public papers call it a flattened butterfly (Kim, Dally and Abts, *Flattened Butterfly: A Cost-Efficient Topology for High-Radix Networks*, 2007) and, in any number of dimensions, HyperX (Ahn and others, *HyperX: Topology, Routing, and Packaging of Efficient Large-Scale Networks*, 2009). The forwarder itself knows nothing of rows: it has `neighbours` links and a table. A chip of a 2 by 2 grid has 2 neighbours, of a 4 by 4 grid 6, and of an 8 by 8 grid 14. ⚠️ It is written from public material alone, and claims no compliance with UALink or anything else.

Three cards in an L are the smallest case: A shares a row with B, B shares a column with C, and A reaches C through B.

```mermaid
flowchart TB
    subgraph a["card A · ID 0x0A"]
        direction TB
        ea["🎭 tensor engine"]
        pa["scale-up port"]
        fa["forwarder<br/>0x3C → port 1"]
        ea --> pa
        pa == "port 0" ==> fa
    end
    subgraph b["card B · ID 0x2B"]
        direction TB
        fb["forwarder<br/>0x3C → port 2"]
        pb["scale-up port"]
        eb["firmware and engine:<br/>idle"]
        fb ~~~ pb ~~~ eb
    end
    subgraph c["card C · ID 0x3C"]
        direction TB
        fc["forwarder<br/>0x3C → port 0"]
        pc["scale-up port"]
        mc["memory:<br/>the window C opened"]
        fc == "port 0" ==> pc
        pc --> mc
    end
    fa == "the row's link<br/>port 1 to port 1" ==> fb
    fb == "the column's link<br/>port 2 to port 1" ==> fc
    fa -. "refused here:<br/>A has no route for the ID,<br/>or the row's link is down" .-> ra(["A's PORT_REFUSED[0]:<br/>here"])
    fb -. "refused here:<br/>B has no route, or it leads back,<br/>or the column's link is down" .-> rb(["A's PORT_REFUSED[0]: beyond<br/>B's PORT_REFUSED[1]: here"])
    pc -. "refused here:<br/>outside C's window" .-> rc(["A's, B's and C's:<br/>beyond"])
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class ea standin
    class pa,pb,pc,fa,fb,fc link
    class mc memory
```

How to read it: follow the thick arrows from A's engine to C's memory. Each forwarder looks the ID `0x3C` up in its own table and sends the access out of the port it finds; at C that is port 0, C's own scale-up port. Each dotted arrow is a place the access can be refused, and leads to a rounded box: what each forwarder on the way then has in its `PORT_REFUSED` register for the port the access came in by, which is "refused here" at the forwarder that refused it and "refused beyond" at each one before ([what is refused, and where](#what-is-refused-and-where) has the register).

## What it does

⚠️ Two things are called a port on this page, as on the [switch's](scale-up-switch.md#what-it-does). A forwarder's port is the hardware, its end of one link: port 0 is the card's own scale-up port, and ports 1 and up are the neighbours'. The table below is the model's own ports: its sockets, the named places where a platform wires it ([ports](../architecture.md#ports)).

| Port | What it is |
|---|---|
| `from_port0`, `to_port0` | The card's own [scale-up port](scale-up-port.md), which meets the forwarder as it would a switch. |
| `from_port1`, `to_port1` ... | The link to each neighbour: what comes from its forwarder, and what goes to it. `sp.ScaleUpForwarder.link_ports(n)` names port `n`'s two. A port with no neighbour may be left unconnected. |
| `host` | The registers, which the host reaches through the card's own PCIe function. |
| `irq0` | The interrupt to the host: it rises when a link has changed, if the host has enabled that port's interrupt. A host that polls can leave it unconnected. |
| `reset` | The card's reset. As it rises the forwarder is as at power-on, its table empty and its fabric not ready, and each neighbour whose link was up is told that it is down. |

| Parameter | What it is |
|---|---|
| `neighbours` | How many links it has beside port 0, 1 to 31. |
| `training_ns` | How long training a neighbour's link takes. Default 1000, a microsecond. |

### Where an access goes

- **The table decides.** An access goes out of the port its accelerator ID's route names. The card's own ID is in the table too, with port 0.
- **The host writes the table**, through the card's PCIe function. 🧵 `sp.GridFabricManager` does it for a [grid](../grid.md#how-the-fabric-comes-up), and for any other shape a host writes its own.
- **The host says when it is done**, with `READY`. 💡 The forwarder makes nothing of it: it is a mark for the host's other programs, which cannot see what the one that wrote the tables remembers. The [switch](scale-up-switch.md) has one register for its whole fabric, and here there is no one place for it, so each card has its own, to be set once *every* card has its ID and its table. ⚠️ A card's reset clears that card's mark and no other's, so a program that wants to know of the whole fabric reads the mark of every card it means to use: one that is late, and has not joined, has none. 🧵 `cards_ready(forwarders)`, in `socpuppet.grid_fabric_manager`, reads them.
- **No access goes back the way it came.** If the route of an access from a neighbour names that neighbour's port, the access is refused.
- **No access goes round for ever.** Each forwarder adds one to a count the access carries, and one that has been forwarded 8 times is refused. A grid's shortest way is forwarded once; only a mistake in the tables reaches 8. 🎓 An internet packet's time to live is the same safeguard.
- **A hop costs no simulated time**, as the rest of the scale-up link costs none.

### Each neighbour's link

The card's firmware needs no change, and does not know that the forwarder is there. It asks its scale-up port to train, as on every card, and the forwarder then trains every neighbour's link, telling each the card's serial number.

- **A link comes up once both cards' firmware has asked.** The first to ask is refused, and the second brings the link up at both ends.
- **`PORT_FAR_END` says who is there**: the serial number of the card at the other end, which is how a host finds out how the cards are wired.
- **The host may hold a link down** with `PORT_CONTROL`, and let it up again. The far end is told each time, and trains the link again by itself.
- **After a card's reset** its links stay down until its firmware asks again, and its table is empty, and its `READY` clear, until the host writes them again. 💡 An empty table is how a grid's fabric manager knows a reset card, and it [has everything go round it](../grid.md#when-things-go-wrong) until it is back.
- **A link's change interrupts the host**, if the host has set the port's bit of `INTERRUPT_ENABLE`, by the [switch's](scale-up-switch.md#what-it-does) rules: once however many links changed, and never lost. It has an MSI-X vector of its own, after the ones for the card's responses (vector 1, on a card with no [data channels](accelerator-frontend.md#channels)), and only a card with neighbours has it. A reset clears the bits, so a reset card tells nobody of its own links until they are set again; its neighbours see the same links change, and say so. 💡 Port 0's `CHANGED` is set as the card starts and nobody clears it, so a host leaves port 0's bit alone, as `sp.GridFabricManager` does.

⚠️ The card's identity has a `LINK` word and a `SWITCH_PORT` word, and its scale-up port has a `STATUS`. On a card with a forwarder these speak of the short link between the port and the forwarder, which is up whenever the firmware has asked. To know about a neighbour's link, read the forwarder's `PORT_STATUS`.

### What is refused, and where

The run that made the access ends as it would with a switch: with `LINK_DOWN`, `NO_ROUTE` or `OUTSIDE_WINDOW` ([how an access is refused](scale-up-link.md#how-an-access-is-refused)). That says why, and not where. `PORT_REFUSED` says where: for each port, the last access that came in by it and was refused, with the ID it was for, the port its route names, the reason, and `BEYOND`, which is set if this forwarder sent the access on and the refusal came back.

To find the broken link, start at the card whose run failed and read `PORT_REFUSED[0]`, which only that card's own accesses write.

| It says | So |
|---|---|
| `LINK_DOWN`, not `BEYOND`, port 1 | This card's link on port 1 is down. |
| `LINK_DOWN`, `BEYOND`, port 1 | A link further on is down. Go to the card on port 1, and read its `PORT_REFUSED` for the port this card is on. |

🎓 PCIe's advanced error reporting has a log of the same kind: the device that saw the error keeps the header of the packet it saw it in.

### What is counted

Each port counts what it sent out: reads, writes and atomics, and the bytes they carried. `PORT_FORWARDED` and `PORT_FORWARDED_BYTES` are how much of that was forwarded, for other cards; the rest was this card's own. An access refused here is not counted, and one refused further on is. ⚠️ The [switch](scale-up-switch.md#what-it-does) counts by the port an access came in on, and the forwarder by the port it leaves by, since its question is how busy each link is.

### The registers

They are in the card's BAR0 (the piece of the host's address map its PCIe function's registers sit in), after the [frontend's](accelerator-frontend.md#the-hosts-registers). The frontend's `FORWARDER` register says how far in: `0x1000`, or `0x2000` on a card with [telemetry](accelerator-card.md#telemetry), whose page of registers comes first. It reads zero on a card with no forwarder.

<!-- regs:scale_up_forwarder start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x000` | `PORTS` | read | How many ports the forwarder has: port 0, which is this card's own scale-up port, and one for each neighbour. 2 to 32. |
| `0x004` | `ROUTE_ID` | read, write | Which accelerator ID `ROUTE` is about. Bits 9 to 0 `ID`: The ID, ten bits. |
| `0x008` | `ROUTE` | read, write | The route to the accelerator ID `ROUTE_ID` names: writing it writes the table, and reading it reads it. Bits 7 to 0 `PORT`: Which port an access for the ID goes out of: 0 for this card's own ID, and a neighbour's port for any other. Bit 31 `VALID`: There is a route. An access for an ID with none is refused as having no route. |
| `0x00C` | `READY` | read, write | Whether the fabric is ready, as whoever made it says on each of its cards. Bit 0 `READY`: The fabric is ready: this card, and every other in it, has its ID and its table. The card's reset clears this card's. The forwarder forwards whether or not this is set; it is for the host's programs that did not make the fabric, to read before they use the links. |
| `0x010` | `INTERRUPT_ENABLE` | read, write | Which ports' links interrupt the host: a bit for each port, bit 0 for port 0. While it is set, the port's `CHANGED` raises `irq0`, once however many ports have changed. While it is clear the port is masked: a change is kept in its `CHANGED`, and interrupts once the bit is set. The card's reset clears every bit. |
| `0x080` | `PORT_STATUS[32]` | read, write | How each port's link is. Bit 0 `UP` (read only): The link is up: both ends have asked for it, and neither has taken it down since. Bit 1 `CHANGED` (write one to clear): The link has come up or gone down since the host last cleared this. |
| `0x100` | `PORT_FAR_END[32]` | read | What the far end of each port said it was, as the link was trained: the serial number of the card there. Zero for a port whose link has never come up. |
| `0x180` | `PORT_CONTROL[32]` | read, write | What the host asks of each port. Bit 0 `DOWN`: Hold the link down: a link that is up goes down, and the far end is told; none comes up while this is set. Clearing it lets the port up again, and the far end is told that too, so that it trains the link again. |
| `0x200` | `PORT_REFUSED[32]` | read | The last access that came in by each port and was refused, here or further on: port 0's is the last of this card's own. Zero if none was since the card's reset. Bits 9 to 0 `ID`: Which accelerator ID it was for. Bits 23 to 16 `PORT`: Which port its route here names, or zero if it has none. If the link it came in by is the one that is down, that port. Bits 25 to 24 `REASON`: Why. 0 `NONE`: None has been refused. 1 `OUTSIDE_WINDOW`: It reached outside the window of the card it was for. 2 `NO_ROUTE`: No route leads to its ID, or the route leads back or round. 3 `LINK_DOWN`: A link on its way is down. Bit 31 `BEYOND`: It was refused further on: this forwarder sent it out of `PORT`, and the refusal came back. Clear if it was refused here. |
| `0x280` | `PORT_READS[32]` | read | How many reads each port has sent out, counted where they leave. Each count wraps at 32 bits. |
| `0x300` | `PORT_WRITES[32]` | read | How many writes each port has sent out. |
| `0x380` | `PORT_ATOMICS[32]` | read | How many atomics each port has sent out: adds, and compares and swaps. |
| `0x400` | `PORT_BYTES[32]` | read | How many bytes of data those reads, writes and atomics carried, either way: what a read brought back, what a write took, and an atomic's word. |
| `0x480` | `PORT_FORWARDED[32]` | read | How many of the accesses each port has sent out were forwarded: they came in from one neighbour and went out to another. The rest were this card's own. Zero for port 0, whose accesses have arrived. |
| `0x500` | `PORT_FORWARDED_BYTES[32]` | read | How many of the bytes in `PORT_BYTES` were those accesses'. |

<!-- regs:scale_up_forwarder end -->

## 🧵 Use it

A card is given neighbours as it is described, and a board joins two cards' forwarders by a port of each:

```python
from socpuppet.boards.accelerator import add_accelerator
from socpuppet.boards.scale_up import connect_neighbours

a, b, c = (
    add_accelerator(
        platform, root_complex, group=platform.group(name),
        device=device, neighbours=2,
    )
    for device, name in enumerate("abc")
)
connect_neighbours(platform, (a, 1), (b, 1))   # the row
connect_neighbours(platform, (b, 2), (c, 1))   # the column
```

With each card a SoC of its own on a board placed onto cores ([placement.md](../placement.md)), `add_card_soc(..., neighbours=n)` describes the card and `neighbours_link(board, name, (card, port), (other, port))` joins two, both in `socpuppet.boards.scale_up`. [The grid](../grid.md) is a whole board of that kind, and `three_cards_in_an_l` in `tests/python/boards_of_several_socs.py` a small one. On the host, `forwarder_of(registers)`, of `socpuppet.grid_fabric_manager`, finds a card's forwarder, and `tests/python/forwarding.py` writes tables by hand.

## Test it

| To see | Run | It needs |
|---|---|---|
| The contract: each link's training, holding down and reset, the interrupt, the ready mark, what is forwarded, counted and refused, over direct links, slow ones and process bridges | `uv run ctest --preset fast -R ScaleUpForwarderContract` | the build |
| Three cards in an L: the first reads, writes and adds to the third's memory, and is refused with either link down; and the same with a process for each card | `uv run pytest tests/python/test_scale_up_forwarder.py` | the build, numpy; the Zephyr firmware for its Zephyr half |

## What it leaves out

- **Time, buffers and arbitration.** An access passes straight through, however busy the links are. A real chip's forwarded traffic competes with its own.
- **Deadlock.** 🎓 With finite buffers, accesses going round a ring of chips can each wait for the next for ever, and real fabrics choose their routes or add virtual channels to avoid it. With no buffers there is nothing to wait for, so tables that would deadlock real hardware work here.
- **More than one way.** A table has one port for each ID. A grid has two shortest ways between chips that share neither a row nor a column, and a real one may spread its traffic over both. Nor does a forwarder choose another way when a link is down: it refuses the access, until [the fabric manager writes a detour](../grid.md#the-way-round) in its table.
- **A run that only waits.** A run that is waiting for another card's data is not stopped when a neighbour's link goes down, as it is when the link to a switch does: the host's `abort` stops it.

## Under the hood

- `src/socpuppet/core/scale_up_forwarder_logic.h` is the forwarder with no simulator, and `src/socpuppet/models/scale_up_forwarder.h` its SystemC shell. The ports, the table and the counters are `src/socpuppet/core/scale_up_routing.h`, which the switch has too.
- `regs/scale_up_forwarder.rdl` says the registers once.
- `tests/cpp/contracts/scale_up_forwarder_contract.h` is its contract.
