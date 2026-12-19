# Scale-up port

`sp.ScaleUpPort()` · C++ `socpuppet::ScaleUpPort` · registry name `scale_up_port`

## What it stands for

The accelerator card's end of its [scale-up link](scale-up-link.md): the block that lets one card's tensor engine read, write and atomically update another card's memory, through a switch, by the other card's accelerator ID.

🎓 In a real AI server the accelerators reach each other through a scale-up fabric: each has a port, the ports meet at switches, and each accelerator is known by an ID the fabric's manager gives it. UALink is the open standard of this kind, and NVLink NVIDIA's own. This port is of UALink's kind, written from the consortium's public white paper and overview alone. ⚠️ It claims no compliance with anything: no packet format, no flow control, no lanes and no timing of a real port are here.

```text
 the card                                                     the switch
 CPU ─ registers ─▶ cpu  ┐
 engine ─ peers' memory ─▶ engine ─┐
                                   ├─▶ link ═══════════════▶ from_port n
 memory ◀── local ◀── a peer's access ◀── from_link ◀═══════ to_port n
                         irq ─▶ the card's interrupt controller
```

## What it does

| Port | What it is |
|---|---|
| `cpu` | Its registers, as the card's CPU reaches them. |
| `engine` | Accesses for peers, from the [tensor engine](tensor-engine.md): each says which accelerator ID it is for. |
| `link` | Towards the switch: what the card sends, and the link's own messages. |
| `from_link` | From the switch: a peer's accesses, and the link going down. `sp.ScaleUpPort.link_ports()` names it and `link`, for `board.link`. |
| `local` | Into the card's memory, where a peer's access lands. |
| `irq` | High while the link has changed and the firmware asked to be told. |
| `reset` | The card's reset: as it rises, the port is as at power-on, with no ID, no window and nothing asked of it, and a link that was up goes down, which the switch is told. A link being trained as it rises is not trained: the switch hears nothing of it. Left unconnected, it never rises. |

| Parameter | What it is |
|---|---|
| `training_ns` | How long training the link takes. Default 1000, a microsecond. |

### Bringing the link up

🎭 Training here stands in for a real link's, in the manner of the [die-to-die link](d2d-link.md) but shorter: the firmware writes the card's serial number to `SERIAL_NUMBER` and a one to `TRAIN`. `training_ns` later the port asks the far end, a switch's port, to bring the link up, and tells it the serial number. If a switch's port answers, the link is up and `FAR_END` says which port it is; if nothing answers, or the switch holds the port down, the link stays down. Either way `CHANGED` says training is over, and so it does when a link that was up goes down.

Once asked, the port keeps the link trained by itself: when the switch lets a port it held down up again, it tells the far end so, and the port trains the link again, with nothing asked of the firmware. 🎓 A real link's state machine does the same once it is enabled: a PCIe port that loses its link goes back to looking for the far end, and trains again as soon as it finds one.

### What a card sends

Once the link is up and the host has given the card its accelerator ID (`ACCELERATOR_ID`), the engine's accesses go out of `link` with the card's ID as theirs. Before either, they are refused at once, the first as the link being down and the second as having no route.

### What a peer may touch

A peer's access is served from the card's memory with no firmware in its path, but only inside the window the firmware has opened (`WINDOW_BASE`, `WINDOW_LENGTH`, `WINDOW_CONTROL`): a peer's address counts from the window's start, and an access that reaches outside it, or comes while it is closed, is refused. An atomic is done here, at the far end, in one go: a read of the word and a write of its new value, with nothing between them.

### The registers

<!-- regs:scale_up_port start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `CONTROL` | write | What the firmware asks of the link. Each bit is an action, and reads as zero. Bit 0 `TRAIN`: Bring the link up: train it with whatever is at the far end, which takes `training_ns`. `CHANGED` says when training has ended, up or not. |
| `0x04` | `STATUS` | read, write | How the link is. Bit 0 `UP` (read only): The link is up: a switch's port answered at the far end, and nothing has taken it down since. Bit 1 `TRAINING` (read only): The link is being trained. Bit 2 `CHANGED` (write one to clear): The link has come up or gone down, or training has ended, since this was cleared. |
| `0x08` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise `irq` while they are set. Bit 2 `CHANGED`. |
| `0x0C` | `SERIAL_NUMBER` | read, write | What this end tells the far end it is, as the link is trained: the card's serial number, which the switch's manager reads to know which card is on which of its ports. |
| `0x10` | `FAR_END` | read | Which of the switch's ports is at the far end, as it said when the link came up. Zero while the link is down. |
| `0x14` | `ACCELERATOR_ID` | read, write | The card's accelerator ID, which the host gives it: every access the card sends says it is from this ID, and the switch routes accesses for it to this card's port. Bits 9 to 0 `ID`: The ID, ten bits. Bit 31 `ASSIGNED`: The card has been given its ID. Until then the port sends nothing, since no route leads back to it. |
| `0x18` | `WINDOW_BASE` | read, write | Where in the card's own memory the window its peers reach starts. A peer's address counts from here. |
| `0x1C` | `WINDOW_LENGTH` | read, write | How many bytes the window is. A peer's access that reaches past it is refused. |
| `0x20` | `WINDOW_CONTROL` | read, write | Whether the window is open. Bit 0 `ENABLED`: Peers may reach the window. While it is not open, every access a peer sends is refused. |

<!-- regs:scale_up_port end -->

## What it leaves out

- **Everything below the transaction.** No lanes, no flits, no credits, no retry: an access is one TLM transaction, and either arrives or is refused.
- **Time.** An access takes none; training takes `training_ns`.
- **More than one window.** One piece of the card's memory is open to peers at a time.
- **Protection by peer.** Every peer that has a route may reach the window; a real fabric partitions its accelerators into groups that see only each other.

## Under the hood

- `src/socpuppet/core/scale_up_link.h` is what every end of the link agrees on: the IDs and the atomics.
- `src/socpuppet/core/scale_up_port_logic.h` is what its registers do and where a peer's access lands, with no simulator; `src/socpuppet/models/scale_up_port.h` is the SystemC shell around it.
- `regs/scale_up_port.rdl` says the registers once.
- `python/socpuppet/zephyr_module/drivers/accelerator/scale_up_port.c` is the Zephyr driver, its functions in `<socpuppet/drivers/scale_up_port.h>`: train the link, give the card its ID, say the port's state, watch for the link going down (by clearing `CHANGED`, then reading it), and open and close the window. It leaves the port's interrupt off: the firmware reads the link's state when the host asks, and while its engine works.
- `tests/cpp/contracts/scale_up_link_contract.h` is what a port relies on of the switch and its peers.
