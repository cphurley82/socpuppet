# The blade spike 🚧

Milestone M40 is an experiment: how does a transaction cross from one process's SystemC kernel to another's, what should carry it, and does a process for each SoC pay? The report, with the recommendation, is [docs/history/blade-spike.md](../../docs/history/blade-spike.md).

🎓 A **blade** is one server of an AI rack: a host CPU and several AI accelerators, each an SoC of its own. SystemC runs one thing at a time, so nine CPUs in one kernel take turns on one core of the machine. Giving each SoC a process of its own gives each a core, and then a read or a write from one SoC to another's memory has to cross from one process to the other. The **process bridge** is what carries it: a pair of bridge ends, one in each process, joined by a **wire** (a socket here, or SIL Kit).

⚠️ Nothing here is part of socpuppet. It is exploratory code:

- The everyday build, coverage and the wheel never see it. It is built only by the `spike` preset, which turns on `SOCPUPPET_BUILD_SPIKES`.
- Nothing under `src/`, `python/` or `tests/` may include or import it.
- It is not written test-first and has no tests: `run.sh` is how it is exercised.
- It includes socpuppet's platform headers and the tests' support headers, so a change there can break it without anything saying so. Run it again before building on it.

## What is here

| Path | What |
|---|---|
| `wire.h` | A message between two processes (a request, a reply, a mark that ends a step, a goodbye) and the `Wire` that carries messages in order. |
| `socket_wire.h` | The wire over a local domain socket, with a thread that reads it, asleep in `recv`, spinning, or spinning for 100 µs and then asleep; or with none (`reading=none`), read by the thread that waits, so that a process is one thread. |
| `bridge.h` | The heart of it. `BridgeEnd` is a SystemC module with a target socket for this process's transactions, which it sends across, and an initiator socket for the other process's, which it makes here. `Doorbell` is how the wire's thread wakes the kernel. |
| `pacing.h` | The two ways a process runs its kernel: `RunFree`, as `socpuppet.pump` does, and `RunInStep`, a step at a time with a mark to each neighbour. |
| `shared_memory.h` | RAM in POSIX shared memory, so that the far process can map it and be given DMI to it. |
| `masters.h` | What makes the traffic: `Talk`, a RISC-V program for a CPU; `Busy`, one that only computes; `Hammer`, a scripted master; `Bulk`, 1 MiB at a time; and `Rebase`, the stand-in for the bridge when every SoC is in one kernel. |
| `blade_spike.cpp` | One process of a scene: one SoC (a bus, RAM, a master) or several joined in its kernel (`socs=N`), and its bridges; or N SoCs in one kernel. Options are `key=value`, listed at its top. Prints one line of JSON marked `[blade]`. |
| `run.py` | Starts the processes of one scene (a pair, a ring or one kernel), collects their lines and appends a record to `results/`. A ring's SoCs can share processes (`--processes`, `--groups`), and a scene can be held to a budget of cores (`--budget`). It refuses a combination that cannot run, and says what to change. |
| `run.sh` | The whole matrix behind the report. |
| `run-quiet.sh` | The few figures that wait for a quiet machine: about three minutes, to run with nothing else busy. |
| `run-compare.sh` | The second round: SIL Kit beside the socket in every scene, and eight SoCs placed onto budgets of 2, 4 and 8 cores. About five minutes, on a quiet machine. |
| `run-two-machines.sh` | The same SIL Kit scenes split across this machine and a second one: a pair, 1 MiB, and a ring of 8 SoCs four here and four there, free-running and in step. About four minutes, with both machines quiet. |
| `compare.py` | Prints the second round's tables from `results/compare-*.jsonl`, as the report lays them out, the two machines' too when there are any. In step, a run *repeats* when every process's work ends at the same simulated moment and the digest of its crossings is the same in every repeat. |
| `wire_bench.cpp` | The floor: a round trip between two processes with nothing but a socket or shared memory between them. |
| `wake_bench.cpp` | How long a thread asleep takes to wake when another writes to it: the price of each hand-over between threads. |
| `silkit/` | SIL Kit on its own (`silkit_bench.cpp`, `steps.py`, `run.sh`), as a wire (`silkit_wire.h`), and keeping the processes in step (`silkit_pacing.h`, `--pace silkit`). |
| `results/` | What the runs printed, one JSON object a line. `results/first-round/` holds the first round's pays and in-step figures, which the second round's replace in the report; `results/loaded/` what a busy machine did. |

## Running it

```sh
uv run cmake --preset spike -B build/blade
uv run cmake --build build/blade --target blade_spike blade_wire_bench blade_wake_bench
BLADE_PROGRAM=build/blade/spikes/blade/blade_spike spikes/blade/run.sh
```

One scene by hand, a CPU against a scripted master in another process:

```sh
uv run python spikes/blade/run.py --program build/blade/spikes/blade/blade_spike \
    --rounds 10000 --pin 1 pair
```

The second round, SIL Kit beside the socket and SoCs on a budget of cores, on a quiet machine, then its tables:

```sh
BLADE_PROGRAM=build/blade/spikes/blade/blade_spike \
BLADE_SILKIT_DIR=/path/to/silkit/install spikes/blade/run-compare.sh
uv run python spikes/blade/compare.py
```

Eight SoCs in two processes of four, each process one thread on a core of its own:

```sh
uv run python spikes/blade/run.py --program build/blade/spikes/blade/blade_spike \
    --socs 8 --processes 2 --reading none --waiting stack --spin-us 50 \
    --pin 1 --every 10000 ring
```

🐧 **Across two machines.** `run.py --remote HOST --remote-from I` starts the ring's processes from the `I`th on another machine, over `ssh` (with `BatchMode`, so a key and no password), inside `--remote-shell` (`{}` is the command; `bash -c {}` by default, `distrobox enter NAME -- bash -c {}` for a container), from `--remote-dir`, held to `--remote-cores` (`"0,6;1,7"`: a list a process, the kernel's core first). Only SIL Kit crosses machines: the registry starts here, listening on every address, and every process is given this machine's address towards the other. The second machine needs the same branch built in the same place, and a remote process that outlives its scene is ended by a `timeout` there.

```sh
BLADE_PROGRAM=build/blade/spikes/blade/blade_spike \
BLADE_SILKIT_DIR=/path/to/silkit/install BLADE_REMOTE=other.local \
BLADE_REMOTE_SHELL='distrobox enter socpuppet-dev -- bash -c {}' \
BLADE_REMOTE_DIR=code/socpuppet-blade-spike spikes/blade/run-two-machines.sh
```

💡 On a machine with other work on it, how each thread is pinned matters more than anything in the bridge: see the report's [what a busy machine does](../../docs/history/blade-spike.md#what-a-busy-machine-does). `--pin N --pin-threads` gives each process N cores and each of its threads one of them.

Each process's `[blade]` line also says where a crossing's time went: `waited_s` (its own crossings, there and back), `queued_s` (the far end's requests, from arriving here to being answered), `taken_s` (replies, from arriving here to being taken), `to_update_s` (from a ring of the doorbell to the kernel's update phase) and `preempted` (how often the system took a core from one of its threads that could still run).

**SIL Kit** is not fetched by the build. Build it from source (MIT, [github.com/vectorgrp/sil-kit](https://github.com/vectorgrp/sil-kit), the spike used 5.0.9) with `-DSILKIT_BUILD_TESTS=OFF -DSILKIT_BUILD_DEMOS=OFF`, install it, and hand the install to the spike with `-DBLADE_SILKIT_DIR=/path/to/install`. That adds `wire=silkit` links and `blade_silkit_bench`; `silkit/run.sh` times SIL Kit's own steps and round trips.

**QBox's hart** needs a build tree with QBox, as `spikes/speed` does: `uv run cmake --preset spike -B build/blade-qbox -DSOCPUPPET_QBOX_DIR=$PWD/build/qbox/install`, then `--cpu qbox_cpu` to `run.py`.
