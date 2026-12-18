# Process bridge

🧵 `sp.ProcessBridgeEnd` · C++ `socpuppet::ProcessBridgeEnd` · registry name `process_bridge_end`

## What it is for

A process bridge is a connection whose two ends are in two processes, each running a SystemC kernel of its own. A transaction made at one end's `target` socket is made at the other end's `initiator` socket, at the same address and with the same data, and its response comes back. 🎓 SystemC runs one thing at a time, so nine CPUs in one kernel take turns on one core of this machine; a process for each SoC of a board gives each a core of its own. The bridge is what joins them, so that two SoCs look the same to their models whether they share a kernel or not.

It stands for no one piece of hardware: it is how the simulator carries what the board's wiring between two chips carries. It does not model that wiring. A PCIe link or a scale-up link between two SoCs is still a model of its own, at one end or the other.

## What it does

```text
this process                                          the far process
bus ─▶ end.target ─▶ a request ══ pipe ══▶ far end.initiator ─▶ far bus
bus ◀── end.initiator ◀── a request ══ pipe ══ far end.target ◀── far bus
```

- **A pipe joins the two ends** (`socpuppet::ProcessBridgePipe`) and carries the bridge's messages in order: a request, its reply, and a goodbye. There are two kinds of pipe. `InProcessPipe` has both ends in one process and one kernel: it is the reference the other placements are held to. `SocketPipe` is a local stream socket between two processes, each message sent as its frame (`core/process_bridge_frame.h`: a header that says how many bytes of data and of extensions follow, then the data, then the extensions).
- **Two sides sending at once cannot wedge.** A socket holds only a few hundred KiB, and two processes each sending the other more than that would each wait for the other to make room. So a send that would wait reads what has come meanwhile, and waits in `poll()` for room or for more. ⚠️ What it read is no longer on the socket for `poll()` to see, so whoever waits on a pipe takes what has come after its last send; a call waiting for its reply sleeps only after a round in which it neither took nor answered anything.
- **A crossing takes no simulated time.** The call that made it waits for its reply on the stack: it does not give its kernel back, so nothing else in its process runs and its clock stands still, as a call in one kernel does. ⚠️ So a crossing stops its whole process, every SoC in that kernel included.
- **The thread that waits reads the pipes.** A process is one thread, and the bridge starts none of its own. A call waiting for its reply reads every pipe of its process and answers the far ends' requests itself, since a far end may be waiting on its own reply. It spins for 50 µs, as a reply often comes within microseconds, then sleeps in `poll()` until something comes, so that a process sharing a core gives it back.
- **Running free.** `socpuppet::RunFree` (`models/run_free.h`) runs a platform as fast as it can while it works (idle time is another matter, below), with no regard for the far processes' clocks, and reads the pipes between one moment and the next. A request that comes while a hart computes is answered as the hart gives the kernel back, at most a quantum of its work later. With nothing due, the loop sleeps until something comes; before the kernel's first run, the processes about to start count as due.
- **Idle time passes as the wall's does.** A gap to the next thing due that is longer than twice the global quantum is idle time, since a busy hart is due again within its quantum, or a little past it (QBox's, a quantum and 96 ns in the disk test): twice the quantum leaves room for that. The run waits idle time out on the wall, for as long as the gap is, or until something comes, as QEMU does with an idle guest under `-icount sleep=on`, and as socpuppet's own interactive Linux does ([linux.md](../linux.md)). Anything due within twice the quantum runs at once, however far ahead of the wall the clock is: a process that works is never held, and one slower than the wall owes nothing. What a far end asks during the wait is answered without putting off the moment waited for, whose wall deadline holds until the clock moves on. 🎓 Without it, firmware that sleeps from one timer to the next leaps from each to the next: the SSD's Zephyr, idle until its host asks, was hours ahead in a moment and past the end of SystemC's time (2⁶⁴ ps, some 213 days) within two seconds. ⚠️ With a global quantum of zero every gap is idle time, so the clock moves no faster than the wall's: give a free-running process a quantum.
- **Goodbye.** Once a process's own work is done it says goodbye across every bridge, which promises it will make no more requests, and goes on answering until every far end has said goodbye too. Without that, a process that finished first would leave a far end still crossing waiting for ever.
- **Debug transport crosses** (a debugger's access: no simulated time, no side effects). It goes as a request of its own, made on the far side by debug transport, and how many bytes the far target gave comes back with them. ⚠️ Debug transport may not wait in simulated time, and an ordinary transaction may: a debug access waiting for its reply answers only the far ends' debug accesses, and their ordinary ones wait for the kernel.
- **Wires cross**: an end has as many one-bit wires each way as it is given (`wire_in0`, `wire_out0`…, the same number at both ends), an interrupt line say; one left unconnected reads low. A wire is sent once it is seen on its own side, a delta cycle after it is written, as a message of its own. The far end's thread does what came in the order it came, its requests and its wires, and waits the delta cycle a SystemC signal takes to be seen after setting each wire: so free-running a wire is set on the far side before the next crossing from here is made there, and a rise and a fall that come together are each seen, as an edge-triggered interrupt needs. ⚠️ A hart that writes a wire and crosses within its quantum, without giving the kernel back, crosses before the wire does, as in one kernel the far model would not yet see it either. ⚠️ A crossing answered by a call of the far side's waiting on its own crossing is made before the wires that came before it are set: that call cannot let the kernel set them. In one kernel the far side's requests are always answered so.
- **A far end that goes away** mid-run, its process ended or its pipe closed before it said goodbye or with a crossing to it still to come (its goodbye promises it will ask nothing more, not that it will answer nothing more), is noticed by the next look at its pipe: a crossing waiting for it fails with `TLM_GENERIC_ERROR_RESPONSE`, nothing more is sent to it, and the run ends with a `std::runtime_error` that names the bridge's end (`` The far end of the process bridge `a.to_b` went away mid-run… ``). A closed socket is always readable, so it is no longer waited on: nothing spins on it. 💡 On macOS, where a far process has no signal of its parent's death, this is also what ends a stray copy: its first look at its pipe finds the parent gone.

⚠️ Running free, each process keeps its own clock, and two processes' clocks are anywhere against each other: firmware that times its neighbour out is timing this machine.

## From Python

🧵 Each process builds its own platform with a `sp.ProcessBridgeEnd` in it, given one half of a connected local socket, and runs it with `Platform.run_free(until=...)`. `extensions="pcie"` carries a PCIe link's extensions, and `wires=` gives it wires each way, the same at both ends. In C++ the registry's ends wait in `ProcessBridgesOfThisProcess()`: a process has one kernel, so one set of bridges.

`sp.FarSide.start(build, **arguments)` starts the second process and makes the socket: the far process imports `build`, a function at the top of a module, and calls it with its half and the arguments, builds the `sp.FarBoard` it returns, and runs it free until every far end of its bridges has said goodbye (`Platform.every_far_end_has_said_goodbye`), as a process whose work is answering others' does. Its consoles' lines come back over a pipe, and a `sp.Transcript` given `far_sides=` hears them with this process's own. ⚠️ They are in the order they were heard here, each with its own process's time: the two clocks do not agree.

A board's PCIe link can be a bridge. The host takes `drive=functools.partial(add_drive_across_a_process_bridge, socket=far_side.socket)` (`socpuppet.boards.drive`), which puts a bridge's end where the drive's endpoint would be, and the far side's build function describes `add_ssd_across_a_process_bridge(platform, socket, blocks=...)` (`socpuppet.boards.ssd`), the SSD and its endpoint behind the other end. `tests/python/test_host_and_ssd_in_two_processes.py` runs Zephyr's disk test so, the host in one process and the SSD in another, with the images unchanged.

```python
ssd = sp.FarSide.start(ssd_with_its_firmware, blocks=4096, image=str(ssd_image))
board = host(drive_blocks=4096,
             drive=functools.partial(add_drive_across_a_process_bridge,
                                     socket=ssd.socket))
transcript = sp.Transcript(board.platform, {"host": board.uart}, far_sides=[ssd])


def a_verdict():
    transcript.listen()
    return ztest.verdict_of(board.uart.output) is not None


board.platform.run_free(until=a_verdict)
ssd.wait()
```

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

- **The link's list** is a `socpuppet::ProcessBridgeExtensions` (`models/process_bridge_extensions.h`), given to each end as it is built. `Carry<Extension>(size, to_bytes, from_bytes)` adds an extension of a fixed size, whose bytes `to_bytes` writes into the span it is given and `from_bytes` makes it from; the two ends of a bridge must be given the same list. ⚠️ A list is refused as it is built, with `std::logic_error`, if it carries an extension twice, more than 256 of them, or more bytes in all than a frame carries. A PCIe link's is `PcieLinkExtensions()` (`models/pcie_link_extensions.h`): `PcieConfigurationAccess` and `PcieRequesterId`, two bytes each.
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

🚧 This is the first part of [M42](../roadmap.md). Still to come, and not designed out:

- **In step**, where the processes keep their clocks together a coarse step at a time, so that a run repeats. ⚠️ A call waiting on the stack cannot run in step (it never lets its own step end), and that combination is to be refused with what to change.
- **DMI**, and a debugger's look at a far RAM without its kernel: RAM shared between processes is to be POSIX shared memory.
- **SIL Kit**, a second kind of pipe between machines. The seam allows it: a pipe read by a thread of its own gives a descriptor that thread makes readable.
- **Placement**: which SoCs share a process, by a budget of cores. A board is split by hand, one far side at a time, and only its PCIe link can be made a bridge yet.

## The contract

Every kind of pipe must pass `ProcessBridgeContract` (`tests/cpp/contracts/process_bridge_contract.h`), run over each in `tests/cpp/contracts/process_bridge_test.cpp`: `InOneKernel`, and `OverALocalSocket`, whose test starts a copy of itself for each other side. That file also holds the socket's own tests: an idle side waits without spinning, a waiting call sleeps after a short spin, and the bridge adds no thread. `tests/cpp/platform/run_free_test.cpp` holds the busy far end's.
