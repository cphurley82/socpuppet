# Lab: a workload crashes, and its neighbour does not notice 🧪

Crash a program on an AI accelerator card on purpose, while another program runs on the same card. Find out which number did it, from what the card saved of the crash, and bring the program back. Then have one hang, and last break a piece of the card that no reset will mend. Programs crash, and a card costs too much for one bad program to stop everybody's. Each step is a command and a few things to look at; the why is a link away. Plan on half an hour.

🌱 The words this lab leans on:

- The **card** is an AI accelerator, a small computer of its own that plugs into a bigger one, its **host**. The program that the card's own CPU runs is its **firmware**.
- An **engine** is the part of the card that does the arithmetic. It is a processor of its own. This card has two, numbers 0 and 1.
- The **users** are programs on the host that share the card, spam and eggs, each on a **channel** of its own, a way to ask the card for things and be answered. 🧪 [The channels lab](channels.md) is about those.
- A **workload** is a program that a user has loaded and then **activated**: the card has set an engine aside for it, and nobody else's work gets in there. 🧪 [The engines lab](card-engines.md) is about that, and comes before this one.
- A **crash** is when the engine itself can no longer be believed. It did something that it may not and gave up, which is a **trap**, or it goes round in circles for ever, which is a **hang**. An engine that is asked for something it cannot do, and says no, has not crashed.
- To **reset** an engine is to have it begin again as if it had just been switched on.
- A **crash dump** is what the card saves of a crashed engine and its work, for a person to read afterwards.
- To **restart** a workload is to have it take runs again.

```mermaid
sequenceDiagram
    participant spam as 🧵 spam
    participant memory as the host's<br/>memory
    participant fw as the card's<br/>firmware
    participant e0 as 🎭 engine 0,<br/>spam's
    participant e1 as 🎭 engine 1,<br/>eggs's
    participant eggs as 🧵 eggs

    spam->>fw: spam.run()
    fw->>e0: RUN
    Note over e0: it crashes
    par spam's crash
        fw->>e0: 1. reads PROGRESS and FAULT
        fw->>e0: 2. RESET
        fw->>memory: 3. the dump: card.crash_dumps
        fw->>memory: 4. a record: card.errors()
        fw->>spam: 5. CRASHED: sp.WorkloadCrashed
        spam->>fw: 6. spam.restart()
    and eggs, all the while
        eggs->>fw: eggs.run()
        fw->>e1: RUN
        e1->>fw: done
        fw->>eggs: its answer
    end
```

How to read it: time runs down the page, and an arrow goes from whoever acts to whoever it is done to. The firmware is who notices (1), by looking at two of the engine's **registers**, small memory cells with a name: `PROGRESS` stands still when an engine hangs, and `FAULT` says `TRAPPED` when it traps. It resets that engine alone (2), then writes what it saved (3) and a short **record** of the error (4) into the host's memory, for whoever looks after the card, and only then answers spam (5). Nothing more happens until spam asks for it (6). The lower half of the box goes on at the same time as the upper: eggs's runs are answered as if nothing had happened.

Every command is run from the top of a checkout. 🎭 Steps 2 to 5 run on a stand-in (a simplified model that holds a block's place): a Python script plays the card's firmware, so they need nothing built but the simulator. Step 6 has the real firmware do the same, and step 8 has 🐧 Linux as the host.

💡 How do you crash an engine on purpose? 🎭 The engine is a stand-in too. Its arithmetic is a table of Python functions, one for each **operation**, the thing that one step of a program has done. So a bad operation is a function that returns *how* it fails in place of an answer. This is the one in steps 2 and 3, from `examples/card_crashes.py`:

```python
def unlucky(operands, _parameters):
    """An operation that copies any number but thirteen, at which it traps."""
    if bytes(operands[0]) == a_float(13):
        return sp.EngineFailure.TRAPPED
    return bytes(operands[0])
```

The programs in this lab double a number, in three steps, 0 to 2: make ready, copy the number, and add the copy to it. In steps 2 to 4 spam's has a bad operation for its copy, and eggs's always has the good one.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. One program crashes, and is brought back

```sh
PYTHONPATH=python uv run python examples/card_crashes.py --scenario trap
```

spam sends its program the number 13, and while that is under way eggs has three runs of its own:

```text
spam has engine 0, and eggs 1.
eggs has 2 x 1 = 2.
eggs has 2 x 2 = 4.
eggs has 2 x 3 = 6.
spam waits for its answer to 13:
  WorkloadCrashed:
    The engine that run 3 was on crashed, at step 1 (CRASHED). The
    accelerator card resets that engine alone, and starts nothing over by
    itself. restart() has an activation take runs again. A program that was
    run by its own handle can be run again as it is. What either keeps in
    the card's memory from run to run may be half written, so put that back
    first. And one that exports memory to other cards is not run again until
    it has been unloaded and loaded afresh.
spam goes on to 21, as if nothing had happened:
  WorkloadCrashed:
    The accelerator card refused run 4, and did none of it: its workload had
    crashed before (CRASHED). restart() has an activation take runs again. A
    program that was run by its own handle can be run again as it is. What
    either keeps in the card's memory from run to run may be half written,
    so put that back first. And one that exports memory to other cards is
    not run again until it has been unloaded and loaded afresh.
spam restarts its workload.
spam has 2 x 21 = 42.
eggs has 2 x 4 = 8.
```

| Look at | What you are looking at |
|---|---|
| `eggs has 2 x 1 = 2.`, and the two after it | eggs's runs were sent after spam's, and are answered as ever. It has an engine of its own, and the crash was in the other |
| `WorkloadCrashed`, the first time | The answer to spam's run. The card's word for it is `CRASHED`, and the 🧵 **runtime**, the library on the host that works the card, makes it a Python error that says at which step, and what to do |
| `WorkloadCrashed`, the second time | There is nothing wrong with 21, and the engine has been reset and is well. But the card does not know what the crash did to what spam keeps in the card's memory, so it refuses, and has done nothing |
| `spam restarts its workload.` | `spam.restart(spams)`. Only spam knows what it lost, so only spam can say "go on". This program keeps nothing from run to run, so it lost nothing |
| `spam has 2 x 21 = 42.` | The same program, still loaded, on the same engine |

One thing to try: have spam make the same mistake twice. In `trap`, after `print("spam restarts its workload.")`, put this line in place of the one that has spam double 21, and guess what eggs will have:

```python
    yield from fail(spam.run(spams, a_float(13), FLOAT), sp.WorkloadCrashed)
```

## 3. Which number was it?

In step 2 you knew that it was 13. Now spam has gone through the numbers from 10 on, one of them did it, and you look after the card. This is what a crash dump is for:

```sh
PYTHONPATH=python uv run python examples/card_crashes.py --scenario dump
```

```text
spam has engine 0, and eggs 1.
spam's workload crashed, at one of the numbers from 10 to 19.
What the card says of it:
  error 1: ENGINE CONTAINED, engine 0 trapped at step 1, hit channel 1,
  failed request 6; its dump has 400 bytes
It saved 400 bytes:
  whose     request 6 of channel 1
  where     engine 0, step 1
  FAULT     6, which is TRAPPED
  the steps
    0  relu: 0x40001100 (4 bytes) -> 0x40001100 (4 bytes)
  > 1  operation 0x101: 0x40001100 (4 bytes) -> 0x40001110 (4 bytes)
    2  add: 0x40001100 (4 bytes), 0x40001110 (4 bytes) -> 0x40001120 (4 bytes)
  operand 0: 00 00 50 41, at 0x40001100
So the number was 13.
```

The record comes from `card.errors()`. The dump comes from `card.crash_dumps`, which has the last few: each is a few hundred bytes here, until `sp.CrashDump.from_bytes` takes it apart into `crash`:

| Look at | What you are looking at |
|---|---|
| `ENGINE CONTAINED` | Where the error arose, and how bad it was: **contained** is one user's trouble and nobody else's. 🧪 [The errors lab](card-errors.md) has the other kinds |
| `its dump has … bytes` | The record is a line, and says that there is more |
| `whose`: `crash.request`, `crash.channel` | Which run it was, and of which user. spam's channel is number 1 |
| `where`: `crash.engine`, `crash.step` | The first thing to know of any crash: how far it had got |
| `FAULT`, from `crash.registers` | The engine's registers as they were before the reset, which wiped them. 6 is the engine's number for `TRAPPED` |
| `the steps`: `crash.descriptors` | The program around the crash, as the engine read it, with `>` at the step that did it: which operation, where its number was, `->` and where the answer was to go. The operation has no name, only `0x101`, since no engine but this one has it |
| `operand 0`: `crash.operands` | What the step was given: the four bytes that were at that address. This is the culprit, and the last line has read them as a number |

⚠️ Those bytes are spam's data. So the dump goes to whoever looks after the card, on `card`, and not to the users: eggs cannot ask for it.

One thing to try: `print(crash)` at the end of `dump`, for the whole of it as a page. Step 4 prints one.

## 4. A hang

An engine that traps says so. One that hangs says nothing, and the firmware has to find out by itself. It is what the example does when asked for nothing else:

```sh
PYTHONPATH=python uv run python examples/card_crashes.py
```

```text
spam has engine 0, and eggs 1.
1. spam's run hangs, and eggs's do not
   eggs has 2 x 1 = 2.
   eggs has 2 x 2 = 4.
   eggs has 2 x 3 = 6.
2. The card notices
   100 ms later spam is told that its workload crashed,
   at step 1.
3. What the card says to whoever looks after it
   error 1: ENGINE CONTAINED, engine 0 hung at step 1, hit channel 1,
   failed request 3; its dump has 400 bytes
   Crash dump: engine 0 hung at step 1, of 3 steps
     run      request 3 of channel 1, program 1, activation 2
     error    1
     time     100.007 ms after the card's CPU started
   The engine's registers:
     STATUS        0x00000004
     LIST_ADDRESS  0x40001040
     LIST_LENGTH   0x00000003
     FAILED_AT     0x00000000
     FAULT         0x00000000
     PROGRESS      0x00000001
   Its steps, and > where it crashed:
           0  relu: 0x40001100 (4 bytes) -> 0x40001100 (4 bytes)
     >     1  operation 0x100: 0x40001100 (4 bytes) -> 0x40001110 (4 bytes)
           2  add: 0x40001100 (4 bytes), 0x40001110 (4 bytes) -> 0x40001120 (4 bytes)
   Operand 0, 4 bytes:
     0x40001100  00 00 a8 41
   Where its result goes, 4 bytes:
     0x40001110  00 00 00 00
4. spam restarts its workload
   spam has 2 x 21 = 42.
   eggs never noticed:
   eggs has 2 x 4 = 8.
```

| Look at | What you are looking at |
|---|---|
| `100 ms later` | Of simulated time. An engine at work keeps changing its `PROGRESS` register, as a sign of life. This one's stood still for 100 ms, and that is when the firmware stops waiting |
| `eggs has 2 x 1 = 2.`, before it | eggs was answered in those 100 ms, and not after them |
| `engine 0 hung at step 1` | Not `trapped`: the record says which kind of crash it was |
| `FAULT 0x00000000` | The engine reports no fault. It never got so far as to say anything |
| `time` | When it was, by the card's own clock: with two dumps, which came first |
| `spam has 2 x 21 = 42.`, at the end | The same number that hung it, and now it is well. This operation, `cursed_once` in the example, hangs the first time only, as a real fault that comes and goes does |

💡 Why not a time limit for a run? A run may honestly take for ever, when it waits for another card. [A hang, or just a long wait?](../models/card-crashes.md#a-hang-or-just-a-long-wait) has how the two are told apart.

## 5. An engine that no reset mends

So far the program was at fault, and a reset had the engine well again. Now the engine is. spam's program is as good as eggs's in this one, and Python breaks the engine it is on for good, with `engines[0].broken = True`: it hangs at whatever it is given.

```sh
PYTHONPATH=python uv run python examples/card_crashes.py --scenario "past mending"
```

```text
spam has engine 0, and eggs 1.
The card has 2 engines: 0 idle, 0 retired.
Engine 0 breaks for good. spam runs its program:
  WorkloadCrashed:
    The engine that run 3 was on crashed, at step 0 (CRASHED). The
    accelerator card resets that engine alone, and starts nothing over by
    itself. restart() has an activation take runs again. A program that was
    run by its own handle can be run again as it is. What either keeps in
    the card's memory from run to run may be half written, so put that back
    first. And one that exports memory to other cards is not run again until
    it has been unloaded and loaded afresh.
spam restarts its workload:
  NoEngine:
    The accelerator card has no idle engine to set aside for the program
    (NO_ENGINE): each belongs to an activation, or is on a run of a program
    that has none. Such a run ends, so ask again in a while; or deactivate
    something. identify() says how many engines there are, and how many were
    idle when it was asked.
The card has 2 engines: 0 idle, 1 retired.
What the card says of it:
  error 1: ENGINE CONTAINED, engine 0 hung at step 0, hit channel 1,
  failed request 3; its dump has 400 bytes
  error 2: ENGINE CONTAINED, engine 0 did not come back from its reset,
  and is used no more
eggs has 2 x 4 = 8.
eggs has done its work, and gives its engine back.
spam restarts its workload, and has engine 1.
spam has 2 x 21 = 42.
```

| Look at | What you are looking at |
|---|---|
| `hung at step 0`, and then `did not come back from its reset` | Two errors. The firmware reset the engine, asked it something simple, and had no answer. After three tries it **retired** the engine: held it in reset, and used it no more |
| `0 idle, 1 retired` | The card still has two engines. One is eggs's, and the other is out of use |
| `NoEngine` | spam's workload was restarted, and the card had no engine for it. The workload is not lost: it is still loaded, and still waits for a restart |
| `eggs has 2 x 4 = 8.` | The card goes on with what it has left |
| `and has engine 1` | Once eggs gives its engine back, spam's next restart finds it. `restart` returns the workload with the engine that it has now |

🎓 On a real card this is what keeps a server going until somebody can come and change the card: half of it is better than none. With its last engine gone the card is of no use, so it says that it has died, and its host resets the whole of it ([step 5 of the errors lab](card-errors.md#5-the-card-dies) has a card die).

## 6. The same with the real firmware

The card's own CPU can run the real thing: an application of [Zephyr](https://zephyrproject.org), a small operating system for such chips. It does what the stand-in does, and the tests hold both to the same contract. Each scenario takes `--real`:

```sh
PYTHONPATH=python uv run python examples/card_crashes.py --real --scenario trap
```

It prints what step 2 shows, word for word, and so does `"past mending"` with step 5. In the other two the dump has other addresses and another time, since this firmware keeps its programs elsewhere and takes time to boot. The engines are still 🎭 the stand-ins, or there would be no crashing them from Python.

⚠️ The firmware has to be one that knows of crashes. If you have built none here, the card's programs are fetched the first time, and the ones of a release from before this lab know nothing of them: then `trap` ends in Python's traceback, with `ENGINE_FAULT`, and `hang` says that the host did not get to its end. To build them from this checkout ([where images come from](../boot-your-firmware.md#1-get-the-firmware)):

```sh
uv run firmware/build.py rom zephyr      # the boot ROMs and the Zephyr images, the card's among them: a while, the first time
```

With images of your own in another folder, name it: `SOCPUPPET_FIRMWARE_DIR=/where/they/are`, before the command.

## 7. The tests behind all this

```sh
uv run pytest tests/python/test_accelerator_host_crashes.py -q
uv run pytest tests/python/test_accelerator_crashes_contract.py -q
uv run pytest tests/python/test_accelerator_crash_dumps_contract.py -q
```

- The first is the runtime's side: what a user is told, the restart, and the last few dumps.
- The second is what any firmware owes its host when a workload crashes, asked of 🎭 the stand-in and of the real Zephyr firmware.
- The third takes dumps of every kind of crash apart.

What needs the real firmware is skipped, and says so, where that is neither built nor to be fetched.

## 8. Linux keeps the dump 🐧

On a real machine the card's **driver**, the part of the Linux kernel that works the card, hears of a crash first. It writes a line in the kernel's log, and hands the dump to **devcoredump**, the kernel's collector of crash dumps from devices of every kind. The collector makes a file of it.

⚠️ From here on you need the **guest**: a whole second computer with a Linux of its own, played by QEMU, an open emulator, with the simulated card in one of its slots. It needs an x86-64 Linux machine, and what [setup, step 8](../setup.md#8-vfio-user-optional) builds, in short:

```sh
uv run tools/build_vfio_user.py          # what joins the card to QEMU
uv run cmake --preset vfio-user && uv run cmake --build --preset vfio-user
uv run tools/build_guest.py              # the guest's Linux, and the card's driver: a while, the first time
```

If you built a guest before this lab was written, run the last one again: its kernel needs the collector. The card's firmware is the stand-in, so nothing else.

```sh
PYTHONPATH=python uv run python examples/card_crashes_linux.py
```

After a few lines of the guest's own as it starts, there is a session as you would type it, `#` at the shell and `>>>` in Python. `do` carries out what is asked of the card, `doubles` is spam's program, which crashes at thirteen, `adds_one` is eggs's, and `half` is 0.5:

```text
# dmesg -n 1
>>> card = open_card("/dev/accel/accel0")
>>> spam, eggs = [do(card.open_channel()) for user in range(2)]
>>> spams = do(spam.activate(do(spam.load(doubles))))
>>> eggss = do(eggs.activate(do(eggs.load(adds_one))))
>>> job = do(spam.execute(spams, thirteen, 4))
>>> struct.unpack("<f", do(eggs.run(eggss, half, 4)))
(1.5,)
>>> do(spam.wait(job))
WorkloadCrashed: The engine that run 3 was on crashed, at step 1 (CRASHED). The accelerator card resets that engine alone, and starts nothing over by itself. restart() has an activation take runs again. A program that was run by its own handle can be run again as it is. What either keeps in the card's memory from run to run may be half written, so put that back first. And one that exports memory to other cards is not run again until it has been unloaded and loaded afresh.
# dmesg | grep -o "error [0-9].*"
error 1: ENGINE CONTAINED, engine 0 trapped at step 1, hit channel 2, failed request 3; its dump has 400 bytes
# ls -1 --color=never /sys/class/devcoredump
devcd1
disabled
# stat -c "%A, user %u" /sys/class/devcoredump/devcd1/data
-rw-------, user 0
>>> file = open("/sys/class/devcoredump/devcd1/data", "rb")
>>> dump = CrashDump.from_bytes(file.read())
>>> dump.engine, dump.step, dump.channel
(0, 1, 2)
>>> struct.unpack("<f", dump.operands[0].data)
(13.0,)
>>> file.close()
# echo seen > /sys/class/devcoredump/devcd1/data
# ls -1 --color=never /sys/class/devcoredump
disabled
>>> do(spam.restart(spams)).engines
(0,)
>>> struct.unpack("<f", do(spam.run(spams, twenty_one, 4)))
(42.0,)
>>> struct.unpack("<f", do(eggs.run(eggss, half, 4)))
(1.5,)
```

| Look at | What you are looking at |
|---|---|
| `dmesg -n 1` | It keeps the kernel's lines off this console. They are in its log all the same |
| `(1.5,)`, before the crash is heard of | eggs has its answer, with spam's run sent first |
| `WorkloadCrashed: …` | The same error as in step 2. The card said it, and the driver passed it on |
| `error 1: ENGINE CONTAINED, …` | The line in the kernel's log. It is the record of step 3, and says how long the dump is, and nothing of what is in it. spam is on channel 2 here and was on 1 there, because on Linux whoever opens the card has a channel too, and has the first |
| `devcd1` | The dump has a folder in `/sys/class/devcoredump/`, and in that the file `data`. `disabled` is a switch of the collector's own |
| `-rw-------, user 0` | Root, who is user number 0, alone may read it, because it has spam's data in it |
| `(0, 1, 2)`, and `(13.0,)` | Step 3 again, from the file: engine 0, step 1, channel 2, and the number that did it |
| `echo seen > …/data` | Writing anything to the file throws it away. ⚠️ The collector keeps one dump for each card, and drops any other that comes meanwhile, so whoever reads one makes room for the next. After five minutes it makes room by itself |
| `(42.0,)`, and `(1.5,)` | spam is back, and eggs never left |

🧵 What runs in the guest is `tools/guest/look_at_a_crash.py`. [The driver's page](../models/card-linux-driver.md#a-workload-that-crashes) has what else it promises, and `tools/guest/outlive_a_crash.py` tries each of those, for the tests:

```sh
uv run pytest -n 0 tests/python/test_qemu_guest_outlives_a_crash.py -q
```

## Where next

- [The card's crashes](../models/card-crashes.md) is the page behind this lab: what the firmware looks at, what becomes of everything after a crash, and what is in a dump, byte by byte.
- [From Python](../models/card-crashes.md#-from-python) has a program of your own to start from, and what to do for one that keeps something from run to run.
- 🧪 [A card says what went wrong inside it](card-errors.md) has the other kinds of error, and a card that dies of one.
