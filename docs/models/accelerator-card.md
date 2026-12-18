# Accelerator card

`socpuppet.boards.accelerator` · the 🧵 runtime is `socpuppet.accelerator_host`

## What it stands for

An AI accelerator card: a PCIe card that a server hands a neural network to, and then the network's inputs, and gets its answers back. 🎓 Qualcomm's Cloud AI 100 is one, and Linux's `qaic` driver is how a host speaks to it; the shape of this card's host interface is borrowed from that driver's public description, and from NVMe's queues. It claims compliance with neither.

The card is an SoC of its own, as the [SSD](ssd-firmware.md) is: a RISC-V CPU running Zephyr firmware, memory for programs and their tensors, and three devices the firmware drives.

```text
  the host                │ the card
                          │
  request ring ──┐        │  ┌──────────┐   ┌──────────────────────────────┐
  response ring ─┤ PCIe ──┼─▶│ endpoint │──▶│ frontend: the rings' heads,  │
  buffers ───────┘        │  └──────────┘   │ tails and doorbell           │
                          │       ▲         └──────────────┬───────────────┘
                          │       │                        │ cpu_irq
                          │  ┌────┴─────┐    ┌─────────────▼────────┐
                          │  │   DMA    │◀───│  CPU + Zephyr        │
                          │  │  engine  │    │  firmware            │
                          │  └────┬─────┘    └─────────────┬────────┘
                          │       ▼                        ▼
                          │  ┌──────────────────┐   ┌───────────────┐
                          │  │ card memory,     │◀──│ tensor engine │──▶ Python's arithmetic
                          │  │ 16 MiB or more   │   └───────────────┘
                          │  └──────────────────┘
```

- The [accelerator frontend](accelerator-frontend.md) is what the host's registers are: where the rings are, and the slot at each end of them.
- The [DMA engine](dma-engine.md) is the SSD's, borrowed whole: the firmware copies each request in with it, and each response, each program and each input and output across.
- 🎭 The [tensor engine](tensor-engine.md) is a stand-in for an NPU, a simplified model that carries out a list of steps on tensors in the card's memory, with Python doing the arithmetic.
- The card's memory is RAM the host never sees. Its BAR0 is registers alone, 4 KiB of them, and everything the host sends crosses by DMA.
- The frontend also holds the card's straps (🎓 what a real card's firmware reads from fuses and pins set when it is made): its serial number and how much memory it has. The board sets them, and the firmware reads them as it starts, so one firmware image runs on a card of any size.

🎭 Where there is no CPU, a Python script stands in for the firmware: `scripted_firmware()`, in `socpuppet.accelerator_firmware`. It does what the Zephyr firmware does, section for section, and the two are held to the same contract.

## What it does

### 🧵 A host, in Python

The runtime is `sp.Card`, from `socpuppet.accelerator_host`. It speaks to the card through a driver, and the driver is the only part that knows what the host is: `PcieCardDriver` is the scripted host's, through the card's registers, and a Linux kernel driver could be another. `bring_up_the_card()` finds the card by its vendor and device ID, enables it, and hands back a `Card`.

```python
import numpy as np
import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import accelerator, bring_up_the_card

weights = np.arange(12, dtype="<f4").reshape(3, 4)

program = sp.Program()
x = program.input(2 * 3 * 4)                     # a 2 by 3 matrix of floats
w = program.constant(weights)
y = program.scratch(2 * 4 * 4)
program.step(ops.MATMUL, [x, w], y, parameters=(2, 3, 4))
program.output(y)

answers = []

def host():
    card = yield from bring_up_the_card()
    handle = yield from card.load(program.image())
    spam = np.ones((2, 3), dtype="<f4")
    answers.append((yield from card.run(handle, spam.tobytes(), 2 * 4 * 4)))
    yield from card.close()

board = accelerator(host=host)
board.platform.build()
board.platform.load_elf("accelerator_socpuppet_accelerator.elf", via=board.card.cpu.socket)
# The card's CPU never stops, so run until the host has its answer.
board.platform.run_until(lambda: answers, timeout=sp.ms(100))
print(np.frombuffer(answers[0], dtype="<f4").reshape(2, 4))
```

`accelerator(host=..., firmware=scripted_firmware().script)` puts the stand-in in the CPU's place, with no ELF to load. `card.execute` starts a run and `card.wait` waits for it, so several can be in flight at once; `card.run` is the two together. A response that is not OK raises `sp.AcceleratorError`, which carries the status and the detail. `card.identify()` gives the card's `sp.Identity`: how much memory it has and has free, how many programs it holds, its serial number, which version of this interface it speaks, and which firmware it runs (`"socpuppet zephyr"`, or `"socpuppet script"` for the stand-in).

### Four cards

`accelerator(host=..., cards=4)` puts four cards beneath the scripted host, each beneath a PCIe root port of its own, as cards in a server are, and `bring_up_the_cards()` opens every one the scan finds and hands back a `Card` for each, in bus order. Each has its own MiB of the host's window for its registers, its own interrupt number at the host's MSI receiver, and its own share of the host's memory for its rings and buffers. Card n is device n, in the group `card`, then `card1` and on, and its serial number is n.

```text
 the host ══ root port 0 ══ card    (bus 1)
          ══ root port 1 ══ card1   (bus 2)
          ══ root port 2 ══ card2   (bus 3)
          ══ root port 3 ══ card3   (bus 4)
```

Each card's firmware is loaded through its own CPU, `for card in board.cards: board.platform.load_elf(image, via=card.cpu.socket)`. 🎭 With the stand-in, each card needs a script of its own, since each keeps what it knows of its own card: `firmware=[scripted_firmware().script for _ in range(4)]`. A host has jobs in flight on every card at once by calling `execute` on each before it `wait`s for any. The scripted host has room for six cards, a MiB of its window for each port.

🐧 The host board carries cards too, beside or instead of its drives: `host(cards=4, root_ports=True)`, from `socpuppet.boards.host`, has four cards with 🎭 the stand-in for their firmware on the links after the drives', and `board.cards` has them. Linux finds each on a bus of its own, places its registers in its port's window and sees its MSI-X capability. No driver of Linux's knows the card yet, so none is bound to it.

### How big a program can be

`accelerator(memory_size=...)` gives each card as much memory as it says: 16 MiB unless told otherwise, and up to 3 GiB. What bounds a program, the tightest first:

- **A tensor is at most 64 MiB**, the most the tensor engine takes for one operand or result: a 4096 by 4096 matrix of 32-bit floats, and no bigger. A bigger weight is split across steps.
- **A program fits in the card's memory.** The firmware keeps the first 4 KiB for itself, so the largest program is the card's memory less 4 KiB: its image (header, steps and weights) and the room after it for its input, output and scratch tensors, all at once, since a LOAD places it whole.
- **The card's memory is at most 3 GiB.** It starts at `0x4000_0000` in the card's CPU's 32-bit address map and ends at 4 GiB. Every length in a request, a program's header and a descriptor is 32 bits, which reaches that far and no further.
- **The host has to hold the image too.** A LOAD copies it in one DMA from one buffer of the host's. ⚠️ The scripted host has 1 MiB of RAM, shared among its cards' rings and buffers, so programs there are small; the host board has 64 MiB unless it is given more.
- ⚠️ **This machine holds every card's memory.** The simulator keeps the whole of it in RAM from the start, so four cards of 3 GiB need 12 GiB of this machine's.

### A program

🎓 A program is what a compiler for a real NPU makes of a network: the steps, and the weights they use. Here it is "shape B" of the [blade's spike](../history/blade-software-spike.md): the tensor engine's own descriptors, and the constants after them, in one image. `sp.Program` makes one from tensors and steps, and works out where each tensor goes.

```text
 ┌────────┬──────────────────────┬──────────────┬─────────────────────────┐
 │ header │ steps (descriptors)  │ constants    │ input, scratch, output  │
 └────────┴──────────────────────┴──────────────┴─────────────────────────┘
 ◀──────────────── the image, IMAGE_LENGTH bytes ─────────▶
 ◀──────────────────────────── MEMORY bytes on the card ──────────────────▶
```

In the image, each address in a step counts from the image's first byte. A LOAD copies the image whole into a piece of the card's memory `MEMORY` bytes long, the first that fits, and adds where it went to each address. An EXECUTE copies the input to `INPUT_OFFSET`, has the tensor engine carry out the steps, and copies the output from `OUTPUT_OFFSET` back to the host. One execute is one run of the steps, start to finish.

### Messages

Every request carries an `ID`, which its response echoes, and every response a `STATUS`. Requests are answered in the order they come.

| Request | What it asks | What it gives back |
|---|---|---|
| `IDENTIFY` | What the card has. | The card's identity, written to `TO_HOST`. |
| `LOAD` | Load the program whose image is `FROM_HOST`. | Its handle, which is never 0. |
| `UNLOAD` | Forget the program `HANDLE`. | Nothing. |
| `EXECUTE` | Run the program `HANDLE` on the input `FROM_HOST`. | The output, written to `TO_HOST`. |

⚠️ A request the card does not understand still gets a response: an opcode it does not know is `UNKNOWN_OPCODE`, a handle it does not hold `BAD_HANDLE`, and so on through the statuses below. The card never stays silent and never stops. The one exception is a request it cannot read at all, from a ring where nothing answers, which has no ID to answer with: it is passed over.

### A request

<!-- regs:accelerator_request start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `OPCODE` | read, write | What the host asks for. 1 `IDENTIFY`: Write the card's identity (regs/accelerator_identity.rdl) into the buffer `TO_HOST` says. 2 `LOAD`: Copy the program in the buffer `FROM_HOST` says into the card's memory, and answer with a handle for it. 3 `UNLOAD`: Forget the program `HANDLE` names, and give its memory back. 4 `EXECUTE`: Run the program `HANDLE` names once, on the input in the buffer `FROM_HOST` says, and put its output in the buffer `TO_HOST` says. |
| `0x04` | `ID` | read, write | The host's own number for the request, which the response to it has too. |
| `0x08` | `HANDLE` | read, write | Which program: the handle the card answered a `LOAD` with. |
| `0x10` | `FROM_HOST_LOW` | read, write | Where in the host's memory the buffer the card reads is, the low 32 bits: a `LOAD`'s program, an `EXECUTE`'s input. |
| `0x14` | `FROM_HOST_HIGH` | read, write | The high 32 bits of where it is. |
| `0x18` | `FROM_HOST_LENGTH` | read, write | How many bytes the buffer the card reads is. |
| `0x20` | `TO_HOST_LOW` | read, write | Where in the host's memory the buffer the card writes is, the low 32 bits: an `EXECUTE`'s output, an `IDENTIFY`'s identity. |
| `0x24` | `TO_HOST_HIGH` | read, write | The high 32 bits of where it is. |
| `0x28` | `TO_HOST_LENGTH` | read, write | How many bytes the buffer the card writes is. |

<!-- regs:accelerator_request end -->

### A response

<!-- regs:accelerator_response start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `ID` | read, write | The `ID` of the request this answers. |
| `0x04` | `STATUS` | read, write | How the request went. 0 `OK`: Done as asked. 1 `UNKNOWN_OPCODE`: The request's opcode is not one the card knows. 2 `BAD_HANDLE`: No program the card holds has the request's handle. 3 `BAD_LENGTH`: A buffer is not the length the request needs: a `LOAD`'s is its image's `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its program says, and an `IDENTIFY`'s has room for the card's identity. 4 `BAD_PROGRAM`: What a `LOAD` was given is not a program the card can run: its header is not one, or it names memory outside its own. 5 `NO_ROOM`: The card has no room for the program: not enough of its memory is free, or it holds as many programs as it can. 6 `HOST_MEMORY`: The card could not read or write a buffer in the host's memory. 7 `ENGINE_FAULT`: The tensor engine could not carry out a step of the program. `DETAIL` says which, counted from 0. |
| `0x08` | `HANDLE` | read, write | A `LOAD`'s answer: the handle the program is known by from now on. Never 0. |
| `0x0C` | `DETAIL` | read, write | More about a failure, where `STATUS` says what. |

<!-- regs:accelerator_response end -->

### The card's identity

<!-- regs:accelerator_identity start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MEMORY_SIZE` | read, write | How many bytes of memory the card has for programs. |
| `0x04` | `MEMORY_FREE` | read, write | How many of those bytes no program has. |
| `0x08` | `PROGRAMS` | read, write | How many programs the card holds. |
| `0x0C` | `MOST_PROGRAMS` | read, write | The most programs it can hold at once. |
| `0x10` | `SERIAL_NUMBER` | read, write | Which card it is: no other card on the host says the same number. |
| `0x14` | `INTERFACE_VERSION` | read, write | Which version of the host interface it speaks: of its requests, responses, identity and program image. 1 `FIRST`: The requests, responses, identity and program image these maps lay out. |
| `0x18` | `FIRMWARE_VERSION` | read, write | Which version of its firmware it runs, as the firmware numbers them. |
| `0x20` | `FIRMWARE_NAME[4]` | read, write | Which firmware it runs: its name, in up to 16 bytes of ASCII, with zeros after it if it is shorter. |

<!-- regs:accelerator_identity end -->

### A program's header

<!-- regs:accelerator_program start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MAGIC` | read, write | What says this is a program at all. 1296519251 `NUMBER`: The four bytes `SPGM`, which as a little-endian number is 0x4D475053. |
| `0x04` | `VERSION` | read, write | Which layout the image is in. 1 `FIRST`: The header, then the rest of the program's image, laid out as its offsets say: its steps, as tensor descriptors, and its weights. |
| `0x08` | `MEMORY` | read, write | How many bytes of the card's memory the program takes: its image, and the room after it for its input, its output and what it works out on the way. No less than `IMAGE_LENGTH`. |
| `0x0C` | `STEPS_OFFSET` | read, write | Where its steps start, counted from the image's first byte: a list of tensor descriptors, each 64 bytes. |
| `0x10` | `STEPS` | read, write | How many steps it has. |
| `0x14` | `INPUT_OFFSET` | read, write | Where an `EXECUTE`'s input goes, counted from the image's first byte. |
| `0x18` | `INPUT_LENGTH` | read, write | How many bytes the input is. |
| `0x1C` | `OUTPUT_OFFSET` | read, write | Where its output is once its steps are done, counted from the image's first byte. |
| `0x20` | `OUTPUT_LENGTH` | read, write | How many bytes the output is. |
| `0x24` | `IMAGE_LENGTH` | read, write | How many bytes the image is, this header among them: what a `LOAD` copies, and the length of its buffer. |

<!-- regs:accelerator_program end -->

## What it leaves out

- **Time.** The card takes no time of its own: the CPU's instructions take time, and nothing else does. A run of a big network takes as long as a small one.
- **More than one host.** One pair of rings, one user. A real card has channels, one per process using it, each with its own rings.
- **A link between cards.** 🚧 Cards reach each other only through the host. A scale-up port, by which one card's engine reaches another's memory, comes in milestone M44.
- **A Linux driver.** 🚧 Linux finds the cards on the host board and leaves them alone; a driver comes later.
- **Protection.** The card copies whatever host memory a request names, as a PCIe device can when there is no IOMMU. A request for host memory where nothing answers gets `HOST_MEMORY`.
- **A real compiler.** A program is written by hand with `sp.Program`, and its steps are the tensor engine's own.
- **Data types.** The standard operations know 32-bit floats only.

## Under the hood

- `python/socpuppet/boards/accelerator_card.py` describes the card: its devices, where each is on its CPU's bus, and the PCIe function the host sees. `python/socpuppet/boards/accelerator.py` puts cards beneath 🎭 a scripted host and brings them up, and `python/socpuppet/boards/host.py` puts them in the host board's slots.
- `firmware/accelerator/` is the Zephyr firmware, and `python/socpuppet/accelerator_firmware.py` 🎭 its stand-in.
- `python/socpuppet/accelerator_host.py` is the 🧵 runtime, `accelerator_messages.py` the messages and `accelerator_program.py` the programs.
- `regs/accelerator_request.rdl`, `accelerator_response.rdl`, `accelerator_identity.rdl` and `accelerator_program.rdl` say the formats once. The tables here, the firmware's C headers and the runtime's Python modules are made from them.
- `tests/python/test_accelerator_contract.py` is the host interface's contract, and both firmwares are held to it: the same requests, the same answers. `tests/python/test_accelerator_cards.py` holds four cards on one host to it, on both firmwares, and `tests/python/test_linux_accelerator_cards.py` has Linux find four on the host board. `tests/python/test_accelerator_board.py` holds the Zephyr board to the card's description.
