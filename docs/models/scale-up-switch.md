# Scale-up switch

`sp.ScaleUpSwitch(port_count=n)` · C++ `socpuppet::ScaleUpSwitch` · registry name `scale_up_switch`

## What it stands for

🎭 A stand-in for the switch of a [scale-up link](scale-up-link.md): a simplified model where the cards' [ports](scale-up-port.md) meet, which *routes* each access: it sends it out of the port of the accelerator it is for.

🎓 A real scale-up switch, UALink's or NVIDIA's NVSwitch, is a chip of its own with many ports, a processor beside it running a management agent, routing tables, partitions and a great deal of buffering. This one has `port_count` ports, a table from accelerator ID to port, counters of what passes through it, and nothing else. It is written from the UALink consortium's public material alone and claims no compliance.

```mermaid
flowchart LR
    c0["card 0's<br/>scale-up port"]
    c1["card 1's<br/>scale-up port"]
    subgraph sw["🎭 sp.ScaleUpSwitch(port_count=2)"]
        direction LR
        route["route each access:<br/>send it to the port its ID's route names"]
        subgraph regs["its registers"]
            direction TB
            table["the routes: ID → port<br/>ROUTE_ID · ROUTE"]
            ports["each port's link<br/>PORT_STATUS · PORT_FAR_END · PORT_CONTROL"]
            counters["what each port's card sent<br/>PORT_READS · PORT_WRITES · PORT_ATOMICS · PORT_BYTES"]
            ready["the fabric manager's mark<br/>READY"]
            enable["which ports interrupt<br/>INTERRUPT_ENABLE"]
        end
        route -. "looks up, and counts" .- regs
    end
    ep["the switch's PCIe function<br/>class 0x0680 · BAR0"]
    host["the host:<br/>🧵 sp.FabricManager"]
    c0 <== "from_port0 · to_port0" ==> route
    c1 <== "from_port1 · to_port1" ==> route
    host -- "PCIe" --> ep
    ep -- "host" --> regs
    enable -. "irq0" .-> ep
    ep -. "an MSI-X message:<br/>a link has changed" .-> host
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    class route,table,ports,counters,ready,enable standin
    class c0,c1 link
    class ep pcie
```

How to read it: the thick arrows are the cards' links, each of them two of the switch's sockets, `from_port` n for what comes in and `to_port` n for what goes out. An access comes in from one card, the routes say which port it leaves by, and the counters note it. The thin arrows are the host's way in: a PCIe function whose BAR0 is the five groups of registers in the inner box, through the switch's `host` socket. The dotted arrows out of the box are the way back: the switch's interrupt.

## What it does

⚠️ Two things are called a port on this page. One of the switch's ports is the hardware, the switch's end of one card's link, numbered from 0. The table below is the model's own ports: its sockets, the named places where a platform wires it to the blocks around it ([ports](../architecture.md#ports)).

| Port | What it is |
|---|---|
| `from_port0`, `from_port1` ... | What comes from the port at the far end of each link. |
| `to_port0`, `to_port1` ... | What goes to it. A port with nothing on it may be left unconnected. `sp.ScaleUpSwitch.link_ports(n)` names port `n`'s two. |
| `host` | The management registers, which the host reaches through a PCIe function of the switch's own. A switch nobody manages may leave it unconnected: its links train all the same, and it routes nothing. |
| `irq0` | The interrupt to the host: it rises when a port's link has changed, if the host has enabled that port's interrupt. A host that polls can leave it unconnected. |

| Parameter | What it is |
|---|---|
| `port_count` | How many ports it has, 1 to 8. |

**Routing.**

- An access that comes in on a port goes out of the port its accelerator ID's route names, unchanged.
- It is refused, and nothing is sent, if the ID has no route or the route's port's link is down. (A card's own port refuses to send while its link is down.)
- The switch routes whether or not `READY` is set: `READY` is the fabric manager's mark, for the host's runtime to read, and the switch does not act on it.

**Each port's link.**

- A port whose link the far end asks to train comes up unless the host holds it down (`PORT_CONTROL`), and the switch remembers what the far end said it was: the card's serial number, in `PORT_FAR_END`.
- Holding a port that is up down takes its link down, and the far end is told; letting it up again tells the far end that too, and the far end's port trains the link again.
- `PORT_STATUS`'s `CHANGED` says a port's link has come up or gone down since the host last cleared it, so that a link that went down and came straight back, as a card's does when the card is reset, is not missed between two looks. 🎓 A PCIe root port's slot status has the same kind of bit, its data link layer state changed.
- `CHANGED` also interrupts the host, if the host has set the port's bit of `INTERRUPT_ENABLE`: `irq0` rises, and the switch's PCIe function sends one MSI-X message, PCIe's kind of interrupt. It rises once however many ports have changed, and again if the host clears one port's `CHANGED` and another's is still set. A change while the bit is clear waits, and interrupts when the bit is set. 🧵 The fabric manager [waits for it](scale-up-link.md#waiting-for-a-change-fabricwatch).

**Counting.**

- The switch counts what it routes, by the port each access came in on: so a port's counters say what the card on it has sent across the link.
- Reads, writes and atomics are counted apart (`PORT_READS`, `PORT_WRITES`, `PORT_ATOMICS`), and `PORT_BYTES` is the data they carried, either way.
- An access the switch refuses is not counted; one a peer's port refuses, outside its window, is.
- 🎓 A real switch counts its ports' traffic for the fabric's software to read: NVIDIA's DCGM reports each NVSwitch port's. 🧵 The fabric manager reads them as `fabric.traffic()`, one `sp.LinkTraffic` for each card.

```mermaid
flowchart LR
    in(["an access arrives<br/>on from_port0,<br/>for ID 0x2B"]) --> route{"is there a route<br/>for 0x2B?"}
    route -- "no" --> noroute(["refused: command error<br/>(the card's NO_ROUTE)<br/>not counted"])
    route -- "yes: port 1" --> up{"is port 1's<br/>link up?"}
    up -- "no" --> down(["refused: generic error<br/>(the card's LINK_DOWN)<br/>not counted"])
    up -- "yes" --> count["count it against port 0:<br/>PORT_WRITES[0] + 1<br/>PORT_BYTES[0] + its length"]
    count --> out(["out of to_port1,<br/>unchanged"])
```

How to read it: the two questions the switch asks of every access, in order, and what the card that sent it hears when the answer is no ([how an access is refused](scale-up-link.md#how-an-access-is-refused)).

### The management function

🎓 A real switch is managed by software on a processor of its own, which the fabric manager talks to over a network. Here the host reaches the switch through a PCIe function beneath a root port, as it reaches the cards: class 0x0680, a bridge of no standard kind, and the registers below at its BAR0. It is what 🐧 Linux finds on its PCI bus, where a small driver takes its interrupt and a program has its registers ([how](card-linux-driver.md#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs)), and what socpuppet's 🧵 `sp.FabricManager` drives.

<!-- regs:scale_up_switch start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `PORTS` | read | How many ports the switch has, 1 to 8. |
| `0x04` | `READY` | read, write | The fabric manager's mark that it has finished. Bit 0 `READY`: The fabric is ready: every card has its ID and every route is written. The switch routes whether or not this is set; the host's runtime reads it before it lets a program use the link. |
| `0x08` | `ROUTE_ID` | read, write | Which accelerator ID `ROUTE` is about. Bits 9 to 0 `ID`: The ID, ten bits. |
| `0x0C` | `ROUTE` | read, write | The route to the accelerator ID `ROUTE_ID` names: writing it writes the table, and reading it reads it. Bits 7 to 0 `PORT`: Which port an access for the ID goes out of. Bit 31 `VALID`: There is a route. An access for an ID with none is refused as having no route. |
| `0x10` | `INTERRUPT_ENABLE` | read, write | Which ports' links interrupt the host: a bit for each port, bit 0 for port 0. While it is set, the port's `CHANGED` raises `irq0`, once however many ports have changed. While it is clear the port is masked: a change is kept in its `CHANGED`, and interrupts once the bit is set. Bits 7 to 0 `PORTS`. |
| `0x20` | `PORT_STATUS[8]` | read, write | How each port's link is. Bit 0 `UP` (read only): The link is up: the far end trained it, and the port has not been held down since. Bit 1 `CHANGED` (write one to clear): The link has come up or gone down since the host last cleared this: so a link that went down and came up again between two looks is not missed, as a card's reset would make it. |
| `0x40` | `PORT_FAR_END[8]` | read | What the far end of each port said it was, as it trained the link: a card's serial number. Zero for a port whose link has never come up. |
| `0x60` | `PORT_CONTROL[8]` | read, write | What the host asks of each port. Bit 0 `DOWN`: Hold the link down: a link that is up goes down, and the far end is told; none comes up while this is set. Clearing it lets the port up again, and the far end is told that too, so that it trains the link again. |
| `0x80` | `PORT_READS[8]` | read | How many reads the card on each port has sent that the switch routed to another port: what crossed the link, counted where it came in. Each count wraps at 32 bits. |
| `0xA0` | `PORT_WRITES[8]` | read | How many writes the card on each port has sent that the switch routed. |
| `0xC0` | `PORT_ATOMICS[8]` | read | How many atomics the card on each port has sent that the switch routed: adds, and compares and swaps. |
| `0xE0` | `PORT_BYTES[8]` | read | How many bytes of data those reads, writes and atomics carried, either way: what a read brought back, what a write took, and an atomic's word. |

<!-- regs:scale_up_switch end -->

💡 `PORT_FAR_END` reads zero for a port whose link has never come up, and a card's serial number may be zero too: read `PORT_STATUS.UP` first, as the fabric manager does.

## Test it

`uv run ctest --preset fast -R ScaleUpLinkContract` runs the link's contract, which holds the switch to what a port relies on: each link coming up with each end knowing the other, routing by ID, the refusal of an ID with no route, a port held down, the atomics, and the interrupt. `uv run pytest tests/python/test_scale_up_link.py` reads its registers and counters from a host's script, and has the refusal of a step across a link that is down. 🧪 [The blade's lab](../labs/blade.md) reads `PORT_STATUS` and the counters by hand.

## What it leaves out

- **Partitions.** Every port may reach every other that has a route; a real switch splits its ports into groups.
- **Buffering and arbitration.** An access passes straight through, in no time.
- **Its own processor.** The host writes the routes itself.
- **Any other event.** Only a link's change interrupts. A real switch has errors and temperatures to report too, and more than one vector to do it with.
- **More than one switch.** One switch joins every card; a real fabric has several, and routes across them.

## Under the hood

- `src/socpuppet/core/scale_up_switch_logic.h` is the switch's registers with no simulator, `src/socpuppet/core/scale_up_routing.h` the ports, routes and counters behind them, and `src/socpuppet/models/scale_up_switch.h` its SystemC shell.
- `regs/scale_up_switch.rdl` says the registers once.
