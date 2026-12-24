# The faster-simulations spike 🚧

This spike asks where a simulation's time on the wall clock goes, and what would make it shorter. It measures one workload, the small transformer of [the blade](../../docs/blade.md) and [the grid](../../docs/grid.md) answering a prompt, in one simulator and shared out among processes ([placement](../../docs/placement.md)), and it keeps the scripts that measured, the experiments that did not pay, and two patches that are not landed.

🎓 Three clocks appear on this page. **Wall time** is what a stopwatch beside the machine says. **Processor time** is how long the machine's cores were busy, summed, so it is more than the wall time when several work at once, or when one spins while it waits. **Simulated time** is the time inside the simulation, the one the chips' own clocks tell.

⚠️ Nothing here is part of socpuppet. It is exploratory code, not written test-first, and nothing under `src/`, `python/` or `tests/` may depend on it. The two `.patch` files change socpuppet's sources and are for measuring with: apply one to a checkout you will throw away.

## What is here

| Path | What |
|---|---|
| `measure.py` | A layout's wall time, processor time, voluntary switches (a process that slept) and preemptions (one whose core the system took for another program): the middle one of several runs, each a process of its own, the layouts taking turns. `--trees before=PATH after=PATH` runs each layout in two checkouts in turn, which is how a change is measured against what it changed, and `--knobs name=KEY=VALUE ...` runs each in one checkout with each setting of the environment in turn, which is how two ways are measured in one build. |
| `phases.py`, `phases_board.py` | A grid's run part by part: built, fabric up, programs loaded, each token, unloaded, by the wall and by the simulated clock. |
| `when.py` | Every line a run said, with when it was said on both clocks. |
| `crossings.py`, `crossings_board.py` | What one access costs by its size, in one kernel and from one process to another. |
| `counts.py` | Sums what each process's bridges counted (it needs `counters-and-knobs.patch` built). |
| `timeline.py` | A crossing stage by stage across the two processes it is between: sent, taken, answered, the reply seen (it needs the same patch built, and `$SOCPUPPET_TIMELINE`). |
| `steps.py` | What one step of the tensor engine costs, for a Python function that does nothing, `ADD` and `REARRANGE`. |
| `counters-and-knobs.patch` | Counters in the process bridges and the free run (crossings, how long each waited, looks at the pipes, steps, idle waits, and a timer by name around any part), written to `$SOCPUPPET_BRIDGE_COUNTS.<pid>`; what each process's bridges did and when, written to `$SOCPUPPET_TIMELINE.<pid>`; and knobs in the environment: `SOCPUPPET_SPIN` (`always` or `never`, in the place of [the policy](#a-call-spins-only-while-spinning-pays)), `SOCPUPPET_SPIN_US`, `SOCPUPPET_SPIN_YIELD`, `SOCPUPPET_OUTSIDE=lazy`, `SOCPUPPET_IDLE_SPIN_US` and `SOCPUPPET_IDLE_SPIN_POLICY` ([what each is](#a-crossing-part-by-part)), `SOCPUPPET_ENGINE_LOOK_NS`, `SOCPUPPET_ENGINE_YIELDS`, `SOCPUPPET_QUANTUM_NS`. |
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

⚠️ None of it was measured with a QEMU guest or on QBox, and vLLM only [in the last round](#a-tensor-operation-is-lent-its-operands), on the desktop. Those need a machine with QEMU and a vfio-user build, which this one has not got, and the desktop that has them was busy.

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

## After the loads: where an answer goes

With the programs loaded side by side, the parts of the 8 by 8 grid's run were timed again (`phases.py`, seconds on the wall):

| Part | 🎭 stand-in, 1 core | 8 cores | Zephyr, 1 core | 8 cores |
|---|---|---|---|---|
| Built, fabric up, 64 programs loaded | 0.65 to 0.72 | 0.86 | 2.03 | 1.16 |
| of which the programs loaded | at once | 0.22 | 1.30 | 0.48 |
| Each of eight tokens | 0.079 | 0.065 | 0.084 | 0.075 |
| Unloaded | at once | 0.22 | 0.14 | 0.23 |

- **A token costs the same on one core as on eight**, as it did: it is a chain of collectives, each waiting for the last.
- **On Zephyr in one kernel the loading is still the largest part**, 1.30 s of 2.9: 64 CPUs' instructions, one core to run them.
- `perf` of the stand-in's grid in one kernel found the Python interpreter (17% of the samples), the switches between SystemC's threads (13%, in six of its functions) and one copy (7%, below).

Four changes came of it, and one of them of vLLM's run, which this spike had not measured before.

### Threads that wait for Python wait in a line

🎓 Python runs on the simulation's main stack only, so a thread process (a script, a tensor engine) hands its Python to one **executor** and waits for it. Every thread that waited for the executor woke after each job, to find it taken again by all but one: with 225 scripts waiting, 225 wakings a job.

Three ways to end that were built into one program and chosen between by a knob (`measure.py --knobs`), so that one build was measured against itself; the patch that did it rewrote the executor three ways and is not kept:

| Layout | As it was | Every job handed over runs before anyone wakes | A line, its head woken | A queue of jobs |
|---|---|---|---|---|
| 8 by 8, 1 core | 1.709 s | 1.459 | 1.529 | 1.529 |
| 8 by 8, 8 cores | 1.685 s | 1.734 | 1.675 | 1.756 |
| 8 by 8, 8 cores, Zephyr | 2.070 s | 2.125 | 2.083 | 2.108 |
| 15 by 15 brought up, 1 core | 3.861 s | 3.350 | 3.453 | 3.466 |

✅ **The line landed**: each waiting thread has an event of its own, and only the head of the line is woken when a job is done, after the thread whose job it was. ❌ Running every job before waking anyone was the quickest in one kernel and 3% slower on eight cores, where a process then does more between two looks at its pipes (433 thousand steps of the free run against 300 thousand, and 14 thousand sleeps in a crossing against 10 thousand).

### A group's programs are loaded with the fabric asked once

`GridFabricManager.ready()` reads a register of every card, and each card's load asked it: 64 times 64 reads to load an 8 by 8 grid. `load_together` now asks each fabric once for the group. With the same simulator, the two Python trees taking turns:

| Layout | Asked by each card | Asked once |
|---|---|---|
| 8 by 8, 8 cores | 1.882 s | 1.673 s |
| 8 by 8, 8 cores, Zephyr | 2.468 s | 2.091 s |
| 8 by 8 brought up, 8 cores | 1.027 s | 0.881 s |
| 15 by 15 brought up, 8 cores | 47.4 s | 35.8 s |
| 4 by 4, 8 cores | 0.535 s | 0.516 s |

In one kernel it is within 2% either way (1.478 s and 1.458 s for the 8 by 8 grid), a read there being a microsecond. ⚠️ Before the executor's line it was 3% slower in one kernel: every script became ready at once, and each woke all the others.

### Bytes from Python are copied in one move

A tensor operation's result came back from Python as chars and was made a vector of bytes one at a time, GCC 13's way with a range of another type ([upstream.md](../../docs/upstream.md#gcc-13s-stdrangescopy-moves-the-bytes-of-a-const-range-one-at-a-time)): 7% of the samples of the grid in one kernel. By pointers it is one `memmove`, there and in the three other places that take bytes from Python.

### A tensor operation is lent its operands

vLLM on the blade's four cards, from this machine's Python (`tests/python/test_vllm_on_cards.py`), took 1.6 s to answer eight tokens where plain vLLM on the CPU takes 0.7 s. ⚠️ These figures are from the desktop, a 24-core x86-64 with other programs' work on it, since the other machine has no vLLM: read each against the one beside it.

- **Timed from vLLM's worker**, a token was 0.19 s, all of it waiting for the cards' run: its own part (the step, the ranks agreeing) is 5 ms.
- **`strace` of the simulation** showed it busy the whole time, not waiting.
- **Timers in the tensor engine's step** said on what, over the eight tokens: 2.8 GB of operands (each card reads its 40 MB of weights again for every token) cleared to zeros before being read into (0.42 s), copied out of the card's RAM (0.18 s), and copied again into a Python `bytes` (0.47 s). numpy's arithmetic was 0.24 s.

| | A token | Eight answered |
|---|---|---|
| As it was | 0.19 s | 1.6 s |
| Python is lent each operand, a view with no copy | 0.075 s | 0.65 s |
| and the engine hands it over where it lies in the card's RAM | 0.05 s | 0.45 s |

While this was measured, `main` gained the cards' key-value cache: a request is then 13 runs of one position each, where the whole context is 8 runs of 32 positions. The whole of both changes against `main` with the cache, the two simulators taking turns under one Python, the middle of three (seconds to answer eight tokens):

| | From the cache | The whole context |
|---|---|---|
| 🎭 stand-in, `main`'s simulator | 1.93 | 1.49 |
| 🎭 stand-in, with both changes | 0.42 | 0.47 |
| Zephyr, `main`'s simulator | 2.00 | 1.48 |
| Zephyr, with both changes | 0.51 | 0.55 |

The cache had looked slower than the whole context, 13 runs to 8, because a run cost the same whatever it worked out: its 40 MB of weights, copied three times.

✅ Both landed. An operation is handed read-only `memoryview`s, good while it runs, and one that keeps an operand stops the run with what to do instead. Where the card's memory is a RAM, the view is of the RAM itself (DMI), so the weights are not copied at all. What is left of a token with the whole context is numpy's arithmetic (0.032 s of 0.05), the result's way back into the RAM (0.008 s) and the rest. 🚧 From the cache a run is 0.03 s, and that is its steps: 2,750 a run on four cards, each a call into Python of 7 µs on average, of which `rearrange` alone is 11,700 calls of 3 µs a request (1.5 µs with `numpy.ndarray` in the place of `as_strided`, not taken: 4% of the answer). Fewer and larger steps, which is the compiler's to give, is what would shorten it.

⚠️ The grid's tensors are small, and for them lending costs a little more than copying did: about 0.6 µs a step. The 8 by 8 grid in one kernel took 1.42 s before the two changes and 1.46 s after, which is also what two builds differ by.

### After this round

`main` as it was when the round began against all of it, the two checkouts taking turns:

| Layout | Firmware | Before | After |
|---|---|---|---|
| Blade, 1 core | 🎭 stand-in | 0.091 s | 0.089 s |
| Blade, 6 cores | 🎭 stand-in | 0.202 s | 0.202 s |
| 4 by 4, 1 core | 🎭 stand-in | 0.277 s | 0.265 s |
| 4 by 4, 8 cores | 🎭 stand-in | 0.535 s | 0.519 s |
| 8 by 8, 1 core | 🎭 stand-in | 1.658 s | 1.464 s |
| 8 by 8, 2 cores | 🎭 stand-in | 2.157 s | 1.981 s |
| 8 by 8, 8 cores | 🎭 stand-in | 1.887 s | 1.654 s |
| 8 by 8, 12 cores | 🎭 stand-in | 1.984 s | 1.740 s |
| 4 by 4, 1 core | Zephyr | 0.480 s | 0.464 s |
| 8 by 8, 1 core | Zephyr | 3.115 s | 2.878 s |
| 8 by 8, 8 cores | Zephyr | 2.459 s | 2.044 s |
| 8 by 8 brought up, 1 core | 🎭 stand-in | 0.480 s | 0.468 s |
| 8 by 8 brought up, 8 cores | 🎭 stand-in | 1.028 s | 0.883 s |
| 8 by 8 brought up, 8 cores | Zephyr | 1.116 s | 0.983 s |
| 15 by 15 brought up, 1 core | 🎭 stand-in | 3.572 s | 3.487 s |

🚧 **What is left, on cores, is what a crossing costs.** The 15 by 15 grid is brought up in 3.5 s in one kernel and 36 s on eight cores: trying every pair is a message forwarded chip to chip, each hop between two processes a crossing of 20 to 30 µs where it is a microsecond inside one.

## A crossing, part by part

The round after took the 🚧 above: where a crossing's 20 to 30 µs goes. `counts.py` on `main` as it then was, on eight cores:

| Layout | Wall | Crossings | Each waited | Of them slept | A look | Pipes a process |
|---|---|---|---|---|---|---|
| 8 by 8 brought up | 0.92 s | 30,327 | 21 µs | 313 | 1.6 µs | 64 to 112 |
| 8 by 8 answering | 1.76 s | 86,145 | 33 µs | | 1.6 µs | 64 to 112 |
| 15 by 15 brought up | 36.3 s | 285,315 | 128 µs | 278,538 | 6.5 µs | some 800 |

🎓 A *look* is one pass over a process's pipes for anything that has come; a call waiting for its reply looks time and again, and so does the loop that runs the platform. Every chip of a grid has a link to each chip in its row and its column, so the pipes grow faster than the chips do.

**The 15 by 15 grid was slow for what a sleep cost, not for what a message cost.** Trying every pair has every chip run a program at once, so a call's reply rarely comes within its 50 µs spin, and nearly every crossing slept. A sleep handed `poll()` the process's 800 descriptors, and the system sets up a wait on each and takes it down again. Spinning for 300 µs in place of 50 took the 36 s to 21 s (`SOCPUPPET_SPIN_US`), which said the sleep was the cost. ✅ A process now waits on one list the system keeps (`epoll`, where there is one): 36.7 s to 10.8 s.

**`timeline.py` follows one crossing through both processes.** The head node's simple crossings while the 8 by 8 grid is brought up on eight cores, in microseconds, each the mean over the run:

| Stage | A sleep by `poll()` | By `epoll` | And a look that asks nothing |
|---|---|---|---|
| The request is sent | 1.1 | 1.2 | 1.1 |
| Until the far process takes it | 9.6 | 6.3 | 3.1 |
| Until it begins to answer | 1.1 | 1.1 | 0.4 |
| The transaction itself | 0.3 | 0.3 | 0.3 |
| The reply is sent | 1.2 | 1.2 | 1.2 |
| Until the caller sees it | 3.8 | 3.8 | 1.6 |
| All of it | 16.9 | 13.9 | 7.8 |

The two sends are 2.3 µs of it and the transaction a quarter of one. The rest is waiting to be noticed: the far process is usually awake and on its way round its loop (a look at the far ends outside, `done()` asked in Python, a look at the pipes), and the caller sees its reply a spin and a half after it came.

✅ **A socket is read once for a message, not twice.** A read that came back short took all there was, and the read after it was a system call to be told so: 1 to 3% of a grid's answer on cores.

✅ **A look asks nothing of a pipe that has nothing.** The system names the pipes that have something in one call, but a look walked all 800 ends to ask each first whether its pipe could still tell by its descriptor, which was the 6.5 µs: 12 s of the 24 s of processor time that bringing the 15 by 15 grid up still took. Now a look reads the pipes the system names and the few that cannot tell just now, which the bridges keep a list of: 0.6 µs a look for either grid, and a crossing of the 15 by 15 grid waits 15 µs where it waited 128. ⚠️ For this a pipe promises one thing more: that it stops telling by its descriptor only in a send (`core/process_bridge_pipe.h`).

✅ **A call that waits asks no end to answer while none has anything to do.** It asked every end each turn of its spin, 800 of them for nothing. The bridges now count what their ends have to do: 6.27 s to 4.82 s for the 15 by 15 grid, and 0.69 s to 0.63 s for the 8 by 8 grid brought up. ⚠️ A count and not a flag that a pass clears: an answer may make a crossing of its own, and its wait must still see what the ends after it have to do. A review found that before any run did.

The builds against `main`, taking turns (`measure.py --trees`), each the middle of five; the last column is from a second sitting, in which the column before it came out within a hundredth part of what it is here:

| Layout | Firmware | `main` | Waits by `epoll` | And reads once | And a look asks nothing | And a waiting call asks none |
|---|---|---|---|---|---|---|
| 15 by 15 brought up, 8 cores | 🎭 stand-in | 36.73 s | 10.75 s | 10.57 s | 6.25 s | 4.82 s |
| 8 by 8 brought up, 8 cores | 🎭 stand-in | 0.896 s | 0.784 s | 0.769 s | 0.678 s | 0.631 s |
| 4 by 4 brought up, 8 cores | 🎭 stand-in | 0.181 s | 0.179 s | 0.175 s | 0.174 s | |
| 8 by 8, 2 cores | 🎭 stand-in | 2.003 s | 1.826 s | 1.810 s | 1.658 s | 1.596 s |
| 8 by 8, 8 cores | 🎭 stand-in | 1.685 s | 1.583 s | 1.545 s | 1.453 s | 1.407 s |
| 8 by 8, 12 cores | 🎭 stand-in | 1.756 s | 1.676 s | 1.648 s | 1.538 s | 1.490 s |
| 8 by 8, 8 cores | Zephyr | 2.069 s | 1.980 s | 1.947 s | 1.857 s | 1.802 s |
| 4 by 4, 8 cores | Zephyr | 0.437 s | 0.440 s | 0.420 s | 0.411 s | |
| 4 by 4, 17 cores | 🎭 stand-in | 0.606 s | 0.577 s | 0.600 s | 0.582 s | 0.597 s |
| Blade, 6 cores | 🎭 stand-in | 0.205 s | 0.207 s | 0.202 s | 0.201 s | 0.201 s |
| 8 by 8, 1 core | 🎭 stand-in | 1.489 s | 1.474 s | 1.460 s | 1.466 s | 1.463 s |
| 15 by 15 brought up, 1 core | 🎭 stand-in | 3.589 s | 3.519 s | 3.503 s | 3.531 s | 3.577 s |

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

### The SSD's firmware built for speed

The card's firmware is built for speed, and the SSD's was tried the same way (`CONFIG_SPEED_OPTIMIZATIONS=y`), on the desktop:

| | Built small | Built for speed |
|---|---|---|
| The SSD's firmware says hello | 0.091 s | 0.088 s |
| The host and the SSD say hello | 0.362 s | 0.335 s |
| and by the simulated clock | 576.6 ms | 508.7 ms |
| The whole boot chain | 0.372 s | 0.350 s |
| The seven files of SSD tests | 34.9 s | 33.7 s |
| Linux on the drive | 92 s | 92 s |

❌ **Not taken.** It gains a few hundredths of a second where the card's gained seconds: the SSD has no megabyte to clear. And it makes the SSD quicker at making its table than the page that teaches the boot says (a quarter of a second), which a test holds it to (`test_a_host_whose_ssd_is_making_its_table_has_printed_nothing`).

### The guest's bring-up loading side by side

`tools/guest/bring_up_the_blade.py` loads the four cards one at a time from inside a QEMU guest. With `load_together` in its place, six turns of each in one guest: 0.98 ms against 0.90 ms for the 🎭 stand-in's cards, and 17.5 ms against 13.9 ms for Zephyr's. ❌ Not taken: milliseconds of a run of seconds.

### Spinning before an idle process sleeps

A far process with nothing to do sleeps at once, and is woken for each request. With `SOCPUPPET_IDLE_SPIN_US=50` it looks at its pipes for 50 µs first: 5% of bringing the 8 by 8 grid up, 2% of its answer, nothing for 15 by 15. ❌ Not taken: with it the 8 by 8 grid on Zephyr never finished, six runs of six, every process asleep and nothing in any pipe, and one run of the stand-in's grid in a hundred or so stopped the same way. ⚠️ The stand-in's one stop showed only because the knob was run many times over, so each change that did land was run 100 times a layout first, and none stopped.

Why it stopped was found afterwards, and half of it was `RunFree`'s own. A 2 by 2 grid on two processes stops too, and a line written for each message sent and taken, and for each wait, gave the order:

1. The head node's script waits for a card's interrupt. Its process is idle: the next thing due is a Zephyr timer 322 s of simulated time ahead, so the run waits on the wall for that.
2. The spin takes the card's interrupt message, and the run goes round without waiting.
3. This time round `done()` is false, and the run's own look finds nothing new, so nothing is said to have come.
4. The run asks how long the kernel is idle, and `Platform::TimeToNextActivity` finishes the moment first: the message is answered, the script wakes, makes its last 54 reads and says `done`.
5. The next thing due is 322 s ahead again, nothing came, and the run waits 322 s of the wall with `done()` true and never asked. Every message has its answer, no pipe holds anything, and every other process waits for this one's goodbye.

The spin's fault was to take what came outside the run's look and not say so. The run's was to wait on a `done()` it had asked before the kernel ran: anything else that takes a far end's request outside its look does the same, and a debugger's read across a bridge from the run's own condition does (`tests/cpp/platform/run_free_test.cpp`). `RunFree` now asks again before it waits whenever it has just finished a moment, and with that rule the knob ran the Zephyr grids of 8 by 8, 4 by 4 and 2 by 2 and the stand-in's 8 by 8 forty times each, and none stopped. The knob is still not taken: the gain is as small as it was.

### Looking outside less often

Each time round its loop a run looks at the far ends outside the simulation and asks `done()`, both in Python, about 1.7 µs and 0.9 µs. With `SOCPUPPET_OUTSIDE=lazy` a wait that a bridge's pipe ended owes the far ends outside no look: 1 to 4% on eight cores, and 1 to 2% once looks were cheap. ❌ Not taken: a free run promises to look at the far ends outside before each sleep, and this bends that for a figure the size of two builds' difference.

### Steps handed to Python several at a time

A step of the tensor engine hands its operation to the executor that runs Python on the main stack, and waits. `steps.py`, a list of 2,000 steps on two operands of 64 floats, in microseconds a step:

| Operation | A step |
|---|---|
| A Python function that does nothing | 1.4 |
| `ADD` | 3.1 |
| `REARRANGE` | 5.6 |

`perf` on the first: the hand-over itself (SystemC's two switches, the events, Python's lock) is 6% of it, under 0.1 µs; the engine and its reads of the card's memory 17%; and three quarters is making the Python objects for one call: a view of each operand, the list, the tuple, the answer's bytes. In vLLM's run on the blade's four cards, on the desktop under a load of 13 to 27, a step waited 1.2 to 1.3 µs to be handed over and back, some of it behind another card's step, and was 6.6 to 6.8 µs on the main stack, of 35,724 steps. ❌ Not taken: handing several steps over at once could save a sixth of a step at the very most, and the rest is numpy on tensors of a few hundred bytes.

### vLLM's start on the cards

A worker of vLLM's takes 2.0 to 2.9 s to compile the model for its card and load it (the desktop, loaded, four workers at once). By timers and PyTorch's own (`torch._dynamo.utils.compile_times`): TorchDynamo tracing the model's bytecode 1.2 s, its guards 0.3 s, AOT Autograd 0.5 s, and socpuppet's part 0.11 s: lowering the graph 0.04 s, building the 42 MB image 0.045 s, loading it on the card 0.03 s. ❌ Nothing taken: nineteen twentieths is PyTorch's. 🎓 Under a profiler, a seventh of a worker's first call is TorchDynamo formatting a stack trace for each of the graph's 780 nodes, which Python 3.13 makes dearer by working out where the carets go.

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
