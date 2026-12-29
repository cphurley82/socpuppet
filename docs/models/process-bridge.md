# Process bridge

🧵 `sp.ProcessBridgeEnd` · C++ `socpuppet::ProcessBridgeEnd` · registry name `process_bridge_end`

## What it is for

A process bridge is a connection whose two ends are in two processes, each running a SystemC kernel of its own. A transaction made at one end's `target` socket is made at the other end's `initiator` socket, at the same address and with the same data, and its response comes back. 🎓 SystemC runs one thing at a time, so nine CPUs in one kernel take turns on one core of this machine; a process for each SoC of a board gives each a core of its own. The bridge is what joins them, so that two SoCs look the same to their models whether they share a kernel or not.

It stands for no one piece of hardware: it is how the simulator carries what the board's wiring between two chips carries. It does not model that wiring. A PCIe link or a scale-up link between two SoCs is still a model of its own, at one end or the other.

## What it does

```mermaid
flowchart LR
    subgraph here["this process · its own SystemC kernel"]
        direction LR
        bus["this side's bus"]
        endh["sp.ProcessBridgeEnd<br/>target · initiator"]
        bus -- "a transaction, into target" --> endh
        endh -- "the far side's, out of initiator" --> bus
    end
    subgraph far["the far process · its own SystemC kernel"]
        direction LR
        endf["sp.ProcessBridgeEnd<br/>initiator · target"]
        fbus["the far side's bus"]
        endf -- "made again, out of initiator" --> fbus
        fbus -- "a transaction, into target" --> endf
    end
    endh <== "the pipe: frames in order<br/>a request · its reply · a wire · a goodbye" ==> endf
    classDef bridge fill:#f1f5f9,stroke:#475569,color:#000
    class endh,endf bridge
```

How to read it: each process has one end of the bridge, and each end has two sockets. What a model sends into one end's `target` comes out of the other end's `initiator` as the same transaction, and the reply returns the same way; the bridge works in both directions at once, since each side has both sockets.

A crossing, running free, start to finish:

```mermaid
sequenceDiagram
    participant m as a model in this process
    participant e as this process's end
    participant f as the far process's end
    participant t as a model in the far process
    m->>e: a write, a plain function call
    e->>f: a request frame: header · data · extensions
    Note over m,e: this process waits on the stack:<br/>nothing else in it runs, and its clock stands still
    f->>t: the same write, made again
    t-->>f: the response status
    f-->>e: a reply frame
    e-->>m: the call returns: no simulated time has passed
```

How to read it: to the model on the left the bridge is an ordinary call that returns with an answer. What it cannot see is that its whole process stood still meanwhile.

- **A pipe joins the two ends** (`socpuppet::ProcessBridgePipe`) and carries the bridge's messages in order: a request, its reply, and a goodbye. There are three kinds of pipe. `InProcessPipe` has both ends in one process and one kernel: it is the reference the other placements are held to. `SocketPipe` is a local stream socket between two processes, each message sent as its frame (`core/process_bridge_frame.h`: a header that says how many bytes of data and of extensions follow, then the data, then the extensions). The third carries the frames over SIL Kit, in a build with it ([below](#the-second-pipe-sil-kit)).
- **Two sides sending at once cannot wedge.** A socket holds only a few hundred KiB, and two processes each sending the other more than that would each wait for the other to make room. So a send that would wait reads what has come meanwhile, and waits in `poll()` for room or for more. ⚠️ What it read is no longer on the socket for `poll()` to see, so whoever waits on a pipe takes what has come after its last send; a call waiting for its reply sleeps only after a round in which it neither took nor answered anything.
- **A crossing takes no simulated time.** The call that made it waits for its reply on the stack: it does not give its kernel back, so nothing else in its process runs and its clock stands still, as a call in one kernel does. ⚠️ So a crossing stops its whole process, every SoC in that kernel included.
- **The thread that waits reads the pipes.** A process is one thread, and the bridge starts none of its own. A call waiting for its reply looks at every pipe of its process and answers the far ends' requests itself, since a far end may be waiting on its own reply.
- **It spins, then sleeps.** A waiting call spins for 50 µs, as a reply often comes within microseconds, then sleeps until something comes, so that a process sharing a core gives it back. ⚠️ Spinning pays only while the process that answers has a core of its own: with more processes than cores, the core a call spins on is one its answer is waiting for. So a process watches its own spins (`core/spin_before_sleeping.h`): after two running that brought no reply, its next 64 waits sleep at once, and then one spins again to see. 🎓 A spin also ends with no reply when the answerer is merely busy, which holds nobody up, so a spin counts only if the system has just taken this process's core for another program, a *preemption*: that is what says the cores are wanted.
- 💡 **A look costs by what has come, not by how many pipes there are.** A look asks the operating system once which of the pipes have anything, by `epoll` on Linux and by `poll()` elsewhere (`core/readable_descriptors.h`), and reads only those: reading each pipe to find it empty cost a system call a pipe, and a process of an 8 by 8 grid has 160 pipes ([how much that was](../../spikes/faster-simulations/README.md#what-landed)). A socket's pipe with nothing costs a look nothing: the look touches the pipes the system names and the few that cannot tell by a descriptor just now, those a send has read from (above), so it takes as long with 800 socket pipes as with 8. ⚠️ That is a socket's pipe only: an in-process pipe and a SIL Kit pipe have no descriptor that says whether anything has come, so each of those is read at every look. A waiting call asks its ends for a request to answer only while one of them has something to do, by a count the bridges keep, where it asked every end at each turn of its spin. A sleep is on a list the system keeps too, where it has `epoll`: handed every pipe each time, `poll()` sets up and takes down a wait on each, and a process of a 15 by 15 grid on eight cores has some 800.
- **Running free.** `socpuppet::RunFree` (`models/run_free.h`) runs a platform as fast as it can while it works (idle time is another matter, below), with no regard for the far processes' clocks, and reads the pipes between one moment and the next. A request that comes while a hart computes is answered as the hart gives the kernel back, at most a quantum of its work later. With nothing due, the loop sleeps until something comes; before the kernel's first run, the processes about to start count as due. 🐧 It also keeps up with far ends outside the simulation, a QEMU guest say, given any (`Platform.run_free(until, far_ends=...)`): it looks at them every 10 ms while the platform works, or every 0.1 ms for the 10 ms after one had something (a guest that reads a register asks again as soon as it is answered), always before it sleeps, and their descriptors wake it as a pipe does ([placement.md](../placement.md#a-qemu-guests-cards-on-cores)).
- **Idle time passes as the wall's does.** A gap to the next thing due that is longer than twice the global quantum is idle time, since a busy hart is due again within its quantum, or a little past it (QBox's, a quantum and 96 ns in the disk test): twice the quantum leaves room for that. The run waits idle time out on the wall, for as long as the gap is, or until something comes, as QEMU does with an idle guest under `-icount sleep=on`, and as socpuppet's own interactive Linux does ([linux.md](../linux.md)). Anything due within twice the quantum runs at once, however far ahead of the wall the clock is: a process that works is never held, and one slower than the wall owes nothing. What a far end asks during the wait is answered without putting off the moment waited for, whose wall deadline holds until the clock moves on. ⚠️ The run asks `done()` again before it waits whenever it has just finished a moment, and not only when something came: working out how long the kernel is idle lets everything due at this moment happen first, and that may be what `done()` waits for. ⚠️ So neither `done()` nor a look at the far ends outside (`PumpedFarEnd.refresh`) may schedule something in the kernel every time it is called: a round that finished a moment does not wait, and an idle run would go round without sleeping until its next timer. 🎓 Without the wait, firmware that sleeps from one timer to the next leaps from each to the next: the SSD's Zephyr, idle until its host asks, was hours ahead in a moment and past the end of SystemC's time (2⁶⁴ ps, some 213 days) within two seconds. ⚠️ With a global quantum of zero every gap is idle time, so the clock moves no faster than the wall's: give a free-running process a quantum.
- **A debugger is heard while the process waits.** A debugger comes through no pipe: what it says to a CPU's GDB server reaches the kernel from another thread, and the kernel takes it as it next runs. So in a process with a CPU that has a `gdb_port`, a wait for idle time to pass is ten milliseconds at most (`Platform::LongestWaitOnTheWall`), after which the run goes round and the kernel hears the debugger: Ctrl-C in GDB is answered while the firmware sleeps, not at its next timer. It costs such a process a hundred rounds a second while it is idle, some 0.3% of a core, and a process without a `gdb_port` nothing. ⚠️ Such a process with nothing scheduled, and no far end in another process, waits for its debugger, where one without a `gdb_port` ends with an error, as nothing will come. 🎓 Nothing in SystemC lets another thread end a wait outside the kernel, which is why it is a short wait and not a wake ([upstream.md](../upstream.md#a-request-from-another-thread-cannot-wake-a-program-that-waits-outside-the-kernel)).
- **Goodbye.** Once a process's own work is done it says goodbye across every bridge, which promises it will make no more requests, and goes on answering until every far end has said goodbye too. Without that, a process that finished first would leave a far end still crossing waiting for ever.
- **Debug transport crosses** (a debugger's access: no simulated time, no side effects). It goes as a request of its own, made on the far side by debug transport, and how many bytes the far target gave comes back with them. ⚠️ Debug transport may not wait in simulated time, and an ordinary transaction may: a debug access waiting for its reply answers only the far ends' debug accesses, and their ordinary ones wait for the kernel.
- **Wires cross**: an end has as many one-bit wires each way as it is given (`wire_in0`, `wire_out0`…, the same number at both ends), an interrupt line say; one left unconnected reads low. A wire is sent once it is seen on its own side, a delta cycle after it is written, as a message of its own. The far end's thread does what came in the order it came, its requests and its wires, and waits the delta cycle a SystemC signal takes to be seen after setting each wire: so free-running a wire is set on the far side before the next crossing from here is made there, and a rise and a fall that come together are each seen, as an edge-triggered interrupt needs. ⚠️ A hart that writes a wire and crosses within its quantum, without giving the kernel back, crosses before the wire does, as in one kernel the far model would not yet see it either. ⚠️ A crossing answered by a call of the far side's waiting on its own crossing is made before the wires that came before it are set: that call cannot let the kernel set them. In one kernel the far side's requests are always answered so.
- **A far end that goes away** mid-run, its process ended or its pipe closed before it said goodbye or with a crossing to it still to come (its goodbye promises it will ask nothing more, not that it will answer nothing more), is noticed by the next look at its pipe: a crossing waiting for it fails with `TLM_GENERIC_ERROR_RESPONSE`, nothing more is sent to it, and the run ends with a `std::runtime_error` that names the bridge's end (`` The far end of the process bridge `a.to_b` went away mid-run… ``). The run says so even when a model ends it over the failed crossing, as a script does with a `sp.BusError`: the bridge parks its error first, and a run keeps its first. A closed socket is always readable, so it is no longer waited on: nothing spins on it. 💡 On macOS, where a far process has no signal of its parent's death, this is also what ends a stray copy: its first look at its pipe finds the parent gone.

⚠️ Running free, each process keeps its own clock, and two processes' clocks are anywhere against each other: firmware that times its neighbour out is timing this machine.

## In step

🎓 The other way to run: every process runs to the same simulated moment, a **step** at a time (`socpuppet::RunInStep`, `models/run_in_step.h`), and none goes past a step's end until all have reached it. What one process asks of another during a step is answered at the step's end, whenever it came on the wall, so a run repeats exactly: the same lines at the same simulated times. It is a read-through where nobody turns the page until the whole cast has reached its foot: each reads at their own pace on the page, and the cast is on the same page at every turn.

```mermaid
sequenceDiagram
    participant a as this process
    participant b as the far process
    Note over a,b: step k: each runs its kernel to the step's end, T, at its own pace on the wall
    a->>b: a request, made during the step: held over there
    b->>a: a request, made during the step: held here
    a->>b: mark 1
    b->>a: mark 1
    Note over a,b: each has the other's mark 1: release what came before it.<br/>The far end's requests are made here, at T
    a->>b: the reply to its request
    b->>a: the reply to its request
    a->>b: mark 2
    b->>a: mark 2
    Note over a,b: each has the other's mark 2: release the replies.<br/>The calls that waited for them wake, at T
    Note over a: then ask done(): once it is true, say goodbye
    Note over a,b: step k + 1
```

How to read it: one step of two processes. Nothing that crosses is acted on when it arrives; it is held until the mark after it, so both sides act on it at the same simulated moment whichever of them the machine happened to run first.

- **A mark** is a message of its own (`kMark`, numbered 5 in the frame), carrying how many marks its process has sent. What came through a pipe before a far end's mark is what it sent before reaching it, and is held until the mark is released (`ProcessBridgeEnd::ReleaseUpToMark`): so it is released at the same step's end however the wall interleaved the two processes.
- **Who waits for whom:** every process for every far end it has a bridge to, at each mark. A process does not wait for a far end once both have said goodbye: neither will ask the other anything more, and it may have left.
- **A crossing waits in the kernel**, not on the stack: its call waits for an event, and the rest of its side runs on. A crossing made during a step is answered at that step's end, and one made at a step's end, by a call that has just been answered say, at the next. ⚠️ So a crossing takes simulated time in step, up to a step, and a call from an `SC_METHOD` cannot cross: waiting is a thread's (SystemC says so). Every model that crosses here crosses from a thread.
- **A wire crosses as a request does**: held to the step's end and set there, in the order it came, before the requests that came after it are made, in one kernel too.
- **A debugger's crossing is answered at once**, on the stack, as running free: debug transport may not wait. Its reply says it is a debugger's, so that it is not held.
- **Idle time is not held to the wall**: a step's end is a simulated moment, and a process with nothing to do gets there at once. The step is the only pacing.
- ⚠️ **A far end that goes away**, before it said goodbye, ends the run with the error that names the bridge's end, as running free. **One that never reaches a step's end**, stuck or far slower, ends it after a timeout of the wall (60 s unless told): `` The far end of the process bridge `a.to_b` did not reach the end of the step at 1 us within 0.2 s of the wall… ``.
- ⚠️ Every process runs with the same step: a mark says how many there have been, not when.
- 🚧 The step is fixed for a run, 1 ms unless told. A crossing costs up to a step of simulated time, so a short step keeps a firmware's register reads quick and a long one keeps the marks few; a step that shrinks while the processes talk is for later.

## From Python

🧵 Each process builds its own platform with a `sp.ProcessBridgeEnd` in it, given one half of a connected local socket, and runs it with `Platform.run_free(until=...)`, or `Platform.run_in_step(until, step=...)`. `extensions="pcie"` carries a PCIe link's extensions and `extensions="scale_up"` a [scale-up link's](scale-up-link.md), and `wires=` gives it wires each way, the same at both ends. In C++ the registry's ends wait in `ProcessBridgesOfThisProcess()`: a process has one kernel, so one set of bridges.

`sp.run_on_cores` starts the other processes and makes their sockets, one for each link between two processes ([placement.md](../placement.md)): each far process imports the board's function, builds its own SoCs with an end in each link that leaves it, and runs, free or in step as the first does, until the far ends of its links nearer the first process have said goodbye. Their consoles' lines come back over a pipe, and a `sp.Transcript` given `far_processes=` hears them with this process's own. ⚠️ They are in the order they were heard here, each with its own process's time: running free, the clocks do not agree. In step they do, and the transcript is put in order of time at the end (`Transcript.put_in_order`).

A board's PCIe link can be a bridge, and a board need not be written twice for it: [placement.md](../placement.md) describes the host and the SSD once, as two SoCs and the link between them, and places them onto one core or two. `tests/python/test_host_and_ssd_in_two_processes.py` runs Zephyr's disk test so, with the images unchanged.

```python
run = sp.run_on_cores(the_host_and_its_ssds, cores=2, until=a_verdict,
                      ssds=1, blocks=4096, host_image=..., ssd_image=...)
```

## The second pipe: SIL Kit

🎓 [SIL Kit](https://github.com/vectorgrp/sil-kit) is Vector's open-source middleware for joining simulators, MIT-licensed. Each process is a **participant**; a **registry**, a small program, introduces the participants to each other, and they then talk directly, by **publish and subscribe**: a participant publishes messages on a named topic, and whoever subscribes to that topic gets them, in order. socpuppet builds it from source beside itself, pinned to release 5.0.8 ([setup.md](../setup.md#7-sil-kit-optional)).

`socpuppet::SilKitParticipant` (`core/silkit_pipe.h`) joins this process to a simulation through its registry, once, and makes a pipe to another participant for each link: a topic each way, named for the link and its two ends, which carries the bridge's frames as a socket does. Nothing above the pipe changes: the ends, the runs free and in step, the goodbyes and the errors are the same, and so is the contract it passes.

- **SIL Kit's threads hand what comes to the kernel's.** SIL Kit receives on a thread of its own, which puts what came in the pipe's mailbox and writes a byte to a descriptor that `poll()` sees, as it sees a socket: so a waiting call and an idle run wait on a SIL Kit pipe as on a socket, and only the kernel's thread touches the bridge.
- **A hello first.** ⚠️ SIL Kit drops what is published before the far end's subscriber is known, so each end says hello, and the first send waits, for up to a minute, until the far end's hello says it has heard this one's.
- **A goodbye is heard before its process ends.** SIL Kit sends from a thread of its own, and what it has yet to send when its process ends is lost, where a socket's kernel would still deliver it. So a goodbye waits until the far end's SIL Kit says it came.
- **A far end that goes** is told of by SIL Kit's system monitor, and is gone once what it sent first has been taken, as with a closed socket.
- **In step it carries the bridge's own marks**, as a socket does: a mark is a message like any other, and SIL Kit delivers a topic's messages in order. Between machines too, and not SIL Kit's own time synchronization: a crossing is answered in the step it was made, so a run says the same lines at the same simulated times over SIL Kit across two machines as over sockets on one. SIL Kit's own steps are quicker on the wall, an empty one 71 µs against the marks' 190 µs on a direct cable, but a crossing takes two of them ([decisions](../history/decisions.md)).

| | a local socket | SIL Kit |
|---|---|---|
| needs | nothing | a build with SIL Kit, and a registry running |
| a process's threads | one | one, and SIL Kit's own |
| between machines | no | ✅ what it is for ([placement.md](../placement.md#across-machines)) |
| other simulators | no | any that speaks SIL Kit |
| a crossing | the kernel's socket, with no copy of ours | a copy into SIL Kit's message, and its thread's hop |
| a round trip, measured when SIL Kit's pipe was added | 21 µs, on an Intel Mac Pro; since, a word's crossing on a 6-core PC running Linux is about 10 µs ([the grid](../grid.md#how-long-it-takes)) | 58 µs on the same Mac; 0.15 ms from it to a machine on a direct 2.5 GbE cable; 1.5 ms across a slower local network |

💡 Use the socket on one machine: it needs nothing and is the default. SIL Kit carries a board across machines, and every bridge of it, those within one machine too ([placement.md](../placement.md#across-machines)); use it on one machine to rehearse that, or to meet another simulator that speaks it. ⚠️ SIL Kit's traffic is neither authenticated nor encrypted: between machines, keep it on a network you trust. ⚠️ A process joined to SIL Kit has SIL Kit's threads in it, so the bridge's own promise to add no thread holds only over a socket.

🧵 From Python, `sp.run_on_cores(..., pipe="silkit")` does all of it for a placed board ([placement.md](../placement.md#over-sil-kit)). By hand, `socpuppet.silkit.Registry` runs a registry while it is open, `socpuppet.silkit.Participant(name, registry)` joins one, and its `hand_over_pipe_to(far, link)` makes a pipe and returns the number a `sp.ProcessBridgeEnd`'s `handed_pipe=` takes it by (in C++, `PipesHandedOverInThisProcess()`): a platform built by name takes only numbers, which name a socket but not a SIL Kit pipe.

## What a transaction carries across

A read or a write, its address and its bytes, and the response status; any other command is refused with `TLM_COMMAND_ERROR_RESPONSE`. The rest of what TLM lets a transaction say is carried or refused, never dropped:

- **Byte enables** are refused with `TLM_BYTE_ENABLE_ERROR_RESPONSE`, and **streaming** (a streaming width less than the data length) with `TLM_BURST_ERROR_RESPONSE`; neither crosses. 🚧 Nothing that crosses a bridge yet makes either.
- **DMI** (direct memory interface: a pointer to a memory's bytes) is neither offered nor granted: a pointer into another process's memory means nothing here. 🚧 Memory shared between processes is to bring it back.
- **Extensions**, what a link's transactions say beyond address and bytes, cross if the link carries them, and are otherwise refused with `TLM_GENERIC_ERROR_RESPONSE`: a transaction is never sent without one. See below.
- **`delay`**, how far ahead of its kernel's clock the initiator is running, is neither carried nor changed. Running free, the two kernels' clocks are not each other's, so there is no time on the far side to be ahead of: the far end makes the transaction at its own kernel's time, with no delay of its own, and its target's delay goes no further. A crossing adds no time to the initiator's.

## Extensions: what a link's transactions say beyond address and bytes

🎓 A TLM extension is a typed note a transaction carries, and a link may need its own. A PCIe link's configuration access says which function it is for, and a transaction coming up the link says which function sent it (its requester ID, which an IOMMU checks). A bridge standing in for the link must carry these, and its core knows no PCIe: the link says which extensions it carries and how each becomes bytes and back.

```mermaid
flowchart LR
    T[transaction<br/>+ PcieRequesterId] -->|"link's list: to bytes"| F[frame<br/>header · data · extensions]
    F -->|"link's list: from bytes"| U[transaction<br/>+ a new PcieRequesterId]
```

- **The link's list** is a `socpuppet::ProcessBridgeExtensions` (`models/process_bridge_extensions.h`), given to each end as it is built. `Carry<Extension>(size, to_bytes, from_bytes)` adds an extension of a fixed size, whose bytes `to_bytes` writes into the span it is given and `from_bytes` makes it from; the two ends of a bridge must be given the same list. ⚠️ A list is refused as it is built, with `std::logic_error`, if it carries an extension twice, more than 256 of them, or more bytes in all than a frame carries. A PCIe link's is `PcieLinkExtensions()` (`models/pcie_link_extensions.h`): `PcieConfigurationAccess`, three bytes, and `PcieRequesterId`, two. A scale-up link's is `ScaleUpLinkExtensions()` (`models/scale_up_link.h`): who an access is from and for, an atomic, and the link's own messages.
- **On the way** the extensions are records after the data, which the frame carries whole and does not read: for each, which one (its place in the list), its size, and its bytes. At most `kLargestProcessBridgeExtensions`, 4 KiB, of them.
- **On the far side** each is made anew from its bytes and put on the transaction, which frees it with itself. A far end's request naming an extension the link does not carry, naming one twice, or whose bytes are not that extension's size, is refused with `TLM_GENERIC_ERROR_RESPONSE` and not made.
- ⚠️ **Anything else on the transaction is refused**, even a note meant only for this side. A transaction that reaches a bridge carrying an extension of its initiator's own (a CPU model's, say) is refused until the link's list says what to do with it.

## What it trusts of its far end

The far end is another process, built from the same socpuppet, and is trusted to follow the frame; nothing it sends is trusted to be small or to match what was asked:

- ⚠️ **No transaction is larger than `kLargestProcessBridgeTransaction`, 1 MiB.** A transaction here that is larger is refused with `TLM_BURST_ERROR_RESPONSE` and does not cross; a far end's request for more is refused the same way and is not made; and a frame whose header says more data follows is refused as soon as its header has come, by an exception that says so, as the stream cannot be read past it.
- **A read's reply that says it succeeded must carry exactly the bytes asked.** One that carries more or fewer fails the read with `TLM_GENERIC_ERROR_RESPONSE`, and nothing is written to its buffer. An error reply's bytes are not looked at, and its status is the read's.
- **A far end's write must carry exactly the bytes it names**, or it is refused with `TLM_GENERIC_ERROR_RESPONSE` and not made.
- **A debug reply gives at most the bytes asked**, and a debug read's reply carries exactly them, or none are given and nothing is written to the buffer.
- **A far end's wire must be one this end has, set to a level of one byte**, or it is not set and the run ends with an error that names the bridge's end, between moments rather than from inside a model's call.

## What it leaves out

🚧 Still to come, and not designed out:

- **DMI**, and a debugger's look at a far RAM without its kernel: RAM shared between processes is to be POSIX shared memory.

## The contract

Every kind of pipe must pass `ProcessBridgeContract` (`tests/cpp/contracts/process_bridge_contract.h`), run over each in `tests/cpp/contracts/process_bridge_test.cpp`, free and in step: `InOneKernel`; `OverALocalSocket`, whose test starts a copy of itself for each other side; and `OverSilKit`, which also starts a registry in the test's process, in a build with SIL Kit (one without skips it, saying how to get it). Running free each must pass `ProcessBridgeRunningFreeContract` too (a crossing takes no simulated time, and nothing else on its side runs meanwhile), and in step `ProcessBridgeInStepContract` (a crossing is answered at the end of its step, and the rest of its side runs meanwhile). Every pipe between two processes must pass `ProcessBridgeBetweenProcessesContract` as well: an idle side waits without spinning, a waiting call sleeps after a short spin, a far side that goes away is noticed and named, idle time is held to the wall, wires cross between processes, and in step a far side that goes or sticks ends the run. That file also holds the socket's own test: the bridge adds no thread. `tests/cpp/platform/run_free_test.cpp` holds the busy far end's.
