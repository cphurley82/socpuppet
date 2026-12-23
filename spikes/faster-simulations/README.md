# The faster-simulations spike 🚧

This spike asks where a simulation's time on the wall clock goes, and what would make it shorter. It measures one workload, the small transformer of [the blade](../../docs/blade.md) and [the grid](../../docs/grid.md) answering a prompt, in one simulator and shared out among processes ([placement](../../docs/placement.md)), and it keeps the scripts that measured, the experiments that did not pay, and two patches that are not landed.

🎓 Three clocks appear on this page. **Wall time** is what a stopwatch beside the machine says. **Processor time** is how long the machine's cores were busy, summed, so it is more than the wall time when several work at once, or when one spins while it waits. **Simulated time** is the time inside the simulation, the one the chips' own clocks tell.

⚠️ Nothing here is part of socpuppet. It is exploratory code, not written test-first, and nothing under `src/`, `python/` or `tests/` may depend on it. The two `.patch` files change socpuppet's sources and are for measuring with: apply one to a checkout you will throw away.

## What is here

| Path | What |
|---|---|
| `measure.py` | A layout's wall time, processor time, voluntary switches (a process that slept) and preemptions (one whose core the system took for another program): the middle one of several runs, each a process of its own, the layouts taking turns. `--trees before=PATH after=PATH` runs each layout in two checkouts in turn, which is how a change is measured against what it changed. |
| `phases.py`, `phases_board.py` | A grid's run part by part: built, fabric up, programs loaded, each token, unloaded, by the wall and by the simulated clock. |
| `when.py` | Every line a run said, with when it was said on both clocks. |
| `crossings.py`, `crossings_board.py` | What one access costs by its size, in one kernel and from one process to another. |
| `counts.py` | Sums what each process's bridges counted (it needs `counters-and-knobs.patch` built). |
| `counters-and-knobs.patch` | Counters in the process bridges and the free run (crossings, how long each waited, looks at the pipes, steps, idle waits), written to `$SOCPUPPET_BRIDGE_COUNTS.<pid>`, and knobs in the environment: `SOCPUPPET_SPIN` (`always` or `never`, in the place of [the policy](#a-call-spins-only-while-spinning-pays)), `SOCPUPPET_SPIN_US`, `SOCPUPPET_SPIN_YIELD`, `SOCPUPPET_ENGINE_LOOK_NS`, `SOCPUPPET_ENGINE_YIELDS`, `SOCPUPPET_QUANTUM_NS`. |
| `firmware-clears-by-words.patch` | The accelerator's firmware zeroing a program's window eight words a turn: the way that was measured and not taken. |

## Running it

```sh
export SOCPUPPET_FIRMWARE_DIR=$PWD/build/firmware     # for the Zephyr layouts
uv run python spikes/faster-simulations/measure.py --runs 5 \
    blade:1 blade:6 grid:4x4:1 grid:4x4:4 grid:8x8:1 grid:8x8:8 zephyr-grid:4x4:1
uv run python spikes/faster-simulations/phases.py 8x8 1 zephyr
uv run python spikes/faster-simulations/crossings.py
```

A layout is `board:size:cores`: `grid:8x8:8` is the 8 by 8 grid answering the prompt on eight cores, `zephyr-` in front has the chips run their Zephyr firmware in place of 🎭 the stand-in (a script in Python that answers as the firmware does), and `up:` brings the grid up and tries every pair without the model.

## Where it was measured

Every figure on this page is from one machine unless it says otherwise: a 6-core, 12-thread Ryzen 5 7600X3D, in an Ubuntu 24.04 container (GCC 13.3, Python 3.13), with nothing else of note running (a load average of 1 to 3, most of it these runs). Each is the middle one of five runs, three for the 8 by 8 grid on Zephyr.

⚠️ **Two builds of the same work differ by up to 5%.** The 8 by 8 grid in one kernel ran in 1.66 s at one commit and 1.75 s at the next, which changed nothing that one kernel runs: `perf stat` counted the same 19.6 billion instructions in both, and 6% more cycles in the second. Where the compiler happens to put the code moves the figure that much, so a difference under a twentieth between two builds is not a finding. It happened again when the spin's policy landed, which no one kernel runs either: 1.64 s before it and 1.75 s after, and 0.274 s and 0.291 s for the 4 by 4 grid; three more lines in the policy's header, which read a knob, put both back. So a change to what processes do is measured in one build, with a knob to turn it off, as [the policy](#a-call-spins-only-while-spinning-pays) was.

⚠️ None of it was measured with a QEMU guest, with vLLM, or on QBox. Those need a machine with QEMU and a vfio-user build, which this one has not got, and the desktop that has them was busy.

## Where the time goes

**In one kernel, on the stand-in**, the 8 by 8 grid takes 1.6 to 1.8 s: about 0.65 s to build the platform, bring the fabric up and load 64 programs, and 0.12 s for each of eight tokens. `perf`, with numpy held to one thread, found no one place: the Python interpreter running the scripts 15%, a memory's copy 17% (a loop of one byte a turn, [fixed](#what-landed)), handing a tensor operation to numpy and back 6%, and the rest thinly spread over SystemC, the routers and the links. With numpy's threads as they come, a quarter of the samples (two thirds, for the 4 by 4) were OpenBLAS's idle threads spinning: 0.7 s of processor time a run, and up to 14% of the wall time of the smallest ([below](#numpys-threads-in-the-process-you-run)).

**In one kernel, on Zephyr**, the same grid takes 11.7 s, and 81% of the samples are in the interpreter that runs the RISC-V instructions. `phases.py` says which instructions: loading the 64 programs is 9.95 s of it and 26.6 s of simulated time, and the tokens cost what they cost the stand-in. A chip's firmware zeroes a megabyte of window for each program with the C library's `memset`, which was four instructions a byte ([below](#the-firmware-clears-a-megabyte-a-byte-at-a-time)).

**On cores**, the time was in asking. A process looked at every one of its bridges' pipes each time round its loop and each turn of a crossing's spin: for the 8 by 8 grid on two cores, `strace -c` counted 23.2 million `recvfrom` calls, 23.1 million of them finding nothing, for 107 thousand messages sent. That is what made two cores take 8.3 s where one took 1.9 s, and it is [fixed](#what-landed). What is left is the crossings themselves: on eight cores the grid makes 53 thousand, each waiting 20 to 30 µs for its reply, and the head node tries and loads the chips one at a time, so there is little to do at once.

## What landed

Five changes came out of the spike, each a commit of its own outside it. Before is `main` as it was when the spike ended, after is all five on top of it, the two checkouts taking turns:

| Layout | Firmware | Before | After |
|---|---|---|---|
| Blade, 1 core | 🎭 stand-in | 0.106 s | 0.091 s |
| Blade, 6 cores | 🎭 stand-in | 0.209 s | 0.203 s |
| 4 by 4, 1 core | 🎭 stand-in | 0.351 s | 0.271 s |
| 4 by 4, 2 cores | 🎭 stand-in | 0.561 s | 0.384 s |
| 4 by 4, 4 cores | 🎭 stand-in | 0.560 s | 0.411 s |
| 4 by 4, 8 cores | 🎭 stand-in | 0.669 s | 0.541 s |
| 4 by 4, 17 cores | 🎭 stand-in | 0.808 s | 0.748 s |
| 8 by 8, 1 core | 🎭 stand-in | 2.23 s | 1.61 s |
| 8 by 8, 2 cores | 🎭 stand-in | 8.62 s | 2.11 s |
| 8 by 8, 8 cores | 🎭 stand-in | 6.27 s | 1.95 s |
| 8 by 8, 12 cores | 🎭 stand-in | 6.83 s | 2.07 s |
| Blade, 1 core | Zephyr | 0.296 s | 0.279 s |
| 4 by 4, 1 core | Zephyr | 1.60 s | 1.48 s |
| 4 by 4, 2 cores | Zephyr | 2.09 s | 1.60 s |
| 4 by 4, 8 cores | Zephyr | 1.92 s | 1.57 s |
| 4 by 4, 17 cores | Zephyr | 1.99 s | 1.84 s |
| 8 by 8, 1 core | Zephyr | 12.5 s | 11.7 s |
| 8 by 8, 8 cores | Zephyr | 23.9 s | 12.1 s |
| 8 by 8, 12 cores | Zephyr | 24.2 s | 12.3 s |
| 8 by 8 brought up, 1 core | 🎭 stand-in | 0.478 s | 0.474 s |
| 8 by 8 brought up, 8 cores | 🎭 stand-in | 4.45 s | 1.05 s |
| 8 by 8 brought up, 8 cores | Zephyr | 4.80 s | 1.23 s |

The figures beside each change below are from the sitting that made it, against `main` as it was that day, which was a little quicker in one kernel than the `main` of the table (1.94 s for the 8 by 8 grid, where the table's took 2.23 s: the memory's loop of bytes had grown from 17% of the samples to 29%).

- ✅ **A process asks all its pipes at once whether anything has come**, with one call to the operating system, and reads only those that say so. The 8 by 8 grid on 2, 8 and 12 cores: 8.35 s to 4.08, 6.14 to 2.98, 6.71 to 3.28.
- ✅ **A bridge's end with nothing asked of it says so without sorting its queue**, which had allocated three queues an end a turn. The same three: to 3.01, 2.47 and 2.61 s.
- ✅ **A memory copies its bytes by one `memmove`.** GCC 13 copies a `const` range a byte at a time ([upstream.md](../../docs/upstream.md#gcc-13s-stdrangescopy-moves-the-bytes-of-a-const-range-one-at-a-time)). The 8 by 8 grid in one kernel: 1.94 s to 1.66.
- ✅ **On Linux the asking is by epoll**, which costs by what has come and not by how many pipes there are: a look at 160 pipes went from 11.7 µs to 1.6. The same three layouts again: to 2.05, 1.93 and 2.04 s.
- ✅ **A bridge's reply and a script's write copy by `memmove` too.** A megabyte written by a script in one kernel: 550 µs to 345. Across two processes, 64 KiB read: 39 µs to 26.

## The firmware clears a megabyte a byte at a time

A chip's firmware zeroes what a program exports with `memset`, half a megabyte at 4 by 4 and a megabyte at 8 by 8, for every chip, on a CPU that is itself interpreted. Zephyr builds for size unless told, the toolchain then links its C library as built for size, and that `memset` is a loop of four instructions for each byte. Two ways out were measured, and both together: `firmware-clears-by-words.patch`, which has the firmware zero the window eight words a turn itself, and `CONFIG_SPEED_OPTIMIZATIONS=y` in the firmware's `prj.conf`, which links the C library built for speed, whose `memset` stores words, and compiles the rest for speed too.

| Layout, on Zephyr | Built for size | Clearing by words | Built for speed | Both |
|---|---|---|---|---|
| Blade, 1 core | 0.281 s | 0.142 s | 0.134 s | 0.133 s |
| Blade, 6 cores | 0.371 s | 0.230 s | 0.224 s | 0.223 s |
| 4 by 4, 1 core | 1.49 s | 0.512 s | 0.484 s | 0.481 s |
| 4 by 4, 8 cores | 1.56 s | 0.642 s | 0.704 s | 0.705 s |
| 8 by 8, 1 core | 11.7 s | 3.30 s | 3.09 s | 3.07 s |
| 8 by 8, 8 cores | 12.1 s | 3.57 s | 3.31 s | 3.27 s |

Loading the 64 programs in one kernel goes from 9.94 s to 1.35 s built for speed, and from 26.6 s of simulated time to 3.0 s; a card has a program that exports a megabyte loaded in 40 ms of its clock where it took 421 ms (36 ms clearing by words).

✅ **Built for speed is what landed**, as the firmware's own `prj.conf`: it is as quick as clearing by words with not a line of ours, and its `memcpy` and its boot are quicker with it (0.9 ms of the card's clock to its first answer, from 1.5 ms). ⚠️ One layout of the six prefers the patch, the 4 by 4 grid on eight cores, by a tenth, in both of two sittings; why was not found. Clearing by words on top of it gains under 1%, and stays a patch.

## The head node loads the chips side by side

The head node loaded each chip's program and waited for it before the next, so sixty-four chips that could each check and clear their own program at once took turns. `collectives.load_together` sends every card its program and then waits for them, and the model's host, the blade's and the grid's scenarios and the grid's bring-up load by it. What a card is asked is what it was. Before is the firmware built for speed with the chips loaded one at a time, after is the same with `load_together`, the two checkouts taking turns:

| Layout | Firmware | One at a time | Side by side |
|---|---|---|---|
| Blade, 6 cores | Zephyr | 0.224 s | 0.216 s |
| 4 by 4, 1 core | Zephyr | 0.482 s | 0.471 s |
| 4 by 4, 8 cores | Zephyr | 0.703 s | 0.436 s |
| 4 by 4, 17 processes on 12 threads | Zephyr | 0.819 s | 0.712 s |
| 8 by 8, 1 core | Zephyr | 3.10 s | 3.05 s |
| 8 by 8, 8 cores | Zephyr | 3.30 s | 2.42 s |
| 8 by 8, 12 cores | Zephyr | 3.49 s | 2.45 s |
| 8 by 8, 8 cores | 🎭 stand-in | 1.94 s | 1.86 s |
| 8 by 8 brought up, 8 cores | Zephyr | 1.17 s | 1.10 s |

- ✅ **On cores, Zephyr's chips load at once**: the 8 by 8 grid on eight cores has its programs loaded 1.5 s after it starts, where it took 2.5 s, and for the first time answers sooner on eight cores than on one.
- **In one kernel the wall time is the same**, since one core does the same work in either order, but the head node's clock is not: its 64 programs are loaded in 47 ms of simulated time where they took 3.0 s, which is what a real head node with 64 chips would see.
- 🎭 The stand-in answers a load at once, so there is nothing to wait for side by side, and its figures move by what two builds differ by.
- ⚠️ `phases.py` hears the head node's `fabric up` only when its script next waits, which is now after every program has been sent: so that line's time has the sending in it (about half a second for 64 programs across eight processes), and `loaded` only the waiting.

## A call spins only while spinning pays

A crossing spun for 50 µs, reading the pipes, before it slept until something came. How long is right was measured first, with `SOCPUPPET_SPIN_US`, on `main` as it was at the start of the spike:

| Layout | 0 µs | 50 µs | 200 µs | 1 ms | 5 ms |
|---|---|---|---|---|---|
| 8 by 8, 8 cores | 2.44 s | 1.93 s | 1.92 s | 1.92 s | 1.92 s |
| 4 by 4, 4 cores | 0.441 s | 0.417 s | 0.408 s | 0.407 s | 0.412 s |
| Blade, 6 cores | 0.209 s | 0.202 s | 0.208 s | 0.216 s | 0.220 s |
| 4 by 4, 17 processes on 12 threads | 0.597 s | 0.777 s | 0.868 s | 1.14 s | 1.53 s |

50 µs is right while each process has a core, and wrong when they have not: a process that spins holds a core that the one answering is waiting for. So whether to spin is now a policy, `core/spin_before_sleeping.h`, which a process keeps for all its calls:

- **After two spins running that brought no reply, the next 64 waits sleep at once**, and then one spins again to see.
- **A spin in vain counts only among the four that follow a preemption**: the system taking this process's core for another program, which `getrusage` counts. A spin also ends with no reply when the process that answers is merely busy, on a machine with cores to spare, and to stop spinning for that costs a sleep each time a reply would have come in a moment. A preemption is what says the cores are wanted.

One build, with `SOCPUPPET_SPIN` forcing every call to spin or none, against the policy:

| Layout | Always spins | Never spins | The policy |
|---|---|---|---|
| Blade, 6 cores | 0.203 s | 0.206 s | 0.201 s |
| 4 by 4, 4 cores | 0.405 s | 0.433 s | 0.406 s |
| 4 by 4, 8 cores | 0.534 s | 0.561 s | 0.532 s |
| 8 by 8, 2 cores | 2.09 s | 2.89 s | 2.13 s |
| 8 by 8, 8 cores | 1.88 s | 2.36 s | 1.87 s |
| 8 by 8, 12 cores | 1.98 s | 2.55 s | 1.97 s |
| 8 by 8, 8 cores, Zephyr | 2.42 s | 2.87 s | 2.43 s |
| 8 by 8, 12 cores, Zephyr | 2.45 s | 2.96 s | 2.46 s |
| 4 by 4, 17 processes on 12 threads | 0.662 s | 0.620 s | 0.620 s |
| 4 by 4, 17 processes on 12 threads, Zephyr | 0.701 s | 0.629 s | 0.657 s |
| 4 by 4, 17 processes on 6 threads | 1.80 s | 1.69 s | 1.70 s |
| 4 by 4, 8 processes on 4 threads | 1.29 s | 1.10 s | 1.09 s |
| 8 by 8, 8 processes on 4 threads | 3.91 s | 3.91 s | 3.53 s |
| Blade, 6 processes on 4 threads | 0.274 s | 0.267 s | 0.266 s |

The rows on fewer threads than the machine has are the same machine with the run kept to that many (`taskset`).

- ✅ **The policy is within 2% of the better of the two in every row but one** (Zephyr, 17 processes on 12 threads, where it is halfway), and on four threads it beats both for the 8 by 8 grid: some of its calls are worth a spin and some are not.
- **Counting spins in vain alone was not enough.** Without the preemptions the 8 by 8 grid on two cores took 2.26 s where always spinning took 2.11 s: two processes of 32 chips each are usually busy when the other asks, so most spins end with no reply, on a machine with ten threads idle. Its processes were preempted about 100 times in a run; the 17 on 12 threads, 2,500 times.
- **The figures were tried, not derived**: two spins in vain and a rest of 64 against four and 32 (which never rests where it should), three and 64, and rests of 128 and 256 or ones that double (no better); the four after a preemption against one, two, eight, 16, 64 and 256 (one misses the 17 processes, eight and more lose a per cent or two where each has a core).
- 🚧 **Not measured where it was meant for**: [a QEMU guest's chips on eight and sixteen cores](../../docs/vllm-in-the-guest.md#what-it-found-on-the-grid) of the 24-core desktop, which answer several times slower than on four. The desktop was running another guest throughout. Nor on macOS, where the system counts preemptions for a whole process and not for a thread.
- ❌ `SOCPUPPET_SPIN_YIELD=1`, giving the core up between looks while spinning: nothing gained where each has a core, and 0.75 s to 1.27 s where they have not.

## What was tried and not landed

### The tensor engine

- ❌ `SOCPUPPET_ENGINE_YIELDS=1`, the engine giving the kernel back between a job's steps: 1.93 s to 1.97 s for the 8 by 8 grid on eight cores. No difference to this workload; what it is for, a guest's registers answered sooner, was not measured.
- ❌ `SOCPUPPET_ENGINE_LOOK_NS`, how often a waiting engine looks again, 1 µs of simulated time as built: 100 ns and 10 ns change nothing, 10 µs makes the 8 by 8 grid 4% slower in one kernel and 100 µs 40%, as the scripts that wait for the engine then poll for longer.

### The quantum

🎓 The quantum is how far one CPU may run ahead of the rest before it lets them catch up, 100 µs of simulated time as built. `SOCPUPPET_QUANTUM_NS` sets it.

| Layout, on Zephyr | 10 µs | 100 µs | 1 ms |
|---|---|---|---|
| 4 by 4, 1 core | 1.96 s | 1.49 s | 1.50 s |
| 4 by 4, 8 cores | 2.08 s | 1.60 s | 1.75 s |
| 8 by 8, 1 core | 15.8 s | 11.7 s | 11.7 s |

❌ **100 µs stays.** A shorter one costs a quarter more, and a longer one gains nothing in one kernel and loses a tenth on cores. On the stand-in, which has no CPU to run ahead, it changes nothing (1.63 s at all three).

### Waiting out idle time more exactly

❌ An idle process waits on the wall for what its clock says is next, by `poll`, which counts in milliseconds. With `ppoll`, which counts in nanoseconds, the 4 by 4 grid on Zephyr on four cores took 1.608 s against 1.615 s. The idle waits are real idleness: the chips waiting for the head node.

### numpy's threads in the process you run

The processes a simulation starts keep numpy to one thread, and the one you run yourself has numpy as it comes, which was decided: that process is yours. With `OPENBLAS_NUM_THREADS=1` set for it, in one kernel: the blade 0.098 s to 0.084 s, the 4 by 4 grid 0.312 s to 0.300 s, the 8 by 8 the same, and 0.7 s less processor time for each. Small on a quiet machine, and it grows with what else wants the cores. Not landed, as it would undo a decision.

### What a crossing costs

By `crossings.py`, a script on one SoC writing to and reading from a RAM on another, in microseconds an access, as landed:

| Bytes | One kernel: write | read | Two processes: write | read |
|---|---|---|---|---|
| 4 | 1.0 | 0.9 | 12.3 | 7.6 |
| 256 | 1.1 | 0.9 | 13.0 | 8.6 |
| 4096 | 1.4 | 1.1 | 14.0 | 11.1 |
| 65,536 | 5.1 | 3.7 | 30.9 | 26.5 |
| 1,048,576 | 345 | 321 | 936 | 979 |

A crossing is about ten times an access in one kernel however small it is: two messages through the operating system and a process woken at each end. After the copies were made `memmove`s, `perf` finds a megabyte's time in the C library's `memmove` and the operating system and nowhere in socpuppet: the bytes are copied six to eight times on their way. 🚧 Fewer copies, or memory that two processes share so that a RAM is not crossed to at all, is the next lever, and a design of its own ([process-bridge.md](../../docs/models/process-bridge.md#what-it-leaves-out)).
