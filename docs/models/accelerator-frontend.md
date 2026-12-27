# Accelerator frontend

`sp.AcceleratorFrontend()` · C++ `socpuppet::AcceleratorFrontend` · registry name `accelerator_frontend`

## What it stands for

The part of socpuppet's [accelerator card](accelerator-card.md) that the host talks to: the hardware between the host and the card's firmware. The host keeps two rings in its own memory, one of requests and one of responses, and the frontend keeps track of them: where each is, and the slot at each end. 🎓 A ring is a queue in a fixed piece of memory: one side writes at the tail and moves it on, the other reads at the head and moves that on, and both wrap round at the end.

It is shaped like the message interface of Qualcomm's Cloud AI 100 as Linux's `qaic` driver uses it, and like NVMe's queues, from their public descriptions: the doorbell is a write of the tail, and the host is interrupted when there are responses, not for each one. It claims to be neither, and a host for one would not work with it.

The frontend does less than an [NVMe frontend](nvme-frontend.md): it never touches the host's memory. The firmware reads each request and writes each response itself, with the card's [DMA engine](dma-engine.md), and tells the frontend when it has. That keeps the decisions, and the bytes, in one place.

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

How to read it: the frontend sits in the middle and never touches a ring's contents. It holds four numbers, a head and a tail for each ring, and turns a write of one side's number into an interrupt for the other side.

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
| `irq0` | The host's one interrupt line, for its one vector. A host that polls can leave it unconnected. |
| `cpu` | The register block of the card's own CPU, 256 bytes. |
| `cpu_irq` | High while a bit of the CPU's `STATUS` that its `INTERRUPT_ENABLE` names is set. Firmware that polls can leave it unconnected. |
| `card_reset` | High for a microsecond when the host resets the card (`RESET.CARD`), for everything on the card that a reset starts again. A card whose host never resets it can leave it unconnected. |

### To the host

The host says where its two rings are and how many slots each has, then sets `CONTROL.ENABLE`, and waits for `STATUS.READY`, which is the firmware's to say. A request is 64 bytes and a response 32 (their layouts are on the [card's page](accelerator-card.md)). One slot of each ring is always left empty, so that a full ring and an empty one look different.

- **The doorbell is the tail.** Writing `REQUEST_TAIL` says the requests before it are there to be taken.
- **The interrupt is for a ring that was empty.** The host is interrupted when the firmware moves `RESPONSE_TAIL` on from `RESPONSE_HEAD`, and not again until the host has written `RESPONSE_HEAD`, which is the acknowledgement.
- ⚠️ **Read the tail again after writing the head.** A response the card wrote while the head lagged behind raises no interrupt of its own: the ring was never empty. `qaic`'s driver does the same.
- **Enabling is a reset.** Both rings start again from slot 0. Disabling takes `READY` away at once, and the firmware forgets every program.
- **`RESET.CARD` resets the whole card.** The frontend is at once as at power-on, but for its straps, and its `card_reset` line is high for a microsecond: on the card it goes to the CPU (through its system controller's `hold`, or a script's `reset`), the CPU's interrupt controller, the tensor engine, the scale-up port, and the [forwarder](scale-up-forwarder.md) of a card that has one. The host then sets its rings up and enables the card again, as at first ([the card's page](accelerator-card.md#a-reset) says what the runtime does).
- **`ABORT` stops runs.** The host writes a request's ID, and the firmware, which reads it as its own `ABORT`, stops that run and every run sent before it ([the card's page](accelerator-card.md#when-a-run-is-stopped)). Enabling the card sets it to zero.

#### The host's registers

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
| `0x030` | `RESET` | write | Resets the whole card. Each bit is an action. Bit 0 `CARD`: Reset the card, as at power-on: its CPU starts its firmware again, and its frontend, tensor engine and scale-up port forget everything, so that its programs and its accelerator ID are gone and its link goes down until the firmware trains it again. The host sets its rings up and enables the card again afterwards, as it did at first. |
| `0x034` | `ABORT` | read, write | Stops runs: every `EXECUTE` whose `ID` is this one, or one sent before it, and that the card has not yet answered, ends with the status `ABORTED`, whether it has started or not. The firmware reads it as the card's CPU's `ABORT`. Enabling the card sets it to zero, which stops nothing. |
| `0x038` | `FORWARDER` | read | Where the registers of the card's scale-up forwarder are, in bytes from the start of this BAR. Zero for a card that has none: one whose scale-up port is its only link. |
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
| `0x070` | `IMAGE_ANSWER` | read, write | The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address goes first. It is dropped if the card has asked nothing. 0 `NONE`: The host has not answered. 1 `OK`: For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay there until the card asks something else. For the others, the host has seen it. 2 `NO_SUCH_IMAGE`: The host has no image of that number. 3 `NOT_IN_IMAGE`: It has the image, and the image does not have all of those bytes. |
| `0x074` | `BOOT_LOG_ADDRESS_LOW` | read, write | The host's: where in its memory the card is to write its boot log, the text its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`, before offering a loader. |
| `0x078` | `BOOT_LOG_ADDRESS_HIGH` | read, write | The host's: the high 32 bits of where it is. |
| `0x07C` | `BOOT_LOG_SIZE` | read, write | The host's: how many bytes of text there is room for there. Text past them is not written. Zero for a host that wants none. |
| `0x080` | `BOOT_LOG_LENGTH` | read | The card's: how many bytes of text it has written there, from the start. Its ROM and then its loader each add to the end, and write this once the bytes are there. |
| `0x084` | `BOOT_STATUS` | read, write | What the card has done in its boot that the host has not acknowledged yet. Bit 0 `STAGE` (write one to clear): The card has got to another stage: read `BOOT_STAGE`. Bit 1 `LOADER_RESULT` (write one to clear): Its ROM has accepted or refused the loader: read `LOADER_RESULT`. Bit 2 `IMAGE_ASK` (write one to clear): Its loader has asked for something: read `IMAGE_ASK`. Acknowledge it before answering, or the next one may go with it. Bit 3 `LOG` (write one to clear): It has written more of its boot log: read `BOOT_LOG_LENGTH`. |
| `0x088` | `BOOT_INTERRUPT_ENABLE` | read, write | Which bits of `BOOT_STATUS` interrupt the host, on vector 0, while they are set. None at power-on, or after a reset of the card. Bit 0 `STAGE`. Bit 1 `LOADER_RESULT`. Bit 2 `IMAGE_ASK`. Bit 3 `LOG`. |

<!-- regs:accelerator_rings end -->

### To the card's CPU

`STATUS` and `INTERRUPT_ENABLE` work as a [command device's](command-device.md) do: a bit of `STATUS` is cleared by writing a one to it, and `cpu_irq` is high while a bit that is enabled is set. The four bits say what the host has done: enabled the card, disabled it, rung the doorbell, read responses.

⚠️ The firmware may be in the middle of a request when the host disables the card, and the host may enable it again before the firmware has noticed. So the frontend keeps the two apart, as the NVMe frontend does: until the firmware writes a one to `DISABLED`, what it writes to `REQUEST_HEAD` or `RESPONSE_TAIL` is taken and dropped, and `READY` is not heard. Writing the one is a promise that the firmware holds nothing from before.

#### The card's straps

`SERIAL_NUMBER` and `MEMORY_SIZE` are what the board says of the card, set when it is described and read-only after: `sp.AcceleratorFrontend(serial_number=1, memory_size=64 << 20)`. 🎓 A real card's firmware learns these from fuses and pins set when the card is made, and the frontend, the card's face to the host, is a natural place to keep them here. The firmware reads its memory's size from them as it starts, so one image runs on a card of any size, and puts the serial number in the card's identity for the host. A third strap, `forwarder_offset`, is for the host: it reads as `FORWARDER` above, where the registers of the card's [scale-up forwarder](scale-up-forwarder.md) are, or 0 on a card with none.

#### The CPU's registers

<!-- regs:accelerator_frontend start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `CONTROL` | read, write | What the firmware says of itself. Bit 0 `READY`: The firmware takes requests. The host sees it as `READY` while it has the card enabled; disabling the card clears it. |
| `0x04` | `STATUS` | read, write | What the host has done. Bit 0 `ENABLED` (write one to clear): The host has enabled the card: its rings are set up, and empty. Bit 1 `DISABLED` (write one to clear): The host has disabled the card, which is a reset. The firmware lets go of everything it held for the host before it writes the one back. Bit 2 `DOORBELL` (write one to clear): The host has rung the doorbell: it wrote the request ring's tail. Bit 3 `RESPONSES_READ` (write one to clear): The host has read responses: it wrote the response ring's head, which gives slots back to a ring that may have been full. Bit 4 `LOADER_OFFERED` (write one to clear): The host has offered the card's ROM a loader: it wrote `LOADER_LENGTH`. Bit 5 `IMAGE_ANSWERED` (write one to clear): The host has answered the card's loader: read `IMAGE_ANSWER`. |
| `0x08` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise `cpu_irq` while they are set. Bit 0 `ENABLED`. Bit 1 `DISABLED`. Bit 2 `DOORBELL`. Bit 3 `RESPONSES_READ`. Bit 4 `LOADER_OFFERED`. Bit 5 `IMAGE_ANSWERED`. |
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
| `0x34` | `SERIAL_NUMBER` | read | The card's serial number, which no other card on the host shares. The host reads it in the card's identity. |
| `0x38` | `MEMORY_SIZE` | read | How many bytes of memory the card has, from where its devicetree says its memory starts. |
| `0x3C` | `ABORT` | read | The host's `ABORT`: the ID of the last of the `EXECUTE`s the host wants stopped. Zero until the host writes it, and again whenever the host enables the card. |
| `0x40` | `BOOT_STAGE` | read, write | The card's: how far it has got in its boot. 0 `BOOTS_ITSELF`: The card boots by itself, from its own flash, and asks the host for nothing. It is so from power-on, and stays so. 1 `STARTING`: The card boots from its host, and has just been powered on or reset: its ROM has not spoken yet. 2 `ROM`: Its ROM runs, and waits for the host to offer it a loader. 3 `LOADER`: Its loader runs. 4 `FIRMWARE`: Its firmware runs: the host can set its rings up and enable the card. |
| `0x44` | `LOADER_ADDRESS_LOW` | read | The host's: where in its memory the loader it offers is, a boot image, the low 32 bits. |
| `0x48` | `LOADER_ADDRESS_HIGH` | read | The host's: the high 32 bits of where it is. |
| `0x4C` | `LOADER_LENGTH` | read | The host's: how many bytes the loader is, its header among them. Writing it is the offer, so the address goes first. It clears `LOADER_RESULT`, and is dropped unless `BOOT_STAGE` is `ROM`. |
| `0x50` | `LOADER_RESULT` | read, write | The card's: what its ROM made of the loader. Until it is written the loader's bytes have to stay where they are. After a refusal the ROM waits for another offer. 0 `NONE`: The card has not said. 1 `ACCEPTED`: The card has the image, and it is whole. 2 `NOT_AN_IMAGE`: What is there does not start as a boot image does. 3 `WRONG_WIDTH`: It is for a CPU whose registers are of another width. 4 `BAD_CRC`: Its bytes do not come to the CRC in its header. 5 `TOO_BIG`: The card has no room for it where it is to go. 6 `CUT_SHORT`: Its header says it has more bytes than the host has of it. 7 `HOST_MEMORY`: The host's memory could not be read where the host said it was. 8 `MISSING`: The host said it has no such image. |
| `0x54` | `IMAGE_ASK` | read, write | The card's: what its loader asks of the host. Writing it asks, so the registers it is about go first, and clears `IMAGE_ANSWER`. One thing at a time: the card waits for the answer, which puts this back to `NOTHING`. 0 `NOTHING`: Nothing, or the host has answered. 1 `READ`: Where are `IMAGE_LENGTH` bytes of the image, from `IMAGE_OFFSET`? 2 `END`: Nothing more of this image: `IMAGE_RESULT` says what became of it. 3 `DONE`: No more images: the host can let go of them all. |
| `0x58` | `IMAGE_NUMBER` | read, write | The card's: which image it asks about, by number. 1 `FIRMWARE`: The card's firmware. The only one yet. |
| `0x5C` | `IMAGE_OFFSET` | read, write | The card's: the first byte a `READ` is for, counted from the image's start. |
| `0x60` | `IMAGE_LENGTH` | read, write | The card's: how many bytes a `READ` is for. |
| `0x64` | `IMAGE_RESULT` | read, write | The card's: what became of the image an `END` is about. 0 `NONE`: The card has not said. 1 `ACCEPTED`: The card has the image, and it is whole. 2 `NOT_AN_IMAGE`: What is there does not start as a boot image does. 3 `WRONG_WIDTH`: It is for a CPU whose registers are of another width. 4 `BAD_CRC`: Its bytes do not come to the CRC in its header. 5 `TOO_BIG`: The card has no room for it where it is to go. 6 `CUT_SHORT`: Its header says it has more bytes than the host has of it. 7 `HOST_MEMORY`: The host's memory could not be read where the host said it was. 8 `MISSING`: The host said it has no such image. |
| `0x68` | `IMAGE_ADDRESS_LOW` | read | The host's: where in its memory the bytes a `READ` asked for are, the low 32 bits. |
| `0x6C` | `IMAGE_ADDRESS_HIGH` | read | The host's: the high 32 bits of where they are. |
| `0x70` | `IMAGE_ANSWER` | read | The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address goes first. It is dropped if the card has asked nothing. 0 `NONE`: The host has not answered. 1 `OK`: For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay there until the card asks something else. For the others, the host has seen it. 2 `NO_SUCH_IMAGE`: The host has no image of that number. 3 `NOT_IN_IMAGE`: It has the image, and the image does not have all of those bytes. |
| `0x74` | `BOOT_LOG_ADDRESS_LOW` | read | The host's: where in its memory the card is to write its boot log, the text its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`, before offering a loader. |
| `0x78` | `BOOT_LOG_ADDRESS_HIGH` | read | The host's: the high 32 bits of where it is. |
| `0x7C` | `BOOT_LOG_SIZE` | read | The host's: how many bytes of text there is room for there. Text past them is not written. Zero for a host that wants none. |
| `0x80` | `BOOT_LOG_LENGTH` | read, write | The card's: how many bytes of text it has written there, from the start. Its ROM and then its loader each add to the end, and write this once the bytes are there. |

<!-- regs:accelerator_frontend end -->

## What it leaves out

- **More than one vector.** One interrupt for every response, where `qaic` has one per channel. (A card with a [forwarder](scale-up-forwarder.md#each-neighbours-link) has a second vector, and it is the forwarder's, for its links, and not the frontend's.)
- **Doorbells per channel.** One pair of rings; a real card has several, one for each user of it.
- **Checking the host.** The rings' sizes and places are taken as read: a ring of 0 or 1 slots holds nothing, and the firmware leaves it alone.
- **Time.** Nothing takes simulated time but the firmware's own work.

## Under the hood

- `src/socpuppet/core/accelerator_frontend_logic.h` is both register blocks and the interrupt rule, with no simulator in it.
- `src/socpuppet/models/accelerator_frontend.h` is the SystemC wrapper: the sockets and the lines.
- `tests/cpp/unit/accelerator_frontend_logic_test.cpp` says what it does, one behaviour each, and `tests/python/test_accelerator_contract.py` holds the whole card to its host interface.
- `python/socpuppet/zephyr_module/drivers/accelerator/accelerator_frontend.c` is Zephyr's driver for the CPU's side, with its functions in `<socpuppet/drivers/accelerator_frontend.h>`.
