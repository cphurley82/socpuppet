# DSP engine

`sp.DspEngine(memory_base=..., memory_size=...)` · C++ `socpuppet::DspEngine` · registry name `dsp_engine` · only in a build with the [DSP core](dsp-core.md), on Linux for x86-64

## What it stands for

The engine of an AI accelerator card, made as a real one is: a processor that runs firmware of its own. 🎓 An **engine** is the part of the card that does the arithmetic. The card's main CPU writes a list of steps into the card's memory ("multiply these two matrices, put the answer there"), tells the engine where the list is, and gets on with something else until the engine interrupts it.

socpuppet has two engines for that part. The 🎭 [tensor engine](tensor-engine.md) is the stand-in: a simplified model that hands each step to Python and is done at once. This one has a [DSP core](dsp-core.md) inside (🎓 a DSP, a digital signal processor, is a processor made for arithmetic on long rows of numbers), and what carries the steps out is a program in C, `firmware/dsp/engine`. The card's CPU cannot tell which it has by how it gives it work: the registers for that are the same, and both engines are held to [one contract](tensor-engine.md#the-contract).

Choose the stand-in to run a model. Choose this one to see what a real core brings with it: firmware to load, arithmetic that rounds in an order of its own, steps that take time, and a program that can crash.

An [accelerator card](accelerator-card.md) can be [made with them](#a-card-made-with-them), for each of its engines.

## What is inside

```mermaid
flowchart LR
    cpu["the card's CPU"]
    mem["the card's memory:<br/>the list, and its tensors"]
    subgraph engine["dsp_engine"]
        mailbox["the mailbox<br/>the CPU's registers on one side,<br/>the firmware's on the other"]
        core["a DSP core<br/>with its vector unit"]
        program["the program's memory<br/>256 KiB: firmware and stack"]
        mailbox -->|"doorbell"| core
        core -->|"reads which list,<br/>writes how it ended"| mailbox
        core --- program
    end
    cpu -->|"cpu"| mailbox
    mailbox -->|"irq"| cpu
    core -->|"local"| mem
```

How to read it: the CPU only ever talks to the mailbox, and only the core touches the tensors.

| Port | What it is |
|---|---|
| `cpu` | The card's CPU's registers, [the tensor engine's](tensor-engine.md#the-registers) to the bit. |
| `local` | The core's way into the card's memory. |
| `remote` | 🚧 The way to other cards' memory, which nothing uses yet. Leave it unconnected. |
| `irq` | High while there is something to tell the CPU, if the CPU asked to be told. Firmware that polls can leave it unconnected. |
| `reset` | The card's reset. As it rises the registers are as at power-on and the core stops. As it falls the firmware starts afresh. Left unconnected, it never rises. The CPU can do the same to this engine alone, with its register `RESET`. |

The core finds the engine's own things at low addresses, and everything else goes out through `local`:

| The core's address | What is there |
|---|---|
| `0x0100_0000` | The program's memory, 256 KiB. The core starts at its first byte. |
| `0x0200_0000` | The firmware's side of the mailbox. |
| `0x0300_0000` | The core's own interrupt controller. The doorbell is its input 0. |
| `0x0400_0000` and up | The card, at the card's own addresses. |

💡 **An address means the same to the core as to the card's CPU.** A step says where its tensors are in the CPU's addresses, so the core sees the card at those, and the firmware uses an address as it stands. The other way, a window that is moved about, would have the firmware work out a new address for each tensor, and get it wrong some day. The price is that the card's memory may not start below `0x0400_0000`, nor go on past 4 GiB, since the core's addresses are 32 bits.

## Using one

```python
engine = card.add(
    "engine", sp.DspEngine(memory_base=0x4000_0000, memory_size=ram.component.size)
)
bus.map(engine.cpu, base=0x1003_0000)
card.connect(engine.local, bus.add_input())
...
card.build()
engine.load_firmware()
```

- **`memory_base` and `memory_size`** say what the engine may touch of the card's addresses, in whole pages of 4 KiB. A step with a tensor anywhere else is refused. ⚠️ Say no more than there is: the core is not told of a store that nothing answered, so a tensor in memory that is not there is lost without a word.
- **`load_firmware()`** puts the build's own firmware in the engine. It takes a path as well, for an image of your own. An engine with none has its core held in reset, and stays `BUSY` with the first list it is given.

### A card made with them

```python
board = accelerator(
    host=host, firmware=scripted_firmware().script, engines=2, engines_are_dsps=True
)
board.platform.build()
board.card.load_engine_firmware()
```

⚠️ Forget the last line and the engines never start. To the card's firmware each is then one that hangs and that no reset mends.

All of a card's engines are of one kind, and each of these may touch all of the card's memory. Such a card takes no table of `operations`, which is how 🎭 the stand-in does its arithmetic. 🎭 The stand-in for the card's own firmware works it as it works the other kind, and [contains its crashes](card-crashes.md). 🚧 The Zephyr firmware has not been tried on one, and the blade, the grid and the boards for a guest have no such cards yet.

## What the firmware does

It is some 1,500 lines of C in `firmware/dsp/engine`, and `main.c` is the place to start reading. From a reset:

1. **It switches the MMU on**, with four things mapped: its own memory, the mailbox, the interrupt controller, and the card's memory it is given (`memory.c`). The next section says why.
2. **It sleeps** until the doorbell rings. 🎓 A sleeping core costs a real chip next to no power, and the simulation next to no time.
3. **It takes the list**: where it is, and how many steps it has, from the mailbox.
4. **For each step** it writes the step's number in the mailbox, stops if the CPU has asked it to (`ABORT`), and copies the descriptor out of the card's memory.
5. **It looks at everything the step says before it writes anything** (`step.c`, and then the operation's own function): how many operands, that each tensor is in the memory it is given and starts at a multiple of 4, that each length is what the shape says, and that each index is of a row there is. A step that fails is refused, with nothing written.
6. **It carries the step out**, 32 floats at a time where it can. In each loop that can be long it says now and then that it is alive, and looks whether the CPU wants the list stopped.
7. **It writes how the list ended** in the mailbox. That is the moment `STATUS` changes and the CPU is interrupted. Then it sleeps again.

Shapes are worked out in 64 bits and stop growing past the longest tensor there may be, 256 MiB, so that `rows × columns × 4` cannot come round to a small number again.

### How the CPU can tell that it is alive

A step may take seconds, and from outside a long one looks just like a firmware that goes round in circles. `PROGRESS` tells the two apart, by the step the engine is at and a **beat**, a number that is there only to change ([the contract](tensor-engine.md#the-contract)).

💡 **The beat comes of the firmware's work, and of nothing else.** A timer that beat beside the core would go on for a firmware that is stuck, and say that all is well. So each loop of the firmware that can be long calls `still_at_it()` as it goes round (`alive.h`), and that writes `ALIVE` in the mailbox. The beat is how many milliseconds into the list the last such write came. Nobody writes, and it stands still.

- **With each sign it looks for an `ABORT`.** If there is one, the firmware says that the list was stopped and starts again from the top. ⚠️ A step stopped halfway has written a part of its result.
- **When a sign is due** the firmware reads off the core's count of its own cycles, with no interrupt and no access to the bus, and so at the cost of a few instructions. There is one at least every 2 ms of a long step.
- **What that costs**, in simulated time: a multiply of large matrices takes up to 4 % more than without it, attention with heads of 32 numbers 11 %, and an operation that goes number by number, such as `INTEGER` or `SOFTMAX`, from a fifth to a third. The less there is to do each time round a loop, the more the few instructions count.
- ⚠️ **A firmware stuck in a loop that says it is alive beats on.** The beat says that work goes on, not that it gets anywhere. 🎓 That is so of any sign of life: a real chip's watchdog is fooled by the same bug.

### How it is reset

The card's reset reaches every engine, and `RESET`, one of the CPU's registers, this one alone. 💡 The register is in the mailbox, and the core is behind it: the CPU need not ask the firmware for anything, so it works on one that hangs.

Either way the registers are as at power-on from that moment, and the core starts at its first instruction once it is let go. Two things make that hold:

- **No reset is too short.** The CPU may write 1 and then 0 with no time between, and the core takes a while to hear of either. So the wrapper keeps the core's reset line high until the core is in reset.
- **What the core had begun before counts for nothing.** An access of its can still be on its way when the CPU resets it, and arrive after the CPU has given the next list. It is dropped, or the old firmware's "that is done" would end the new list.

### When the firmware goes wrong

⚠️ A DSP core is not told of a store that nobody answered ([DSP core](dsp-core.md#what-it-leaves-out)), and a stray store to one of the card's registers would do as it was told. So the firmware ties its own hands. 🎓 An **MMU** (memory management unit) stands between a core and its bus and lets through only the addresses it has been told of, a page at a time. A load, a store or a call to anywhere else is a **fault**: the core drops what it was doing and jumps to a handler.

The handler writes in the mailbox that the firmware has crashed, and the core goes to sleep for good. What the card's CPU then reads is `STATUS` = `ERROR`, the step in `FAILED_AT`, and `TRAPPED` in `FAULT`, where a step that was refused has `STEP`. The steps before it are done and the ones after it are not. The engine refuses every `RUN` until [it is reset](#how-it-is-reset): what the firmware has in its memory is not to be trusted after a fault, and the CPU is to know that before it goes on. ⚠️ A step that crashed may have written part of its result, which one that was refused never has.

⚠️ Firmware that crashes with no list to carry out has nothing to say so with. The next list finds it out: the engine is `BUSY` and [has no beat](#how-the-cpu-can-tell-that-it-is-alive), as one that hangs.

⚠️ **A reset does not load the firmware again.** It starts the core at the first instruction of what is in the engine's memory. Firmware that has written over itself stays spoiled, and no reset mends it: the card gives such an engine up after three tries ([`RETIRED`](card-crashes.md)). A variable keeps its value too, unless it is one that C starts at zero.

What the MMU does not catch:

- **A store that is wrong but lands in the memory the engine is given.** It spoils a tensor, as it would on a real card.
- **A call into the card's memory.** A page can be marked as one that no code is run from, but the core, as QEMU has it, does not ask that of a program that is in charge of the core, as this one is. Some words found there [crash the simulator](../upstream.md#a-hexagons-translator-crashes-on-a-word-that-is-no-instruction).

## Which operations it has

All 19 of [the standard operations](tensor-engine.md#each-operations-shapes). 🚧 It has none of what the stand-in does without its table: no `ATOMIC_ADD`, no `COMPARE_AND_SWAP`, no `WAIT`, and no tensor in another card's memory. A step that asks for one is refused, a tensor on another card as `OUTSIDE_WINDOW` and the rest as `STEP`.

| File | Operations | How |
|---|---|---|
| `moves.c` | `COPY`, `GATHER`, `SCATTER`, `CONCATENATE`, `REARRANGE`, `SELECT` | A row at a time, 128 bytes to an instruction. The last two go number by number. |
| `integers.c` | `INTEGER` | Number by number. |
| `matrices.c` | `MATMUL`, `LINEAR`, `BATCH_MATMUL` | 32 floats at a time. |
| `elementwise.c` | `ADD`, `MULTIPLY`, `RELU`, `MEAN`, `RMS_NORM`, `UNARY` | 32 floats at a time, but for `UNARY`, which goes one by one. |
| `attention.c` | `SOFTMAX`, `ATTENTION`, `CACHED_ATTENTION` | 32 floats at a time, but for *e* to the power of each score. |

An operation of your own goes in `other_operation`: link a source that has a function of that name with the engine's, as `socpuppet_dsp_engine_firmware(<name> <file>)` does in `cmake/DspFirmware.cmake`, and give the image to `load_firmware`.

### How close its answers are

What an operation only moves, compares or works out in whole numbers is exact. A float it works out is within a **tolerance** of numpy's: 1e-5 of the largest number in the step's answer.

🎓 The two differ because a sum of floats is rounded at each number added, so the order matters, and a vector unit keeps 32 sums side by side. On matrices of random numbers up to 512 on a side no answer was seen to be off by as much as 1e-6, and 1e-5 leaves room for longer sums. A sum is made in two levels, 128 numbers and then the next 128 beside them, since a sum of some thousand numbers alike that is made one by one drifts past 1e-5 on its own.

## The mailbox

What stands between the card's CPU and the engine's firmware. 🎓 A **mailbox** is how two processors that share no program hand each other work: registers that one writes and the other reads, and a **doorbell**, an interrupt that says there is something to read.

On the CPU's side are [the tensor engine's registers](tensor-engine.md#the-registers). On the firmware's side:

<!-- regs:dsp_engine_mailbox start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `ASKED` | read | What the card's CPU asks. The doorbell, input 0 of the core's interrupt controller, rises as `LIST` is set. Bit 0 `LIST`: There is a list to carry out, which has not ended. Bit 1 `ABORT`: The CPU has asked for that list to be stopped. |
| `0x04` | `LIST_ADDRESS` | read | Where in the card's memory the list starts, as the CPU gave it. |
| `0x08` | `LIST_LENGTH` | read | How many descriptors the list has, as the CPU gave it. |
| `0x0C` | `STEP` | read, write | Which step of the list the firmware is at, counted from 0. If the list ends in a fault, it is what the CPU reads in `FAILED_AT`. |
| `0x10` | `ENDED` | write | Write how the list ended: what the CPU is to read in `FAULT`, which is 0 if every step was carried out. After `TRAPPED`, which says that the firmware has crashed, the engine is given no list until it is reset. Reads as zero. Refused with no list to end. |
| `0x14` | `MEMORY_ADDRESS` | read | Where the memory the engine is given starts, in the card's address map. |
| `0x18` | `MEMORY_LENGTH` | read | How many bytes of it there are. |
| `0x1C` | `ALIVE` | write | Write anything to say that work on the list goes on. The `BEAT` in the CPU's `PROGRESS` is how many milliseconds into the list the last write came, so that it changes for as long as there are some, at most once a millisecond, and no longer. Reads as zero. |

<!-- regs:dsp_engine_mailbox end -->

💡 The step is kept in the mailbox and not in the firmware's own variables, so that a program that crashes has already said where it was.

## Building and testing it

The core, its compiler and the `qbox` tree are the DSP core's ([Getting it](dsp-core.md#getting-it)). With them, the firmware is built with the rest, and `_core.dsp_engine_firmware` is where it is.

```sh
uv run cmake --build --preset qbox
uv run pytest tests/python/test_dsp_engine.py             # what is this engine's alone
uv run pytest tests/python/test_tensor_*_contract.py      # the contract, on both engines
uv run pytest tests/python/test_accelerator_crash*.py      # a card's crashes, with both kinds of engine
uv run ctest --preset qbox -R ADspEnginesMailbox          # the mailbox, which every build has
```

- `tests/python/tensor_engines.py` has the engine's entry in the contract's suite: what it has, its tolerance, and its **patience**, how much simulated time a list may take. That is 50 ms. The longest result there may be, of 256 MiB, takes between 5 and 10, and nearly every other step of the suite's well under one.
- `tests/cpp/dsp/accidents.c` is linked with the firmware into a second image, which stores, loads and calls where it may not, goes round in circles, no longer looks for an `ABORT`, loses count of its steps, or writes over its own start.
- `tests/python/test_accelerator_crashes_contract.py`, with [the rest of its suite](card-crashes.md#how-it-is-tested), puts that image in a card's engines, and has the card's firmware find each of those out.
- ⚠️ In a build without the core or its compiler these tests are skipped, and say which is missing.

## What it leaves out

- **Memory of its own for tensors.** A real engine copies the part of a tensor it is working on into fast memory beside the core, with a DMA engine. Here the core works on the card's memory where it is, and that memory costs it no time.
- **Real speed.** The core counts 1 ns for each packet of instructions, and nothing for memory ([DSP core](dsp-core.md#what-it-leaves-out)). By that count a multiply of a 32 × 512 matrix by a 512 × 512 one takes 2.2 ms, and attention over 256 positions, in 8 heads of 32 numbers, 33 ms. ⚠️ Steps shorter than a **quantum** (🎓 how far one part of the simulation may run ahead of the rest, 100 µs unless told otherwise) can look as if they took no time.
- **Several hardware threads, and the matrix unit** a real one has: the DSP core has neither.
- **The atomics, `WAIT` and other cards**, above. 🚧
- **What it was doing when it crashed.** 🚧 The firmware is told the cause and the address of a fault, and throws both away. A dump of the core for the card's host to fetch comes with M80 ([the roadmap](../roadmap.md)).
- **A boot like a real card's**, where the card's loader fetches the engine's firmware, checks it and only then lets the core go. 🚧 Here Python puts it there.

## Under the hood

- `src/socpuppet/core/dsp_engine_mailbox.h` is the mailbox, with no simulator in it, and `tests/cpp/unit/dsp_engine_mailbox_test.cpp` says what it does, one behaviour each.
- `src/socpuppet/models/dsp_engine.h` is the SystemC wrapper, a [command device](command-device.md) with a [DSP core](dsp-core.md) and a [memory](memory.md) inside.
- `cmake/DspFirmware.cmake` has the engine's addresses, once, for the wrapper and the firmware.
- 💡 Borrowed: *e* to a power and the square root are [picolibc](https://github.com/picolibc/picolibc)'s, a small open C library that comes with the compiler. The rest of the firmware is socpuppet's.
