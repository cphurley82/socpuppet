# Tensor engine

`sp.TensorEngine(operations=...)` · C++ `socpuppet::TensorEngine` · registry name `tensor_engine`

## What it stands for

🎭 The tensor engine of socpuppet's [accelerator card](accelerator-card.md): a stand-in for an NPU (🎓 a neural processing unit, the block a chip hands its tensor arithmetic to), as the [NPU spike](../history/npu-spike.md) chose. It is the "behavioral NPU" there: the card's CPU writes a list of steps into the card's memory, each a descriptor that names an operation, its operands and where its result goes, and the engine carries them out one after the other and says how it went.

The [DSP engine](dsp-engine.md) is the same part played by a processor with firmware of its own, behind the same registers.

🧵 The engine does no arithmetic of its own. It knows a tensor only as so many bytes at an address, and each operation is a Python callable, looked up by its number in a table that Python gives it. `socpuppet.tensor_operations` has numpy's standard ones, and a table of one's own is a dict away: the same matrix multiply in torch, a convolution, or a deliberately wrong answer, to watch what the firmware makes of it.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 190}}}%%
sequenceDiagram
    participant cpu as the card's CPU
    participant eng as 🎭 sp.TensorEngine
    participant mem as the card's memory
    participant py as 🧵 Python: the operations table
    cpu->>mem: write the steps: a list of descriptors, 64 bytes each
    cpu->>eng: LIST_ADDRESS, LIST_LENGTH, COMMAND = RUN
    loop each step, in order
        eng->>mem: local: read the descriptor
        eng->>mem: local: read its operands (or remote: another card's)
        eng->>py: operation(operands, parameters)
        py-->>eng: the result, as a buffer
        eng->>mem: local: write the result (or remote)
    end
    eng-)cpu: STATUS = DONE, irq
```

How to read it: the engine is a loop over the list. It moves bytes and keeps count; what the bytes mean, a matrix or a vector of floats, only the Python operation knows.

## What it does

```python
from socpuppet.tensor_operations import OPERATIONS

engine = card.add("engine", sp.TensorEngine(operations=OPERATIONS))
bus.map(engine.cpu, base=0x1003_0000)                  # the CPU's registers
platform.connect(engine.local, bus.add_input())         # its way into the card's memory
platform.connect(engine.irq, plic.source3)              # its interrupt to the CPU
```

A card may have [several](card-engines.md#what-the-hardware-has-to-do), each like this one and knowing nothing of the others.

| Port | What it is |
|---|---|
| `cpu` | Its register block, 64 bytes. |
| `local` | How it reads descriptors and operands from the card's memory and writes results to it. |
| `remote` | How it reaches other cards' memory, through the card's [scale-up port](scale-up-port.md). A card with no port leaves it unconnected, and a step for a peer is refused (`FAULT` says `OUTSIDE_WINDOW`, the answer of nothing at all). |
| `irq` | High while a bit of `STATUS` that `INTERRUPT_ENABLE` names is set. Firmware that polls can leave it unconnected. |
| `reset` | The card's reset: as it rises, the registers are as at power-on, and a list being carried out stops, saying nothing of how it went. Left unconnected, it never rises. |

`operations` is the table: a mapping from an operation's number, 32 bits, to a `TensorOperation`, which is called as `operation(operands, parameters)`. `operands` is a list of read-only `memoryview`s, one for each operand, and `parameters` is the step's four numbers, which say whatever the operation wants them to, such as a matrix's shape. It returns its result as anything with the buffer protocol (`bytes`, a numpy array, even a view whose elements are not side by side, which is taken in order), or `None` to say the step cannot be carried out. A table whose key is not a number, is one of the engine's own (its atomics, below), or whose operation cannot be called is refused when the engine is described, with what to do about it.

⚠️ An operand is lent, not given: the view is of the bytes where the engine has them, with no copy made, so that a table of 16 MB of weights costs nothing to hand over. It is good while the operation runs, and whatever is made of it shares its bytes: a part of it, `numpy.frombuffer(operand)`. An operation that still has one of those when it returns stops the run with a `BufferError` that says so. Keep a copy instead: `bytes(operand)`, or numpy's `copy()`.

🎓 Where the bytes are depends on the card's memory. A RAM hands out DMI (the direct memory interface: a pointer to a memory's bytes), and then the view is of the RAM itself: nothing is copied between the card's memory and numpy. An operand in a peer's window is copied across the scale-up link first. One behind a traced connection is copied too: a tracer hands out no direct pointer, so that a trace shows every read.

### What `socpuppet.tensor_operations` has

Each works on 32-bit little-endian floats, a matrix row by row, and answers `None` for operands that are not the shapes its parameters say.

| Number | Name | Parameters | What it is |
|---|---|---|---|
| 1 | `MATMUL` | `m, k, n` | The m by k matrix times the k by n one. |
| 2 | `ADD` | `rows, columns` | A matrix plus a second of the same shape, or plus one row added to each of its rows (a bias). |
| 3 | `RELU` | none | Each number, or 0 where it is below 0. 🎓 ReLU, the rectified linear unit, is the activation between a network's layers. |
| 4 | `COPY` | none | The operand as it is: how a tensor moves, from one place to another, or to another card's memory. |
| 5 | `GATHER` | `rows, columns` | A row of the rows by columns table for each index in the second operand, 32-bit integers, in their order. 🎓 How a language model looks its tokens up in its table of embeddings. |
| 6 | `RMS_NORM` | `rows, columns` | Each row divided by its root mean square (with `RMS_NORM_EPSILON`, 10⁻⁵, added to the mean square first), then times the second operand, a row of `columns`, number by number. 🎓 Root mean square normalization keeps a network's numbers to a size it can work with; Llama's models have one before every block. |
| 7 | `ATTENTION` | `positions, heads, head size` | Causal attention: the three operands are the queries, keys and values, each a positions by (heads times head size) matrix, and each head of each position takes a mix of the values of its own position and the ones before it, weighted by a softmax of its query times their keys over the square root of the head's size. 🎓 How a transformer lets each word look at the words before it. Each head is worked out on its own, so its answer is the same to the last bit whichever heads are beside it. |
| 8 | `MULTIPLY` | `rows, columns` | A matrix times a second of the same shape, number by number, or times one row, each of its rows by it, as `ADD` adds. |
| 9 | `LINEAR` | `m, k, n` | The m by k matrix times the transpose of the n by k one. 🎓 How PyTorch's `nn.Linear` keeps its weights, a row for each output, so a model's weights are carried as they are, and one tied to another (a language model's embeddings, say) is carried once. |
| 10 | `BATCH_MATMUL` | `batch, m, k, n` | A batch of matrix multiplies: each m by k matrix of the first operand times the k by n one at its place in the second. 🎓 Attention multiplies each head's queries by its keys, a batch of heads at once. |
| 11 | `UNARY` | `function` | A function of each number: `UNARY_NEGATE` (1) its negative, `UNARY_RSQRT` (2) one over its square root, `UNARY_SIGMOID` (3) 1 / (1 + e⁻ˣ). 🎓 A number times its sigmoid is SiLU, the activation of Llama's feed-forward blocks. |
| 12 | `MEAN` | `rows, columns` | The mean of each row: a number for each. |
| 13 | `SOFTMAX` | `rows, columns` | Each row made weights that add up to one: e to each number over the row's sum of them, the row's largest taken from each first. 🎓 How attention turns its scores into how much of each value to take. |
| 14 | `REARRANGE` | `dimensions` | The first operand's numbers picked out and laid out afresh, row by row: the second operand, 32-bit integers, says where to start, then each dimension's size and stride (how many numbers apart its neighbours are). It has 8 dimensions at most. 🎓 One operation for a transpose (strides swapped), a slice (a start, and fewer of each), and a broadcast (a stride of 0 repeats), as numpy's `as_strided` views an array. |
| 15 | `CONCATENATE` | `rows, first, second` | Each row of the first operand, `first` numbers, then the same row of the second, `second` numbers. 🎓 Rotary positions turn each half of a head's numbers into the other's. |
| 16 | `INTEGER` | `count, kind` | Each of the first operand's 32-bit integers with the second's, or with its one number, by `kind`: `INTEGER_ADD` (1), `INTEGER_SUBTRACT` (2), `INTEGER_MULTIPLY` (3), of truths `INTEGER_AND` (4) and `INTEGER_OR` (5), whose answers are 1 or 0 and which take any number but 0 for true, and the truths `INTEGER_AT_LEAST` (6, ≥) and `INTEGER_BELOW` (7, <). 🎓 How a card works out which of a token's rows of a table split across cards are its own. |
| 17 | `SELECT` | `rows, columns` | Each number of a `rows` by `columns` matrix from the second operand where the first operand's 32-bit integer is not 0, and from the third where it is. The first has one for each number or one for each row; the second and third one for each number or one for all. 🎓 PyTorch's `where`: how a card zeroes the rows of tokens that are not its own. |
| 18 | `SCATTER` | `rows, columns` | The `rows` by `columns` matrix with the rows of the second operand put in place of its own, each at its index in the third operand, 32-bit integers: what `GATHER` takes out, put in. Of two rows with the same index the later one stays. 🎓 How a card keeps a position's keys and values in its [key-value cache](#a-key-value-cache): a row of them at the position's index. |
| 19 | `CACHED_ATTENTION` | `positions, heads, head size` | One position's causal attention, from a key-value cache. The operands are the position's queries, a row of heads times head size; the cache, a row for each of `positions`, its keys and then its values; and the position, a 32-bit integer. Each head takes a mix of the values of the rows up to the position's own, as `ATTENTION` does for that position, and reads nothing of the rows after it. |

⚠️ numpy is not one of socpuppet's own dependencies: `pip install "socpuppet[numpy]"`. It is imported only when an operation is first carried out, so a board with these operations is described and built without it.

### A key-value cache

🎓 A language model works a token out by letting it look at the tokens before it: each attention block makes a **query** for the new token, and a **key** and a **value** for every token, and mixes the values by how well the query matches each key. The keys and values of the tokens before do not change when a new token comes. So a real accelerator keeps them, a layer's worth for each request, in its own memory: the **key-value cache** (KV cache). A new token is then one position's work, not the whole context's, and what the cards of a split model send each other is one position's numbers.

Here the cache is a tensor of the card's program. 💡 A program's memory is its own from its `LOAD` to its `UNLOAD`, and nothing clears it between runs ([the card's page](accelerator-card.md#a-program)), so a tensor that a step wrote in one run is there in the next: that is all the keeping a cache needs, and neither the engine's registers nor a program's format changed for it. What it took is two operations, and a run whose input is one token and its position:

1. the block works out the token's queries, keys and values, a row each;
2. `SCATTER` puts the keys and values, side by side, in the cache's row for the position;
3. `CACHED_ATTENTION` mixes the values of the rows up to the position, by the queries.

`socpuppet.transformer` writes its programs so with `cache=True` ([the blade](../blade.md#the-key-value-cache)).

- **Its size is the context's**: a row for each position the model reads at once, and a step for a position past the last cannot be carried out, so the run ends with the card's `ENGINE_FAULT` at that step.
- **Nothing clears it for a new request.** A request starts at position 0, each run writes its position's row before it reads the rows up to it, and the rows after are never read: so what an earlier request left there is no part of an answer. 🎓 A real stack does not zero a cache either; it hands the memory to the next request.
- **A reset loses it**, with the program it is a part of, and so does loading the program again. The host puts it back by running the tokens so far through the card again ([when things go wrong](../blade.md#with-a-cache-a-fault-costs-the-cache)).
- 🎭 **What this leaves out.** A real accelerator writes one row into the cache where it is; this engine reads its operands whole and writes its result whole, so each run copies the whole cache through `SCATTER`, which costs a simulation nothing it counts. The cache this page's program keeps is one request's, and its prompt's tokens go in a run each, where a real stack works a prompt out in one run (prefill) and keeps its cache in pages (blocks) that it shares out among the requests of a batch. 💡 Neither wants more of the engine: [vLLM's plugin](../vllm-plugin.md#the-key-value-cache) does both with these operations, a block table being indices for `GATHER`.

### Another card's tensors, atomics, and waiting

On a card with a [scale-up link](scale-up-link.md), a step's operands and its result may be in another card's memory: its descriptor's `REMOTE` word names the other card by its accelerator ID and says which of the step's tensors are there, each at an address counted from the start of the window that card opened. The engine fetches those operands across the link before the operation and stores the result after it, through `remote`, with no CPU in the way. 💡 The card's own 32-bit map stays as it is: another card's memory is never mapped into it, so firmware that relocates a program's addresses leaves a remote one alone.

Three operations are the engine's own, at the top of the numbers, so a table never has them. `ATOMIC_ADD` adds `PARAMETER[0]` to a 32-bit word, and `COMPARE_AND_SWAP` makes it `PARAMETER[0]` if it was `PARAMETER[1]`: the word is the step's one operand, and its result is the word's old value, each 4 bytes; each is done in one go, at the far end when `REMOTE` says the word is a peer's. 🎓 Two cards adding to one counter at once is how one tells another it has finished: neither add is lost.

`WAIT` is how the other one hears it: the step waits until a 32-bit word of the card's own memory is at least `PARAMETER[0]`, looking at it once every simulated microsecond, and its result is the word's value then. Meanwhile other cards add to the word across the link. 🎓 It is a semaphore, and what a GPU's collectives do with a flag in their memory: one card writes its data into another's window, then adds one to a word there, and the other waits for the word before it reads the data. In Python it is `program.wait_for(word, at_least=n, seen=tensor)`. ⚠️ A wait for a word nobody adds to lasts until the card's CPU stops it: the command `ABORT` ends the list at the step that waits, with the fault `ABORTED`. 🎓 A GPU's kernel that spins on a flag is stopped the same way, from outside it, when NCCL's communicator is aborted. The card's firmware does so when the host aborts the run, or when the card's link goes down while the list waits ([the card's page](accelerator-card.md#when-a-run-is-stopped)); it has no patience of its own.

### A step that cannot be carried out

The engine stops at the first step that cannot be, sets `ERROR`, and says in `FAILED_AT` which step it was; the steps before it were carried out. A step cannot be when:

- its operation is not in the table, or the operation answers `None`;
- it says it has more than three operands, or an operand or its result is longer than 256 MiB (the length its descriptor says, before anything is read or worked out);
- an operand is where nothing answers;
- the result is not as long as `RESULT_LENGTH` says (and then nothing is written);
- the list is empty, which is more likely the firmware's mistake than its meaning;
- an atomic or a wait has other than one operand, or its operand or result is not one word;
- a wait's word is another card's: a card waits on its own memory;
- another card's port, or the switch between, refuses an access across the scale-up link;
- the CPU stops the list, with the command `ABORT`, while the step waits or before it begins.

`FAULT` says which: `STEP` for the step itself, the link's refusal (`OUTSIDE_WINDOW`, `NO_ROUTE` or `LINK_DOWN`), or `ABORTED`, so that the firmware and then the host can tell a refusal from a bug.

An operation that raises is a bug in the arithmetic, not something for the firmware to hear about: the run stops with its exception, as it does when a script raises.

### An engine that fails itself

A step that cannot be carried out is no trouble to the engine, which takes the next list. A worse thing is an engine that has itself gone wrong, and that only a reset mends. 🎭 This one never does so by accident, so an operation can ask for it: it returns an `sp.EngineFailure` in place of a result.

```python
def cursed(operands, parameters):
    return sp.EngineFailure.HUNG

engine = card.add("engine", sp.TensorEngine(operations={**OPERATIONS, 0x100: cursed}))
```

Of that step nothing is written, and no step after it is begun. What the registers say is all that the card's firmware has to go by:

| `sp.EngineFailure` | `STATUS` | `PROGRESS` | `FAILED_AT` and `FAULT` | Interrupts | `ABORT` |
|---|---|---|---|---|---|
| `HUNG` | `BUSY` | stands still | 0 | no | does nothing |
| `DEAF` | `BUSY` | the step, and a beat that goes on | 0 | no | does nothing |
| `TRAPPED` | `ERROR` | 0 | the step, and `TRAPPED` | as for any error | does nothing: no list is under way |
| `NONSENSE` | `BUSY`, `DONE` and `ERROR`, whatever is written to it | all ones | all ones | for as long as any interrupt is enabled | does nothing |

In each of them the engine refuses a `RUN` on the bus. A reset mends it, by its own `RESET` or the card's, and it is as at power-on. [What a card is to make of it](card-crashes.md#what-a-crash-is) is another page's. 🎭 The stand-in firmware does it, and 🚧 the Zephyr firmware does not yet.

The failure is the operation's, so it goes with the program that has the step, to whichever engine that is given. For an engine that is itself past mending, 🧵 Python breaks it where it is placed, once the platform is built: `engine.broken = True`, or `board.card.engines[0].broken = True` on a [card](accelerator-card.md). It hangs with every list from then on, an empty one too, whatever resets it. A list that it was on goes on to its end. With `broken = False` it is well from its next reset on.

### The registers

<!-- regs:tensor_engine start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `COMMAND` | write | Write a command to have the list the other registers say carried out, or stopped. Reads as zero. 1 `RUN`: Carry out the list of descriptors that `LIST_ADDRESS` and `LIST_LENGTH` say, one after the other. 2 `ABORT`: Stop the list being carried out: a step that waits stops waiting, and the list ends there with `ERROR`, its `FAULT` `ABORTED`. One that does not wait may end first, and then the list ends at the next. Taken while `BUSY`, unlike `RUN`. With no list being carried out it does nothing, so that it cannot stop the next. |
| `0x04` | `STATUS` | read, write | How the last command went. Giving the next command forgets it. Bit 0 `DONE` (write one to clear): The command was carried out. Bit 1 `ERROR` (write one to clear): The command was not carried out, or not all of it. Bit 2 `BUSY` (read only): A command has been given and is not yet carried out. No other is taken meanwhile. |
| `0x08` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise the interrupt line while they are set. Bit 0 `DONE`. Bit 1 `ERROR`. |
| `0x0C` | `LIST_ADDRESS` | read, write | Where in the card's memory the list of descriptors starts. Each is 64 bytes, laid out as `tensor_descriptor` says, and the next follows at once. |
| `0x10` | `LIST_LENGTH` | read, write | How many descriptors the list has. |
| `0x14` | `FAILED_AT` | read | Which descriptor of the last list could not be carried out, counted from 0, when `STATUS` says `ERROR`. The ones before it were. 0 for an empty list, which is an error too. |
| `0x18` | `FAULT` | read | Why the descriptor `FAILED_AT` names could not be carried out, when `STATUS` says `ERROR`: a refusal across the scale-up link says which. `NONE` otherwise. 0 `NONE`: Nothing failed: the last list was carried out whole. 1 `STEP`: The step itself could not be carried out: its descriptor, its operation, or the card's own memory. 2 `OUTSIDE_WINDOW`: A peer refused the step's access across the scale-up link: it reached outside the window the peer opened, or the peer's window is closed. 3 `NO_ROUTE`: The scale-up link has no route to the peer the step named, or this card has no accelerator ID yet. 4 `LINK_DOWN`: A link on the way to the peer is down. 5 `ABORTED`: The CPU stopped the list at this step, with the command `ABORT`. 6 `TRAPPED`: The engine itself has crashed, at this step, and takes nothing more until it is reset. |
| `0x1C` | `PROGRESS` | read | That the engine is alive, while it has a list: one of the two fields changes at least every 10 ms, whether a step works or waits. 0 with no list. Bits 23 to 0 `STEP`: The step it is at, counted from 0. Bits 31 to 24 `BEAT`: The engine's sign of life within a step: a number that changes, and takes at least 200 ms to come round to where it was. |
| `0x20` | `RESET` | read, write | Resets this engine and no other part of the card. It is no part of what it resets, so an engine that hears nothing else obeys it. Bit 0 `HELD`: The engine is held in reset: every other register reads as at power-on, and a write to one is refused. A list it was carrying out has stopped, saying nothing of how it went. Write a zero to let the engine go. The card's own reset clears it. |

<!-- regs:tensor_engine end -->

### A descriptor

<!-- regs:tensor_descriptor start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `OPERATION` | read, write | Which operation: a number the engine looks up in its table of operations, which Python sets, or one of the engine's own, at the top of the numbers: its atomics, and its wait. 4294967041 `ATOMIC_ADD`: The engine's own, not its table's: adds `PARAMETER[0]` to the 32-bit word that is operand 0, in one go, and its result is the word's old value. `OPERANDS` is 1, and operand 0 and the result are each 4 bytes. 4294967042 `COMPARE_AND_SWAP`: The engine's own: makes the 32-bit word that is operand 0 `PARAMETER[0]` if it was `PARAMETER[1]`, in one go, and its result is the word's old value. `OPERANDS` is 1, and operand 0 and the result are each 4 bytes. 4294967043 `WAIT`: The engine's own: waits until the 32-bit word that is operand 0, in the card's own memory, is at least `PARAMETER[0]`, and its result is the word's value then. Other cards add to the word across the scale-up link meanwhile: it is how one card's program waits for another's. `OPERANDS` is 1, and operand 0 and the result are each 4 bytes. |
| `0x04` | `OPERANDS` | read, write | How many operands it takes, 0 to 3: the first that many of `OPERAND_ADDRESS` and `OPERAND_LENGTH`. |
| `0x08` | `RESULT_ADDRESS` | read, write | Where in the card's memory the result goes, or in the peer's window if `REMOTE` says so. |
| `0x0C` | `RESULT_LENGTH` | read, write | How many bytes the result is. An operation whose result is another length has failed. |
| `0x10` | `OPERAND_ADDRESS[3]` | read, write | Where in the card's memory each operand is, or in the peer's window if `REMOTE` says so. |
| `0x1C` | `OPERAND_LENGTH[3]` | read, write | How many bytes each operand is. |
| `0x28` | `PARAMETER[4]` | read, write | Four numbers the engine hands the operation as they are, which it reads as it likes: a matrix multiply, its three dimensions. |
| `0x38` | `REMOTE` | read, write | Which of the step's tensors are in another card's memory, across the scale-up link, and which card's. Each such address counts from the start of the window that card opened. 0: every tensor is in this card's memory. Bits 9 to 0 `PEER`: The other card's accelerator ID. Bits 18 to 16 `OPERANDS`: One bit for each operand, operand 0 lowest: it is in the peer's window. Bit 24 `RESULT`: The result goes to the peer's window. |

<!-- regs:tensor_descriptor end -->

## The contract

Any engine behind these registers must do what this section says, whatever carries the steps out: 🎭 the stand-in, or a real core with firmware of its own. The card's firmware, the lowering that writes a model's program and the cards across the link count on it. The suite holds each engine to it, a test for each promise:

- `tests/python/test_tensor_engine_contract.py`: the registers, the list, each refusal, the atomics, `WAIT`, `ABORT`, a reset, and another card's memory.
- `tests/python/test_tensor_operations_contract.py`: each standard operation, held to numpy's answer.

Beside what is above, it says:

- **A step is done or it is refused.** Of a refused step nothing is written, not even the part of its result that has a place. The steps before it are done, the ones after it are not, and the engine takes the next `RUN`.
- **Shapes are worked out without overflow.** Parameters are 32 bits each, so `rows × columns × 4` can be more than 32 bits hold, and a step whose lengths only match what is left is refused.
- **Nor does an address wrap.** A list or a tensor that goes on past the end of the 32-bit address map is refused there, and does not go on at its start.
- **An operand may be anywhere that is a multiple of 4**, and of nothing more: a tensor can be a part of another. A list starts at a multiple of 16.
- **A result may take the place of an operand**: `ADD`'s of either one it is as long as, `RELU`'s of its operand, and `SCATTER`'s of its matrix. 🎓 Programs add to their activations and keep a cache in place. An engine need not allow it of any other step.
- **A write that means nothing is refused on the bus**: a command there is not, a `RUN` while `BUSY`, a register that is only read. A debugger reads the registers and cannot write them.
- **`WAIT` compares numbers that are never negative.** How often it looks at its word is the engine's own.
- **While it has a list the engine shows that it is alive.** `PROGRESS` has the step it is at and a **beat**, a number that is there only to change. One of the two changes at least every 10 ms, whether a step works or waits, and a beat takes at least 200 ms to come round to where it was. 🎓 A run may wait for another card for ever, and a long multiplication may take a real core seconds, so no clock tells either from an engine that hangs. A sign of life does.
- **An engine looks for an `ABORT` as often**: a wait ends at once, and a list of short steps before its next one. A step that is stopped in the middle may have written a part of its result.
- **The CPU can reset the engine and nothing else**, with `RESET`: the engine is held in reset from a write of 1 to a write of 0, which may follow at once. Meanwhile every other register reads as at power-on, and a write to one is refused. The register is no part of what it resets. 🎓 On a chip it is a bit in the block that holds the reset lines, so an engine whose own logic is stuck cannot fail to obey it.
- **Nothing of a list is begun once a reset has come**: no step, no write to the card's memory, and no access to another card. ⚠️ An access to another card that was asked for before the reset cannot be called back. It arrives, whole, perhaps after the engine has been let go, and what it brings back is dropped. A new list waits for it. The card's other engines get their turn at the port as they would have.
- **An engine that has crashed, and still can, says so**: its list ends with `ERROR`, with the `FAULT` `TRAPPED`, and it refuses a `RUN` until it is reset. 🎓 That is a processor's last resort, and most of what goes wrong in one ends there. An engine that cannot say it has crashed is found out by its beat.
- **After a reset the engine takes a `RUN`**, whatever it was doing before. One written while the card's `reset` line is still high is not lost: its list is carried out once the reset is over, if not before.
- **With no scale-up port, a step for another card is refused** as `OUTSIDE_WINDOW`. An engine that cannot reach other cards yet does the same, and never takes the address for one of its own memory's.
- **What an operation only moves or compares is exact**, to the last bit. A float it works out is within the engine's **tolerance** of numpy's: a share, which the engine states, of the largest number in the step's answer. The stand-in's is 0. 🎓 Floats added in another order round differently, and a vector unit adds in an order of its own.
- **`ATTENTION` answers for a head the same whatever heads are beside it**, to the last bit, on every engine: a model whose heads are split across cards rests on it.

How long a list takes is no part of it.

🚧 The DSP engine has no `RESET` yet, and an access to it is refused on the bus. Nor does it ever say `TRAPPED`.

### Each operation's shapes

An operand is a row of 32-bit numbers: `f32` is a float, `i32` an integer with a sign, `any` 32 bits that the operation never looks into. The table says how many of them each operand has, and the result. A step is refused if it has another number of operands, if one of them is another length, if `RESULT_LENGTH` is not the result's, or for what the last column says. [What each one works out](#what-socpuppettensor_operations-has) is above.

| Number | Name | Parameters | Operands | Result | Answer | Refused too |
|---|---|---|---|---|---|---|
| 1 | `MATMUL` | `m, k, n` | `m × k` f32; `k × n` f32 | `m × n` f32 | tolerance | |
| 2 | `ADD` | `rows, columns` | `rows × columns` f32; as many, or `columns`, f32 | `rows × columns` f32 | tolerance | |
| 3 | `RELU` | none | any number of f32 | as many f32 | tolerance | |
| 4 | `COPY` | none | any number of bytes | the same bytes | exact | |
| 5 | `GATHER` | `rows, columns` | `rows × columns` any; `picked` i32, any number | `picked × columns` any | exact | an index below 0, or not below `rows` |
| 6 | `RMS_NORM` | `rows, columns` | `rows × columns` f32; `columns` f32 | `rows × columns` f32 | tolerance | |
| 7 | `ATTENTION` | `positions, heads, size` | three of `positions × heads × size` f32 | as many as one f32 | tolerance | more than 8192 positions: a head's scores, `positions × positions` f32, are a tensor too, and no longer than the longest |
| 8 | `MULTIPLY` | `rows, columns` | as `ADD` | `rows × columns` f32 | tolerance | |
| 9 | `LINEAR` | `m, k, n` | `m × k` f32; `n × k` f32 | `m × n` f32 | tolerance | |
| 10 | `BATCH_MATMUL` | `batch, m, k, n` | `batch × m × k` f32; `batch × k × n` f32 | `batch × m × n` f32 | tolerance | |
| 11 | `UNARY` | `function` | any number of f32 | as many f32 | tolerance | a function not 1 to 3 |
| 12 | `MEAN` | `rows, columns` | `rows × columns` f32 | `rows` f32 | tolerance | |
| 13 | `SOFTMAX` | `rows, columns` | `rows × columns` f32 | `rows × columns` f32 | tolerance | |
| 14 | `REARRANGE` | `dimensions` | any number of any; `1 + 2 × dimensions` i32 | the sizes multiplied, any | exact | more than 8 dimensions, a start or a stride below 0, a size below 1, a number past the operand's end |
| 15 | `CONCATENATE` | `rows, first, second` | `rows × first` any; `rows × second` any | `rows × (first + second)` any | exact | |
| 16 | `INTEGER` | `count, kind` | `count` i32; `count`, or 1, i32 | `count` i32, which wrap at 32 bits | exact | a kind not 1 to 7 |
| 17 | `SELECT` | `rows, columns` | `rows × columns`, or `rows`, i32; then two of `rows × columns`, or 1, any | `rows × columns` any | exact | |
| 18 | `SCATTER` | `rows, columns` | `rows × columns` any; `put × columns` any; `put` i32, any number | `rows × columns` any | exact | an index below 0, or not below `rows` |
| 19 | `CACHED_ATTENTION` | `positions, heads, size` | `heads × size` f32; `positions × 2 × heads × size` f32; 1 i32 | `heads × size` f32 | tolerance | a position below 0, or not below `positions` |

A shape with nothing in it, a matrix of no rows say, may be carried out or refused. Either way the list ends and the registers say how, however many rows of nothing the parameters say. 🎭 The stand-in carries each out, as numpy would: the answer has nothing in it, or is zeros where a `MATMUL` has nothing between its two matrices. It refuses a `MEAN` of no columns, since there is no mean of no numbers.

### Putting another engine under it

An engine is an entry in `ENGINES`, in `tests/python/tensor_engines.py`, and no test is edited:

```python
EngineUnderContract(
    name="the spam engine",
    add=add_the_engine,        # adds it to a platform; what it returns has its ports
    load=load_its_firmware,    # once the platform is built
    operations=frozenset({COPY, ADD, MATMUL}),
    has=frozenset({WAIT}),     # of what EVERYTHING there names
    tolerance=1e-5,
    patience=sp.ms(50),        # how much simulated time a list may take
    missing=why_it_is_not_here,  # for an engine this build may not have
)
```

The [DSP engine](dsp-engine.md)'s is there to copy from. What the engine does not have yet it leaves out of `operations` and `has`, and each test that wants it is skipped with a reason that names it. What is the stand-in's alone, its table of Python operations and the operands it lends them, is in `tests/python/test_tensor_engine_stand_in.py` and `tests/python/test_tensor_operations.py`.

## What it leaves out

- **A sign of life in its arithmetic.** 🎭 Only a step that waits has a beat here, a new one each millisecond. A step that works is over at the instant it begins, so nobody can look at it meanwhile. ⚠️ The exception is a step whose tensors are on another card, across a link that takes time: the beat stands still while such an access is under way.
- **Time.** A list is carried out in no simulated time at all, however big its tensors, but for the time a `WAIT` waits. 🚧 A timing model comes later.
- **Its own memory.** A real NPU has on-chip SRAM it fills and drains with DMA of its own, and tiles a big matrix to fit. This one reads its operands straight from the card's memory, whole.
- **Data types.** The engine knows bytes; what they mean is the operation's. The standard operations know 32-bit floats, and 32-bit integers where one takes indices or works on whole numbers (`GATHER`, `REARRANGE`, `INTEGER`, `SELECT`, `SCATTER`, `CACHED_ATTENTION`'s position).
- **More than one list at a time.** A `RUN` is refused while a list is being carried out; only an `ABORT` is taken then.
- **A debugger's hands.** A debugger can read the registers and cannot write them.
- **Atomics from the card's CPU.** The engine's atomics are atomic against each other's, here and across the link, but the card's CPU reads and writes its memory as it likes: a word that peers add to is the engine's to touch.

## Under the hood

- `src/socpuppet/core/tensor_engine_logic.h` is the registers and the list, with no simulator in it, and `src/socpuppet/core/tensor_operations.h` the interface its operations are reached through.
- `src/socpuppet/models/tensor_engine.h` is the SystemC wrapper, a [command device](command-device.md) like the DMA engine.
- `src/socpuppet/bindings/python_tensor_operations.h` is the table of Python callables, each called through the executor that runs Python for the simulation.
- `tests/cpp/unit/tensor_engine_logic_test.cpp` says what the logic does, one behaviour each, and `tests/python/test_tensor_engine_stand_in.py` what is the Python table's.
- `python/socpuppet/zephyr_module/drivers/accelerator/tensor_engine.c` is Zephyr's driver, with its one function in `<socpuppet/drivers/tensor_engine.h>`.
