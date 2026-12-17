# The blade spike: how a transaction crosses between two processes, and what carries it

This is the report of a time-boxed spike for milestone M40 in [roadmap.md](../roadmap.md#the-blade-phase-10). It ends with a recommendation and a stop: the decision is recorded at the end when it is made. The spike's code is in [spikes/blade](../../spikes/blade/README.md), behind the `spike` preset, and what its runs printed is in `spikes/blade/results/`.

**In one paragraph.** 🧦 Build the process bridge ourselves, on a local socket with shared memory for RAM, read by the thread that waits so that a process is one thread; give it SIL Kit as a second wire from the start, for a blade across machines; and place the SoCs onto the cores the user gives. The crossing works with three calls SystemC 3.0 already has, on both of socpuppet's CPU models (DBT-RISE's and QBox's): a CPU waiting for a reply from another process stops its clock and lets its kernel go on answering the other side, so two processes calling each other at once never deadlock, and a transaction takes no simulated time, as in one kernel. On a quiet machine a crossing costs 4.3 µs between processes of one thread, against under a microsecond in one kernel and 17 µs over SIL Kit; 1 MiB there and back costs 0.20 ms through the bridge and 0.04 ms through shared memory, against 1.2 ms over SIL Kit; in step, the bridge's own marks cost 13 µs a step, and every crossing happens at the same simulated moment with the same data in every run. **A process for each SoC pays**, and well: with about 50 µs of a CPU's work between crossings, 2, 4 and 8 processes are 1.3, 2.4 and 4.9 times faster than one kernel, and with half a millisecond or more, eight processes finish within 13 to 31 per cent of one SoC running alone. **SIL Kit keeps up where crossings are rare**: from half a millisecond of work it is within 10 per cent of the socket, and it is slower where they are frequent (1.4 times for eight SoCs at 50 µs, three times when the CPUs do nothing but cross). **With fewer cores than SoCs, grouping SoCs in a process wins**: on 2 cores, eight SoCs in two processes of four were level with eight processes left to the system's scheduler when the CPUs mostly computed, and 3.7 to 17 times faster when they crossed often. **Across two machines** on a slow local network, a crossing costs the network's round trip (1.9 ms) and 1 MiB its throughput, so a ring of eight split between them beat one kernel only with about 5 ms of work between crossings; in step the crossings were the same as on one machine. The surprise was the machine: with a background job at the lowest priority on every core, a sleeping thread took about a millisecond to wake, and the same pair took 32 s instead of 0.24 s. QBox's `PassRPC` stands without QEMU but not without QBox's own SystemC, and has no notion of in step.

**Two rounds, one report.** The spike ran twice. The first round built the bridge and timed it on the socket; the maintainer then asked for two more things before deciding. First, a whole comparison with SIL Kit, since a blade is expected to span machines: its rings beside the socket's, its own time synchronization driving each kernel, TCP only as between machines, the cores a process needs with it, and a second machine. Second, **placement onto a budget of cores**: the user says how many cores a blade may use, and SoCs beyond that share a process and its one kernel, so that one kernel and a process each are the two ends of one scale; for that a process must need one core, so the spike now has a process of one thread, whose waiting thread reads the wire itself. Where the second round measured what the first had, its figure is the one given here; [the machine and the method](#the-machine-and-the-method) says how the two differ. A blade across [two machines](#two-machines) was built and timed too.

## The question

🎓 A **blade** is one server of an AI rack: a host CPU and several AI accelerators, each an SoC of its own, the host reaching each over PCIe and the accelerators reaching each other over a scale-up link. SystemC runs one process at a time, so nine CPUs in one kernel take turns on one core of the machine. The plan ([decisions.md](decisions.md#2026-12-17)) gives each SoC a process of its own, with its own kernel and its own core, joined by a **process bridge**: a pair of modules, one in each process, that carry a transaction (in TLM, transaction-level modelling, a read or a write with its data made as one call, `b_transport`) from one kernel to the other and its answer back. The bridge is **free-running** by default, each process running as fast as it can, and **in step** by a switch, each process running a step of simulated time and waiting for its neighbours before the next, so that a run repeats.

The spike was asked ten questions: how the crossing works without a deadlock and how an idle kernel waits for the outside; free-running, prototyped; in step, timed, and the earlier SIL Kit figures explained; whether a process for each SoC pays; SIL Kit, QBox's `PassRPC` and sockets of our own compared; bulk data and shared memory; shipping; Python's side; debugging; and what M42 should then be.

## The machine and the method

Every figure here but [two machines](#two-machines)' is from one machine (a **hart** below is one CPU core, the RISC-V word): a desktop with an Intel Core Ultra 9 285K, 24 cores with one thread each, 8 **performance cores** (P) at up to 5.7 GHz numbered 0 to 7 and 16 **efficient cores** (E) at 4.7 GHz numbered 8 to 23; Linux 7.0, GCC 15, socpuppet's `spike` preset (a release build with debug information), DBT-RISE's interpreter as the hart unless QBox's is named. DBT-RISE's interpreter runs about 37 million instructions a second here on a P-core and 28 million on an E-core, and its hart takes 100 ns of simulated time an instruction, so the boards' 100 µs quantum (the time a hart runs before it gives the kernel back) is 1,000 instructions, about 27 µs on the wall.

**The figures are from a quiet machine.** A volunteer-computing client normally runs on this machine at the lowest priority (nice 19, and the idle scheduling class) on about twenty of the 24 cores. The spike's first measurements were taken beside it; the maintainer then suspended it, and every figure in this report but the ones in [what a busy machine does](#what-a-busy-machine-does) was measured again with its processes stopped. `results/conditions.jsonl` records the client's state and the load average before and after each run: stopped throughout. Those busy results are kept in `results/loaded/`, and are used only where they teach what a busy machine does to a blade. `spikes/blade/run-quiet.sh` repeats the figures that matter most in about three minutes, for a machine that is quiet another day.

**The second round** is `spikes/blade/run-compare.sh`: every scene of its own three times, appending to `results/compare-*.jsonl`, and `spikes/blade/compare.py` prints its tables. It ran in 186 s with nothing failed, and recorded the machine's condition before and after in `results/compare-conditions.jsonl`: the client's processes stopped throughout, and the machine 0.47 cores busy over a second before and 0.78 after.

**Where the threads ran, and how the rounds differ.** In the second round's rings each process's kernel thread is on a performance core of its own (process *i* on core *i*) and its other threads, if any, on efficient cores from core 8; one kernel and one SoC alone run on core 0; and at `every` 100,000 a ring runs 100 rounds, not 500. In the first round the later processes' kernels were on efficient cores. So where both rounds measured a scene (the pays table, the rings in step and 1 MiB through the bridge), the second round's figure is the one given here, and the first round's are kept in `results/first-round/`; the pair and the ways to wait are the first round's, measured quiet and not repeated.

A **scene** is one run of `spikes/blade/run.py`: one or more `blade_spike` processes, each printing one line of JSON. Unless a row says otherwise, a figure is the median of three runs of `spikes/blade/run.sh`; the three were within a few per cent of each other unless a row says so. **Pinned** means each process was held to cores of its own with `taskset`, process *i* to the *i*th group of cores; with **a thread a core** (`--pin-threads`), each thread of the process was also held to one core of its group, the kernel's the first. The traffic is one of four masters: `cpu`, a RISC-V program that writes a word to the other SoC's RAM and reads it back, `rounds` times, with `every` turns of a two-instruction countdown loop of work between; `busy`, a CPU that only computes; `hammer`, a scripted master doing what `cpu` does from a SystemC thread; and `bulk`, 1 MiB written and read back.

## What was tried

Everything is in `spikes/blade/`, about 4,500 lines with the scripts.

- 🧪 **The bridge**, `bridge.h`. A `BridgeEnd` has a target socket for transactions from its own process, which it sends across a wire, and an initiator socket for transactions from the other, which it makes on its own bus from an `SC_THREAD` (`Serve`). A **wire** carries messages in order: a request, a reply, a mark that ends a step, a goodbye. Two wires were built: a local domain socket of our own (`socket_wire.h`, a reading thread each end), and SIL Kit's publish and subscribe (`silkit/silkit_wire.h`). Each process reports where a crossing's time went: waiting for its own replies, its requests queued before they were answered, replies waiting to be taken, a doorbell waiting for the kernel's update phase, and how often the system took a core from one of its threads.
- 🧪 **Two ways to wait for a reply.** *In the kernel*: the waiting thread calls `sc_suspend_all()`, so that the clock stands still, and `sc_core::wait()`s on an event the reply notifies, while the kernel goes on serving the far end's requests. *On the stack*: the thread does not give the kernel back; it spins, and answers the far end's requests itself, inline, while it waits.
- 🧪 **Two pacings**, `pacing.h`: `RunFree`, socpuppet's pump ([pump.py](../../python/socpuppet/pump.py)) in C++, and `RunInStep`.
- 🧪 **Shared memory**, `shared_memory.h`: a RAM in POSIX shared memory that the far process maps, and DMI (direct memory interface, a pointer straight into the memory) to it from the bridge.
- 🧪 **SIL Kit on its own**, `silkit/`: 5.0.9 built from source, its steps timed with 2 to 17 participants and its round trips by size, in seven configurations.
- 🧪 **`PassRPC` on its own**: QBox at the commit socpuppet pins, with socpuppet's patches, configured with `WITHOUT_QEMU`, and its own test run.
- 🧪 **A process of one thread** (second round): the socket wire with no reading thread, read by the thread that waits (`--reading none`).
- 🧪 **SoCs grouped in a process** (second round): `socs=N` holds N SoCs in one kernel, joined there, with bridges only to other processes; `run.py --processes`, `--groups` and `--budget` place a ring onto a budget of cores.
- 🧪 **SIL Kit's own time synchronization** driving each kernel (second round), `silkit/silkit_pacing.h`, and SIL Kit with TCP only.
- 🧪 **The floor**, `wire_bench.cpp`, a round trip between two processes with nothing but a socket or shared memory between them, and `wake_bench.cpp`, how long a sleeping thread takes to wake.

## Answers

| # | Question | Answer | How |
|---|---|---|---|
| 1 | The mechanism | ✅ Answered. A reply wakes the kernel by `async_request_update()`; the waiting thread holds the clock with `sc_suspend_all()` and `wait()`s while the kernel serves the far end; a kernel whose only thread is waiting stays in `sc_start` by `async_attach_suspending()`, and an idle one waits on the wall outside it, as the pump does. Both directions at once: 10,000 rounds each way, no deadlock, on DBT-RISE and on QBox, where waiting inside `b_transport` works | measured |
| 2 | Free-running | ✅ Answered, on two harts, a pair and rings of 4 and 8. ❌ The stretch goal (the disk test across) was not reached. Firmware sees a crossing take no time, and its neighbour's clock anywhere | measured |
| 3 | In step | ✅ Answered: 13 µs a step for two, at all three lengths; every crossing repeats, at the same moment with the same data, with the bridge's own marks and with SIL Kit's steps. SIL Kit's earlier figures reproduced on the busy machine and refuted on the quiet one: they were the background job's | measured |
| 4 | Does it pay? | ✅ Answered for 2, 4 and 8: yes from about 50 µs of work between crossings, and close to the ideal from half a millisecond. ⚠️ Not on a busy machine | measured |
| 5 | The candidates | Partly. Sockets and SIL Kit built, run and timed as the bridge's wire; `PassRPC` built and its own test run without QEMU, not timed; macOS read, not run. Fates below | measured, read |
| 6 | Bulk data | ✅ Answered: 0.04 ms for 1 MiB there and back through shared memory. ❌ socpuppet's `Memory` cannot be shared today | measured, read |
| 7 | Shipping | ✅ The socket and shared memory go in the wheel; SIL Kit would be an option like libslirp; `PassRPC` never | read, measured in part |
| 8 | Python's side | Partly: a design, below | designed, not built |
| 9 | Debugging | Partly: a design, below; a stop spreads along the crossings | read, not run |
| 10 | The recommendation | [below](#recommendation) | |
| 11 | SIL Kit, the whole comparison | ✅ Answered: level with the socket from half a millisecond of work, up to three times slower where the CPUs only cross; in step, two of its steps a crossing; TCP only costs a fifth to a half more where crossings are frequent or large, and nothing where they are rare; a process needs a second core when its kernel's thread spins | measured |
| 12 | Placement on a budget of cores | ✅ Answered: a process of one thread is never more than 11 per cent slower than one of three, and up to 2.7 times faster with eight SoCs; grouping SoCs in a process never lost to leaving them to the scheduler, and won 1.9 to 17 times on 2 and 4 cores where crossings are frequent; how to choose a placement designed | measured, designed |
| 13 | Two machines | ✅ Answered, over SIL Kit on one 100 Mb/s local network: a crossing costs the network's round trip, bulk its throughput, a step half a round trip to one; a ring split across beat one kernel only at the most work; in step, the same crossings as on one machine | measured |

## The mechanism, in pictures

```mermaid
sequenceDiagram
    participant CPU as A: CPU's thread
    participant KA as A: kernel
    participant WA as A: wire's thread
    participant WB as B: wire's thread
    participant KB as B: kernel and Serve
    CPU->>WA: b_transport: send the request
    Note over CPU,KA: sc_suspend_all(), then wait(arrived):<br/>the clock stands still, the kernel keeps serving
    WA-->>WB: socket
    WB->>KB: queue it, async_request_update()
    KB->>KB: Serve: b_transport on B's bus
    KB-->>WA: reply
    WA->>KA: async_request_update() wakes the kernel
    KA->>CPU: arrived: take the reply, sc_unsuspend_all()
```

🎓 Three pieces of SystemC 3.0 make it work, all in the standard:

- **`async_request_update()`** is the one call another thread may make into a kernel. The wire's thread queues the message and asks for an update; in its next update phase the kernel notifies the event the waiting thread sleeps on. The spike's `Doorbell` is a primitive channel that does only that.
- **`async_attach_suspending()`**: a kernel with nothing left to do ends `sc_start`, unless a channel is attached as suspending, and then it sleeps on a semaphore until an update is asked for. The bridge attaches while a thread waits for a reply, and detaches after.
- **`sc_suspend_all()`** stops the clock from moving while a reply is awaited, and delta cycles still run, so the kernel serves the far end's requests and anything else at the same moment. Without it, a CPU waiting for a reply would let the rest of its SoC run on in simulated time; with it, a crossing takes no simulated time, as a call in one kernel takes none.

⚠️ `sc_suspend_all()` stops the clock for the whole process: a second hart in the same process stands still while the first waits for a reply. With one hart a process, as the blade plans, that is what one kernel does too (a hart's `b_transport` holds the others there as well).

**No deadlock when both call at once.** In the pair scenes a CPU in A and a scripted master in B each cross to the other's RAM 10,000 times, both at once. Waiting in the kernel, a request that arrives while the process's own thread waits is answered by `Serve`, an `SC_THREAD` of the bridge, in a delta cycle, and nothing is answered inline. Waiting on the stack, the waiting thread answers it itself: in one run 19,118 of B's 20,000 answers were made inline. In a ring of four, a CPU waiting on the stack has to answer the requests that come in by *any* of its process's wires, since the request that holds up its own reply comes in by the other one; the spike's first ring hung for exactly that reason until the waiting thread served every bridge end of the process.

**A far end that is computing** answers when its hart next gives the kernel back, at the end of its quantum: on the quiet machine a request to a process whose hart only computes waited 15 µs on average there and 25 µs at most, against a quantum of 27 µs on the wall, and the whole crossing cost 18 µs (`results/busy-far-end.jsonl`, three runs). ⚠️ When the crossings are milliseconds apart and the wire's threads sleep between them, each wakes on an idle core: the same crossing then cost 200 µs, where back-to-back crossings with the same sleeping threads cost 23 µs.

**How an idle kernel waits for the outside.** As the pump does: while a CPU works, the kernel runs a millisecond of simulated time at a go; when nothing is due within two quanta, the loop waits on the wall (a condition variable every wire's thread rings) for a request, the next due event or 10 ms, then runs the kernel for as long as it waited. ⚠️ So an idle process's clock follows the wall, and a busy one's runs at its CPU's speed.

**On QBox's hart.** QBox runs QEMU's CPU in a coroutine and its `b_transport` reaches SystemC through `run_on_sysc`, whose comment allows "side-effects in SystemC (e.g. calling wait)". The spike waited in the kernel from there, and it works: QBox's pair ran 10,000 rounds each way in 0.23 s pinned, waiting in the kernel, against DBT-RISE's 0.21 s, and in 0.087 s waiting on the stack against 0.078 s. The warning in [models/qbox-cpu.md](../models/qbox-cpu.md) is about a block of ours that waits while QEMU holds its lock, which `run_on_sysc` has let go by the time a bridge is reached.

## The pair, free-running

🧪 A CPU in one process and a scripted master in the other, each crossing to the other's RAM 10,000 times there and back (20,000 crossings a process, both at once):

| How it waits | Wall | A crossing | Notes |
|---|---|---|---|
| One kernel, no bridge | 0.016 s | under 1 µs | The reference |
| In the kernel, wire threads asleep, not pinned | 0.24 s | 12 µs | |
| The same, one core a process | 0.21 s | 11 µs | The kernel's thread and the wire's take turns at one core: 9,000 preemptions a run |
| In the kernel, spinning 200 µs before sleeping, two cores a process | 0.11 s | 5.5 µs | |
| **On the stack, spinning, a thread a core** | **0.078 s** | **3.9 µs** | Nothing sleeps |
| 🧵 **One thread a process**, on the stack, reading the wire, one core a process | **0.087 s** | **4.3 µs** | Second round. As fast as nothing sleeping, on a third of the cores |
| An idle far end (no master), one core a process | 0.15 s | 7 µs | No slower than a busy one |
| SIL Kit as the wire, in the kernel, not pinned / one core a process / two | 0.35 / 0.32 / 0.33 s | 17 / 16 / 16.5 µs | Second round |
| SIL Kit over TCP only, not pinned | 0.44 s | 22 µs | Second round |
| QBox's hart, one kernel / in the kernel, one core / on the stack | 0.011 / 0.23 / 0.087 s | | |

The wire's own floor, with nothing but a socket between two processes, is 2.3 µs a round trip for 64 bytes asleep and 1.5 µs spinning, and 0.3 µs through shared memory. What a crossing adds to that is hand-overs between threads: the reply comes in on the wire's thread and must reach the CPU's. 🧪 `wake_bench` measures one hand-over: a thread asleep in `read` on an eventfd, woken by a thread on another core. On the quiet machine that took a median of 100 µs between two P-cores (99th percentile 194 µs), 6 µs between two E-cores, and 93 µs left to the scheduler. 💡 Why the P-cores are slower to wake was not traced; it is consistent with an idle P-core going to a deeper idle state (the shallowest that takes long to leave, C2, is listed at 127 µs) than an E-core does. So a thread that sleeps between crossings pays up to a hundred microseconds when it wakes on an idle P-core, and a design that keeps the waiting thread busy, or has it read the wire itself, pays none.

## What was found on the way

- **An idle hart's clock runs away.** In a ring, a process whose CPU had finished and gone to sleep moved its clock on by more than a second while its neighbour, still working, read a millisecond. The pump's rule (a CPU due within two quanta counts as working) apparently reads a DBT-RISE hart asleep in `wfi` as working, so the kernel runs flat out (not traced). This is what firmware sees of time free-running: ⚠️ its neighbour's clock is anywhere, and a timeout across the bridge times this machine.
- **Spinning has to give way.** The first version spun for its reply in the CPU's thread for up to the spin's length, and a ring of four stalled for up to that long at every crossing, since the request the far end needed answered first could not be answered while the thread spun. The spin now ends as soon as any request comes in.
- **Threads that spin need a core each, and they get one only if told.** Held to three cores, a process's three spinning threads were found two to a core and taking turns at it; `--pin-threads` gives each its own. Under load, without it, a ring of four at the most work took 1.3 to 2.8 s, and with it 0.8 to 1.1 s.
- **A message's length was ambiguous.** The first wire put a read's length in the header and then waited for that many bytes of data that a read request does not carry; the pair hung after one crossing. Worth a test in M42's contract suite: a read request carries no data, a read's reply carries it.
- **One SoC alone would not end.** `one_kernel=1` had no window for the program's far address, so the CPU faulted and never finished; one SoC now reaches its own RAM through the window, which is the baseline the payoff table needs.
- **SIL Kit uses domain sockets already.** Its default configuration has `EnableDomainSockets: true` and `TcpNoDelay: true`, so TCP was not the cause of the earlier figures.
- **A process could take itself for idle before it had started** (second round). Before a kernel's first run nothing is known to be due, so `RunFree` took the idle branch and spun for its whole spin before waiting, and the pays scenes' spin was 100 s: two processes doing that at once each waited for the other to send something, and with 50 rounds most runs hung until killed. A process whose neighbour crossed first was rung out of it, so the runs that finished paid at most the delay to their neighbour's first crossing, up to one round's work, at the start. `RunFree` now runs the kernel's start before it looks, and never spins past the next due moment or 10 ms. **What it could have touched in the first round**: the free-running scenes with a long spin, which are the first round's pays table and its pair spinning on the stack. Run again side by side, the first round's code and the fixed code, six times each at the first round's lengths, no run of the old code hung and the times agreed within their spread (a ring of two at `every` 1,000: 31 to 34 ms, against 30 to 34; a pair of 2,000 rounds: 46 to 57 ms, against 44 to 62, on a busier machine); the hang needed runs of about 50 rounds, which only the second round's smoke tests used. So the first round's figures stand as measured, and the second round's were all taken with the fix.
- **A ring over SIL Kit deadlocked in its hello** (second round). Each wire said hello until it had heard both the far end's answer and the far end's own hello; in a ring each process starts its two wires one after the other, so every process waited for its neighbour to start the wire back, all the way round. A wire now needs only its own hello answered. The first round ran SIL Kit only as a pair, where it cannot happen.
- **In step, waiting on the stack never ends** (second round). A request in step is answered at the end of the far end's step, and a CPU spinning on the stack never lets its own step end, so two processes wait for each other for ever; tried, it hung. `blade_spike` and `run.py` now refuse it, and the other combinations that cannot run, before starting, with what to change.
- **The full QBox tree does not build without QEMU.** `WITHOUT_QEMU` fails on `monitor`, which includes a QEMU header; the `PassRPC` targets alone build.

## What a busy machine does

The spike's first measurements ran beside the volunteer client (load average 10 to 28, its processes on about twenty cores at nice 19). Kept in `results/loaded/`, it is what a blade will meet on a desktop doing something else, or on a shared CI runner.

- **A wake took about a millisecond.** The same `wake_bench` took a median of 940 µs between two busy P-cores and 885 µs between two others, with tails at 2 and 3 ms; 230 µs left to the scheduler. A busy core is not idle, so the idle states are not the cause there; the cluster just under 950 µs is consistent with the scheduler's 1 ms tick, a woken thread at normal priority waiting for the tick to take the core from the running background task. That is as far as the evidence goes.
- **A spinning thread lost its core for milliseconds at a time.** Nothing need sleep for a crossing to be slow: in rings where every thread spun, each process counted 1,000 to 4,000 preemptions (the system taking a core from a thread that could still run), and a reply sat for 0.8 to 3.6 ms on average in front of a CPU thread spinning to take it, which a spinning thread on its core would take in microseconds.
- **So nothing paid.** The pair that takes 0.24 s quiet took 32 s unpinned and 0.39 s pinned; eight processes at the most work between crossings were 1.9 times faster than one kernel (`results/loaded/pays-first.jsonl`), where quiet, with the same cores, they were 5.2 times (`results/first-round/`); and the rings' crossings to a computing far end took 2.5 to 5 ms (`results/loaded/busy-machine-crossings.jsonl`) where quiet they take 18 µs. Same binary, same scene: what changed was the machine.
- **SIL Kit suffered the same way.** Two participants with 1 ms of work took 2.3 ms a step, one after the other, and from nine participants up every configuration cost most of a millisecond a step, empty; quiet, 1.0 ms side by side and 17 to 34 µs empty (below).

⚠️ For a blade: a free-running run on a machine with other work on it is slower by a large and unpredictable factor, and pinning helps (32 s became 0.39 s) without curing it. M42's tests must not assert a wall time.

## In step, and SIL Kit's steps

🧪 **The bridge in step.** The pair at three step lengths, 1,000 rounds (4,000 crossings), the median of three: the bridge's own marks (`RunInStep`), one core a process, and SIL Kit's time synchronization driving each kernel ([below](#in-step-kept-by-sil-kits-time-synchronization)), two cores a process:

| Step | The bridge's marks: wall, steps, simulated | SIL Kit's steps: wall, steps, simulated | Repeats? |
|---|---|---|---|
| 100 µs | 26 ms, 2,001 and 2,002, 0.20 s | 47 ms, 4,002, 0.40 s | ✅ |
| 1 ms | 26 ms, 2,001 and 2,002, 2.0 s | 46 ms, 4,002, 4.0 s | ✅ |
| 10 ms | 26 ms, 2,001 and 2,002, 20 s | 46 ms, 4,002 and 4,003, 40 s | ✅ |

In step, a crossing is answered at the end of the step it was sent in, so each crossing costs the CPU up to a step of simulated time, and a program that crosses every few instructions takes a step a crossing: here 2,000 crossings took 2,000 steps with the bridge's marks, and the simulated time is the step's length times that; with SIL Kit's, a crossing takes two steps. ⚠️ So in step changes what firmware measures: a read from the neighbour takes a step. On the wall a step of the bridge's marks cost 13 µs whatever its length, about what a crossing costs free-running, because both are one exchange on the wire.

🧪 **What repeats, and what does not.** Each process keeps a **digest** of its crossings: a checksum (FNV-1a) over the simulated time, address, command and data of every crossing it makes and every one it answers, and of every reply. Twelve runs each of four scenes in step, the pair at 100 µs and 10 ms and a ring of eight with no work and at `every` 10,000, each with the bridge's marks and with SIL Kit's steps (`results/compare-repeats.jsonl`, taken while the machine was busy, which is the harder test):

- ✅ **The same in every run**: each process's digest, and the simulated moment its work ended. Every crossing happened at the same simulated time, to the same address, with the same data, in all twelve runs of every scene, with either way of keeping step.
- **What differed was the count of steps, by one, after the work had ended.** With the bridge's marks it differed between the processes of one run and from run to run: in the pair, 2,001 and 2,002 in one run, 2,002 and 2,001 in the next, both 2,001 in a third. With SIL Kit's, every process of a run took the same count, and the count differed between runs: 4,002 in most, 4,003 in others.
- **Why, by reading the code** (not shown by measurement): a process stops when its work is done and every neighbour has said goodbye, and a goodbye is sent outside the step marks, so whether it has come by the end of the next step is a race on the wall. With SIL Kit's steps the first process stops the whole simulation once it has heard every process say it is done, and the step at which that message arrives depends on the wall too. Firmware sees neither: its last crossing is behind it.

**So both repeat everything firmware sees, and the bridge's own marks repeat as well as SIL Kit's.** The quiet second round's figures predate the digest, and there *repeats* means the simulated moment each process's work ended was the same in all three runs.

🧪 **SIL Kit's steps.** `silkit/steps.py` runs N participants that each do a fixed spin of work a step, logs when each step began and ended on the wall, and from that says how much of the time the participants were in the same step at once (**together**: 1.0 is side by side, 1/N is one after another). Pinned means a core a participant. Each cell is the wall time a step, an empty step / a step with 1 ms of work, and *together* for the 1 ms step; one run of 3,000 to 20,000 steps each, on the quiet machine:

| Configuration | 2 | 3 | 5 | 9 | 17 |
|---|---|---|---|---|---|
| Default, the synchronous handler | 4 / 1004 µs (1.00) | 4 / 1006 (1.00) | 8 / 1093 (0.92) | 28 / 1189 (0.83) | 65 / 1443 (0.59) |
| **The same, pinned** | **4 / 1004 (1.00)** | **4 / 1005 (1.00)** | **7 / 1008 (1.00)** | **17 / 1019 (0.99)** | **34 / 1037 (0.97)** |
| The asynchronous handler | 8 / 1123 (0.94) | 10 / 1285 (0.77) | 13 / 1313 (0.79) | 33 / 1467 (0.60) | 88 / 1559 (0.51) |
| The asynchronous handler, pinned | 7 / 1112 (0.90) | 6 / 1012 (0.99) | 9 / 1016 (0.99) | 22 / 1027 (0.99) | 39 / 1045 (0.98) |
| `TcpQuickAck` on, asynchronous, pinned | 10 / 1121 (0.89) | 10 / 1013 (1.00) | 17 / 1019 (1.00) | 48 / 1053 (0.97) | 100 / 1113 (0.93) |
| Aggregation on, asynchronous, pinned | 7 / 1084 (0.93) | 6 / 1010 (1.00) | 10 / 1013 (1.00) | 23 / 1027 (0.99) | 42 / 1048 (0.97) |
| Aggregation on, synchronous, pinned | 4 / 1004 (1.00) | 4 / 1006 (1.00) | 8 / 1008 (1.00) | 44 / 1574 (0.70) | 170 / 1580 (0.68) |

- ✅ **Quiet, SIL Kit keeps time well.** With its default configuration and a core a participant, an empty step costs 4 µs for two and 34 µs for seventeen, and steps of 1 ms run side by side: 1,037 µs a step for seventeen. Unpinned it is a little worse from five up. Nothing needs configuring; the asynchronous handler, quick acknowledgement and aggregation help nowhere.
- ❌ **The earlier figures were the busy machine's.** The step costs measured before the spike, when the blade was planned (33 µs for two, about 1 ms from five up, which the decision record no longer carries), and this spike's first measurements, in which two participants with 1 ms of work took 2.3 ms a step one after the other, were taken beside the background job; quiet, the same runs give 1.0 ms side by side. The first version of this report explained the turns by SIL Kit's synchronous handler running on its I/O thread; that is withdrawn, since quiet the synchronous handler runs side by side. `results/loaded/silkit-steps.jsonl` keeps the busy figures.
- **Its round trips, free-running**, unpinned: 8.7 µs for 64 bytes (17 µs at the 99th percentile), 49 µs for 64 KiB and 1.3 ms for 1 MiB. Pinned to one core a process, SIL Kit's two threads in each share it, and a round trip took 409 µs, 1 ms at the 90th percentile: a thread waiting for another on its own core can wait up to a scheduler tick.

## Does it pay?

🧪 N CPUs in a ring of N processes, each writing to and reading from its neighbour's RAM 500 times (100 at `every` 100,000) with `every` turns of the countdown loop between, against the same N SoCs in one kernel joined by a stand-in for the bridge, and against **one SoC alone**, the ideal: what each process would take if the others cost it nothing. Free-running, on four wires: **the socket, three threads**, three cores a process, a thread a core, waiting on the stack, nothing asleep; **the socket, one thread**, one core a process, the waiting thread reading the wire ([below](#a-process-of-one-thread)); **SIL Kit**, waiting on the stack, two cores a process, the kernel's and one for SIL Kit's threads; and **SIL Kit over TCP only** ([below](#between-machines-tcp-only-on-this-one)). Every kernel on a performance core of its own. The wall time of the slowest process, from its start to the end of its work, the median of three (`results/compare-pays.jsonl`); ⚠️ marks a cell whose three runs were more than 10 per cent apart:

| `every` | One SoC alone | SoCs | One kernel | Socket, three threads | Socket, one thread | SIL Kit | SIL Kit, TCP only | The fastest against one kernel | The fastest against alone |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 0.2 ms | 2 | 0.6 ms ⚠️ | 6.3 ms ⚠️ | 6.6 ms ⚠️ | 14 ms ⚠️ | 17 ms ⚠️ | 10× slower | |
| | | 4 | 1.2 ms ⚠️ | 11 ms ⚠️ | 6.1 ms ⚠️ | 19 ms | 20 ms | 5× slower | |
| | | 8 | 2.4 ms | 15 ms ⚠️ | 5.6 ms ⚠️ | 17 ms ⚠️ | 24 ms ⚠️ | 2.3× slower | |
| 1,000 | 21 ms | 2 | 43 ms | 33 ms ⚠️ | 36 ms | 39 ms | 41 ms ⚠️ | 1.3× faster | 1.56 |
| | | 4 | 85 ms | 42 ms ⚠️ | 35 ms ⚠️ | 47 ms | 48 ms ⚠️ | 2.4× faster | 1.66 |
| | | 8 | 170 ms | 46 ms | 35 ms ⚠️ | 49 ms | 55 ms | 4.9× faster | 1.67 |
| 10,000 | 212 ms | 2 | 423 ms | 233 ms | 243 ms | 256 ms | 257 ms | 1.8× faster | 1.10 |
| | | 4 | 845 ms | 253 ms | 266 ms | 251 ms | 258 ms | 3.4× faster | 1.19 |
| | | 8 | 1.67 s | 322 ms ⚠️ | 289 ms | 278 ms | 278 ms | 6.0× faster | 1.31 |
| 100,000 | 432 ms | 2 | 846 ms | 435 ms | 444 ms | 443 ms | 440 ms | 1.9× faster | 1.01 |
| | | 4 | 1.67 s | 451 ms | 455 ms | 455 ms | 452 ms | 3.7× faster | 1.05 |
| | | 8 | 3.33 s | 577 ms | 491 ms | 489 ms | 492 ms | 6.8× faster | 1.13 |

🎓 A turn of the countdown loop is two instructions, so a round at `every` = 1,000 is about 2,000 instructions, 50 to 60 µs of the interpreter's work; at 10,000 about half a millisecond; at 100,000 about 5 ms. **A process for each SoC pays from about 50 µs of work between crossings, and from half a millisecond it is close to the ideal**: eight processes finish within 13 to 31 per cent of one SoC alone, and 2, 4 and 8 processes are 1.9, 3.7 and 6.8 times faster than one kernel at 5 ms. With a crossing every few instructions it does not pay: the crossings, 4 to 12 µs each, cost more than the parallelism gives back, and the processes are 2.3 to 10 times slower than one kernel.

**Which wire is fastest depends on how often the CPUs cross.** From half a millisecond of work between crossings the four are within about 10 per cent of each other, but for three threads at eight SoCs, 11 and 17 per cent behind one thread, which is consistent with their 24 threads filling a machine of 24 cores (not traced). Where the CPUs cross often, one thread is the fastest from four SoCs (1.2 to 2.7 times faster than three); at two SoCs three threads are 2 to 11 per cent faster than one, which probably pays for looking at the wire every quantum and for sleeping after 50 µs of spinning (not traced). SIL Kit is compared in [its own section](#does-it-pay-over-sil-kit).

💡 What it means for a blade: an accelerator running its own firmware on a job handed to it by a descriptor works for a long time between crossings, and a process of its own pays; a host polling an accelerator's register in a loop crosses every few instructions, and costs. M43's firmware should wait on an interrupt, not poll across the bridge, and the scale-up link's heavy traffic belongs in shared memory.

## SIL Kit, the whole comparison

🧪 A blade is expected to span machines, and SIL Kit is the candidate for that whatever carries it on one machine, so the second round runs it in every scene the socket was run in, side by side, in the same window, with every kernel on a performance core (`results/compare-pays.jsonl` and `results/compare-silkit.jsonl`, the median of three; `compare.py` prints these tables from them).

### Does it pay, over SIL Kit

The [pays table](#does-it-pay) has SIL Kit's rings beside the socket's. Against the faster of the socket's two ways at each row:

- **From half a millisecond of work between crossings, level**: 0.96 to 1.10 times the socket's time at `every` 10,000, and 1.00 to 1.02 at 100,000. Eight processes over SIL Kit are 6.0 and 6.8 times faster than one kernel there, as over the socket.
- **At about 50 µs, behind by a fifth to two fifths**: 1.19, 1.34 and 1.40 times the socket's time for 2, 4 and 8 SoCs (against three threads alone, 1.06 to 1.19). It still pays: 1.1, 1.8 and 3.5 times faster than one kernel.
- **Where the CPUs only cross, two to three times behind**: 2.2 times for two SoCs and 3.1 for four and eight.

So a crossing over SIL Kit costs more than one over the socket (17 µs against 4.3 µs in the pair), and that shows only where crossings are frequent.

### In step, kept by SIL Kit's time synchronization

🎓 The first round kept time with the spike's own marks (`RunInStep`). Here each process is a SIL Kit participant with a time synchronization service, started together by SIL Kit's system controller, and SIL Kit decides when each may take its next step: when every participant has finished the one before. Its step handler runs on SIL Kit's own thread and the kernel stays on the thread that built it, so the handler is the asynchronous one: it says a step is due, the kernel's thread runs the step and completes it (`silkit/silkit_pacing.h`, `--pace silkit`). A step is: answer the neighbours' requests and hand over their replies from the steps before, run the kernel for the step, mark its end to each neighbour.

**A crossing takes two steps.** The spike's own marks make three exchanges a step (the end of the step, the requests answered, the replies taken), so a request made in a step is answered by its end. SIL Kit makes one, so a request made in step *k* is answered at the start of *k* + 1 and its reply taken at the start of *k* + 2. A run with SIL Kit's steps takes twice the steps of one with ours, and twice the simulated time at the same step length; at half the step length it costs firmware the same. What makes it repeat is that a process takes only what its neighbours sent in steps already finished, which have all come once their marks have, because SIL Kit delivers a participant's messages to another in order and before the step they enable; each process counts a step whose mark had not come (`late_marks`), which should never happen.

The pair at three step lengths is in [the section on step](#in-step-and-sil-kits-steps): 46 ms against the bridge's marks' 26 ms, twice the steps and twice the simulated time. Rings of 2, 4 and 8 in step at 1 ms, at the pays table's amounts of work: the bridge's marks with three threads a process, a thread a core, waiting in the kernel (waiting on the stack cannot run in step, [above](#what-was-found-on-the-way)); SIL Kit's steps with two cores a process; and beside them the fastest free-running time from the [pays table](#does-it-pay). The median of three:

| `every` | SoCs | The bridge's marks | SIL Kit's steps | Free-running, the fastest | Late marks | Repeats? |
|---|---|---|---|---|---|---|
| 0 | 2 / 4 / 8 | 8.0 / 18 / 19 ms | 31 / 43 / 69 ms | 6.3 / 6.1 / 5.6 ms | 0 | ✅ |
| 1,000 | 2 / 4 / 8 | 30 / 33 / 58 ms | 55 / 73 / 91 ms | 33 / 35 / 35 ms | 0 | ✅ |
| 10,000 | 2 / 4 / 8 | 228 / 245 / 336 ms | 261 / 285 / 347 ms | 233 / 251 / 278 ms | 0 | ✅ |
| 100,000 | 2 / 4 / 8 | 442 / 473 / 738 ms | 525 / 640 / 918 ms | 435 / 451 / 489 ms | 0 | ✅ |

- **In step costs little with the bridge's marks**, up to four SoCs: within 5 per cent of the fastest free-running time from 50 µs of work, and below it at `every` 1,000 and 10,000. At eight SoCs it costs a fifth to two thirds more (58 against 35 ms, 738 against 489 ms); each step waits for the slowest of the eight, which would explain it (not traced).
- **SIL Kit's steps cost more**: 1.03 to 1.35 times the bridge's marks' time from half a millisecond of work (918 against 738 ms for eight at 100,000), 1.6 to 2.2 times at 50 µs, and 2.4 to 3.9 times where the CPUs only cross, since each crossing takes two of its steps.
- **No late marks**: in every run, every mark had come before the step that needed it, so SIL Kit did deliver a participant's messages before the step they enable.
- *Repeats* here is the moment each process's work ended, the same in all three runs; the digest, which came after these runs, says more in [what repeats](#in-step-and-sil-kits-steps).

### Between machines: TCP only, on this one

⚠️ SIL Kit between machines talks TCP; on one machine it uses local domain sockets by default. These rows turn them off in each participant's configuration (`Middleware: EnableDomainSockets: false`, `--silkit-tcp`), so that the registry and every pair of participants talk TCP, which was checked by the sockets each process held. **This is TCP on loopback: a floor for a real network, not a measurement of one.** A network adds its own round trip (tens of microseconds on a good one), on every crossing.

| | Domain sockets | TCP only |
|---|---|---|
| The pair, 10,000 rounds, waiting in the kernel, not pinned | 0.35 s, 17 µs a crossing | 0.44 s, 22 µs |
| Rings of 2, 4 and 8 | in the [pays table](#does-it-pay) | in the pays table |
| 1 MiB there and back through the bridge, two cores a process | 1.22 ms ⚠️ | 1.82 ms ⚠️ |

**TCP costs where crossings are frequent or large, and nowhere else**: 27 per cent more a crossing in the pair, half again for 1 MiB (both runs ⚠️ more than 10 per cent apart), 4 to 36 per cent in the rings where the CPUs cross often, and nothing measurable from half a millisecond of work. On loopback TCP is a few microseconds slower than a domain socket; a network will add far more, which is [two machines](#two-machines)' question.

### How many cores a process needs with SIL Kit

A process with SIL Kit as its wire has four threads: the kernel's, SIL Kit's I/O thread (which reads and writes every connection and calls the subscribers' handlers), and two that sleep: socpuppet's logging (spdlog's asynchronous logger) and SIL Kit's watchdog. The first round found a round trip of 409 µs when SIL Kit's two working threads shared a core.

| | One core a process | Two cores a process |
|---|---|---|
| The pair, 10,000 rounds, waiting in the kernel | 317 ms | 330 ms |
| A ring of 8, `every` 1,000, waiting on the stack | 1.57 s ⚠️ | 49 ms |
| A ring of 8, `every` 10,000, waiting on the stack | 1.47 s ⚠️ | 278 ms |

**It depends on whether the kernel's thread spins.** In the pair the CPU waits in the kernel, asleep, so SIL Kit's I/O thread has the core whenever the kernel waits: one core is no slower than two, with 110,000 preemptions a run as the two threads hand the core back and forth. In the ring the CPUs wait on the stack, spinning, and on one core the spinning thread holds the core that SIL Kit's I/O thread needs to deliver the very reply it spins for, until the system takes the core away: 32 and 5 times slower. ⚠️ So a SIL Kit process needs a second core when its kernel's thread spins, and lives on one when it waits in the kernel, at the cost of a wake-up a crossing; a ring on one core waiting in the kernel was not measured. With SIL Kit a budget of K cores holds K / 2 processes that spin, or K that sleep to wait; over the socket a process of one thread spins and needs one.

## Placement: a budget of cores

🎓 The user says how many cores a blade may use, its **budget**. If there are at least as many cores as SoCs, each SoC gets a process and a core. If there are more SoCs than cores, several SoCs share one process and its one kernel, joined there as they are in one kernel today, at no cost, and only a connection that leaves the process is a bridge. Which SoCs go in which process is the **placement**. So "one kernel" (every SoC in one process) and "a process each" are the two ends of one scale, and a budget picks a point on it. With several machines it is the same, machine by machine: a machine's SoCs are placed onto its cores.

🧪 The spike now runs the mixture: `blade_spike socs=N` holds N SoCs in its kernel, a chain whose first SoC is reached from the process before and whose last reaches out to the process after, and `run.py ring --socs 8 --processes P` (or `--groups 3,3,2`) puts a ring of 8 SoCs into P processes. The ring stays a ring: neighbours in the same process are joined in the kernel (by the same stand-in for the bridge, `Rebase`, that one kernel uses), neighbours in different processes by a bridge.

### A process of one thread

The first round's fast way spins three threads a process: the kernel's and a reading thread for each of its two wires. No budget of cores can honour that: a host and eight accelerators would want 27. So the second round builds what the first recommended for M42 and did not try: **the thread that waits reads the wire itself**, and there is no reading thread (`--reading none`). A socket wire with no thread of its own is read without waiting, a piece of a message at a time, by whoever looks: a CPU waiting on the stack for its reply reads every wire of the process while it spins, answers what has come, and after 50 µs sleeps in `poll()` on the sockets, so that a process sharing a core gives it back; a kernel running free looks at its wires between runs of a quantum (`look_us`), so a far end's request waits at most a quantum of this process's hart, as it waited for the doorbell before. The old way stays selectable (`--reading sleeps` or `spins`).

⚠️ **One thread cannot wait in the kernel free-running.** A CPU waiting in the kernel leaves the thread asleep inside `sc_start`, and nothing else would read the wire to wake it; `blade_spike` and `run.py` refuse the combination and say to wait on the stack. In step it works, since the kernel runs to the step's end while the CPU waits and the wires are read there. A process of one thread has one thread that runs: the second, socpuppet's logging, sleeps throughout.

| | Three threads | One thread, one core a process |
|---|---|---|
| The pair, 10,000 rounds, on the stack | 0.078 s, 3.9 µs a crossing (spinning, a thread a core, the first round) | 0.087 s, 4.3 µs |
| Rings of 2, 4 and 8 | the [pays table](#does-it-pay) | the pays table |
| 1 MiB there and back | 0.37 ms ⚠️ (two cores a process, the reading threads asleep) | 0.20 ms |

**One thread is within 12 per cent of three spinning, on a third of the cores**, and moves 1 MiB in half the time the bridge takes with its reading threads asleep. In the rings it is the fastest from four SoCs where the CPUs cross often, and at most 11 per cent behind three threads at two SoCs ([the pays table](#does-it-pay)). Looking at the wire every quantum costs a CPU that computes a few per cent at most: from half a millisecond of work, one thread is within 5 per cent of three threads.

### Eight SoCs on 2, 4 and 8 cores

🧪 Eight SoCs in a ring, the whole scene held to a budget of K cores, the first K (all performance cores), with `taskset`: **shared**, eight processes of one thread sharing the K cores; **grouped**, the eight SoCs in K processes of 8/K SoCs, a core each, the SoCs of a process joined in its kernel; and **one kernel**, on one core, which is a budget of one. 500 rounds, 100 at `every` 100,000, the median of three (`results/compare-placement.jsonl`):

| `every` | One SoC alone | One kernel | 2 cores: shared / grouped | 4 cores: shared / grouped | 8 cores: shared / grouped |
|---|---|---|---|---|---|
| 0 | 0.2 ms | 2.4 ms | 242 ms ⚠️ / 14 ms ⚠️ | 29 ms ⚠️ / 5.6 ms ⚠️ | 5.8 ms ⚠️ / 6.1 ms ⚠️ |
| 1,000 | 21 ms | 170 ms | 379 ms / 102 ms | 122 ms ⚠️ / 64 ms | 42 ms ⚠️ / 34 ms |
| 10,000 | 212 ms | 1.67 s | 1.19 s / 889 ms | 577 ms / 519 ms | 275 ms ⚠️ / 276 ms |
| 100,000 | 432 ms | 3.33 s | 1.84 s / 1.77 s | 947 ms / 916 ms | 498 ms / 496 ms |

At 8 cores shared and grouped are the same eight processes, pinned to the same cores by the system or by us. The ideal for a budget of K is one kernel's time divided by K (each core runs 8/K SoCs' work), and no better than one SoC alone.

- ✅ **Grouping never lost, and won where the SoCs talk.** On 2 cores grouped was 17 times faster than shared where the CPUs only cross, 3.7 times at 50 µs of work, 1.3 times at half a millisecond and level at 5 ms; on 4 cores 5.2, 1.9, 1.1 times and level; on 8 cores, where they are the same processes, level. 🎓 Grouped processes take turns at nothing: each core runs one kernel, and its SoCs take turns inside it at the cost of a function call. Shared processes take turns at the cores by the system's scheduler, and a crossing to a process that is not on a core waits until the scheduler gives it one.
- **From half a millisecond of work, a budget of K gets close to one kernel's time over K**: grouped took 1.06 to 1.33 times the ideal, so eight SoCs on 2 cores were 1.9 times faster than one kernel, on 4 cores 3.2 to 3.6 times and on 8 cores 6.0 to 6.7 times. At 50 µs it took 1.2 to 1.6 times the ideal.
- ⚠️ **Where the CPUs only cross, one kernel is best of all**: 2.4 ms, against 5.6 ms for the best placement on any budget. SoCs that talk constantly belong in one kernel whatever the budget, which is what a placement chosen from [crossings counted](#how-a-placement-would-be-chosen) would do.

So the system's scheduler is not placement enough: left to it, eight SoCs on two cores ran up to 17 times slower than grouped, and **the placement belongs in M42**.

### How a placement would be chosen

Which SoCs to put together is a design question, not a measurement.

- **By default, an even split of neighbours.** K processes, the SoCs in the order the board lists them, cut into K runs of nearly equal size (8 into 3 is 3, 3 and 2), so that neighbours in the list share a kernel. For a blade the list puts the host first and the accelerators in the order of the scale-up link, so a cut falls between accelerators that are neighbours on the link, not between the host and the first.
- **An explicit list from the user**, which SoCs share a process (as `--groups` does by count), for when the user knows where the traffic is.
- **Later, from the crossings counted.** A run with every SoC in one kernel can count the transactions on each connection between SoCs (a counter on each `Rebase`, or on each bus input that comes from another SoC), and the placement then cuts the ring, or the blade's graph, where the counts are smallest, so that the busiest connections stay inside a kernel: a partition of a graph into K parts of balanced work with the least traffic between them, which for a ring or a short list is a matter of trying the cut points. The work of each SoC (instructions a second, from the same run) balances the parts.
- **Across machines, the same twice.** First split the SoCs between machines, cutting where traffic is least, since a network crossing costs most; then place each machine's SoCs onto its cores.

### What firmware sees when two SoCs share a kernel

- **Two SoCs in one kernel share one clock.** Their simulated times are the same, a crossing between them is a function call that takes no time, and the order in which their harts take turns (a quantum each) is the same every run. A third SoC in another process, free-running, sees both as one process: its clock against theirs is anywhere. So a firmware's neighbour is one of two kinds, one whose time agrees with its own and one whose time does not, and which kind depends on the placement, not on the board. ⚠️ Firmware must not tell the two apart: it should treat every neighbour as free-running, and M43's firmware should not time a neighbour out (as the risks already say).
- **SoCs that share a kernel run more slowly, together.** Each runs 1/k of the time, so against a neighbour in another process their work proceeds at a different rate from one placement to another. A race between SoCs that a placement hides another can show.
- **A crossing stops the whole process.** While one SoC's CPU waits for a reply from another process, its clock stands still (`sc_suspend_all`), and so does every SoC in its kernel, as a hart's `b_transport` holds the others in one kernel today. A CPU polling across the bridge then slows its kernel-mates too.
- **In step, the placement changes simulated time.** In step, a crossing between processes takes a step (two with SIL Kit's steps) and a crossing between kernel-mates takes none, so the same firmware takes different simulated times under two placements, though each repeats. If runs in step must be the same whatever the placement, a connection between kernel-mates must hold its transactions to the step's end as a bridge does: a stand-in for the bridge that delays, in place of the `Rebase` that does not. Not built.
- **Interrupts** between kernel-mates are seen at once; across processes, free-running, before the next crossing, and in step at the step's end (when M42 carries signals).

## Two machines

🐧 A blade is expected to span machines, and a second one now exists for the spike: a desktop with 6 cores and 12 hardware threads (an AMD Ryzen 5 7600X3D) on the same local network. Only SIL Kit crosses machines, over TCP, with its registry on the first machine. `run.py --remote` starts the processes there over `ssh`, and `spikes/blade/run-two-machines.sh` runs the scenes, three times each, recording both machines' condition (`results/compare-two-machines.jsonl`):

- **The pair split across**: a CPU here and a scripted master there, free-running and in SIL Kit's steps at 1 ms; and 1 MiB through the bridge, across the network.
- **A ring of 8 SoCs, four here and four there**, placed three ways: a process each (four on each machine), two SoCs a process, and four a process (one kernel on each machine, joined by a bridge each way); free-running at the pays table's amounts of work, beside the same placements all on this machine.
- **The same three in SIL Kit's steps** at 1 ms and `every` 10,000, beside the same here, and whether every crossing's digest is the same across machines as on one.

Here each kernel is on a performance core of its own and SIL Kit's threads on efficient cores; there each process has a core and its second hardware thread, the kernel on the first.

**Both machines were quiet**: the volunteer-computing client on the second machine was paused for the run, and `results/compare-conditions.jsonl` has 0.08 to 0.12 cores busy there and 0.65 to 0.93 here, before and after. The script took 161 s, and nothing failed.

🎓 **The network is slow for a wired one, and it sets every figure below.** Both machines' cards report 1,000 Mb/s, and each reaches the other directly on the local network, but measured with both quiet, once each, a round trip took 1.02 ms at least, 1.65 ms on average and 2.27 ms at most (`ping`, 20 packets), and 300 MiB of zeros through an `ssh` pipe went at 12 MB/s one way and 11.7 MB/s the other, about 94 Mb/s. So something between the two (a switch, a router's port or a cable) carries a tenth of what the cards could: this is a 100 Mb/s path with a round trip of a millisecond and more. Read the figures as this network's.

| | Across two machines | On one machine |
|---|---|---|
| The pair, free-running, a crossing | 1.9 ms ⚠️ | 16.5 µs, two cores a process |
| The pair, in SIL Kit's steps at 1 ms, a crossing | 1.4 ms, two steps of 0.70 ms | 23 µs, two steps of 11.5 µs |
| 1 MiB there and back through the bridge | 189 ms | 1.82 ms, TCP only on loopback |

- **A crossing between machines costs about the network's round trip**: 1.9 ms free-running against 1.65 ms on average for `ping`, so SIL Kit's own share, 17 µs on one machine, is lost in it. In SIL Kit's steps a crossing took 1.4 ms, two steps of 0.70 ms, each about half a round trip, since a step waits for the far end's message one way.
- **Bulk goes at the network's throughput**: 2 MiB (1 MiB each way) at 12 MB/s takes 175 ms, and the bridge took 189 ms.
- 🚧 Both would scale with a faster network; how far, and where SIL Kit's own costs would begin to show, was not measured.

A ring of 8 SoCs, four on each machine, free-running, 500 rounds (100 at `every` 100,000), the slowest process's time, the median of three. *Here* is the same placement all on the first machine (8 processes is the pays table's SIL Kit column), and one kernel for the 8 SoCs is 2.4 ms, 170 ms, 1.67 s and 3.33 s:

| `every` | 8 processes: across / here | 4 processes: across / here | 2 processes: across / here |
|---|---|---|---|
| 0 | 1.46 s ⚠️ / 17 ms ⚠️ | 1.49 s / 17 ms | 1.52 s / 15 ms ⚠️ |
| 1,000 | 1.54 s / 49 ms | 1.54 s / 75 ms | 1.52 s / 115 ms ⚠️ |
| 10,000 | 1.59 s / 278 ms | 2.00 s / 513 ms | 2.61 s / 934 ms |
| 100,000 | 0.96 s / 489 ms | 1.60 s / 894 ms | 2.95 s / 1.74 s |

- **Across these two machines a process for each SoC beat one kernel only at the most work**: at `every` 100,000, 0.96 s against 3.33 s in one kernel (3.5 times faster), though twice the 0.49 s on one machine; level at 10,000 (1.59 s against 1.67 s); and far slower below, 9 times at 1,000 and hundreds of times where the CPUs only cross.
- **Where crossings are frequent, the network sets the time whatever the placement**: about 1.5 s at `every` 0 and 1,000 in all three, which is the thousand crossings each SoC at the cut makes across the network (500 rounds, a write and a read), at about a round trip each.
- **Grouping across machines did not help**: with cores to spare on both machines, 8 processes were fastest, as on one machine, and 2 processes of four were slower than one kernel at 10,000.

In step at 1 ms, the ring of 8 at `every` 10,000, 100 rounds, 603 steps; the median of three:

| In step, 1 ms, `every` 10,000 | Across | Here | A step across / here | The same crossings as here? |
|---|---|---|---|---|
| 8 processes | 792 ms | 81 ms ⚠️ | 1.31 / 0.13 ms | ✅ |
| 4 processes | 559 ms | 125 ms ⚠️ | 0.93 / 0.21 ms | ✅ |
| 2 processes | 680 ms | 195 ms | 1.13 / 0.32 ms | ✅ |

- **A step across machines costs between half the network's round trip and one**: it added 0.7 to 1.2 ms a step to the same placement here.
- ✅ **In step, across machines changes nothing firmware sees**: at every placement, in all three runs, each process's digest of crossings and the moment its work ended were the same across two machines as on one.

So **a placement keeps the SoCs that talk often on one machine**: across this network a crossing costs a millisecond and more, and only SoCs that work about 5 ms between crossings gain from a second machine's cores.

**What the scene needed that one machine does not:**

- **The registry on the network.** The registry listens on every address of the first machine (`silkit://0.0.0.0:8513`), and every participant is given that machine's address as the second machine reaches it, not `localhost`; `run.py` asks the system which address it would use. After the registry introduces them, participants connect to each other directly, each on a port SIL Kit picks, so the network must let those through: here nothing between the two machines stops them, and between networks a firewall would need them named (`AcceptorUris` in the participant configuration).
- **SIL Kit and nothing else.** No domain socket and no shared memory reach the other machine, so every byte crosses the network, a far RAM gives out no DMI, and bulk goes at the network's speed: 189 ms for 1 MiB there and back on this one. The scale-up link's heavy traffic between accelerators on different machines is the cost to watch, and the reason to put the accelerators that talk most on one machine ([placement](#how-a-placement-would-be-chosen)).
- **Starting a process there.** `run.py` runs each remote process through `ssh` with a key (no password, `BatchMode`), inside the shell where the build lives (`--remote-shell`, here a container), from the same commit built in the same place (`--remote-dir`); it reads the process's line from `ssh` as from a child of its own. Nothing checks that the two builds match.
- **Ending it there.** A process on another machine is not the parent's child, so killing the parent does not end it: every remote command runs under `timeout` there, the scene's limit and 5 s.
- **Each machine's own layout of cores.** The second machine numbers its cores 0 to 5 and their second hardware threads 6 to 11, where the first has no second threads, so `--remote-cores` lists each remote process's cores (`0,6;1,7`), the kernel's first.
- **Both machines' condition.** The script records each machine's load and how busy it was over a second, and the second machine's containers, before and after.
- **Time.** Free-running, each machine's idle process follows its own wall clock, as on one machine. In step, SIL Kit's synchronization works across machines unchanged, and each step costs between half a round trip and one.

**Our socket wire over TCP** would also cross machines: a TCP socket in place of the domain socket, and the parent handing out addresses in place of paths, much of which SIL Kit's registry does. Not built: it would be the one-machine wire's code with another address family, against SIL Kit's ready discovery, lifecycle and time keeping.

## The candidates

| | Sockets and shared memory of ours | SIL Kit 5.0.9 | QBox's `PassRPC` |
|---|---|---|---|
| What it is | A domain socket a pair of processes, a framing of five kinds of message, and `shm_open` for RAM | Vector's middleware for simulators that talk: a registry, publish and subscribe, RPC, lifecycles, time kept in step | QBox's SystemC module that sends `b_transport`, signals and DMI to a child process over rpclib (msgpack RPC over TCP) |
| Licence | MIT, ours | MIT | BSD-3-Clause |
| TLM and SystemC | All ours: the spike's bridge, about 500 lines | Nothing: the bridge is ours either way, and SIL Kit is its wire | ✅ All of it, with QBox's own SystemC, CCI and reporting |
| Round trip, 64 B | 2.3 µs median asleep, 1.5 µs spinning; 0.3 µs in shared memory | 8.7 µs median, 17 µs at the 99th percentile | Not timed |
| The bridge's pair over it | 0.24 s unpinned, 0.078 s spinning; 0.087 s with one thread a process | 0.35 s unpinned, 0.33 s two cores a process; 0.44 s over TCP only | Not built |
| Rings of 2, 4 and 8 free-running | The pays table | The pays table: level with the socket from half a millisecond of work, up to three times slower where the CPUs only cross | Not built |
| Threads a process | One that runs, with the waiting thread reading the wire; or three, a reading thread a wire | Four: the kernel's, SIL Kit's I/O thread, and two asleep (its watchdog, socpuppet's logging); two cores a process when the kernel's thread spins, one when it waits in the kernel | Not built |
| 1 MiB there and back | 0.20 ms through the bridge with one thread; 0.04 ms through shared memory | 1.3 ms in its own bench; 1.22 ms through the bridge, 1.82 ms over TCP only | Copies through msgpack, or DMI to shared memory if the memory is QBox's `gs_memory` |
| In step | Ours, a mark to each neighbour a step (`RunInStep`, 15 lines): 13 µs a step for two; every crossing repeats | ✅ Built in: 4 µs an empty step for two and 34 µs for seventeen, a core each, steps side by side; driving the bridge's kernels, a crossing takes two of its steps, 1.03 to 3.9 times the time of ours; every crossing repeats | ❌ None: `sync_policy` is declared and not used; time runs on while it waits |
| Between machines | ❌ A domain socket stays on one machine; the same code over TCP would cross, with addresses handed out by us (not built) | ✅ TCP, a registry that introduces participants, and time kept across machines; no shared memory, so bulk crosses the network | rpclib's TCP would cross; nothing else of it was looked at |
| A kernel that waits | Ours (above) | Ours | A `gs::async_event` the caller waits on (its own comment calls it temporary), and fatal from a method process |
| Builds | Nothing new | 15 MB installed, a 7 MB library stripped; vendors asio, fmt and spdlog; CI on Linux, Windows and macOS | Without QEMU: configure 75 s, the `PassRPC` targets 18 s, its test passes (165 ms). Needs QBox's shared SystemC, CCI, lua, fmt 9, rpclib, libelf, libzip and libcrypto |
| macOS | ✅ POSIX only | ✅ in its CI; not tried here | By reading, likely: `shm_open` has an `__APPLE__` path and socpuppet already patches rpclib's asio for macOS. Not tried |
| In the wheel | ✅ | As an option: possible (MIT, one library), not needed | ❌ QBox's shared SystemC is not socpuppet's static one |
| Alive | Ours | ✅ Maintained, by two vendors | ✅, but its test of the reverse direction is commented out |

**Others, a paragraph each.**

- **The SystemC standard's own** answer is the three calls above and no transport: SystemC 3.0 lets another thread into a kernel, and leaves the wire to the user.
- **ZeroMQ or nanomsg** would replace the socket and its framing, about 180 lines of the spike, and add a library; the waiting and the TLM are still ours.
- **gRPC or Cap'n Proto RPC** are heavier transports with a code generator; the round trip is the wire's floor plus theirs, and the bridge needs five message kinds.
- **Commercial co-simulation backplanes** are closed, and out by the vision's rules. **FMI 3.0** (the Functional Mock-up Interface) defines co-simulation steps between models in one process and has no transport between processes; SIL Kit is what its users reach for there.
- **QEMU's own multi-process** (`-machine x-remote`, vfio-user) carries PCIe between QEMU processes and is not SystemC.

### Fates

| Candidate | Fate | Why |
|---|---|---|
| 🧦 Sockets and shared memory of ours | **Recommended** for M42, on one machine | The bridge is ours whichever wire carries it; the socket is the fastest wire measured, needs nothing, and goes in the wheel on both systems; shared memory is the only way bulk is fast; read by the waiting thread, a process is one thread, which a budget of cores needs |
| SIL Kit | **The second wire, from the start of M42**, behind an option, for a blade across machines or beside another vendor's simulator; not the wire on one machine | It works as the bridge's wire, across two machines too, and keeps up with the socket from half a millisecond of work between crossings; but a crossing costs four times the socket's (17 µs against 4.3 µs), bulk six times (1.22 ms against 0.20 ms), it adds no TLM, no SystemC and no shared memory, a process that spins needs a second core for its I/O thread, its steps take two a crossing, and it is a 7 MB dependency |
| QBox's `PassRPC` | **Not borrowed** | It stands without QEMU, but not without QBox's own shared SystemC, CCI and half a dozen libraries; it has no notion of in step, lets time run while it waits, and its DMI needs QBox's memory model |
| ZeroMQ, gRPC and the rest | Not tried | Each replaces only the 180 lines of the wire |

## Bulk data and shared memory

🧪 `master=bulk` writes 1 MiB to the other process's RAM and reads it back, 20 times, two cores a process unless a row says otherwise; the bridge's rows are the second round's, the median of three, ⚠️ where the three were more than 10 per cent apart:

| How | Median there and back |
|---|---|
| SIL Kit publish and subscribe, its own bench | 1.3 ms |
| SIL Kit as the bridge's wire, over TCP only | 1.82 ms ⚠️ |
| SIL Kit as the bridge's wire | 1.22 ms ⚠️ |
| Through the bridge over the socket, a reading thread asleep | 0.37 ms ⚠️ |
| Through the bridge over the socket, one thread a process (one core) | 0.20 ms |
| The floor: a socket with nothing else, 1 MiB each way | 0.11 ms |
| 🧪 Shared memory: the far RAM mapped here, DMI from the bridge, no crossing | **0.04 ms** |

**Can socpuppet's RAM be shared memory today? No.** `socpuppet::Memory` keeps its bytes in a `std::vector` through `MemoryStore`, so nothing outside the process can map them. The spike's `SharedMemory` is a 120-line target with the same three interfaces over `shm_open` and `mmap`, and M42 would give `MemoryStore` a second backing rather than a second model. ⚠️ Shared memory is not a crossing: a write through it is seen by the far end at once, with no transaction in the far kernel, so a model there that watches its RAM (a doorbell in RAM, a DMA engine snooping) would not see it. It suits RAM that only CPUs and DMA read; a register block always crosses.

## Shipping

- 🧦 **The socket and shared memory are POSIX and need nothing**: they go in the wheel on Linux and macOS, with nothing in `tools/doctor.py`. Windows is not a wheel socpuppet builds.
- **SIL Kit, if ever wanted**, would be an option like libslirp: MIT, one shared library of 7 MB stripped, built from source with CMake (the build was not timed here), with an area in `tools/doctor.py` and a test that skips without it. It could go in a manylinux wheel; its macOS build is in its CI and was not tried.
- **`PassRPC`** would bring QBox's build, which is optional and from source already, and never the wheel.

## Python's side

Designed here, not built.

- 🧵 **Who starts the processes.** A `Blade` in Python (M45's name to choose) is given a board a process, starts each as `python -m socpuppet.bridge_process` (a fresh interpreter, as the pytest plugin starts one, never `fork()`), hands each the paths of its wires in a scratch directory, and waits for each to say it is elaborated. No registry is needed: the parent knows every wire, and a domain socket is a path.
- **Consoles.** Each process sends its UART's lines to the parent with the process's simulated time, as `Transcript` notes them now. ⚠️ The times are of different clocks free-running, so the parent orders lines by when they arrived on the wall, and keeps each process's own time beside them. In step, the times are one clock's to within a step, and the order can be by time.
- **Assertions across processes.** The parent asks each process for what it is asked about now (a console line, a memory read, a register) over a control socket, so a test is written as today, against handles that happen to be in another process. A `Platform` stays one a process, so the pytest plugin's rule is untouched: the test's own process holds no platform, or holds one of the boards.
- **One platform a process stands.** Each bridge process builds exactly one `Platform`, and the kernel's one start is not tested again.

## Debugging

Read, not run.

- **A GDB on each CPU in each process** works as it does now: each process gives its harts GDB servers on ports of its own (M8's per-core patch), and the parent hands out the ports.
- **What replaces "a stopped CPU stops the world".** In one kernel, a hart stopped in its debugger stops everything, by design ([gdb-spike.md](gdb-spike.md)). Free-running, a stopped hart stops its own process, and the stop spreads along the crossings: a CPU in another process that crosses to the stopped one waits for its reply with its own clock stopped (`sc_suspend_all`), and one that does not cross runs on. ⚠️ So a breakpoint in one accelerator leaves the others running unless they talk to it, and a timeout in their firmware counts the time spent at the breakpoint. In step, a stopped process stops every other at the end of the step, since its marks do not come.
- ⚠️ **A debug read across the bridge needs the far kernel.** `transport_dbg` crosses and is answered by the far end's `Serve`; if the far process is stopped in a debugger, a debugger in this one reading the far RAM waits too. Through shared memory it does not.

## Cost

| | Lines in the spike | Lines for M42, estimated | Notes |
|---|---|---|---|
| Messages and the socket wire | 380 | 250 | No reading thread: the waiting thread reads |
| The bridge end | 560 | 450 | Without the ways that lost: one way to wait, with a short spin |
| Pacing, free and in step | 90 | 150 | Into `Platform`'s run loop, beside the pump, which it is |
| Shared memory | 120 | 100 | A second backing for `MemoryStore` |
| The process launcher and the Python side | 240 of scripts | 400 | 🧵 Python: start, wire, pin, transcript, control |
| Placement | 120, in `blade_spike` and `run.py` | 150 | 🧵 A budget of cores, an even split or the user's list, SoCs joined in a kernel |
| The contract suite | | 400 | C++ and Python |
| SIL Kit's wire, its steps and bench | 690 | 250 | The second `Wire`, its time synchronization as a pacing, an option in the build and an area in the doctor; not the bench |
| Processes on a second machine | 120 in `run.py`, and a script of 150 | none in M42 | 🐧 Later: `ssh`, a remote shell, the registry on the network, a check that both builds match |

About 2,150 lines in all, a quarter of it the tests.

## Recommendation

🧦 **Build the process bridge ourselves, on a local socket, with shared memory for RAM, and borrow no transport for it on one machine; carry it over SIL Kit between machines; and place the SoCs onto the cores the user gives.** Four facts decide the first part.

1. **The bridge is ours whichever wire carries it.** Neither SIL Kit nor anything else open knows TLM, a SystemC kernel that must keep serving while it waits, or DMI. What the spike wrote on top of the wire, the bridge end and its two pacings, is 650 of its lines, and the socket wire 180.
2. **The wire is not where the time goes; hand-overs between threads are.** A socket's round trip is 2 µs. A crossing costs 4 µs when nothing sleeps and 12 µs when the threads sleep between crossings, because a woken thread waits for its core (up to 100 µs on an idle P-core here). How the bridge waits is ours to write with any transport, and the spike's fastest way is the one to keep: the waiting thread reads the wire itself, answers inline and spins briefly before it sleeps, 4.3 µs a crossing with one thread a process.
3. **Bulk is shared memory.** 1 MiB took 1.22 ms through the bridge over SIL Kit, 0.20 ms over the socket and 0.04 ms through shared memory. SIL Kit and `PassRPC` offer no shared memory that fits socpuppet's `Memory`, and the spike's took 120 lines.
4. **It ships.** A socket and `shm_open` are POSIX: the wheel on Linux and macOS, nothing in the doctor.

**A process for each SoC pays** from about 50 µs of a CPU's work between crossings, and from half a millisecond it is close to the ideal; that is a blade's accelerators, each on a job of its own, and not a host polling across the bridge. **Free-running by default, in step at a millisecond by a switch**, as planned: with the bridge's own marks in step cost within 5 per cent of free-running up to four SoCs and a fifth to two thirds more at eight, and every crossing repeats, so in step is affordable at 1 ms; but a crossing then takes a step of simulated time, which firmware sees.

**SIL Kit is the second wire, from the start.** A blade is expected to span machines, and for that SIL Kit is the wire, and for a blade beside another vendor's simulator: TCP, a registry, and time kept in step across machines, which the socket has none of. So the bridge's `Wire` is a seam with two implementations from M42's first specification, the socket and SIL Kit (behind an option, as libslirp is), and the contract suite proves the bridge over both; a blade on one machine uses the socket, and shared memory, which no wire between machines can give. SIL Kit is the second wire and not the only one because, on one machine, it keeps up only where crossings are rare: level from half a millisecond of work, but 1.2 to 1.4 times slower at 50 µs and up to three times where the CPUs only cross; its steps take two a crossing; and a process that spins needs a second core for its I/O thread. Across two machines it works as it is: a crossing cost the network's round trip and bulk its throughput, so nothing in SIL Kit needed tuning, and in step the crossings were the same as on one machine.

**A process is one thread, and a budget of cores places the SoCs, in M42.** The waiting thread reads the wire, so a process needs one core and a budget of K cores holds K processes; one thread is within 12 per cent of three spinning in the pair, and faster in rings from four SoCs. With more SoCs than cores, SoCs share a process and its kernel, an even split by default or the user's list: grouping never lost to leaving eight processes to the system's scheduler, and on 2 cores it won 3.7 to 17 times where the SoCs talk, so the scheduler is not placement enough. SoCs that talk constantly belong in one kernel whatever the budget.

### What the second round settled, and what could still change this

The first version of this report named what each of the second round's figures would change. They are in:

- **SIL Kit within a few per cent of the socket?** Only from half a millisecond of work between crossings; at 50 µs it is a fifth to two fifths behind, and where the CPUs only cross two to three times. So SIL Kit stays the wire between machines and for a user who asks for it, not the wire on one machine.
- **SIL Kit's process on one core?** It works when the kernel's thread sleeps to wait, and is 5 to 32 times slower when it spins. So with SIL Kit a process that spins costs two cores, and M42's SIL Kit wire should wait in the kernel when the budget is short; a ring that does so on one core was not measured.
- **TCP only far slower than domain sockets?** No: 4 to 36 per cent where the CPUs cross often, half again for 1 MiB, nothing where crossings are rare. What a real network costs is the open question below.
- **Grouped faster than shared on 2 and 4 cores?** Yes, by up to 17 times: the placement is in M42.
- **One thread slower than three where crossings are frequent?** No: it is faster from four SoCs, and at most 11 per cent behind at two. M42 builds one way, with no reading thread.
- **Any late mark in SIL Kit's steps?** None in any run, so SIL Kit delivered every participant's messages before the step they enable.
- **Across machines, a crossing much dearer than the network's round trip, or bulk much slower than its throughput?** No: 1.9 ms against a 1.65 ms round trip, and 189 ms for 1 MiB there and back where the throughput allows 175 ms; a step in SIL Kit's time costs half a round trip to one. The network accounts for the figures, so neither tuning SIL Kit nor a wire of ours over TCP is called for by them. What they do call for is a placement that keeps SoCs that talk often on one machine.

What could still change it:

- **A fast network.** These figures are one slow network's (100 Mb/s, a round trip over a millisecond). On a faster one both costs would shrink, and SIL Kit's own, 17 µs a crossing on one machine, would become a larger share; not measured.
- **A busy machine.** Every figure here is from a quiet one; on a busy one nothing paid, and placement was not measured there.

### What M42 should be

Specifications short enough for `/tdd`, in order:

1. **One transaction crosses.** A write to one end's target socket is made on the far end's initiator socket at the same offset, with its data; a read comes back with the far end's bytes; the far end's response status comes back as it was. The contract suite runs each specification over a `Wire` of each kind: an in-process wire with the two ends in one kernel, the local socket between two processes, and SIL Kit between two processes (where SIL Kit is built, as libslirp's tests are).
2. **The framing.** A read request carries no data, a read reply exactly the bytes asked, a write's reply none. (The spike's first hang.)
3. **Both at once.** Two masters, one each side, cross to each other 10,000 times each, and both finish; and in a ring of three, each crossing to the next. (Over SIL Kit, a ring: the second round's hang.)
4. **No time passes.** Free-running, a crossing takes no simulated time on the side that made it, and a second hart in that process does not run while it waits.
5. **A busy far end answers within its quantum.** A CPU crossing to a process whose hart only computes gets its reply within a quantum of the far hart's work.
6. **An idle kernel waits.** A process with nothing due neither ends its run nor spins for ever: it answers a crossing that arrives after a second of the wall; and a kernel that has not yet run is not taken for idle. (The second round's hang.)
7. **One thread a process.** Over the socket, a process has one thread that runs: the thread that waits reads the wires; a far end's request is answered within a quantum of this process's hart; a CPU waiting on the stack sleeps after a short spin, so a process sharing a core gives it back; a combination that cannot run with one thread is refused with what to change.
8. **Debug transport crosses**, and a debugger's read of the far RAM through shared memory does not need the far kernel.
9. **A far end that goes away** fails the crossing with an error response, and the error names the bridge.
10. **In step, it repeats.** A crossing made in a step is answered at the step's end; two runs of a scene give the same digest of their crossings (each one's simulated time, address and data) and the same console, at 1 ms, though the count of steps after the work may differ: with the bridge's own marks, and with SIL Kit's time synchronization driving each kernel, where a crossing takes two steps.
11. **Shared RAM.** A `memory` given a shared name is backed by POSIX shared memory (a second backing for `MemoryStore`); the far bridge end grants DMI to it; a write through DMI is read by the owner.
12. **Signals.** An interrupt line raised in one process is raised in the other: free-running before the next crossing, in step at the step's end.
13. 🧵 **A placement.** Given N SoCs and a budget of K cores, a blade starts as many processes as the smaller, the SoCs split evenly in the board's order or as the user lists them; the SoCs of a process are joined in its kernel and only a connection between processes is a bridge; a test passes under every placement.
14. 🧵 **Python starts a blade.** A blade of boards starts its processes, wires them, gives each a core of its own where the system allows, and gives one `Transcript` of every console; a test asserts on lines from two processes.
15. **The exit**: M6's disk test with the host in one process and the SSD in another, neither image changed, free-running and in step.

### Risks

- ⚠️ **A busy machine.** Beside a background job at the lowest priority, a hand-over took a millisecond and the payoff fell from 5.2 to 1.9 times for eight processes. Pinning helped and did not cure it. A blade is fastest on a machine doing nothing else, and a test must never assert a wall time.
- **Cores.** A process wants a core for each thread that spins: a host and eight accelerators with three threads each want 27, more than this machine has. The process of one thread brings it to one over the socket; over SIL Kit a process keeps SIL Kit's I/O thread beside the kernel's, and needs a second core for it when the kernel's thread spins.
- **Placement shows through.** Two SoCs in one kernel share a clock and a third in another process does not, and in step a crossing between processes takes a step where one between kernel-mates takes none, so the same firmware takes different simulated times under two placements. A test must not depend on the placement, and firmware must treat every neighbour as free-running.
- **One thread looks every quantum.** With no reading thread, a free-running kernel stops to read its wires after each quantum of simulated time, a call to `sc_start` each; measured, it costs a CPU that computes a few per cent at most, but a model with a much shorter quantum would pay more.
- **SIL Kit's ordering.** That SIL Kit's steps repeat rests on SIL Kit handing a participant's messages to another before the step they enable; the spike counts when it does not (`late_marks`) and waits, so a run is right either way, but the guarantee was read in its behaviour, not in its documentation.
- **A second machine** costs a network round trip a crossing: across the network measured, a ring of eight split between two machines beat one kernel only with about 5 ms of work between crossings. Only one slow network was measured, and nothing checks that the two machines run the same build.
- **macOS.** macOS has no call to hold a thread to a core (its affinity policy is a hint; by reading, not tried). On the quiet machine pinning made little difference (0.24 s unpinned against 0.21 s pinned for the pair), so this matters mostly on a busy Mac; how a Mac's threads wake was not measured.
- **`sc_suspend_all` stops every hart of the process** while one waits; fine with a hart a process, a cost with an SMP host.
- **Time free-running is not one clock.** An idle hart's clock runs away, and firmware that times out its neighbour is timing this machine. M43's firmware should not time a neighbour out, or should do so generously.
- **Debugging across processes**: a stop spreads only along the crossings, and a debug read of a stopped process's registers waits for it.
- **One machine.** The figures are from one desktop, quiet for the run; a Mac and a CI runner were not measured, and the second machine only as half of a blade, over one slow network.

## Not exercised

- ❌ **The stretch goal**: M6's Zephyr disk test with the SSD in another process was not reached. The bridge carries `b_transport` and debug transport only; the disk test also needs interrupts (a signal across) and the NVMe's DMA into the host's RAM, which the bridge's other direction carries but nothing wired.
- Signals (interrupt lines) across the bridge; a reset across it.
- `PassRPC` timed against the bridge, or built against socpuppet's SystemC.
- macOS, for any of it. Everything used is POSIX, and SIL Kit and QBox's pieces claim it.
- QBox's hart in a ring, or in step.
- A GDB on a process of the bridge.
- A blade across two machines on a fast network, or across more than two; the socket wire over TCP between machines.
- SIL Kit's synchronous step handler running the kernel on SIL Kit's own thread; the spike hands the step to the kernel's thread.
- A placement chosen from crossings counted in a one-kernel run, and a stand-in for the bridge that holds kernel-mates' transactions to the step's end: designed, not built.

## For docs/upstream.md

📮 Nothing new is proposed. One thing worth an entry if the maintainer wants it: QBox's `WITHOUT_QEMU` build fails on `monitor`, which includes a QEMU header. It does not block the recommendation.

## Decisions

Made on 2026-12-17 by the maintainer, after the report.

- **The process bridge is ours, on a local socket with shared memory for RAM, and SIL Kit is its second wire**, as recommended. On one machine a blade uses the socket; between machines, SIL Kit, behind an option of the build. The bridge's contract suite runs over both from M42's first specification.
- **A process is one thread, and a budget of cores places the SoCs**, in M42: with fewer cores than SoCs, several share a kernel.
- **Free-running by default, in step at a millisecond by a switch**, with the bridge's own marks on one machine and SIL Kit's time synchronization between machines.
- 🦜 **Not QBox's `PassRPC`.**
