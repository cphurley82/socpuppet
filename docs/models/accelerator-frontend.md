# Accelerator frontend

`sp.AcceleratorFrontend()` · C++ `socpuppet::AcceleratorFrontend` · registry name `accelerator_frontend`

## What it stands for

The part of socpuppet's [accelerator card](accelerator-card.md) that the host talks to: the hardware between the host and the card's firmware. The host keeps two rings in its own memory, one of requests and one of responses, and the frontend keeps track of them: where each is, and the slot at each end. A card that several programs share has such a pair for each, a [channel](#channels), and what this page says of one pair up to there is true of every one. 🎓 A ring is a queue in a fixed piece of memory: one side writes at the tail and moves it on, the other reads at the head and moves that on, and both wrap round at the end.

It is shaped like the message interface of Qualcomm's Cloud AI 100 as Linux's `qaic` driver uses it, and like NVMe's queues, from their public descriptions: the doorbell is a write of the tail, and the host is interrupted when there are responses, not for each one. It claims to be neither, and a host for one would not work with it.

The frontend does less than an [NVMe frontend](nvme-frontend.md): it never touches the host's memory. The firmware reads each request and writes each response itself, with the card's [DMA engine](dma-engine.md), the part that copies between the host's memory and the card's (DMA is direct memory access), and tells the frontend when it has. That keeps the decisions, and the bytes, in one place.

```mermaid
sequenceDiagram
    participant host as the host
    participant fe as sp.AcceleratorFrontend
    participant fw as the card's CPU (its firmware)
    host->>host: write a request into the request ring, in the host's memory
    host->>fe: bar0: REQUEST_TAIL (the doorbell)
    fe-)fw: cpu_irq: STATUS.DOORBELL
    Note over fw: copies the request in by DMA, does it,<br/>and copies the response out by DMA
    fw->>fe: cpu: REQUEST_HEAD, then RESPONSE_TAIL
    fe-)host: irq0, if the response ring was empty
    host->>host: read the response from the response ring
    host->>fe: bar0: RESPONSE_HEAD
    fe-)fw: cpu_irq: STATUS.RESPONSES_READ
```

How to read it: the frontend sits in the middle and never touches a ring's contents. For a pair of rings it holds four numbers, a head and a tail for each, and turns a write of one side's number into an interrupt for the other side.

## What it does

```python
frontend = card.add("frontend", sp.AcceleratorFrontend())
platform.connect(endpoint.bar0, frontend.bar0)              # the host's registers
platform.connect(frontend.irq0, endpoint.irq0)              # its interrupt to the host
bus.map(frontend.cpu, base=0x1001_0000)                     # the CPU's registers
platform.connect(frontend.cpu_irq, plic.source1)            # its interrupt to the CPU
```

| Port | What it is |
|---|---|
| `bar0` | The host's register block, 4 KiB. Connect it to a [PCIe endpoint](pcie-endpoint.md). |
| `irq0` | The host's interrupt line for its first *vector*, the number an interrupt has at the host: 0. A host that polls can leave it unconnected. |
| `irq1`, `irq2` and so on | One for each [data channel](#channels), for the vector of the same number. A card with no data channels has none of them. |
| `event_irq` | On a card that [reports its errors](card-errors.md), the line for its last vector: there are records in the event ring, or the card has died. |
| `bite` | On such a card, the line of its CPU's [watchdog](watchdog.md), which says that the firmware has hung. Left unconnected, it never does. |
| `cpu` | The register block of the card's own CPU: 256 bytes, and 256 more for each data channel. |
| `cpu_irq` | High while a bit of the CPU's `STATUS` that its `INTERRUPT_ENABLE` names is set. Firmware that polls can leave it unconnected. |
| `card_reset` | High for a microsecond when the host resets the card (`RESET.CARD`), for everything on the card that a reset starts again. A card whose host never resets it can leave it unconnected. |

### To the host

The host says where its two rings are and how many slots each has, then sets `CONTROL.ENABLE`, and waits for `STATUS.READY`, which is the firmware's to say. A request is 64 bytes and a response 32 (their layouts are on the [card's page](accelerator-card.md)). One slot of each ring is always left empty, so that a full ring and an empty one look different.

- **The doorbell is the tail.** Writing `REQUEST_TAIL` says the requests before it are there to be taken.
- **The interrupt is for a ring that was empty.** The host is interrupted when the firmware moves `RESPONSE_TAIL` on from `RESPONSE_HEAD`, and not again until the host has written `RESPONSE_HEAD`, which is the acknowledgement.
- ⚠️ **Read the tail again after writing the head.** A response the card wrote while the head lagged behind raises no interrupt of its own: the ring was never empty. `qaic`'s driver does the same.
- **Enabling is a reset.** Both rings start again from slot 0. Disabling takes `READY` away at once, and the firmware forgets every program.
- **`RESET.CARD` resets the whole card.** The frontend is at once as at power-on, but for its straps, and its `card_reset` line is high for a microsecond: on the card it goes to the CPU (through its system controller's `hold`, or a script's `reset`), the CPU's interrupt controller, every tensor engine, the scale-up port, and the [forwarder](scale-up-forwarder.md) of a card that has one. From the host's write until the line falls, the frontend does not hear the card's CPU, which may still be busy with what it was doing: a write is lost, and a read is all zeros. The host then sets its rings up and enables the card again, as at first, and need not wait to do so ([the card's page](accelerator-card.md#a-reset) says what the runtime does). 🚧 Open: nothing here says whether a copy that the DMA engine has under way as the reset comes is over once the card can be enabled again.
- **`ABORT` stops runs.** The host writes a request's ID, and the firmware, which reads it as its own `ABORT`, stops that run and every run sent before it ([the card's page](accelerator-card.md#when-a-run-is-stopped)). Enabling the card sets it to zero. 🚧 Open: it stops runs alone, so a host that gives up waiting for an `ASSIGN_ID` cannot take it back, and the card may still do it later.

#### The host's registers

<!-- regs:accelerator_rings start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x000` | `CONTROL` | read, write | What the host asks of the card. Bit 0 `ENABLE`: The host has set its rings up and wants the card to take requests. Setting it puts both rings' heads and tails at 0; clearing it is a reset, after which the card holds nothing from before, and disables every data channel with it. |
| `0x004` | `STATUS` | read | What the card says of itself. Bit 0 `READY`: The card's firmware has seen the host enable it and takes requests. Clear while the host has not enabled it. Bits 11 to 8 `CHANNELS`: How many data channels the card has beside its control channel, as the board made it: the same from power-on, whatever `READY` says, and 0 for a card with none. Bit 12 `ERRORS`: The card reports its errors, as the board made it: it has the registers that are about errors and events. On a card that does not, an access to one of those is refused. |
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
| `0x030` | `RESET` | write | Resets the whole card. Each bit is an action. Bit 0 `CARD`: Reset the card, as at power-on: its CPU starts its firmware again, and its frontend, tensor engine and scale-up port forget everything, so that its programs and its accelerator ID are gone and its link goes down until the firmware trains it again. The host sets its rings up and enables the card again afterwards, as it did at first. |
| `0x034` | `ABORT` | read, write | Stops runs: every `EXECUTE` whose `ID` is this one, or one sent before it, and that the card has not yet answered, ends with the status `ABORTED`, whether it has started or not. The firmware reads it as the card's CPU's `ABORT`. Enabling the card sets it to zero, which stops nothing. |
| `0x038` | `FORWARDER` | read | Where the registers of the card's scale-up forwarder are, in bytes from the start of this BAR. Zero for a card that has none: one whose scale-up port is its only link. Its interrupt is on the vector after the last channel's, 1 + `STATUS.CHANNELS`. |
| `0x040` | `BOOT_STAGE` | read | The card's: how far it has got in its boot. 0 `BOOTS_ITSELF`: The card boots by itself, from its own flash, and asks the host for nothing. It is so from power-on, and stays so. 1 `STARTING`: The card boots from its host, and has just been powered on or reset: its ROM has not spoken yet. 2 `ROM`: Its ROM runs, and waits for the host to offer it a loader. 3 `LOADER`: Its loader runs. 4 `FIRMWARE`: Its firmware runs: the host can set its rings up and enable the card. |
| `0x044` | `LOADER_ADDRESS_LOW` | read, write | The host's: where in its memory the loader it offers is, a boot image, the low 32 bits. |
| `0x048` | `LOADER_ADDRESS_HIGH` | read, write | The host's: the high 32 bits of where it is. |
| `0x04C` | `LOADER_LENGTH` | read, write | The host's: how many bytes the loader is, its header among them. Writing it is the offer, so the address goes first. It clears `LOADER_RESULT`, and is dropped unless `BOOT_STAGE` is `ROM`. |
| `0x050` | `LOADER_RESULT` | read | The card's: what its ROM made of the loader. Until it is written the loader's bytes have to stay where they are. After a refusal the ROM waits for another offer. 0 `NONE`: The card has not said. 1 `ACCEPTED`: The card has the image, and it is whole. 2 `NOT_AN_IMAGE`: What is there does not start as a boot image does. 3 `WRONG_WIDTH`: It is for a CPU whose registers are of another width. 4 `BAD_CRC`: Its bytes do not come to the CRC in its header. 5 `TOO_BIG`: The card has no room for it where it is to go. 6 `CUT_SHORT`: Its header says it has more bytes than the host has of it. 7 `HOST_MEMORY`: The host's memory could not be read where the host said it was. 8 `MISSING`: The host said it has no such image. |
| `0x054` | `IMAGE_ASK` | read | The card's: what its loader asks of the host. Writing it asks, so the registers it is about go first, and clears `IMAGE_ANSWER`. One thing at a time: the card waits for the answer, which puts this back to `NOTHING`. 0 `NOTHING`: Nothing, or the host has answered. 1 `READ`: Where are `IMAGE_LENGTH` bytes of the image, from `IMAGE_OFFSET`? 2 `END`: Nothing more of this image: `IMAGE_RESULT` says what became of it. 3 `DONE`: No more images: the host can let go of them all. |
| `0x058` | `IMAGE_NUMBER` | read | The card's: which image it asks about, by number. 1 `FIRMWARE`: The card's firmware. The only one yet. |
| `0x05C` | `IMAGE_OFFSET` | read | The card's: the first byte a `READ` is for, counted from the image's start. |
| `0x060` | `IMAGE_LENGTH` | read | The card's: how many bytes a `READ` is for. |
| `0x064` | `IMAGE_RESULT` | read | The card's: what became of the image an `END` is about. 0 `NONE`: The card has not said. 1 `ACCEPTED`: The card has the image, and it is whole. 2 `NOT_AN_IMAGE`: What is there does not start as a boot image does. 3 `WRONG_WIDTH`: It is for a CPU whose registers are of another width. 4 `BAD_CRC`: Its bytes do not come to the CRC in its header. 5 `TOO_BIG`: The card has no room for it where it is to go. 6 `CUT_SHORT`: Its header says it has more bytes than the host has of it. 7 `HOST_MEMORY`: The host's memory could not be read where the host said it was. 8 `MISSING`: The host said it has no such image. |
| `0x068` | `IMAGE_ADDRESS_LOW` | read, write | The host's: where in its memory the bytes a `READ` asked for are, the low 32 bits. |
| `0x06C` | `IMAGE_ADDRESS_HIGH` | read, write | The host's: the high 32 bits of where they are. |
| `0x070` | `IMAGE_ANSWER` | read, write | The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address goes first. It is dropped if the card has asked nothing, and so is `NONE`, which answers nothing. 0 `NONE`: The host has not answered. 1 `OK`: For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay there until the card asks something else. For the others, the host has seen it. 2 `NO_SUCH_IMAGE`: The host has no image of that number. 3 `NOT_IN_IMAGE`: It has the image, and the image does not have all of those bytes. |
| `0x074` | `BOOT_LOG_ADDRESS_LOW` | read, write | The host's: where in its memory the card is to write its boot log, the text its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`, before offering a loader. |
| `0x078` | `BOOT_LOG_ADDRESS_HIGH` | read, write | The host's: the high 32 bits of where it is. |
| `0x07C` | `BOOT_LOG_SIZE` | read, write | The host's: how many bytes of text there is room for there. Text past them is not written. Zero for a host that wants none. |
| `0x080` | `BOOT_LOG_LENGTH` | read | The card's: how many bytes of text it has written there, from the start. Its ROM and then its loader each add to the end, and write this once the bytes are there. |
| `0x084` | `BOOT_STATUS` | read, write | What the card has done in its boot that the host has not acknowledged yet. Write the ones back first, and then read what they are about: the card goes on meanwhile. Bit 0 `STAGE` (write one to clear): The card has got to another stage: read `BOOT_STAGE`. Bit 1 `LOADER_RESULT` (write one to clear): Its ROM has accepted or refused the loader: read `LOADER_RESULT`. Bit 2 `IMAGE_ASK` (write one to clear): Its loader has asked for something: read `IMAGE_ASK`. Bit 3 `LOG` (write one to clear): It has written more of its boot log: read `BOOT_LOG_LENGTH`. |
| `0x088` | `BOOT_INTERRUPT_ENABLE` | read, write | Which bits of `BOOT_STATUS` interrupt the host, on vector 0, while they are set. None at power-on, or after a reset of the card. Bit 0 `STAGE`. Bit 1 `LOADER_RESULT`. Bit 2 `IMAGE_ASK`. Bit 3 `LOG`. |
| `0x08C` | `EVENT_CONTROL` | read, write | What the host asks of the event ring. Bit 0 `ENABLE`: The host has set the event ring up and wants the card to write a record in it of each error. Setting it puts the ring's head and tail at 0. It is dropped, and reads back as 0, unless the card's own `STATUS.READY` is set and `EVENT_STATUS.RELEASING` is clear. Disabling the card clears it. Bit 1 `DUMP_ROOM`: There are 64 KiB in the host's memory right after the ring's last slot, and they are the card's, for a crash dump. Write a one to give them, as the ring is enabled or later, and again once a dump has been taken out: the card clears it as it writes the record of an error that has a dump there. Write `ENABLE`'s one with it, since a zero there disables the ring. It is dropped while the ring is not enabled. Writing a zero here leaves it as it is, since the card may be writing there: to take the room back, disable the ring, which clears it, and wait until `EVENT_STATUS.RELEASING` is clear. |
| `0x090` | `EVENT_STATUS` | read | What the card says of the event ring. Bit 0 `READY`: The card's firmware has seen the host enable the ring and writes records in it. Bit 1 `RELEASING`: The host has disabled the ring, and the firmware has not let go of it yet. Until this is clear the card may still write to the ring, so its memory has to stay where it is, and the ring cannot be enabled again. |
| `0x094` | `EVENT_BASE_LOW` | read, write | The host's: where in its memory the event ring is, the low 32 bits. Set it before `EVENT_CONTROL.ENABLE`. |
| `0x098` | `EVENT_BASE_HIGH` | read, write | The host's: the high 32 bits of where it is. |
| `0x09C` | `EVENT_SLOTS` | read, write | The host's: how many records of 32 bytes the ring has room for, one of them always empty. Set it before `EVENT_CONTROL.ENABLE`. |
| `0x0A0` | `EVENT_HEAD` | read, write | The host's: the slot of the next record it will read. Writing it gives the slots before it back to the card, and acknowledges the interrupt. After writing it, read `EVENT_TAIL` and `FATAL` again: what the card said while the head lagged behind raises no interrupt of its own. |
| `0x0A4` | `EVENT_TAIL` | read | The card's: the slot after the last record it has written. When it moves on from the head, the ring was empty and is not, the card interrupts on `EVENT_VECTOR`. It moves once more on a card that has died, for the record of what it died of. |
| `0x0A8` | `EVENTS_LOST` | read | How many errors since the card was powered on or reset have no record, because the ring was full or was not enabled. They are counted in `ERRORS` as any other is, and their numbers are missing from the records' sequence. A watchdog's bite is one of them. |
| `0x0AC` | `ERROR_SEQUENCE` | read | How many errors the card has had since it was powered on or reset, of every source and severity: the number of the last one, as its record has it. One read tells a host that polls whether there is anything new. |
| `0x0B0` | `FATAL` | read | Whether the card has had an error it cannot go on from, and where it arose. The frontend says so by itself, whatever has become of the firmware: until the host resets the card, its `READY` and every channel's read 0, nothing can be enabled, and nothing its CPU writes about a ring or its boot is heard. 0 `NONE`: Nowhere: there is no error. 1 `MEMORY`: The card's memory. 2 `LINK`: The card's scale-up link. 3 `ENGINE`: The card's tensor engine. 4 `FIRMWARE`: The firmware itself. 5 `SENSOR`: One of the card's sensors: what it measures is past a limit, or it does not answer. |
| `0x0B4` | `FATAL_WHERE` | read | Where the error that `FATAL` is about was: an address in the card's memory for `MEMORY`, or for `FIRMWARE` a number of the firmware's own, or 0 if the watchdog bit. Zero while `FATAL` is. |
| `0x0B8` | `EVENT_VECTOR` | read | Which vector the card interrupts on for its events: the ring is no longer empty, or `FATAL` is no longer `NONE`. It is the card's last, after its channels' and its forwarder's, if it has one. A fatal error interrupts whether or not the ring is enabled. |
| `0x0BC` | `TELEMETRY` | read | Where the card's telemetry page is, in bytes from the start of this BAR: its registers are regs/accelerator_telemetry.rdl's. Zero for a card that has none. |
| `0x0C0` | `ERRORS[4]` | 4 blocks, `0x10` bytes apart | How many errors the card has had since it was powered on or reset, counted by the frontend: a block for each source, `MEMORY` first, then `LINK`, `ENGINE` and `FIRMWARE`, in the order of their numbers. `SENSOR`'s are in the telemetry page, in `SENSOR_ERRORS`. Disabling the card leaves them as they are. |
| `+0x000` | `ERRORS.CORRECTED` | read | How many the card corrected. |
| `+0x004` | `ERRORS.CONTAINED` | read | How many it could not correct, and went on from. |
| `+0x008` | `ERRORS.FATAL` | read | How many it could not go on from, which is 0 or 1. |
| `0x100` | `CHANNEL[15]` | 15 blocks, `0x100` bytes apart | The data channels' registers: channel n's are at n times `0x100`, so the first here is channel 1's. Each register is at the offset the control channel has its own at. A card has the first `STATUS.CHANNELS` of them, and an access to the others is refused. |
| `+0x000` | `CHANNEL.CONTROL` | read, write | What the host asks of the channel. Bit 0 `ENABLE`: The host has set the channel's rings up and wants the card to take requests from it. Setting it puts both rings' heads and tails at 0. It is dropped, and reads back as 0, unless the card's own `STATUS.READY` is set and the channel's `RELEASING` is clear. Clearing it closes the channel: its runs are stopped, its programs are unloaded, and nothing more is answered on it. |
| `+0x004` | `CHANNEL.STATUS` | read | What the card says of the channel. Bit 0 `READY`: The card's firmware has seen the host enable the channel and takes requests from it. Bit 1 `RELEASING`: The host has disabled the channel, and the card's firmware has not let go of what the channel held yet. Until this is clear the card may still read and write the rings and the buffers, so their memory has to stay where it is, and the channel cannot be enabled again. |
| `+0x008` | `CHANNEL.REQUEST_BASE_LOW` | read, write | Where the channel's request ring is in the host's memory, the low 32 bits. Set it before `ENABLE`. |
| `+0x00C` | `CHANNEL.REQUEST_BASE_HIGH` | read, write | The high 32 bits of where it is. |
| `+0x010` | `CHANNEL.REQUEST_SLOTS` | read, write | How many requests of 64 bytes the ring has room for, one of them always empty. Set it before `ENABLE`. |
| `+0x014` | `CHANNEL.REQUEST_HEAD` | read | The card's: the slot of the next request it will take. |
| `+0x018` | `CHANNEL.REQUEST_TAIL` | read, write | The host's: the slot after the last request it has put in the ring. Writing it is the channel's doorbell. |
| `+0x01C` | `CHANNEL.RESPONSE_BASE_LOW` | read, write | Where the channel's response ring is in the host's memory, the low 32 bits. Set it before `ENABLE`. |
| `+0x020` | `CHANNEL.RESPONSE_BASE_HIGH` | read, write | The high 32 bits of where it is. |
| `+0x024` | `CHANNEL.RESPONSE_SLOTS` | read, write | How many responses of 32 bytes the ring has room for, one of them always empty. Set it before `ENABLE`. |
| `+0x028` | `CHANNEL.RESPONSE_HEAD` | read, write | The host's: the slot of the next response it will read. Writing it gives the slots before it back to the card, and acknowledges the channel's interrupt and no other channel's. After writing it, read `RESPONSE_TAIL` again, as on the control channel. |
| `+0x02C` | `CHANNEL.RESPONSE_TAIL` | read | The card's: the slot after the last response it has written. When it moves on from the head, the ring was empty and is not, the card interrupts on the channel's own vector: vector n for channel n. |
| `+0x034` | `CHANNEL.ABORT` | read, write | Stops the channel's runs, as the control channel's `ABORT` stops its own: every `EXECUTE` sent on this channel whose `ID` is this one, or one sent before it, and that the card has not yet answered. IDs are each channel's own, so no other channel's run is stopped. Enabling the channel sets it to zero, which stops nothing. |

<!-- regs:accelerator_rings end -->

### To the card's CPU

`STATUS` and `INTERRUPT_ENABLE` work as a [command device's](command-device.md) do: a bit of `STATUS` is cleared by writing a one to it, and `cpu_irq` is high while a bit that is enabled is set. The bits say what the host has done: enabled the card, disabled it, rung the doorbell, read responses, and, in [a boot from the host](#a-boot-from-the-host), offered a loader or answered one.

⚠️ The firmware may be in the middle of a request when the host disables the card, and the host may enable it again before the firmware has noticed. So the frontend keeps the two apart, as the NVMe frontend does: until the firmware writes a one to `DISABLED`, what it writes to `REQUEST_HEAD` or `RESPONSE_TAIL` is taken and dropped, and `READY` is not heard. Writing the one is a promise that the firmware holds nothing from before.

#### The card's straps

`SERIAL_NUMBER` and `MEMORY_SIZE` are what the board says of the card, set when it is described and read-only after: `sp.AcceleratorFrontend(serial_number=1, memory_size=64 << 20)`. 🎓 A real card's firmware learns these from fuses and pins set when the card is made, and the frontend, the card's face to the host, is a natural place to keep them here. The firmware reads its memory's size from them as it starts, so one image runs on a card of any size, and puts the serial number in the card's identity for the host. A third strap, `forwarder_offset`, is for the host: it reads as `FORWARDER` above, where the registers of the card's [scale-up forwarder](scale-up-forwarder.md) are, or 0 on a card with none. A fourth, `boots_from_host=True`, is for both: it says the card has no flash, and `BOOT_STAGE` tells the two sides so ([below](#a-boot-from-the-host)). A fifth, `channels`, is for both too: how many [data channels](#channels) the card has. A sixth, `engines`, is for the CPU: how many [tensor engines](tensor-engine.md) the card has, in `CONTROL.ENGINES`, so that one firmware image runs on a card of any number and touches no engine that is not there. A seventh, `telemetry=True`, is for both: the card has sensors, and [a page for what they say](#telemetry).

#### The CPU's registers

<!-- regs:accelerator_frontend start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x000` | `CONTROL` | read, write | What the firmware says of itself. Bit 0 `READY`: The firmware takes requests. The host sees it as `READY` while it has the card enabled; disabling the card clears it. Bit 8 `ERRORS` (read only): The card reports its errors, as the board made it: it has the registers that are about errors and events. On a card that does not, an access to one of those is refused. Bit 9 `TELEMETRY` (read only): The card has sensors, as the board made it, and a telemetry page for what they say: its registers, regs/accelerator_telemetry.rdl's, come straight after this block. On a card that has not, an access there is refused. Bits 20 to 16 `ENGINES` (read only): How many tensor engines the card has, as the board made it: the same from power-on, and through a reset. 0 if the board does not say. |
| `0x004` | `STATUS` | read, write | What the host has done. Bit 0 `ENABLED` (write one to clear): The host has enabled the card: its rings are set up, and empty. Bit 1 `DISABLED` (write one to clear): The host has disabled the card, which is a reset. The firmware lets go of everything it held for the host, on every channel, before it writes the one back. Writing it clears `DISABLED` of every data channel too. Bit 2 `DOORBELL` (write one to clear): The host has rung the doorbell: it wrote the request ring's tail. Bit 3 `RESPONSES_READ` (write one to clear): The host has read responses: it wrote the response ring's head, which gives slots back to a ring that may have been full. Bit 4 `LOADER_OFFERED` (write one to clear): The host has offered the card's ROM a loader: it wrote `LOADER_LENGTH`. Bit 5 `IMAGE_ANSWERED` (write one to clear): The host has answered the card's loader: read `IMAGE_ANSWER`. Bit 6 `WARNING_ASKED` (write one to clear): The host has asked for a warning limit: it wrote the `WARNING_ASKED` of a sensor in the telemetry page. Write the one back first, and then read what every sensor's is. |
| `0x008` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise `cpu_irq` while they are set. Bit 0 `ENABLED`. Bit 1 `DISABLED`. Bit 2 `DOORBELL`. Bit 3 `RESPONSES_READ`. Bit 4 `LOADER_OFFERED`. Bit 5 `IMAGE_ANSWERED`. Bit 6 `WARNING_ASKED`. |
| `0x00C` | `REQUEST_BASE_LOW` | read | Where the host's request ring is, the low 32 bits. |
| `0x010` | `REQUEST_BASE_HIGH` | read | The high 32 bits of where it is. |
| `0x014` | `REQUEST_SLOTS` | read | How many requests of 64 bytes it has room for. |
| `0x018` | `REQUEST_HEAD` | read, write | The slot of the next request the firmware will take. It writes the slot after a request once it has dealt with it, which the host sees. |
| `0x01C` | `REQUEST_TAIL` | read | The host's: the slot after the last request it has put in the ring. |
| `0x020` | `RESPONSE_BASE_LOW` | read | Where the host's response ring is, the low 32 bits. |
| `0x024` | `RESPONSE_BASE_HIGH` | read | The high 32 bits of where it is. |
| `0x028` | `RESPONSE_SLOTS` | read | How many responses of 32 bytes it has room for. |
| `0x02C` | `RESPONSE_HEAD` | read | The host's: the slot of the next response it will read. |
| `0x030` | `RESPONSE_TAIL` | read, write | The slot after the last response the firmware has written into the ring. Writing it hands the responses before it to the host, and interrupts the host if the ring was empty. |
| `0x034` | `SERIAL_NUMBER` | read | The card's serial number, which no other card on the host shares. The host reads it in the card's identity. |
| `0x038` | `MEMORY_SIZE` | read | How many bytes of memory the card has, from where its devicetree says its memory starts. |
| `0x03C` | `ABORT` | read | The host's `ABORT`: the ID of the last of the `EXECUTE`s the host wants stopped. Zero until the host writes it, and again whenever the host enables the card. |
| `0x040` | `BOOT_STAGE` | read, write | The card's: how far it has got in its boot. 0 `BOOTS_ITSELF`: The card boots by itself, from its own flash, and asks the host for nothing. It is so from power-on, and stays so. 1 `STARTING`: The card boots from its host, and has just been powered on or reset: its ROM has not spoken yet. 2 `ROM`: Its ROM runs, and waits for the host to offer it a loader. 3 `LOADER`: Its loader runs. 4 `FIRMWARE`: Its firmware runs: the host can set its rings up and enable the card. |
| `0x044` | `LOADER_ADDRESS_LOW` | read | The host's: where in its memory the loader it offers is, a boot image, the low 32 bits. |
| `0x048` | `LOADER_ADDRESS_HIGH` | read | The host's: the high 32 bits of where it is. |
| `0x04C` | `LOADER_LENGTH` | read | The host's: how many bytes the loader is, its header among them. Writing it is the offer, so the address goes first. It clears `LOADER_RESULT`, and is dropped unless `BOOT_STAGE` is `ROM`. |
| `0x050` | `LOADER_RESULT` | read, write | The card's: what its ROM made of the loader. Until it is written the loader's bytes have to stay where they are. After a refusal the ROM waits for another offer. 0 `NONE`: The card has not said. 1 `ACCEPTED`: The card has the image, and it is whole. 2 `NOT_AN_IMAGE`: What is there does not start as a boot image does. 3 `WRONG_WIDTH`: It is for a CPU whose registers are of another width. 4 `BAD_CRC`: Its bytes do not come to the CRC in its header. 5 `TOO_BIG`: The card has no room for it where it is to go. 6 `CUT_SHORT`: Its header says it has more bytes than the host has of it. 7 `HOST_MEMORY`: The host's memory could not be read where the host said it was. 8 `MISSING`: The host said it has no such image. |
| `0x054` | `IMAGE_ASK` | read, write | The card's: what its loader asks of the host. Writing it asks, so the registers it is about go first, and clears `IMAGE_ANSWER`. One thing at a time: the card waits for the answer, which puts this back to `NOTHING`. 0 `NOTHING`: Nothing, or the host has answered. 1 `READ`: Where are `IMAGE_LENGTH` bytes of the image, from `IMAGE_OFFSET`? 2 `END`: Nothing more of this image: `IMAGE_RESULT` says what became of it. 3 `DONE`: No more images: the host can let go of them all. |
| `0x058` | `IMAGE_NUMBER` | read, write | The card's: which image it asks about, by number. 1 `FIRMWARE`: The card's firmware. The only one yet. |
| `0x05C` | `IMAGE_OFFSET` | read, write | The card's: the first byte a `READ` is for, counted from the image's start. |
| `0x060` | `IMAGE_LENGTH` | read, write | The card's: how many bytes a `READ` is for. |
| `0x064` | `IMAGE_RESULT` | read, write | The card's: what became of the image an `END` is about. 0 `NONE`: The card has not said. 1 `ACCEPTED`: The card has the image, and it is whole. 2 `NOT_AN_IMAGE`: What is there does not start as a boot image does. 3 `WRONG_WIDTH`: It is for a CPU whose registers are of another width. 4 `BAD_CRC`: Its bytes do not come to the CRC in its header. 5 `TOO_BIG`: The card has no room for it where it is to go. 6 `CUT_SHORT`: Its header says it has more bytes than the host has of it. 7 `HOST_MEMORY`: The host's memory could not be read where the host said it was. 8 `MISSING`: The host said it has no such image. |
| `0x068` | `IMAGE_ADDRESS_LOW` | read | The host's: where in its memory the bytes a `READ` asked for are, the low 32 bits. |
| `0x06C` | `IMAGE_ADDRESS_HIGH` | read | The host's: the high 32 bits of where they are. |
| `0x070` | `IMAGE_ANSWER` | read | The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address goes first. It is dropped if the card has asked nothing, and so is `NONE`, which answers nothing. 0 `NONE`: The host has not answered. 1 `OK`: For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay there until the card asks something else. For the others, the host has seen it. 2 `NO_SUCH_IMAGE`: The host has no image of that number. 3 `NOT_IN_IMAGE`: It has the image, and the image does not have all of those bytes. |
| `0x074` | `BOOT_LOG_ADDRESS_LOW` | read | The host's: where in its memory the card is to write its boot log, the text its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`, before offering a loader. |
| `0x078` | `BOOT_LOG_ADDRESS_HIGH` | read | The host's: the high 32 bits of where it is. |
| `0x07C` | `BOOT_LOG_SIZE` | read | The host's: how many bytes of text there is room for there. Text past them is not written. Zero for a host that wants none. |
| `0x080` | `BOOT_LOG_LENGTH` | read, write | The card's: how many bytes of text it has written there, from the start. Its ROM and then its loader each add to the end, and write this once the bytes are there. |
| `0x084` | `CHANNELS` | read | How many data channels the card has beside its control channel, as the board made it. 0 for a card with none. The host reads it as `CHANNELS` of its `STATUS`. |
| `0x088` | `INTERRUPTING` | read | Which channels are raising `cpu_irq`, bit n for channel n and bit 0 for the control channel: each has a bit of its `STATUS` set that its `INTERRUPT_ENABLE` enables. It is one read to find whose `STATUS` to look at, and it clears as they are acknowledged there. Bits 15 to 0 `VALUE`. Bit 16 `EVENTS`: The event ring is: look at `EVENT_STATUS`. |
| `0x08C` | `EVENT_CONTROL` | read, write | What the firmware says of the event ring. Bit 0 `READY`: The firmware writes a record of each error in the ring. The host sees it as `EVENT_STATUS.READY` while it has the ring enabled. |
| `0x090` | `EVENT_STATUS` | read, write | What the host has done to the event ring. The bits are where a channel's `STATUS` has its own. Bit 0 `ENABLED` (write one to clear): The host has enabled the ring: it is set up, and empty. Bit 1 `DISABLED` (write one to clear): The host has disabled the ring, which clears the other bits here. The firmware lets go of it before it writes the one back. Writing the one back to the card's own `DISABLED` clears this one too. Bit 3 `EVENTS_READ` (write one to clear): The host has read records: it wrote `EVENT_HEAD`. Bit 8 `DUMP_ROOM` (read only): There is room in the host's memory for a crash dump, 64 KiB right after the ring's last slot: the host's `EVENT_CONTROL.DUMP_ROOM`. It raises no interrupt, and goes with the ring when the host disables it. |
| `0x094` | `EVENT_BASE_LOW` | read | The host's: where in its memory the event ring is, the low 32 bits. Set it before `EVENT_CONTROL.ENABLE`. |
| `0x098` | `EVENT_BASE_HIGH` | read | The host's: the high 32 bits of where it is. |
| `0x09C` | `EVENT_SLOTS` | read | The host's: how many records of 32 bytes the ring has room for, one of them always empty. Set it before `EVENT_CONTROL.ENABLE`. |
| `0x0A0` | `EVENT_HEAD` | read | The host's: the slot of the next record it will read. Writing it gives the slots before it back to the card, and acknowledges the interrupt. After writing it, read `EVENT_TAIL` and `FATAL` again: what the card said while the head lagged behind raises no interrupt of its own. |
| `0x0A4` | `EVENT_TAIL` | read, write | The card's: where the host reads how far its records go, and who has the room for a dump, in one write. Bits 30 to 0 `SLOT`: The slot after the last record the firmware has written. When it moves on from the head, the ring was empty and is not, the host is interrupted. Bit 31 `DUMP` (write only): The last of these records has a crash dump, and the room for one is the host's again: `EVENT_STATUS.DUMP_ROOM` clears with this write. Reads as zero. |
| `0x0A8` | `EVENTS_LOST` | read, write | How many errors since the card was powered on or reset have no record, as the host reads it. What is written is added to it, so the firmware writes 1 for an error that the ring has no room for, or that comes while there is no ring. |
| `0x0AC` | `ERROR_SEQUENCE` | read | How many errors the card has had since it was powered on or reset, of every source and severity: the number of the last one, as its record has it. One read tells a host that polls whether there is anything new. |
| `0x0B0` | `FATAL` | read | Whether the card has had an error it cannot go on from, and where it arose. The frontend says so by itself, whatever has become of the firmware: until the host resets the card, its `READY` and every channel's read 0, nothing can be enabled, and nothing its CPU writes about a ring or its boot is heard. 0 `NONE`: Nowhere: there is no error. 1 `MEMORY`: The card's memory. 2 `LINK`: The card's scale-up link. 3 `ENGINE`: The card's tensor engine. 4 `FIRMWARE`: The firmware itself. 5 `SENSOR`: One of the card's sensors: what it measures is past a limit, or it does not answer. |
| `0x0B4` | `ERROR_WHERE` | read, write | Where the error that `REPORT` is about to report was. The host reads it, as `FATAL_WHERE`, if that one is `FATAL`, and after that it stays as it is. |
| `0x0B8` | `EVENT_INTERRUPT_ENABLE` | read, write | Which bits of `EVENT_STATUS` raise `cpu_irq` while they are set. Bit 0 `ENABLED`. Bit 1 `DISABLED`. Bit 3 `EVENTS_READ`. |
| `0x0BC` | `REPORT` | write | Reports an error: the frontend counts it in `ERRORS`, or in the telemetry page if its source is `SENSOR`, and gives it its number, `ERROR_SEQUENCE`. One that is `FATAL` puts the card in the state that `FATAL` says, and nothing is counted after it: of what the firmware writes then, only the record of this error is heard, which is one write of `EVENT_TAIL`, or of `EVENTS_LOST`. A source or a severity there is not is refused, and so is `SENSOR` on a card with no telemetry page. Reads as zero. Bits 7 to 0 `SOURCE`: Where it arose. 0 `NONE`: Nowhere: there is no error. 1 `MEMORY`: The card's memory. 2 `LINK`: The card's scale-up link. 3 `ENGINE`: The card's tensor engine. 4 `FIRMWARE`: The firmware itself. 5 `SENSOR`: One of the card's sensors: what it measures is past a limit, or it does not answer. Bits 15 to 8 `SEVERITY`: How bad it is. 1 `CORRECTED`: The card put it right and went on: nobody lost anything. 2 `CONTAINED`: The card could not put it right and can go on: what it hit is lost, and nothing else. 3 `FATAL`: The card cannot go on. Only the host's reset brings it back. |
| `0x0C0` | `ERRORS[4]` | 4 blocks, `0x10` bytes apart | How many errors the card has had since it was powered on or reset, counted by the frontend: a block for each source, `MEMORY` first, then `LINK`, `ENGINE` and `FIRMWARE`, in the order of their numbers. `SENSOR`'s are in the telemetry page, in `SENSOR_ERRORS`. Disabling the card leaves them as they are. |
| `+0x000` | `ERRORS.CORRECTED` | read | How many the card corrected. |
| `+0x004` | `ERRORS.CONTAINED` | read | How many it could not correct, and went on from. |
| `+0x008` | `ERRORS.FATAL` | read | How many it could not go on from, which is 0 or 1. |
| `0x100` | `CHANNEL[15]` | 15 blocks, `0x100` bytes apart | The data channels' registers: channel n's are at n times `0x100`, so the first here is channel 1's. Each register is at the offset the control channel has its own at. A card has the first `CHANNELS` of them, and an access to the others is refused. |
| `+0x000` | `CHANNEL.CONTROL` | read, write | What the firmware says of the channel. Bit 0 `READY`: The firmware takes requests from the channel. The host sees it as the channel's `READY` while it has the channel enabled. |
| `+0x004` | `CHANNEL.STATUS` | read, write | What the host has done to the channel. Bit 0 `ENABLED` (write one to clear): The host has enabled the channel: its rings are set up, and empty. Bit 1 `DISABLED` (write one to clear): The host has disabled the channel, which clears the other bits here. The firmware lets go of everything it held for the channel before it writes the one back, and until then the host cannot enable the channel again. Bit 2 `DOORBELL` (write one to clear): The host has rung the channel's doorbell: it wrote the request ring's tail. Bit 3 `RESPONSES_READ` (write one to clear): The host has read responses of the channel's: it wrote the response ring's head. |
| `+0x008` | `CHANNEL.INTERRUPT_ENABLE` | read, write | Which bits of the channel's `STATUS` raise `cpu_irq` while they are set. Bit 0 `ENABLED`. Bit 1 `DISABLED`. Bit 2 `DOORBELL`. Bit 3 `RESPONSES_READ`. |
| `+0x00C` | `CHANNEL.REQUEST_BASE_LOW` | read | Where the channel's request ring is in the host's memory, the low 32 bits. |
| `+0x010` | `CHANNEL.REQUEST_BASE_HIGH` | read | The high 32 bits of where it is. |
| `+0x014` | `CHANNEL.REQUEST_SLOTS` | read | How many requests of 64 bytes it has room for. |
| `+0x018` | `CHANNEL.REQUEST_HEAD` | read, write | The slot of the next request the firmware will take. It writes the slot after a request once it has dealt with it, which the host sees. |
| `+0x01C` | `CHANNEL.REQUEST_TAIL` | read | The host's: the slot after the last request it has put in the ring. |
| `+0x020` | `CHANNEL.RESPONSE_BASE_LOW` | read | Where the channel's response ring is in the host's memory, the low 32 bits. |
| `+0x024` | `CHANNEL.RESPONSE_BASE_HIGH` | read | The high 32 bits of where it is. |
| `+0x028` | `CHANNEL.RESPONSE_SLOTS` | read | How many responses of 32 bytes it has room for. |
| `+0x02C` | `CHANNEL.RESPONSE_HEAD` | read | The host's: the slot of the next response it will read. |
| `+0x030` | `CHANNEL.RESPONSE_TAIL` | read, write | The slot after the last response the firmware has written into the ring. Writing it hands the responses before it to the host, and interrupts the host on the channel's own vector if the ring was empty. |
| `+0x03C` | `CHANNEL.ABORT` | read | The host's `ABORT` of the channel: the ID of the last of the `EXECUTE`s on it that the host wants stopped. Zero until the host writes it, and again whenever the host enables the channel. |

<!-- regs:accelerator_frontend end -->

### Channels

🌱 A **channel** is a pair of rings, one of requests and one of responses, with everything that makes the pair work alone: its heads and tails, its doorbell, its interrupt to the host, a way to stop its runs, and a way to be opened and closed. Every card has one, the pair this page has described so far, and that is its **control channel**, channel 0. A card may have **data channels** beside it, numbered from 1, one for each of several users of the card: programs on the host that share it and need not know of each other.

`sp.AcceleratorFrontend(channels=2)` has two data channels, and `accelerator(host=..., channels=2)` is a board with such a card. With no `channels` a card has its control channel alone, and all of its registers and lines are as they would be if there were no such thing. The most is 15: each channel has 256 bytes of registers on either side, and sixteen of those, the control channel's among them, fill the 4 KiB the frontend has of the card's BAR0.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 340}}}%%
flowchart LR
    subgraph hostg["the host"]
        drv["the card's driver:<br/>IDENTIFY, ASSIGN_ID, a reset"]
        one["one program:<br/>its rings, its buffers"]
        two["another program:<br/>its rings, its buffers"]
    end
    subgraph card["the card"]
        subgraph fe["sp.AcceleratorFrontend(channels=2)"]
            c0["control channel · 0x000"]
            c1["data channel 1 · 0x100"]
            c2["data channel 2 · 0x200"]
        end
        fw["the card's CPU: its firmware takes<br/>one request from each channel in turn"]
        fe -. "cpu_irq" .-> fw
    end
    drv <-- "doorbell · vector 0" --> c0
    one <-- "doorbell · vector 1" --> c1
    two <-- "doorbell · vector 2" --> c2
```

How to read it: each arrow between the host and the card is one user's own, so that one can come, go, or be stopped with no word to the others. They meet at the firmware, which is one program on one CPU.

**Where the registers are.** Channel n's are at n times `0x100` in either block, each at the offset where the control channel has its own of the same name: a data channel's `REQUEST_TAIL` for the host is at `n * 0x100 + 0x18`, as the control channel's is at `0x18`. So code that is given a base address works any channel. The host reads how many data channels there are in `CHANNELS`, a field of the card's `STATUS` that is 0 on a card with none, and the CPU in its own `CHANNELS`. An access to a channel the card does not have is refused.

**A channel's life**, once the card itself is `READY`:

1. The host puts the channel's rings in its memory, writes where they are and how many slots each has, and sets the channel's `CONTROL.ENABLE`. Both rings start from slot 0, and `ABORT` from 0.
2. `cpu_irq` rises. The firmware reads `INTERRUPTING`, which has a bit for each channel that has something to say, finds `ENABLED` in that channel's `STATUS`, writes the one back, reads where the rings are, and sets the channel's `CONTROL.READY`. The host sees `READY`.
3. The host writes requests and moves `REQUEST_TAIL`. The firmware is told by `DOORBELL`, and answers in the channel's own response ring. When that goes from empty to not empty, the host is interrupted on vector n, and its write of the channel's `RESPONSE_HEAD` acknowledges it. The rules are those of the control channel, [above](#to-the-host).
4. The host clears `CONTROL.ENABLE`. `READY` goes at once, the CPU is told `DISABLED` and nothing else, and what the firmware writes to the channel is dropped. The host reads `RELEASING`.
5. The firmware stops the channel's runs, unloads its programs, gives their memory back, and then writes the one back to `DISABLED`. `RELEASING` clears.
6. The host may now use the rings' and buffers' memory for something else, or enable the channel again.

⚠️ Between 4 and 6 the card may still be reading and writing the channel's memory: a copy that was under way goes to its end. A driver that frees a page of it while `RELEASING` is set has handed a stranger's page to the card. Setting `ENABLE` in that time does nothing, and it reads back as 0.

**What the host's driver can count on**, and has to do:

- A channel can be enabled only while the card's own `STATUS.READY` is set. Before that the write does nothing.
- Disabling one channel leaves the others as they are. Disabling the card disables every channel, and `RESET.CARD` puts every one as it was at power-on.
- When a channel says `READY`, the card has let go of every channel that was disabled before that one was enabled.
- A program belongs to the channel its `LOAD` came by. On any other channel its handle is `BAD_HANDLE`, whoever asks.
- A request's `ID` is counted on its own channel: two channels may use the same one, and a channel's `ABORT` stops only runs that were sent on it.
- `IDENTIFY` is answered on any channel. `ASSIGN_ID` is about the whole card and is the control channel's alone: on a data channel it is refused with `CONTROL_CHANNEL_ONLY`.
- After writing `RESPONSE_HEAD`, read `RESPONSE_TAIL` again, on every channel.
- Firmware from before there were channels never says `READY` on one. A card whose identity says interface version `FIFTH` or later has firmware that does.

**What the firmware has to do:**

- Hear `DISABLED` of a channel before anything else about it, and write the one back only when nothing of the channel's is left: no run, no program, no copy under way. The control channel's `DISABLED` is the whole card's: let go of every channel, and that one acknowledgement clears `DISABLED` of them all.
- Before saying `READY` on a channel, let go of every channel that says `DISABLED`. The host may enable one of those next, and an `ENABLE` does nothing while the channel is `RELEASING`.
- Look for `DISABLED`, and at the channel's `ABORT`, while a run of that channel goes on. `ABORT` raises no interrupt.
- Take one request from each enabled channel that has one, in turn, so that a user with one request does not wait for all of another's hundred. Each [tensor engine](card-engines.md) has one run at a time, and a run waits if every engine has one. Of several channels with a run waiting for an engine, none is given one twice while another waits.
- Wait for no run. Start it, go on hearing and answering every other channel, and look at the engine again each time round. A run may take as long as another card makes it, and nobody but its own channel is to notice.
- Let no channel's full response ring hold up another. A host may leave its responses unread for as long as it likes, so a response with no room is kept, and the other channels are answered meanwhile.
- Pass over a `DOORBELL` on a channel that is not enabled: a host may write a tail at any time.
- Keep for each program which channel it came by, and answer `BAD_HANDLE` to every other.

🎓 **What it stands for**: a card that many processes use at once gives each a queue of its own, so that one user's requests and answers never mix with another's, and one can go away without the rest noticing. Linux's `qaic` driver does it for Qualcomm's Cloud AI 100, NVMe has a pair of queues for each of a host's CPUs, and a network card has them by the hundred. What is left out is what keeps the users apart. On a real host an IOMMU, which checks a device's accesses to memory, can hold each user's queue to that user's memory, if the accesses carry an ID that says whose they are. Here every channel's accesses are simply the card's, and a channel's user is trusted with the addresses it gives. Nor is there a priority or a share of the engine: it is a turn each.

🧪 [The channels lab](../labs/channels.md) shows all of it from the host's side. The 🧵 runtime gives each user a channel with `card.open_channel()` ([several users of one card](accelerator-card.md#several-users-of-one-card)), and the card's firmware answers on every one: the real one, Zephyr's, and the 🎭 stand-in for it. 🐧 The card's Linux driver gives one to each file that is opened on the card ([its page](card-linux-driver.md#several-users-of-one-card)).

### A boot from the host

The boot registers are for a card that has no flash (memory that keeps its contents with the power off) and so nothing to start from but its ROM, the small program that was fixed when the chip was made. Its host has to hand it everything else, at power-on and again after every reset. Two programs go across, each a [boot image](boot-image.md), which is the program's bytes behind a short header with a CRC, a sum that shows up damage:

- **The loader**, a small program whose one job is to fetch bigger ones. The host offers it and the ROM takes it.
- **The firmware**, which the loader asks the host for.

The ROM and the loader are real programs for the card's RISC-V CPU, in [`firmware/accelerator_boot`](../../firmware/accelerator_boot/README.md), which has what each one does and every line it can say. The firmware is the same [Zephyr application](../../firmware/accelerator/README.md) as on any card. A card is described to boot this way with `boot=from_host`, from `socpuppet.boards.boot`. 🎭 The card's stand-in, a script in place of its CPU, plays all three, and the 🧵 runtime plays the host's part: [the card's page](accelerator-card.md#a-boot-from-the-host) has how to boot a card with it, and what a failure looks like. 🐧 On Linux the card's driver is the host, and [its page](card-linux-driver.md#a-card-that-boots-from-its-host) says which files it hands a card.

```mermaid
sequenceDiagram
    participant host as the host
    participant fe as sp.AcceleratorFrontend
    participant cpu as the card's CPU
    Note over cpu: the ROM runs
    cpu->>fe: BOOT_STAGE = ROM
    fe-)host: irq0: BOOT_STATUS.STAGE
    host->>fe: BOOT_LOG_ADDRESS and SIZE, LOADER_ADDRESS, then LOADER_LENGTH (the offer)
    fe-)cpu: cpu_irq: STATUS.LOADER_OFFERED
    Note over cpu: copies the loader in by DMA, and checks it
    cpu->>fe: LOADER_RESULT = ACCEPTED
    fe-)host: irq0: BOOT_STATUS.LOADER_RESULT
    Note over cpu: the loader runs
    cpu->>fe: BOOT_STAGE = LOADER
    loop for each piece: the header, then the rest
        cpu->>fe: IMAGE_NUMBER, OFFSET and LENGTH, then IMAGE_ASK = READ
        fe-)host: irq0: BOOT_STATUS.IMAGE_ASK
        host->>fe: IMAGE_ADDRESS, then IMAGE_ANSWER = OK
        fe-)cpu: cpu_irq: STATUS.IMAGE_ANSWERED
        Note over cpu: copies the piece in by DMA
    end
    cpu->>fe: IMAGE_RESULT = ACCEPTED, then IMAGE_ASK = END
    host->>fe: IMAGE_ANSWER = OK
    cpu->>fe: IMAGE_ASK = DONE
    host->>fe: IMAGE_ANSWER = OK
    Note over cpu: the firmware runs
    cpu->>fe: BOOT_STAGE = FIRMWARE
    fe-)host: irq0: BOOT_STATUS.STAGE
    host->>fe: the rings, and CONTROL.ENABLE, as on any card
```

How to read it: time runs down, and the direction changes half way. The host leads while the ROM runs, because a ROM knows how to take one thing and no more; then the loader leads, because the card is the one that knows what it needs. After `BOOT_STAGE` says `FIRMWARE` the card is like any other.

- **The stage says who is on stage.** `BOOT_STAGE` is the ROM, then the loader, then the firmware, each announcing itself. `STARTING` is a card whose ROM has not spoken yet. `BOOTS_ITSELF` is a card with a flash, or one whose firmware was loaded straight into its memory: its host has nothing to do but enable it, and what its firmware writes to `BOOT_STAGE` is dropped, so that one firmware serves both kinds.
- **The offer is the length.** The host writes where the loader is and then `LOADER_LENGTH`, which is the doorbell of the ROM. ⚠️ Only a card at the stage `ROM` hears it: an offer at any other time is dropped, so wait for the stage first, after a reset too.
- **An image is asked for by number, a piece at a time.** The loader says which bytes of which image, and the host says where in its memory they are, or `NO_SUCH_IMAGE`, or `NOT_IN_IMAGE` if the image ends before they do. A loader reads the header first and learns from it how much more to ask for. Image 1 is the card's firmware, and the only one yet.
- **One thing at a time.** The loader waits for the answer to everything it asks, `END` and `DONE` among them, so the host misses none of it. Asking clears `IMAGE_ANSWER` and answering clears `IMAGE_ASK`, so either side can poll one register instead of taking interrupts. A write of `NONE` is no answer, and is dropped.
- **A refusal says which image and why.** The ROM's is in `LOADER_RESULT`, and it waits for another offer. The loader's is in `IMAGE_RESULT`, with the image's number beside it, when it asks `END`; the stage then stays `LOADER`, and the way out is a reset.
- **The boot log is text in the host's memory.** A host has no wire to the card's UART, the serial port its ROM talks on, so it says where the text is to go and how much room there is. The ROM and then the loader copy what they say there with the DMA engine, each at the end of what is there, and write `BOOT_LOG_LENGTH`. They do it before they report a result, so a host that reads a refusal already has the sentence that explains it. When there is no more room the log just ends.
- **A reset puts all of it back.** Every boot register is as at power-on, the log's place and `BOOT_INTERRUPT_ENABLE` among them, so the host writes those again for the next boot.

The host's interrupt is vector 0, the control channel's, with a second cause: a bit of `BOOT_STATUS` that `BOOT_INTERRUPT_ENABLE` names. 💡 A boot is over before the first response, so a vector of its own would sit idle for the rest of the card's life; and since nothing is enabled at power-on, a driver that has never heard of boots is never interrupted by one. ⚠️ A host that does enable it has three things to know:

- **Write the ones back to `BOOT_STATUS` first**, and then read the registers they are about, or the card's next news may be cleared with the last.
- **Look at both causes.** While a boot bit holds the vector high, a response does not make it rise. Writing `BOOT_STATUS` makes it fall, and rise again if there is a response, so nothing is lost by a host that acknowledges every bit it enables.
- **Keep `STAGE` enabled after the boot.** A card back at the stage `ROM` that the host did not reset is one whose CPU started again by itself, bitten by its [watchdog](watchdog.md) say, the timer that resets a CPU whose firmware has hung. Its frontend was not reset and still holds the rings of before, so the way out is `RESET.CARD` and another boot.

🎓 **What it stands for**: an accelerator for a datacentre can be made with no flash. A ROM, a loader the host points it to, and a loader that then asks the host for the firmware image by image are how Linux's own documentation describes Qualcomm's Cloud AI 100 starting (its names for the pieces are PBL, SBL and the Sahara protocol). These registers have that shape and none of its details. A card with nothing to rot needs no field engineer with a programmer: the firmware is a file on the host, and updating it is a reset.

### Errors

A card described with `errors=True` reports what goes wrong inside it, and the frontend has three parts in that. It counts the errors its firmware reports, by source and severity. It keeps track of one ring more, the event ring, in which the firmware writes a record of each, with no request before it and an interrupt of its own, and of whose the room behind that ring is, which is for [a crash dump](card-crashes.md#where-it-goes). And it holds a card that has died to being dead: from a `FATAL` error, or a bite of the watchdog, until the host's reset, it says so in `FATAL`, is ready for nothing, and drops what the firmware writes.

[The card's errors](card-errors.md) has all of it: what an error is, how to make one happen, and what the firmware and the host's driver have to do. On a card without it `STATUS.ERRORS` is clear, its registers are not there, and everything else is as on this page.

### Telemetry

`sp.AcceleratorFrontend(errors=True, telemetry=True)` has a second page of registers, the **telemetry page**, for what the card's sensors say: [the card's telemetry](card-telemetry.md) has what a sensor, a look and a limit are. The host finds it where `TELEMETRY` says, which is 0 on a card with none, and the CPU straight after its own registers, if `CONTROL.TELEMETRY` is set. An access to the page of a card that has none is refused.

The words are at the same places on both sides, and each word is written by one of them: `WARNING_ASKED` by the host, and every other by the CPU. A write from the other side is refused. Only `SENSOR_ERRORS` is neither's: the frontend counts there the errors whose source is `SENSOR`, as it counts the others in `ERRORS`. The frontend keeps the words, and understands only that one: when the host writes the `WARNING_ASKED` of any sensor, `WARNING_ASKED` is set in the CPU's `STATUS`.

- **A reset of the card clears the page.** Disabling the card does not: a card is as warm without a host as with one.
- **A card that has died keeps it**, with the last readings in it, since nothing its CPU writes is heard any more.

The card's firmware fills the page in, be it the Zephyr firmware or 🎭 its stand-in. With firmware from before there were sensors the host reads zeros there: no sensors.

#### The telemetry page's registers

What the host may do with each. The CPU writes those the host only reads, and reads `WARNING_ASKED`.

<!-- regs:accelerator_telemetry start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x000` | `LOOKS` | read | How many looks at its sensors the firmware has had since the card was powered on or reset. One that stands still is a firmware that does. |
| `0x004` | `LOOK_EVERY` | read | How many milliseconds there are between two looks. |
| `0x010` | `SENSOR_ERRORS_CORRECTED` | read | How many errors whose source is `SENSOR` the card corrected since it was powered on or reset, counted by the frontend as `ERRORS` are: a sensor past its warning limit, or one that does not answer. |
| `0x014` | `SENSOR_ERRORS_CONTAINED` | read | How many it went on from with something lost: a sensor past its critical limit. |
| `0x018` | `SENSOR_ERRORS_FATAL` | read | How many it could not go on from, which is 0 or 1. |
| `0x100` | `SENSOR[8]` | 8 blocks, `0x20` bytes apart | The card's sensors, by number: eight words for each. All zero, which is a `KIND` of `NONE`, where there is no sensor. |
| `+0x000` | `SENSOR.KIND` | read | What the sensor measures, and so what its other numbers are in. 0 `NONE`: There is no such sensor, or no firmware that looks at it. 1 `TEMPERATURE`: A temperature, in thousandths of a degree Celsius. 2 `POWER`: A power, in thousandths of a watt. |
| `+0x004` | `SENSOR.STATE` | read | How the sensor is. Bit 0 `VALID`: There is a reading. Bit 1 `WARNING`: It is past the warning limit, or has not come back by the hysteresis since. Bit 2 `CRITICAL`: It is past the critical limit, or has not come back by the hysteresis since. Bit 3 `FAULT`: The sensor does not answer. |
| `+0x008` | `SENSOR.READING` | read | The last reading, a signed number. |
| `+0x00C` | `SENSOR.WARNING_ASKED` | read, write | The host's: the warning limit it wants. 0, as after every reset of the card, asks for the card's own. Writing it tells the card's CPU, in its `STATUS.WARNING_ASKED`, and `WARNING` says what the card made of it. Disabling the card leaves it as it is. |
| `+0x010` | `SENSOR.WARNING` | read | The warning limit in force. |
| `+0x014` | `SENSOR.WARNING_HIGHEST` | read | The highest the warning limit can be set to. |
| `+0x018` | `SENSOR.CRITICAL` | read | The critical limit, or 0 if the sensor has none. |
| `+0x01C` | `SENSOR.HYSTERESIS` | read | How far below a limit a reading has to fall before it counts as back. |

<!-- regs:accelerator_telemetry end -->

## What it leaves out

- **Signatures.** A boot image has a CRC and nothing more, which catches damage and not malice: a card here runs whatever its host hands it. A real card's ROM checks who signed the loader, and the loader who signed the firmware.
- **What keeps a card's users apart.** Each [channel](#channels) has its own rings, doorbell and vector, and nothing holds its accesses to its own user's memory, or gives it a share of the engine.
- **Checking the host, or the card.** The rings' sizes and places are taken as read: a ring of 0 or 1 slots holds nothing, and the firmware leaves it alone. Nor does the frontend check that a boot goes in order: a stage or a result is whatever the card's CPU wrote.
- **Time.** Nothing takes simulated time but the firmware's own work, so a boot from the host takes only as long as the card's CPU does.

## Under the hood

- `src/socpuppet/core/accelerator_frontend_logic.h` is both register blocks and the interrupt rule, with no simulator in it.
- `src/socpuppet/models/accelerator_frontend.h` is the SystemC wrapper: the sockets and the lines.
- `tests/cpp/unit/accelerator_frontend_logic_test.cpp` says what it does, one behaviour each, and `tests/python/test_accelerator_contract.py` holds the whole card to its host interface.
- `tests/cpp/unit/accelerator_channels_test.cpp` has the data channels' rules, one behaviour each. `tests/python/test_accelerator_channels_contract.py` has two of them at work on a whole card, each test for whichever firmware it is given, with 🎭 `tests/python/channel_host.py` for a channel's user, and `tests/python/test_accelerator_users.py` has the runtime for one. To see what a firmware has to do, read `script` in `python/socpuppet/accelerator_firmware.py`, the 🎭 stand-in for one, and the few methods after it, or `main` in `firmware/accelerator/src/main.c`, the real one, and the few functions before it. `tests/python/test_accelerator_enabled_again.py` has a host that disables the card and enables it again at every moment of the firmware's hearing it.
- `tests/cpp/unit/accelerator_errors_test.cpp` has the errors' rules, one behaviour each. `tests/python/test_accelerator_errors_contract.py` holds a card's firmware to its part in them, with 🎭 `tests/python/event_host.py` for the host, and `tests/python/test_accelerator_host_errors.py` has the runtime for one.
- `tests/python/test_accelerator_boot_contract.py` walks whole boots through the boot registers, refusals and a reset among them, with 🎭 the script of `tests/python/flashless_card.py` for the host and the firmware's stand-in for the card. `tests/python/test_accelerator_host_boot.py` has the runtime for the host.
- `tests/python/test_accelerator_rom.py`, `test_accelerator_loader.py` and `test_accelerator_boots_from_its_host.py` have the real ROM, loader and firmware on the card's own CPU, with 🎭 the same script for the host, and `test_accelerator_host_boots_real_firmware.py` has them with the runtime.
- `python/socpuppet/zephyr_module/drivers/accelerator/accelerator_frontend.c` is Zephyr's driver for the CPU's side, with its functions in `<socpuppet/drivers/accelerator_frontend.h>`.
