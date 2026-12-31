# Bus isolator

`sp.BusIsolator()` · C++ `socpuppet::BusIsolator` · registry name `bus_isolator`

A gate between a CPU and its bus that shuts while the CPU is being reset, so that nothing the CPU was still doing lands in a block that has just been reset.

## What it stands for

🎓 A chip is seldom reset all at once. A part of it is, while the rest runs on, and a transfer may be crossing the edge between the two at that moment. So designers put **isolation** there: logic that cuts the part off before its reset, answers for whoever is gone, and lets nothing half-finished through. AXI interconnects have blocks for it, under names such as isolator, decoupler or reset shim.

## What it does

```python
isolator = card.add("isolator", sp.BusIsolator())
platform.connect(cpu.socket, isolator.target)
platform.connect(isolator.initiator, bus.target)
platform.connect(frontend.card_reset, isolator.isolate)
```

- **While `isolate` is high, no access gets through.** A write is lost and a read is all zeros. Neither is an error, which a CPU would take a trap for: whoever asked is on its way out and will never use the answer.
- **While it is low, every access passes**, unchanged and in no simulated time. Left unconnected, `isolate` stays low.
- **A debugger looks through it at any time.** `peek` and `poke` pass, whatever the line says.

💡 **Why a simulation needs it too.** One reset goes to many blocks, and its lines do not all rise in the same delta cycle, SystemC's smallest step, in which no time passes: the way to a CPU is through its [system controller](system-controller.md), which takes one more. A CPU that is let run on just then could write to an engine that had been reset already. An [accelerator card](accelerator-card.md#a-reset) has an isolator for that.

## What it leaves out

- **Memory that the CPU reaches directly.** A CPU model is given a pointer to a memory's bytes (direct memory access, DMI) and from then on does not go over the bus for them, so those reads and writes do not pass here. A card's memory keeps what is in it through a reset anyway.
- **Transfers in flight.** An access here is one call, so there is never half of one to finish or to wait for.

## The tests

`tests/cpp/platform/bus_isolator_test.cpp` has the gate by itself, and `tests/python/test_accelerator_reset_while_busy.py` a card that is reset while its CPU does nothing but write.
