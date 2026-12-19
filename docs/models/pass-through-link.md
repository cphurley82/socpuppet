# 🎭 Pass-through link

`sp.PassThroughLink()` · C++ `socpuppet::PassThroughLinkEndpoint` · registry name `pass_through_link_endpoint`

## What it stands in for

🎭 A stand-in is a simplified model: it holds the real block's place on stage so that the rest of the cast can rehearse against it, and it says here what it leaves out.

The die-to-die (D2D) link of a chiplet design: the connection between two dies in one package, in the style of [UCIe](https://www.uciexpress.org) (🎓 a die is one piece of silicon, and a chiplet design is one chip built from several). On real hardware it is a physical layer that has to be trained before use, a protocol on top, and a sideband channel for management.

## What it does

```python
d2d = platform.link("d2d", sp.PassThroughLink(), compute, io)
platform.connect(cpu.socket, d2d.a.target)      # leaving the compute die
platform.connect(d2d.b.initiator, bus.target)   # arriving on the IO die
```

It hits the same marks as the real link in two respects, which is what lets everything around it be built first:

- **One endpoint per die.** `platform.link()` places an endpoint in each group and joins them. Each die's logic talks only to its own endpoint.
- **Traffic both ways.** `a.target` → `b.initiator`, and `b.target` → `a.initiator`. A device on the IO die is the target of a register access and, later, the initiator of a DMA write into the compute die's memory.

```mermaid
flowchart LR
    subgraph this["this die's end"]
        direction TB
        t1["target"] --> pi1["peer_initiator"]
        pt1["peer_target"] --> i1["initiator"]
    end
    subgraph other["the other die's end"]
        direction TB
        pt2["peer_target"] --> i2["initiator"]
        t2["target"] --> pi2["peer_initiator"]
    end
    this <== "what goes into one end's target<br/>comes out of the other's initiator" ==> other
    classDef link fill:#e9d5ff,stroke:#7e22ce,color:#000
    class pi1,pt1,pi2,pt2 link
```

How to read it: each end has a `target` for its die's bus to send into and an `initiator` for what arrives. Inside, each end's `peer_initiator` is joined to the other's `peer_target`, so a transaction crosses straight through, unchanged.

Everything is passed on unchanged: transactions, debug accesses, and DMI (the direct memory interface: a pointer to a memory's bytes, which lets a CPU skip the bus).

## What it leaves out

Nearly everything that makes the real link interesting:

- **Link state.** No reset, training or retraining. The link is always up.
- **Latency and bandwidth.** Crossing it takes no time.
- **Errors.** Nothing is ever dropped or corrupted, and nothing can be injected.
- **Sideband.** There is no management channel and no control over the other die's reset.

⚠️ It also grants DMI, which the real link does not: there, every access has to cross the link and be seen doing so. Software that relies on fast paths through this stand-in will slow down when the real link replaces it. The host does not slow down: its memory is on its CPU's own die, and what it keeps on the other die it reaches a register at a time.

## The contract

Any link, this stand-in included, must pass `LinkContract` (`tests/cpp/contracts/link_contract.h`). The contract allows a link to refuse DMI, and [the real link](d2d-link.md) does.

The real link is [d2d-link.md](d2d-link.md). Nothing it does needs a wire to cross: an interrupt or a reset is a message on its sideband, or it stays on its die. 💡 Swapping this stand-in for the real one is one line in a board, plus firmware to train the link — the stand-in's link is up from the start, and the real one is not. The host board does exactly that when it is given a manager, `host(manager=...)`, and is this stand-in when it is not.
