# Accelerator frontend

`sp.AcceleratorFrontend()` · C++ `socpuppet::AcceleratorFrontend` · registry name `accelerator_frontend`

## What it stands for

The hardware of socpuppet's accelerator card between its host and its firmware: the registers where the host says where its two rings are and rings the doorbell, and where the card's firmware moves their heads and tails.

🚧 The rest of this page is written as the card is built.

### The host's registers

<!-- regs:accelerator_rings start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x000` | `CONTROL` | read, write | What the host asks of the card. Bit 0 `ENABLE`: The host has set its rings up and wants the card to take requests. Setting it puts both rings' heads and tails at 0; clearing it is a reset, after which the card holds nothing from before. |
| `0x004` | `STATUS` | read | What the card says of itself. Bit 0 `READY`: The card's firmware has seen the host enable it and takes requests. Clear while the host has not enabled it. |
| `0x008` | `REQUEST_BASE_LOW` | read, write | Where the request ring is in the host's memory, the low 32 bits. Set it before `ENABLE`. |
| `0x00C` | `REQUEST_BASE_HIGH` | read, write | The high 32 bits of where it is. |
| `0x010` | `REQUEST_SLOTS` | read, write | How many requests of 64 bytes the ring has room for, one of them always empty. Set it before `ENABLE`. |
| `0x014` | `REQUEST_HEAD` | read | The card's: the slot of the next request it will take. The slots from here up to the tail hold requests it has not taken yet. |
| `0x018` | `REQUEST_TAIL` | read, write | The host's: the slot after the last request it has put in the ring. Writing it is the doorbell, which tells the card there is something new. |
| `0x01C` | `RESPONSE_BASE_LOW` | read, write | Where the response ring is in the host's memory, the low 32 bits. Set it before `ENABLE`. |
| `0x020` | `RESPONSE_BASE_HIGH` | read, write | The high 32 bits of where it is. |
| `0x024` | `RESPONSE_SLOTS` | read, write | How many responses of 32 bytes the ring has room for, one of them always empty. Set it before `ENABLE`. |
| `0x028` | `RESPONSE_HEAD` | read, write | The host's: the slot of the next response it will read. Writing it gives the slots before it back to the card, and acknowledges the interrupt. After writing it, read `RESPONSE_TAIL` again: a response the card wrote while the head lagged behind raises no interrupt of its own. |
| `0x02C` | `RESPONSE_TAIL` | read | The card's: the slot after the last response it has written. When it moves on from the head, the ring was empty and is not, the card interrupts on its vector 0. |

<!-- regs:accelerator_rings end -->

### The CPU's registers

<!-- regs:accelerator_frontend start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `CONTROL` | read, write | What the firmware says of itself. Bit 0 `READY`: The firmware takes requests. The host sees it as `READY` while it has the card enabled; disabling the card clears it. |
| `0x04` | `STATUS` | read, write | What the host has done. Bit 0 `ENABLED` (write one to clear): The host has enabled the card: its rings are set up, and empty. Bit 1 `DISABLED` (write one to clear): The host has disabled the card, which is a reset. The firmware lets go of everything it held for the host before it writes the one back. Bit 2 `DOORBELL` (write one to clear): The host has rung the doorbell: it wrote the request ring's tail. Bit 3 `RESPONSES_READ` (write one to clear): The host has read responses: it wrote the response ring's head, which gives slots back to a ring that may have been full. |
| `0x08` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise `cpu_irq` while they are set. Bit 0 `ENABLED`. Bit 1 `DISABLED`. Bit 2 `DOORBELL`. Bit 3 `RESPONSES_READ`. |
| `0x0C` | `REQUEST_BASE_LOW` | read | Where the host's request ring is, the low 32 bits. |
| `0x10` | `REQUEST_BASE_HIGH` | read | The high 32 bits of where it is. |
| `0x14` | `REQUEST_SLOTS` | read | How many requests of 64 bytes it has room for. |
| `0x18` | `REQUEST_HEAD` | read, write | The slot of the next request the firmware will take. It writes the slot after a request once it has dealt with it, which the host sees. |
| `0x1C` | `REQUEST_TAIL` | read | The host's: the slot after the last request it has put in the ring. |
| `0x20` | `RESPONSE_BASE_LOW` | read | Where the host's response ring is, the low 32 bits. |
| `0x24` | `RESPONSE_BASE_HIGH` | read | The high 32 bits of where it is. |
| `0x28` | `RESPONSE_SLOTS` | read | How many responses of 32 bytes it has room for. |
| `0x2C` | `RESPONSE_HEAD` | read | The host's: the slot of the next response it will read. |
| `0x30` | `RESPONSE_TAIL` | read, write | The slot after the last response the firmware has written into the ring. Writing it hands the responses before it to the host, and interrupts the host if the ring was empty. |

<!-- regs:accelerator_frontend end -->
