# The accelerator card's errors

What an [accelerator card](accelerator-card.md) says when something inside it goes wrong, how it says it, and what its firmware and its host each have to do about it. A card does this if it is described with `errors=True`:

```python
from socpuppet.boards.accelerator import accelerator

board = accelerator(host=host, errors=True)
board.platform.build()
board.platform.run(sp.us(500))
board.card.memory_errors.inject(0x20_0000, corrected=True)    # 🧵 and now its memory has one
```

The hardware's side is built, and 🧵 the runtime reads what a card reports. The card's real firmware, the Zephyr application in [`firmware/accelerator`](../../firmware/accelerator/README.md), reports errors, and so does 🎭 the stand-in for it (`scripted_firmware()`). [The Linux driver](card-linux-driver.md#the-cards-errors) logs them, counts them in sysfs, and mends a card that has died.

## What an error is

A card is a computer of its own, and parts of it fail: a bit of its memory flips, the cable to its neighbours is pulled out, its firmware has a bug. The host cannot see any of that. It sees a wrong answer, or a run that failed, or a card that says nothing at all. An **error** here is something that went wrong *inside* the card and that the card itself noticed, and it has three things the host can read:

- a **source**, the part of the card it arose in: `MEMORY`, `LINK`, `ENGINE` or `FIRMWARE`, or `SENSOR` on a card with [telemetry](card-telemetry.md);
- a **severity**, how bad it is;
- a **count**: how many there have been with that source and that severity since the card was powered on or reset.

What the host got wrong is not one. A request that names a program the card does not hold, or an address in the host's memory that is not there, is answered with its status, as ever, and counted nowhere: the card is fine, and says so.

### The three severities

| Severity | What it means | An example |
|---|---|---|
| `CORRECTED` | Nothing was lost. The hardware put it right, and the count is what matters: one is weather, and a thousand a day is a part that is wearing out. | One bit of a word in the card's memory flipped, and the memory's error-correcting code flipped it back. |
| `CONTAINED` | Something was lost, and the card knows whose. That one run or program has failed, and everyone else's goes on. | Two bits flipped, which cannot be put right, in the middle of one program's weights. Its runs are refused from then on, and the program beside it does not notice. |
| `FATAL` | The card cannot go on. Nothing it said after this could be trusted, so it says nothing more, and the host has to reset it. | Two bits flipped in the memory where the firmware keeps its own notes. |

🎓 Every serious chip sorts its errors much like this, by one question: who has to stop? For the first it is nobody, for the second one user, for the third everybody. PCI Express has the same idea for its links in its Advanced Error Reporting, and servers have it for their memory and processors. The three names here are socpuppet's own, and the card claims to follow none of those standards.

## From the card to the host's log

```mermaid
flowchart TD
    memory["the memory's error log<br/>🧵 inject()"]
    engine["the tensor engine<br/>a step it cannot do"]
    link["the scale-up port<br/>its link went down"]
    firmware["the card's firmware<br/>sorts it: whose is it, and who must stop?"]
    watchdog["the watchdog<br/>the firmware hung"]
    frontend["the frontend<br/>counts it and numbers it"]
    ring["the event ring,<br/>in the host's memory"]
    driver["the host's driver<br/>logs it"]

    memory --> firmware
    engine --> firmware
    link --> firmware
    firmware -- "1 · REPORT" --> frontend
    firmware -- "2 · a record, by DMA" --> ring
    watchdog -- "its bite" --> frontend
    frontend -- "3 · an interrupt, on EVENT_VECTOR" --> driver
    ring -- "4 · the record" --> driver
    frontend -. "the counts and FATAL,<br/>at any time" .-> driver

    classDef hardware fill:#dbeafe,stroke:#2563eb,color:#111
    classDef software fill:#dcfce7,stroke:#16a34a,color:#111
    classDef memory fill:#fef3c7,stroke:#d97706,color:#111
    class memory,engine,link,watchdog,frontend hardware
    class firmware,driver software
    class ring memory
```

How to read it: blue is hardware, green is software, and yellow is a piece of the host's memory. Follow the numbers. The error starts at the top, the firmware decides what it is, and it goes two ways to the host: as a number in the frontend, which cannot be lost, and as a record in a ring, which says more and can be.

- **The count is the truth.** One write to `REPORT` counts the error and gives it the next number, in `ERROR_SEQUENCE`. The host reads the counts whenever it likes, with a plain read and no help from the firmware: `ERRORS` in its [registers](accelerator-frontend.md#the-hosts-registers) has three for each source, `MEMORY`'s first.
- **The record is the story.** It says where exactly, and whose work was hit. It goes in the **event ring**.

### The event ring

The card's other rings are for questions and answers, and nobody asks a memory to fail. So the card has one ring more, in one direction: the host gives it memory, and the card puts a record there of each error, with no request before it.

- **Setting it up is the host's.** It writes where the ring is and how many records it has room for (`EVENT_BASE_LOW`, `EVENT_BASE_HIGH`, `EVENT_SLOTS`), sets `EVENT_CONTROL.ENABLE`, and waits for `EVENT_STATUS.READY`. The card has to be ready first. As with every ring, one slot stays empty.
- **It has an interrupt of its own**, the card's last vector, which `EVENT_VECTOR` names: a driver gives it a handler that does nothing else. It comes when the ring was empty and is not, and the host acknowledges it by writing `EVENT_HEAD`. ⚠️ After writing the head, read `EVENT_TAIL` and `FATAL` again: what the card said in between has no interrupt of its own.
- **A full ring loses records and nothing else.** The firmware does not wait for room, since a card held up by its own complaints would be a poor thing. It goes on, and adds one to `EVENTS_LOST`. So it does while the ring is not enabled. The counts are right regardless: they add up to the records written and `EVENTS_LOST` together.
- **A gap says where.** The records carry the errors' numbers. After 4 comes 9: 5, 6, 7 and 8 have no record.
- **Taking the ring back is as with a data channel.** The host clears `ENABLE` and waits for `EVENT_STATUS.RELEASING` to clear before it uses the memory for anything else. Disabling the card takes the ring with it. Neither touches the counts.

### What a record says

<!-- regs:accelerator_event start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `SEQUENCE` | read, write | The error's number, as `ERROR_SEQUENCE` was when it was counted. The first since power-on or a reset is 1. One that is more than the last record's and 1 says that the errors between have no record. |
| `0x04` | `SOURCE` | read, write | Where in the card it arose. 0 `NONE`: Nowhere: there is no error. 1 `MEMORY`: The card's memory. 2 `LINK`: The card's scale-up link. 3 `ENGINE`: The card's tensor engine. 4 `FIRMWARE`: The firmware itself. 5 `SENSOR`: One of the card's sensors: what it measures is past a limit, or it does not answer. |
| `0x08` | `SEVERITY` | read, write | How bad it is. 1 `CORRECTED`: The card put it right and went on: nobody lost anything. 2 `CONTAINED`: The card could not put it right and can go on: what it hit is lost, and nothing else. 3 `FATAL`: The card cannot go on. Only the host's reset brings it back. |
| `0x0C` | `WHERE` | read, write | Where exactly, in the source's own terms. For `MEMORY`, bytes from the start of the card's memory. For `LINK`, the switch's port the link was on. For `ENGINE`, the step that failed or that the engine had got to, counted from 0. For `FIRMWARE`, a number of the firmware's own that is not 0. For `SENSOR`, the sensor's number. 4294967295 `UNKNOWN`: It is not known where, as for an error the memory's log had no room for, or an engine that could not say its step. |
| `0x10` | `CHANNEL` | read, write | Whose work it hit, if it hit anybody's. Bits 3 to 0 `NUMBER`: The channel, 0 for the control channel. Bit 31 `HIT`: It hit the work of a channel: a run, or a program it had loaded. Clear if it was nobody's. |
| `0x14` | `REQUEST` | read, write | The `ID`, on that channel, of the request that failed by it, or 0 if none was running. |
| `0x18` | `ENGINE` | read, write | Which of the card's engines it has to do with. It says something only if `SOURCE` is `ENGINE`, and then it is the engine the error arose in, or if `REQUEST` is not 0, and then it is the engine that request's run was on. Bits 7 to 0 `NUMBER`: The engine, counted from 0. Bits 15 to 8 `CRASH`: Of an error whose `SOURCE` is `ENGINE`, whether the engine crashed. 0 `NONE`: No crash: the engine refused a step, and is well. 1 `HUNG`: It stopped: its `PROGRESS` did not change for 100 ms. 2 `DEAF`: It went on, 100 ms after it was told to stop. 3 `TRAPPED`: It said so itself: its `FAULT` was `TRAPPED`. 4 `NONSENSE`: Its registers said what cannot be. 5 `RETIRED`: It did not come back from its reset, and is used no more. An error of its own, after that of the crash. |
| `0x1C` | `DUMP` | read, write | Of an error whose `SOURCE` is `ENGINE`, how many bytes of crash dump (regs/accelerator_dump.rdl) the card wrote for it, after the ring's last slot, or 0 for none. |
| `0x1C` | `READING` | read, write | Of an error whose `SOURCE` is `SENSOR`, what the sensor said, a signed number in the units of its `KIND`. 2147483648 `NONE`: It said nothing, which is the error: it does not answer. |

<!-- regs:accelerator_event end -->

## When the card cannot go on

A `FATAL` error ends the card's life, and the frontend is what holds it to that. 🎓 It has to be the hardware: the firmware that would say so is the very thing that may be broken.

- **`FATAL` says which source**, and `FATAL_WHERE` where. `FATAL` is `NONE` on every card that is well, so one read tells a dead card from one that is busy, booting or disabled.
- **The card is ready for nothing.** `STATUS.READY` and every channel's are clear, and enabling the card does nothing. No more requests are answered, not even one that was half done.
- **The firmware is not heard any more.** The frontend drops what it writes, `BOOT_STAGE` among it, so firmware that started again by itself could not pass for a card that is well. All that still gets through is the one record of what it said the card died of: a write of `EVENT_TAIL`, or of `EVENTS_LOST` if there was no room.
- **The host is interrupted on `EVENT_VECTOR`**, whether or not it has enabled the event ring.
- **Only the host's `RESET.CARD` brings it back.** The card is then as at power-on: its counts are zero, its programs are gone, and a card that boots from its host is [booted again](accelerator-card.md#a-boot-from-the-host). 💡 So read the counts before the reset, not after. There is no use waiting for `RELEASING` first: nobody is left to let go.

What if the firmware just stops, and declares nothing? Then its [watchdog](watchdog.md) does it: a counter that resets the CPU if the firmware does not come by and feed it. Its bite goes to the frontend too, and is a `FATAL` error whose source is `FIRMWARE` and whose `FATAL_WHERE` is 0. There is no record of it, since the one who would write it has hung, so it is one of `EVENTS_LOST`. ⚠️ Firmware that never switches its watchdog on can still hang in silence, and a host that wants to notice has only its own patience.

## Making one happen

🧪 [The card errors lab](../labs/card-errors.md) makes most of these happen, a command at a time, and shows what comes of each.

Real errors are rare, and never come while anyone is watching. Here 🧵 Python says when, to the nanosecond.

| Source | How | What it stands for |
|---|---|---|
| `MEMORY` | `card.memory_errors.inject(address, corrected=...)`, between two runs or from a script inside one. `address` counts from the start of the card's memory. | The memory's error detection finding a bad word. 🎭 The [memory error log](memory-error-log.md) is a stand-in: it says what was found, and the bytes themselves are not harmed. |
| `LINK` | Have the [switch](scale-up-switch.md) hold the card's port down: `yield from fabric.hold_down(port)`. | A cable pulled out, or a port that failed. |
| `ENGINE` | Run a program with a step the [engine](tensor-engine.md) cannot do, such as an operation it does not have. | A fault in the engine's own logic, and what the firmware sees of one is the same. The engine here never fails of itself. |
| `FIRMWARE` | Change its instructions in the card's memory, `platform.poke(function, bytes(4), via=card.cpu.socket)`, so that it crashes when it gets there. `0x0000006F`, a jump to itself, hangs it. | A bug. |

## Reading them from Python

🧵 The runtime, `sp.Card`, does all that [the host's driver has to do](#what-the-hosts-driver-has-to-do), wherever it works the card's registers itself: on the scripted host, where the tests have it, and [through VFIO](accelerator-card.md#one-runtime-on-every-host), with the same code. Here a card's memory corrects one error, and has another in the middle of the firmware's own notes, just as a run is asked for:

```python
import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

program = sp.Program()                           # a very small one: y = relu(x)
x = program.input(4)
program.step(ops.RELU, [x], x)
program.output(x)

told = []

def host():
    card = yield from bring_up_the_card()
    memory = board.card.memory_errors
    eggs = yield from card.load(program.image())

    memory.inject(0x20_0000, corrected=True)     # nobody is any the worse for it
    yield sp.wait(sp.us(100))
    job = yield from card.execute(eggs, b"spam", 4)
    memory.inject(0x10, corrected=False)         # where the firmware's notes are
    try:
        yield from card.wait(job)
    except sp.CardWasReset as error:
        told.append(f"The run: {error}")

    eggs = yield from card.load(program.image())  # brings the card back first
    told.append(f"Another: {(yield from card.run(eggs, b'spam', 4))}")

    errors = yield from card.errors()
    told.extend(str(record) for record in errors.records)
    told.append(f"since the reset: {errors.counts.total}")
    told.append(f"in all, of the memory's: {errors.totals.memory}")

board = accelerator(
    host=host, firmware=scripted_firmware().script, errors=True
)
board.platform.build()
board.platform.run_until(lambda: len(told) == 6, timeout=sp.ms(100))
print("\n".join(told))
```

It prints how the run ended, what the next one gave, and what the card had said:

```text
The run: The card died (MEMORY, at 0x10) before it answered request 2, and has forgotten it. Load the program again, and run it again.
Another: b'spam'
error 1: MEMORY CORRECTED, at 0x200000
error 2: MEMORY FATAL, at 0x10
since the reset: 0
in all, of the memory's: SourceCounts(corrected=1, contained=0, fatal=1)
```

How to read it: the first error stopped nobody. The second killed the card, so the run ended with an exception that says what the card died of. The next `load` found the card reset and brought it back, and the run after it gave its answer. The counts in the card's registers started at zero again with the reset, and the runtime's totals did not.

**`errors = yield from card.errors()`** is an `sp.CardErrors`, and asking changes nothing about the card. It has:

| | What it is |
|---|---|
| `counts` | An `sp.ErrorCounts`, as the card's registers have them, since it was powered on or last reset: `counts.memory.corrected`, and so on for `memory`, `link`, `engine`, `firmware` and `sensor`, each with `corrected`, `contained` and `fatal`. `counts.total` is all of them. |
| `totals` | The same, with those from before each reset too: the runtime reads the counts just before it resets the card. ⚠️ If somebody else resets the card, what it had since the runtime last looked is not among them. |
| `events_lost` | How many of `counts` have no record. |
| `records` | Every record the runtime has read, as `sp.ErrorRecord`s, the oldest first. `event` is what the card wrote, and `missed` how many errors just before it have no record: the gap in the numbers. `limit` is, for a [sensor](card-telemetry.md#past-the-warning-limit) past a limit, where that was. Printed, one is a line for a log. |

Under Linux, [through the card's driver](card-linux-driver.md#the-cards-errors), the counts and the totals are the driver's, and `records` is empty: each record is a line in the kernel's log instead. A card that does not report errors raises `sp.NoErrorReports`.

**What each error does to a program of yours:**

- **`CORRECTED`: nothing.** It is counted and recorded.
- **`CONTAINED`, in a program's memory:** every run of that program raises `sp.CardMemoryError`, a kind of `sp.AcceleratorError`, the one under way among them. Load the program again, and unload the bad one. A step that the engine could not do, or a link that went down, is the `sp.AcceleratorError` it always was, and now has a record as well.
- **`FATAL`: the card is lost, and comes back.** Whoever waits for a run or an answer gets an `sp.CardWasReset`, or on a [channel](accelerator-card.md#several-users-of-one-card) an `sp.ChannelLost`, and its `death` says what the card died of: an `sp.CardDeath`, with `source` and `where`. The runtime reads the counts and resets the card as soon as it sees this, and the next request boots it again if it boots from its host, and enables it. The programs are gone: their handles raise `sp.StaleHandle`, as after [any reset](accelerator-card.md#a-reset).
- **`FATAL`, again and again:** after three deaths running, with no answer to a request in between, the runtime stops and raises `sp.CardKeepsDying`. `card.errors()` still answers, and `card.reset()` tries once more. A [fabric manager](scale-up-switch.md) leaves out such a card if it boots from its host, as one that did not boot.

⚠️ **The runtime has no thread of its own.** It looks at the card whenever you use it or wait for it, and the card's interrupt ends such a wait at once. In between, the card's records wait in the event ring, which has room for 31. More than that are counted and have no record.

## What the firmware has to do

`tests/python/test_accelerator_errors_contract.py` holds a firmware to this, whichever it is given, all but the last two: a test cannot give a firmware it knows nothing of a bug. The real firmware's functions have names, so `test_accelerator_firmware_fails.py` gives it two, a crash and a hang, and `test_accelerator_watchdog.py` checks that nothing which only takes long is taken for a hang.

1. **Speak of them.** Where the frontend's `CONTROL.ERRORS` is set, `INTERFACE_VERSION` is `SIXTH` or later. That is no sign of errors by itself: from `SEVENTH` on, which has [activations](card-engines.md) too, firmware says the same on every card, and `STATUS.ERRORS` says whether this one reports any. Where `CONTROL.ERRORS` is clear there are no such registers, and nothing here applies.
2. **Answer the host about the event ring**: take `EVENT_STATUS.ENABLED`, read where the ring is, and set `EVENT_CONTROL.READY`. At `DISABLED`, stop writing, and then write its one back. See to it while a run goes on too: a run may wait for another card as long as it likes, and a host that takes its ring back waits for the answer.
3. **Report every error once, and in this order**: `ERROR_WHERE`, then `REPORT`, then read `ERROR_SEQUENCE`, then the record in the ring by DMA, then `EVENT_TAIL`. If there is no room or no ring, write 1 to `EVENTS_LOST` in place of the last two, which adds it. A record whose DMA fails is lost in the same way. If a request failed by it, all of that comes before the response, so that the host never knows less than its user does.
4. **Look at the memory's error log**, by its interrupt or often enough, and before and after each run at the least. What it finds is:

   | In the log | Where | What it is |
   |---|---|---|
   | corrected | anywhere | `CORRECTED`, and nobody's |
   | not corrected | the firmware's own memory, which starts at address 0 | `FATAL` |
   | not corrected | a program's memory | `CONTAINED`, on the channel that loaded it. The run in progress, if it is that program's, ends with `MEMORY_ERROR`, though its host may have stopped it meanwhile, and `DETAIL` is the step it had got to. Every later `EXECUTE` that names the program is refused with `MEMORY_ERROR`, before anything of it is done, until it is unloaded; one its host had stopped before it began is `ABORTED`, as ever. If the program exports memory to other cards, its window is shut before the error is reported, so that they do not read what is bad. |
   | not corrected | memory no program has | `CONTAINED`, and nobody's |
   | corrected ones the log lost | not known | one `CORRECTED` for each, with `WHERE` `UNKNOWN` |
   | uncorrected ones the log lost | not known | `FATAL`: it could have been anywhere |

5. **Report the engine's faults.** A run answered `ENGINE_FAULT` is `ENGINE`, `CONTAINED`, with the step.

   The record of any error that failed a run, whatever its source, has the number of [the engine it was on](card-engines.md#when-something-goes-wrong) in `ENGINE`.
6. **Report the card's own link going down**: `LINK`, `CONTAINED`, with the switch's port it was on, and a run that it failed, if it failed any ([which one](card-engines.md#when-something-goes-wrong)). A run that the record names does end `LINK_DOWN`, or `MEMORY_ERROR` if its memory went bad as well, though it may have got to its end in the moment between. A link that has not come up yet has not gone down: training that ends without it is nobody's error, and stops no run. A run of a program that [does not use the link](card-engines.md#when-something-goes-wrong) goes on. A run that starts once the link is down has not failed by it either: it waits, or its step that needs the link fails. So a link that came up and was down again before the firmware had looked is not reported either, since the port's registers say the same of both. Another card's link is that card's to report.
7. **Declare what it cannot go on from.** An assertion or a crash of its own is `FATAL`, `FIRMWARE`, with a number that is not 0. After a `FATAL`, write its record and stop.
8. **Switch the watchdog on, and feed it from the loop that answers requests**, not from a timer: a timer goes on ticking happily while the loop is stuck.

### What the real firmware adds

The contract leaves some of it to the firmware. This is what `firmware/accelerator` does with what it leaves:

- **One image runs on every card.** It reads `CONTROL.ERRORS` as it starts. It says that it speaks `EIGHTH` on them all. On a card that does not report its errors it touches none of these registers nor the memory's log, and leaves the watchdog off.
- **`FATAL_WHERE` of its own crash** is one more than the reason Zephyr gives: 1 for a CPU exception, 2 for an interrupt nobody handles, 3 for a stack that overflowed, 4 for an oops, 5 for a panic, which is how the firmware itself gives up, and from 17 what the RISC-V port adds. The console has the registers. If it crashes while it is telling of another error, that one's record is counted in `EVENTS_LOST`. If it crashes before it has counted even its own crash, it stops, and the watchdog declares it.
- **The watchdog waits one second**, of the card's time. The loop feeds it each time round, and with nothing to do it wakes every quarter of a second for that alone. 💡 So a simulation with an idle card of this kind never runs out of things to do: give `run()` a time, or `run_until()` a condition.
- **A run that waits long for another card is not a hang.** The loop does not wait for it. It goes round, looking at the run, the host's aborts, the link and the memory, and feeds the watchdog each time. The run goes on until its peer comes or its host stops it, however long that is. Loading a big program feeds it too, piece by piece.

### Two things to know about the hardware

⚠️ **The host's `RESET.CARD` does not reach the watchdog**: the [watchdog](watchdog.md)'s model has its reset tied off. It goes on counting into the next boot, from wherever it was, and a bite in the middle of a boot starts the card's CPU over and makes the card dead again. So:

- **A ROM that may have to wait for its host has to switch the watchdog off first**, by writing 0 to its configuration, as the ROM in [`firmware/accelerator_boot`](../../firmware/accelerator_boot/README.md) does, whose host may take its time to offer a loader.
- **A ROM that waits for nobody can leave it alone, if it is quick.** The ROM of a card with a flash, `firmware/rom`, does. ⚠️ It has only what is left of the second, so a card reset at the very end of it could be bitten as it boots.
- **The firmware has to feed it before it sets how long it waits**: the count may be past that already.

🎓 On silicon, one reset line would see to all of it.

⚠️ **A `FATAL` can be left with no record and not counted as lost**, if the host disables the event ring in the same few instructions. After `FATAL` the frontend takes one more word from the firmware, `EVENT_TAIL` or `EVENTS_LOST`. If the ring is disabled between the firmware's last look at it and its write of `EVENT_TAIL`, the frontend drops that write, and it was the one. The error itself is not lost: `FATAL`, `FATAL_WHERE` and the counts have it. So a host that has disabled the ring believes those, and does not wait for `EVENTS_LOST` to account for the last error.

## What the host's driver has to do

There are two of them: 🧵 the runtime (`python/socpuppet/accelerator_errors.py`), where it works the card's registers itself, and 🐧 [the Linux driver](card-linux-driver.md#the-cards-errors) (`drivers/accel/socpuppet/errors.c`).

1. **Look before it uses any of this**: `STATUS.ERRORS` says whether the card has it.
2. **Set the event ring up once the card is ready**, after every enable and every reset, with a handler on vector `EVENT_VECTOR`.
3. **In the handler**: read records from `EVENT_HEAD` to `EVENT_TAIL`, write `EVENT_HEAD`, and look at the tail and `FATAL` again until there is nothing new. Write `EVENT_HEAD` even if there was no record: a card that died without one is waiting for that acknowledgement. ⚠️ The card says `FATAL` a moment before it writes the last record, so give it that moment: every error has a record or is one of `EVENTS_LOST`, so the two together come to `ERROR_SEQUENCE` once it is done.
4. **Log each record**, and note a gap in the numbers or a change of `EVENTS_LOST`.
5. **Show the counts from the registers**, not from adding records up. They start at zero again with each reset, so a total for the driver's lifetime is the driver's to keep: read them just before resetting the card.
6. **At a `FATAL`**: end every request in flight with an error, read the counts, reset the card, boot it if it boots from the host, and tell its users that their programs are gone. If it dies again at once, stop after a few tries.
7. **At `MEMORY_ERROR`**: tell the user of that program. Loading it again writes its memory afresh.

## What it leaves out

- **Damage.** An injected memory error changes no byte, and an engine's fault leaves no wrong number behind. What is modelled is the telling.
- **Links that correct themselves.** A real link notices a garbled packet and sends it again, which is a `CORRECTED` error by the thousand. Here a link is up or down, so `LINK` has no `CORRECTED` errors, and no way to be `FATAL` either.
- **Links between neighbours.** On a [grid of cards](scale-up-forwarder.md) the forwarder has the links to the card's neighbours, and an interrupt and a manager of its own for them. The errors here are of the card's own port.
- **Retiring memory.** A real card may stop using a piece of memory that has failed too often. Here memory that is loaded again is as good as new.
- **Resetting one part.** A tensor engine that has failed could be reset by itself on a real card. Here there is the whole card's reset.
