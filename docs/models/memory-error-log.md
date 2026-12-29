# 🎭 Memory error log

`sp.MemoryErrorLog()` · C++ `socpuppet::MemoryErrorLog` · registry name `memory_error_log`

## What it stands for

The part of a memory that knows when its own bytes have gone bad. It is a stand-in, a simplified model: it has the log a CPU reads, and 🧵 Python says what goes in it.

🎓 A memory chip loses a bit now and then: a cell leaks, or a particle from outside goes through it. So a memory that matters keeps a few bits more beside each word than the word needs, an **error-correcting code** (ECC), worked out from the word as it is written and checked as it is read. With the usual code one bad bit can be found and put right, and two can be found and not put right. The controller in front of the memory writes down where it was, and the CPU's software reads that. Many controllers do not wait for somebody to read the bad word, either: a **scrubber** reads all of the memory in the background, over and over, to find a single bad bit while it is still single.

## What it does

```python
errors = card.add("memory_errors", sp.MemoryErrorLog(memory_size=16 << 20))
bus.map(errors.cpu, base=0x1006_0000)
platform.connect(errors.irq, plic.source6)

platform.build()
platform.run(sp.us(5))
errors.inject(0x1234, corrected=False)      # 5 µs in, the memory has a bad word
platform.run(sp.us(5))
```

| Port | What it is |
|---|---|
| `cpu` | The register block, 32 bytes. |
| `irq` | High while the log has something to tell the CPU that the CPU asked to be told. Firmware that polls can leave it unconnected. |
| `reset` | As it rises the log is as at power-on: empty, and its counts at zero. Left unconnected, it never rises. |

- **`inject(address, corrected=...)`** is an error found now, `address` bytes from the memory's start: put right, or not. *Now* is the simulated time the platform is at: between two runs, or inside one, if a script of the platform's calls it. An address outside the memory is refused with a `ValueError`.
- **The log is a queue of eight.** `KIND` and `ADDRESS` are the oldest error's, and a one written to `TAKE` moves on to the next.
- **A full log loses where an error was, and not that it was.** It is counted in `LOST_CORRECTED` or `LOST_UNCORRECTED`, and `STATUS.LOST` says there is something new in those.

💡 A loop that misses nothing: while `STATUS.PENDING` is set, read `KIND` and `ADDRESS` and write `TAKE`. Then, if `STATUS.LOST` is set, write its one back first, and read the two counts after.

### The registers

<!-- regs:memory_error_log start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `STATUS` | read, write | What there is for the CPU to see to. Bit 0 `PENDING` (read only): The log has an error in it: `KIND` and `ADDRESS` say which. Bit 1 `LOST` (write one to clear): Errors were found while the log was full, and are nowhere but in `LOST_CORRECTED` and `LOST_UNCORRECTED`. Write the one back first, and then read those. |
| `0x04` | `INTERRUPT_ENABLE` | read, write | Which bits of `STATUS` raise `irq` while they are set. Bit 0 `PENDING`. Bit 1 `LOST`. |
| `0x08` | `KIND` | read | What the oldest error in the log is. 0 `NONE`: The log is empty. 1 `CORRECTED`: The memory put the error right: the bytes there are good. 2 `UNCORRECTED`: It could not: what the bytes there were is lost. |
| `0x0C` | `ADDRESS` | read | Where in the memory it is, in bytes from the memory's start. Zero while the log is empty. |
| `0x10` | `TAKE` | write | Takes the oldest error out of the log. Reads as zero. Bit 0 `OLDEST`: Write a one once `KIND` and `ADDRESS` have been read: they are then the next error's. |
| `0x14` | `LOST_CORRECTED` | read | How many corrected errors were found while the log was full, since power-on or a reset. |
| `0x18` | `LOST_UNCORRECTED` | read | How many errors that were not corrected were found while the log was full, since power-on or a reset. Where they are is not known. |

<!-- regs:memory_error_log end -->

## What it leaves out

- **The damage.** The bytes in the memory are as they were, and a read of a bad word gives the good one. ⚠️ So software that goes on regardless is not caught by a wrong answer here, as it might be on a real card: a test looks at what the software says of the error.
- **The reading.** An error is found the moment it is injected, as if the scrubber had just come by, and not when somebody reads the word. The log is beside the memory and not in the way to it, which is why it costs a run nothing.
- **The code.** No bits are kept and none are checked: whether an error can be put right is for whoever injects it to say.
- **Which chip.** A real log says which rank, bank, row and column too, so that a technician knows which part to change. Here an address is all there is.

## In a devicetree

```dts
card_memory_errors: memory-error-log@10060000 {
	compatible = "socpuppet,memory-error-log";
	reg = <0x0 0x10060000 0x0 0x20>;
	interrupts-extended = <&card_plic 6 1>;
};
```

⚠️ The Zephyr board `socpuppet_accelerator` has this node, and a card has the log only if it reports its errors. One image runs on both kinds of card, so nothing touches these registers before the firmware has read in the frontend's `CONTROL.ERRORS` that they are there.

Zephyr reads it with a driver of socpuppet's own, `<socpuppet/drivers/memory_error_log.h>`. It takes the errors out of the log, says how many were lost since it was last asked, and calls the firmware back, once, when there is something to take. The card's firmware uses it: [what the firmware has to do](card-errors.md#what-the-firmware-has-to-do).

## Under the hood

- `src/socpuppet/core/memory_error_log_logic.h` is the registers and the queue, with no simulator in it, and `tests/cpp/unit/memory_error_log_logic_test.cpp` says what they do, one behaviour each.
- `src/socpuppet/models/memory_error_log.h` is the SystemC wrapper, and `tests/python/test_memory_error_log.py` has a script read the log as a CPU would.
- 💡 It is ours because no open model to borrow was found. RISC-V has a published interface for error records, RERI, with far more in it than this, and no open model of it turned up; this block does not follow it.
- An accelerator card described with `errors=True` has one beside its memory: [the card's errors](card-errors.md) says what its firmware makes of what it reads.
