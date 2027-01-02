# The accelerator card's crashes

✅ **Built: the card, 🧵 the runtime and 🐧 the card's Linux driver, and 🧪 [a lab](../labs/card-crashes.md) that crashes a workload on purpose.** Each kind of engine says that it is alive and can be reset by itself, and the 🎭 stand-in fails when asked to. The card's firmware notices a crash, writes the dump, mends the engine and restarts the workload, be it the Zephyr firmware or 🎭 the stand-in for that. 🧵 The runtime says so to the user whose workload crashed, who can `restart` it. Where it works the card's registers itself, it gives the card room for a dump, and keeps the last few. 🐧 The driver logs the crash, and hands its dump to the kernel's collector. This page is the contract for an [accelerator card](accelerator-card.md) on which one user's work can crash without taking the rest down, written before the code so that it can be argued with: how the card notices, what it does about it, what it tells its host, and what the host's driver and the user do next. Where there was a choice, the page says what it recommends and what it turned down. [The questions for the maintainer](#questions-for-the-maintainer) are at the end.

It builds on two others: [the card's errors](card-errors.md), and [the card's engines](card-engines.md), which the Zephyr firmware and 🎭 its stand-in both work.

## What it stands for

An **engine** is the part of a card that does the arithmetic. On a real card for a data centre it is a processor with a program of its own, and like any program it can crash, or go round in circles for ever. Such a card has several engines and several users. Resetting the whole card mends the engine, and throws out everybody's work to do it.

So a real card does it in the small. Its firmware notices that one engine is in trouble, stops the work it was on, saves what may explain it, and resets that engine alone. The driver on the host picks up what was saved and tells the one user it concerns. Everybody else never hears of it. That is a lot of software for something that ought not to happen, and it is hard to try on real hardware, where nothing crashes when asked to. Here 🧵 Python asks, and it does.

🎓 The words and numbers on this page are socpuppet's own, and the card claims to be compatible with nobody's.

## The words

- A **program**, an **activation** and a **workload** are [as they were](card-engines.md#the-words): what was loaded, an engine set aside for it, and the two together.
- A **run** is one `EXECUTE`: an input, the program's steps, an output.
- A **crash** is an engine failing in a way it cannot go on from by itself. Its workload has crashed with it.
- A **beat** is an engine's sign of life: a number that keeps changing for as long as it works.
- A **crash dump** is what the card saves of a crash, for a person to read afterwards.
- To **restart** a workload is to have it take runs again.

```mermaid
%%{init: {"sequence": {"wrap": true, "width": 170}}}%%
sequenceDiagram
    participant eggs as 🧵 eggs
    participant spam as 🧵 spam
    participant driver as the host's driver
    participant fw as the card's firmware
    participant e0 as 🎭 engine 0
    participant e1 as 🎭 engine 1
    spam->>fw: EXECUTE 3
    fw->>e0: RUN
    eggs->>fw: EXECUTE 4
    fw->>e1: RUN
    Note over e0: hangs: no beat for 100 ms
    fw->>e0: read its registers, then RESET
    e1-)fw: DONE
    fw-->>eggs: the output
    fw-->>driver: the dump, by DMA
    fw-)driver: an error's record: engine 0 hung
    fw-->>spam: CRASHED, at step 2
    Note over driver: a line in the log, and a file for whoever looks after the machine
    spam->>fw: ACTIVATE 3
    fw-->>spam: OK, the same activation
    spam->>fw: EXECUTE 3
```

How to read it: time runs down the page. spam's workload crashes, and is mended, in the middle of eggs's run, and nothing eggs sees is any different. The driver hears of it before spam does.

## What a crash is

There is a lesser trouble already. A step that the engine cannot do, such as an operation it does not have, is refused: the run ends `ENGINE_FAULT`, and the engine takes the next one. That engine is well. It said no. A crash is when the engine itself can no longer be believed:

| Reason | What the firmware sees | What it stands for |
|---|---|---|
| 1 `HUNG` | The engine is on a list, and `PROGRESS` has not changed for 100 ms | A program going round in circles, or logic that is stuck |
| 2 `DEAF` | The beat goes on, but 100 ms after an `ABORT` the engine is still on its list | A program that no longer looks at what it is asked |
| 3 `TRAPPED` | The engine says so: `FAULT` is `TRAPPED` | A processor that did something it may not, such as touching memory that is not there, and jumped to its last resort (🎓 a **trap**) |
| 4 `NONSENSE` | Its registers say what cannot be: done and busy at once, neither of them with a list to do, a failed step the list does not have, a fault there is no name for | Broken logic |

### A hang, or just a long wait?

A run may wait for another card, by the step [`WAIT`](tensor-engine.md#another-cards-tensors-atomics-and-waiting), and may do so for ever: that is the host's affair, and no hang. A big matrix takes a real core seconds, and that is no hang either. The firmware cannot tell any of these apart by the clock.

So **the engine has to say that it is alive**. It gets a register, `PROGRESS`, with the step it is at and a beat. While it has a list, waiting or working, one of the two changes at least every 10 ms. The firmware reads it as it goes round. An engine that waits beats, and one that hangs does not. *Turned down*:

- **A time limit for a run**, which is what many real drivers have. It has to be longer than the longest honest run, and here there is none.
- **Leaving `WAIT` out of a time limit for each step.** The firmware would have to read every program, and an engine that hung in the middle of a wait would never be found.

An engine also has to look for an `ABORT` as often as it beats. That is what makes `DEAF` fair: an engine in the middle of a long step has 100 ms to notice, and needs 10.

🎭 The stand-in works in no simulated time, so what beats is its `WAIT`. The [DSP engine](dsp-engine.md), whose steps take time, beats from inside its long loops, and looks for an `ABORT` there.

### Making one happen

✅ Built, and 🎭 the stand-in firmware contains it. The arithmetic of 🎭 the tensor engine is a table of Python functions, so a bad one is a function that says [how it fails](tensor-engine.md#an-engine-that-fails-itself) in place of an answer:

```text
def cursed(operands, parameters):
    return sp.EngineFailure.HUNG           # or DEAF, TRAPPED, NONSENSE

board = accelerator(host=host, firmware=..., engines=2, errors=True,
                    operations={**OPERATIONS, 0x100: cursed})

board.card.engines[0].broken = True    # and no reset will mend it
```

💡 So the crash belongs to the workload, as most do: the program with the step `0x100` crashes whichever engine it is given, as often as it is run. The function can count, and crash only the third time. *Turned down*: a method that makes a given engine fail at a given moment, as `memory_errors.inject` does. A test of two workloads would have to know which engine each of them got.

## What the card does

In one sentence: **the workload is stopped where it was, its engine is mended at once, and nothing of it runs again until its user says so.**

### What becomes of what

| | After a crash |
|---|---|
| The run that was on the engine | Ends with `CRASHED`. `DETAIL` is the step it had got to, and there is no output. |
| Runs sent after it to the same activation | Refused with `CRASHED`, before anything of them is done, until the workload is restarted. `DETAIL` is `NOT_STARTED`, and no step: a crash at step 0 would look the same. |
| The activation | Is still there, with the same handle, and marked as crashed. |
| The engine | Is reset, and stays with the activation. The next user's `ACTIVATE` does not get it. |
| The program | Stays loaded. |
| What the program kept from run to run | ⚠️ Not to be relied on. The steps before the crash were carried out, and the one that crashed may have written half its answer. |
| Every other workload, program, channel and request | Is as it was. |

*Turned down*:

- **Restarting the workload without being asked.** A model that keeps a conversation in the card's memory would carry on with half a line of it missing, and its user would get wrong answers and no error.
- **Throwing the program out.** The weights are what takes long to load. No step writes them, and they are most likely well.
- **Giving the engine back at once.** Somebody else could have it by the time the user asks, and the restart would fail with `NO_ENGINE`. A crash would cost a user their place.

**A run that named the program, with no activation**, had only borrowed its engine. It ends `CRASHED`, the engine goes back to being idle, and there is nothing to restart: the next `EXECUTE` borrows another. That is as it is after an `ENGINE_FAULT`, and software from before there were activations has no way to say more.

**A run that its host had already told to stop** ends `CRASHED` too, and not `ABORTED`, since what it leaves behind is a crashed workload. If its channel was closed, nobody is answered, and the engine is idle once it is mended. So does one that bad memory or the link had hit before its engine crashed.

### A restart

It is an `ACTIVATE` that names the crashed activation in place of a program. The answer has the same handle, and the engine it has now.

- It does nothing to the program's memory. The user starts over with what they kept there, or loads the program again.
- `DEACTIVATE` works as ever, and gives the engine back.
- An `ACTIVATE` that names an activation which has not crashed is `BAD_HANDLE`, as it was.
- A restart waits until the engine has answered after its reset and the dump is written, and so does a `DEACTIVATE`. The channel's later requests wait behind it.
- Bad memory goes before a crash: a program that has both is refused with `MEMORY_ERROR`, at a run and at a restart. A crash goes before the rest of what a run is refused for.

⚠️ **A program that exports memory to other cards has to be loaded again.** The cards of a split model count each other's steps in words of that memory, and after a crash the counts no longer agree. So the card shuts the program's window when it crashes, as it does for [bad memory](card-errors.md#what-the-firmware-has-to-do), and refuses to run or activate it, with `CRASHED`, until it is unloaded. The other cards' runs are waiting for this one, and their host stops them as it does when any card of a group fails. Then their programs are loaded again too, [as after any abort](accelerator-card.md#when-a-run-is-stopped): a run that was stopped can leave a part counted that its card never took. In the next run that card would take it for the part of one that is late, and answer with a wrong sum and no error.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Active: ACTIVATE a program
    Active --> Crashed: its engine crashes
    Crashed --> Active: ACTIVATE it again
    Active --> [*]: DEACTIVATE
    Crashed --> [*]: DEACTIVATE
    Active: Active<br/>takes runs
    Crashed: Crashed<br/>refuses them
```

How to read it: the life of one activation. It has an engine all the way. Closing its channel ends it from either state.

### How an engine comes back

**Each engine gets a reset of its own**, a register `RESET` that the card's CPU holds at 1 and then lets go. Today there is one reset line, for the whole card. The register is in the engine's own block, beside the others, but it is not a part of what it resets: a hung engine does not have to hear it. On a DSP engine that is plain to see, since the registers are in the [mailbox](dsp-engine.md#the-mailbox) and the core is behind it. *Turned down*: a third `COMMAND`, which a deaf engine would have to obey; and a block that has the resets of all the engines, as a real chip has. That one would be truer, and costs a model and a wire to each engine.

**Then the firmware asks it something.** It gives the engine a list with no steps, which every engine has to refuse. An engine that refuses it within 100 ms has heard and has answered, and is well.

**If it does not, it is reset again, three times in all**, and then it is **retired**: held in reset, and used no more. The [identity](accelerator-card.md#the-cards-identity) says how many are, in `RETIRED`. `COUNT` stays what it was, since the engine is still on the card. A crashed workload whose engine is retired gets another idle one when it restarts, or `NO_ENGINE`.

**If that was the last engine**, the card is of no use to anybody. It says `FATAL`, with the source `ENGINE`, and the host resets the whole card, which reaches the engines too. After three such deaths running [the driver leaves it down](card-linux-driver.md#a-card-that-dies). So a card with one engine contains a crash as well as any other, as long as the engine comes back.

💡 **An engine that crashes often is not retired for it.** The three tries are for one that does not come back. Most crashes are the program's doing, and one bad program, restarted again and again, would go through a card's engines one by one and take them from everybody. It cannot get far as it is: each crash needs its user to ask for a restart first.

## What the card says

**One error, with one record**: the source is `ENGINE` and the severity `CONTAINED`, as for a step that was refused, because the question they answer has the same answer: one user's work is lost, and nobody else's. `WHERE` is the step, `CHANNEL` and `REQUEST` are the run's. If the engine could not say its step, as one whose registers are nonsense cannot, `WHERE` is `UNKNOWN`, and the run's `DETAIL` is `UNKNOWN_STEP`, the same number. What sets a crash apart from a refused step is in the word `ENGINE`, beside the engine's number, and there is one word more ([the record](card-errors.md#what-a-record-says) has where each is):

- **`CRASH`**: `NONE` for a step that it refused; for a crash, its [reason](#what-a-crash-is); or `RETIRED`.
- **`DUMP`**: how many bytes of crash dump go with this record, or 0 for none.

⚠️ `CRASH` and `DUMP` are read by the record's `SOURCE`, and say this when it is `ENGINE`. `NUMBER` says which engine in [any record of a run that failed](card-engines.md#when-something-goes-wrong). An error from another source may use the word `DUMP` for something of its own, as telemetry is to do for a sensor's reading.

An engine that is retired is a second error, `ENGINE` and `CONTAINED`, which hit nobody's work: `CRASH` is `RETIRED`, and `WHERE` is `UNKNOWN`, since it was on no step.

*Turned down*: a source of its own for crashes. The source says where an error arose, and that is the engine; and there is no room in the frontend's registers for a fifth source's counts.

The order is the one [errors have](card-errors.md#what-the-firmware-has-to-do): dump, record, and only then the answer to the run. The host never knows less than its user. In full: the dump's sections, the error's `REPORT`, which gives the error its number, the dump's first 64 bytes, which have that number in them, the record, and the answer. The host sees none of the dump until the record's tail moves, and by then it is whole.

A card that does not report errors contains a crash just the same. It has no event ring, so there is no record and no dump, and the user's `CRASHED` is all that is said. Nor can it say `FATAL` when its last engine is retired. It stays up, and answers `NO_ENGINE` to a restart, to an `ACTIVATE`, and to a run that would borrow an engine.

## The crash dump

### Where it goes

**Straight into the host's memory.** The host makes room right after the last slot of the [event ring](card-errors.md#the-event-ring), 64 KiB, and says so with one bit, `DUMP_ROOM`, beside the ring's `ENABLE`. The card copies a dump there by DMA, and the bit clears as the record's tail is written. The room is the host's then. Once it has taken the dump, it sets the bit again.

**How the frontend knows which tail is a dump's**: the firmware says so in the write itself, with a bit beside the slot's number, `EVENT_TAIL.DUMP`. So the host never sees the record without the room, or the room without the record, and there is nothing for the frontend to remember. *Turned down*:

- **Any record takes the room.** An error of the memory would cost the next crash its dump.
- **The firmware clears the bit itself, in `EVENT_STATUS`**, a write before the tail's. Its other bits are cleared by writing ones, and firmware that writes back what it read would give the room away unused.
- **The frontend reads the record as it goes by.** It [touches nothing in the host's memory](accelerator-frontend.md#what-it-stands-for), and the DMA engine goes past it.

**The host takes the room back with the ring**, by disabling it and waiting for `RELEASING`. It cannot do so by clearing the bit: a dump may be half written, and only the ring has a way for the firmware to say that it has let go.

Why not keep it in the card's memory, for the host to fetch with a request?

- **On a card with no data channels the driver has nobody to ask.** The control channel is the program's that has the card open, and it may be the one that crashed.
- **It would take room from everybody's programs**, all the time, for something rare.
- **There is no question of how long to keep it.** The card keeps nothing.

**A second crash before the host has taken the first dump has no dump.** Its record says `DUMP` 0, and everything else about it is the same. The next dump says how many went without. The first is worth keeping, since the later ones are often only its consequences, and the kernel's own collector holds to the same rule.

**No room, no dump.** The bit is clear until a host sets it, so one from before this page sees no change.

### What is in it

It is made for one question: what was this engine doing? So it has the engine's registers, the steps around the crash, and the start of each tensor that the step was given. It has nothing of any other program.

All of it is 32-bit words, the low byte first. It begins with 64 bytes:

<!-- regs:accelerator_dump start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MAGIC` | read, write | What says this is a dump at all. 1262702419 `NUMBER`: The four bytes `SOCK`, which as a little-endian number is 0x4B434F53. |
| `0x04` | `VERSION` | read, write | Which layout the dump is in. 1 `FIRST`: These 64 bytes, and then the sections. A new kind of section does not change it, and a reader skips those it does not know. |
| `0x08` | `LENGTH` | read, write | How many bytes the dump has, with these. The error's record says the same. 65536 `MOST`: As much as there is room for: 64 KiB. |
| `0x0C` | `SECTIONS` | read, write | How many sections follow. |
| `0x10` | `REASON` | read, write | How the engine crashed. A dump is of a crash, so it is never `NONE` or `RETIRED`. 0 `NONE`: No crash: the engine refused a step, and is well. 1 `HUNG`: It stopped: its `PROGRESS` did not change for 100 ms. 2 `DEAF`: It went on, 100 ms after it was told to stop. 3 `TRAPPED`: It said so itself: its `FAULT` was `TRAPPED`. 4 `NONSENSE`: Its registers said what cannot be. 5 `RETIRED`: It did not come back from its reset, and is used no more. An error of its own, after that of the crash. |
| `0x14` | `ENGINE` | read, write | Which engine, counted from 0. |
| `0x18` | `STEP` | read, write | The step it had got to, counted from 0 among those of its list. 4294967295 `UNKNOWN`: The engine could not say. |
| `0x1C` | `STEPS` | read, write | How many steps its list had. |
| `0x20` | `CHANNEL` | read, write | The channel the run came by. |
| `0x24` | `REQUEST` | read, write | The run's `ID` there. |
| `0x28` | `PROGRAM` | read, write | The handle of the program. |
| `0x2C` | `ACTIVATION` | read, write | The handle of the activation, or 0 if the run had none and the engine was borrowed. |
| `0x30` | `ERROR` | read, write | The number of the error that this is the dump of, as its record's `SEQUENCE`. |
| `0x34` | `MISSED` | read, write | How many crashes since the last dump, or since the card's firmware started, had none. |
| `0x38` | `TIME_LOW` | read, write | When, in microseconds since the card's CPU started, the low 32 bits. |
| `0x3C` | `TIME_HIGH` | read, write | The high 32 bits. |

<!-- regs:accelerator_dump end -->

Then each section, one after the other: 16 bytes that say what it is, and its bytes, made up with zeros to a multiple of 16.

<!-- regs:accelerator_dump_section start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `KIND` | read, write | What it is a copy of. A reader skips a kind that it does not know. 1 `REGISTERS`: The engine's registers, read before its reset, from its first. 2 `DESCRIPTORS`: Steps of its list, as the engine read them, each a tensor descriptor: the one it had got to, and those around it. 3 `OPERAND_0`: The step's first operand. 4 `OPERAND_1`: Its second. 5 `OPERAND_2`: Its third. 6 `RESULT`: Where its result goes, as it was: the engine may have written part of it. |
| `0x04` | `LENGTH` | read, write | How many bytes of it are here, without the zeros. |
| `0x08` | `ADDRESS` | read, write | Where in the card's address map they were. |
| `0x0C` | `WHOLE` | read, write | How many bytes the whole of it was: more than `LENGTH` if only a part is here. Of a list, all of its steps. |

<!-- regs:accelerator_dump_section end -->

| Section | How much of it, at most |
|---|---|
| `REGISTERS` | 64 bytes |
| `DESCRIPTORS` | 1 KiB: the step it had got to, up to 8 before it and up to 7 after, as [the engine read them](tensor-engine.md#a-descriptor) |
| `OPERAND_0`, `OPERAND_1`, `OPERAND_2` | The first 4 KiB of each |
| `RESULT` | The first 4 KiB |

- **It is about 17 KiB at the most**, and the 64 KiB leave room for what a real core has to add: its own registers, and a piece of its stack.
- **The firmware sees to the bounds.** A step's addresses were checked at the `LOAD`, but the dump checks them again: a tensor that is not inside the program's own memory is left out. So is one on another card, and one with nothing in it.
- **The step may be unknown**, if the registers are nonsense. Then there are the first 16 descriptors, and no tensors.

*Turned down*: **the program's whole memory**, which is gigabytes of weights that the user has on disk. **An ELF core file**, the format debuggers read and what some kernel drivers write: no debugger knows this engine, and a table of sections is what a beginner can take apart in ten lines of Python. **The firmware's log**, since the card has no log the host can read once it has booted.

### Who may see it

⚠️ **A dump has a user's data in it**: a few thousand of the numbers they were working on, and what their model looks like around one step. So it goes to the driver alone, and from there to whoever looks after the machine. The user is told that their workload crashed, and at which step, by the answer to their run. No other user learns anything, not even that there was a crash.

*Turned down*, for now: letting users read the dumps of their own workloads. It would be fair, and it needs a call of the driver's own, since the kernel's collector gives a file to root and to nobody else.

## The new words and numbers

✅ All of it is in `regs/`. No message changes its size.

| Where | Name | Value |
|---|---|---|
| A response's `STATUS` | ✅ `CRASHED` | 18: the workload has crashed |
| Its `DETAIL` | ✅ `NOT_STARTED`, `UNKNOWN_STEP` | of a `CRASHED`, where it is no step: the request was refused for a crash before it; or the engine could not say |
| The identity's `ENGINES`, at `0x3C` | ✅ `RETIRED` | bits 23 to 16: how many engines are not used any more |
| The identity's `INTERFACE_VERSION` | ✅ `EIGHTH` | 8. Both firmwares did, until they looked after [the card's sensors](card-telemetry.md) as well: they say `NINTH` now |
| An error's record | ✅ `CRASH`, `DUMP` | [as above](#what-the-card-says) |
| The host's `EVENT_CONTROL` | ✅ `DUMP_ROOM` | bit 1: there are 64 KiB for a dump after the ring's last slot, and they are the card's to write. Writing a one sets it, and a zero does nothing |
| The card's side of it, `EVENT_STATUS` | ✅ `DUMP_ROOM` | bit 8, read only: the same bit |
| And the card's `EVENT_TAIL` | ✅ `DUMP` | bit 31, write only: this record has a dump, and the room is the host's again |
| The [engine's registers](tensor-engine.md#the-registers) | ✅ `PROGRESS` | `0x1C`, read only. Bits 23 to 0 `STEP`: the step it is at. Bits 31 to 24 `BEAT`: changes while it is on a list, a new one each millisecond of a `WAIT` on the stand-in, and of a long step's work on the [DSP engine](dsp-engine.md#how-the-cpu-can-tell-that-it-is-alive). |
| | ✅ `RESET` | `0x20`: the engine is held in reset while bit 0 is set. The card's own reset clears it. |
| | ✅ `FAULT` | 6 `TRAPPED`: the engine has crashed, and takes nothing more until it is reset |

`EIGHTH` is what a firmware that does all this speaks on every card, whether it has one engine or sixteen and whether or not it reports errors. The numbers follow on from the engines' page. Telemetry is built after this, and takes the ones after these.

| | A card from before | A card with this contract |
|---|---|---|
| **A host from before** | As today. | It gives no room, so it gets no dumps. Its user meets `CRASHED`, a status it does not know, where before the run would never have ended. |
| **A host that knows of crashes** | `INTERFACE_VERSION` is less than `EIGHTH`. An engine that hangs stays hung until the card is reset. | This page. |

## What the firmware has to do

✅ The Zephyr firmware does this, and so does 🎭 its stand-in. One suite of tests is for both: `tests/python/test_accelerator_crashes_contract.py`, and `test_accelerator_crash_dumps_contract.py` for the dump. It is all in [the one loop there is](card-engines.md#what-the-firmware-has-to-do), at the step that looks at each engine with a run.

1. **Look at the engine.** Has it trapped, or is what it says nonsense? If its `PROGRESS` is the same as when the loop last saw it change, 100 ms ago or more, it hangs. If it was told to `ABORT` 100 ms ago or more, it is deaf.
2. **Mark the crash.** The run is over and the activation has crashed, so nothing more is begun on it. Shut the program's window if it exports memory. A run that was sent after this one is not refused yet: it waits until this one is answered.
3. **Read what the reset will wipe**: the engine's registers.
4. **Pull the engine's reset, let it go, and give it the empty list.** Go on round the loop. The answer is looked for on later rounds, once the run is answered, and so are the second and third try. So an engine is never retired, and a card never dies of its last one, before the host has heard of the crash.
5. **Write the dump, if there is room**, a piece of at most 4 KiB each time round, so that other users' copies come in between. The program's memory holds still meanwhile: no run is on it, its window is shut, and an `UNLOAD` or a restart waits until the dump is done.
6. **Report the error, write its record, and then answer the run.** If the host takes the ring back half way, stop, let go of it, and count the record as lost.
7. **Restart when asked**, once the engine has answered.

💡 How long that takes is no promise, but it was measured, for a small program whose engine traps and whose dump is written. From sending the run to the error's record it was 0.2 ms with 🎭 the stand-in, and 1.0 to 1.4 ms with the Zephyr firmware, whose CPU does ten instructions in a microsecond. A run that goes well is answered in 0.3 ms there.

What has to hold:

- **Nothing waits.** The loop feeds the [watchdog](watchdog.md) throughout, and an engine that is hung is never a firmware that is.
- **Better late than wrong.** A big `LOAD` can hold the loop up for longer than 100 ms. So one look is never enough: `PROGRESS` has to be the same at two looks that are 100 ms apart. The other way round, a beat takes at least 200 ms to come round to where it was, so that a loop which looks twice in that time cannot miss it. A loop that was held up for longer than that between two looks cannot tell, and starts counting again.
- **A crash while another is being dealt with** is dealt with too. Each engine has its own note. Only the room for a dump is shared, and the second goes without.
- **`EVENT_TAIL` does not read back as it was written.** `DUMP` is write only. Firmware that reads the tail back, to see whether the host has reset the ring meanwhile, compares `SLOT` and nothing else. One that compared the whole word would take every record with a dump for a lost one.

### What to allow for

Three things about an access to another card, for whoever builds this. All are true of 🎭 the stand-in engine as it is, and the DSP engine makes no such access yet. None has a test: in one kernel, which is how the suite runs its cards, an access to another card is over in the instant it began, so the engine is never found waiting for one.

- ⚠️ **It has no beat.** `PROGRESS` stands still from when the engine asks until it is answered, so a well engine that waits longer than 100 ms for an answer looks `HUNG`. How long that is in simulated time depends on how the cards are run:
  - In one kernel, and across processes that run [free](../placement.md#free-or-in-step), it takes none, so 100 ms is safe.
  - Across processes [in step](process-bridge.md), each bridge on the way costs up to a step or two, and a step is 1 ms unless told otherwise. A few bridges are far inside 100 ms. A step of 10 ms, over a grid with a bridge at each hop, is not.
  - Nothing bounds the wait for a turn at the port, which counts too (below).

  So the 100 ms has to be longer than the slowest access of the board at hand, turns and all. 🚧 Before cards that run in step have their crashes looked for, either their step is held short enough, or the engine learns to beat while an access is under way.
- ⚠️ **It outlives a reset.** An engine that is let go takes its next list only once an access that was under way is over, so the empty list can go unanswered for that long, with `STATUS` at `BUSY` and `PROGRESS` standing still. The three tries have to allow for it: each waits for its answer for as long as an access may take, or a well engine is `RETIRED`.
- ⚠️ **It may wait long for its turn.** The engines [share one port](card-engines.md#what-the-hardware-has-to-do), and one with accesses back to back goes ahead of one that waits. The one that waits looks hung, and it is well.

## What the host's driver has to do

✅ 🐧 [The Linux driver](card-linux-driver.md#a-workload-that-crashes) does all of this. 🧵 The runtime does the first three where it works the card's registers itself: on the scripted host, and in a program that has the card through VFIO or vfio-user.

1. **Give room**: 64 KiB more behind the event ring, and `DUMP_ROOM` set once the ring is enabled, after every reset too. Only firmware that speaks `EIGHTH` is given any. 🧵 The runtime asks which it speaks each time it enables a card that reports errors, before its user can ask for anything, with an `IDENTIFY` whose `ID` is 0. A host with too little memory for the room has the ring alone, and no dumps. 🐧 The driver asks in the same way, on the control channel, whenever a program enables a channel, and remembers the answer until the card is enabled anew. On a card with no data channels that channel is the program's, so the driver asks before the program's `ENABLE` returns. Its own question is not a request that the card has answered when it counts [the three deaths](card-linux-driver.md#a-card-that-dies), or a card that dies each time it starts would never be left down.
2. **At a record whose `DUMP` is not 0**, copy that many bytes out and set `DUMP_ROOM` again at once, with `ENABLE`, since a zero there would disable the ring. ⚠️ The card's word for how many is not trusted: more than there is room for is cut down to that, and the error's line in the log says so. 🧵 The runtime has no log, and the record says it when it is printed.
3. **Log it**, one line, as for every error.
4. **Hand the copy to the kernel's collector**, and forget it.

```text
socpuppet_accel 0000:00:04.0: error 7: ENGINE CONTAINED, engine 0 hung at step 2, hit channel 1, failed request 9; its dump has 14528 bytes
```

### The kernel's collector

Linux has one place for dumps like this, whatever the device: **devcoredump**. A driver hands it a buffer (`dev_coredumpv`), and it makes a file, `/sys/class/devcoredump/devcd1/data`, and announces it to the programs that watch for new devices, so that a rule of the machine's can save it. What it does and does not:

- **Root alone may read the file.**
- **Reading does not remove it.** Writing anything to it does, and so do five minutes.
- **It keeps one for each device.** Hand it a second while the first is there, and it throws the second away without telling the driver. So a workload that crashes over and over leaves its first dump, and the log's line says that the card gave a dump, not that there is a file.
- **It can be left out of a kernel**, and then the call does nothing but free the buffer. The driver looks when it is built, and on such a kernel it gives the card no room at all. Everything else on this page works, with no dump.

✅ **The guest's kernel has it, by a way round.** It is an option that nobody can choose by itself: it comes with the first driver in the kernel that asks for it, and ours is built outside the kernel, which cannot ask. The smallest way found is `CONFIG_REMOTEPROC=y` in `tools/guest/linux.config`, the kernel's framework for processors beside the main one, which selects it and brings no driver of its own. 🚧 The kernel of the simulated RISC-V host leaves it out, so there is no dump there. 🎓 A distribution's kernel mostly has it, because many Wi-Fi drivers ask.

### What each user is told

| Who | What they get |
|---|---|
| The user whose run crashed | Their run's response, from `RECEIVE`, like any other: `STATUS` is `CRASHED`. No call fails, and their file stays enabled. |
| The same user's later runs | A response with `CRASHED` for each, until the restart. |
| Everybody else | Nothing. No call of theirs fails, no sleep ends early, and nothing of theirs is reset. |
| Whoever looks after the machine | The line in the log, one more in `errors/engine_contained`, and the dump. |

It is not one of the card's deaths, and does not count towards the three.

*Turned down*: an errno for it. The driver passes messages on and does not read them, and an errno such as `EIO` already means that the whole card was lost.

## 🧵 From Python

`examples/card_crashes.py` is this in full, with a neighbour whose runs go on all the while, and 🧪 [the card crashes lab](../labs/card-crashes.md) walks through it:

```bash
uv run python examples/card_crashes.py
```

Here `handle` is a loaded program of spam's that answers a float with a float, and `x` is what it is given:

```python
running = yield from spam.activate(handle)
try:
    output = yield from spam.run(running, x, 4)
except sp.WorkloadCrashed as crash:              # an sp.AcceleratorError
    print(crash.step)                            # 2
    yield from spam.restart(running)             # the same handle, good again
    output = yield from spam.run(running, x, 4)
```

- **`sp.WorkloadCrashed`** is raised by the run that was on the engine, and by every later one until the restart. `step` is where the engine crashed. It is `None` if the engine could not say, and if the run was refused because the workload had crashed before it: then `was_refused` is true, and none of the run was done.
- **`restart`** returns the activation, with the same handle, so that `running` is good again. ⚠️ Its `engines` may be others, if the one it had did not come back from its reset. Then `restart` can raise `sp.NoEngine` too. One that has not crashed is refused with `BAD_HANDLE`.

What the user has to do depends on what their program keeps:

| The program | To go on |
|---|---|
| Keeps nothing from run to run | `restart`, and run it again. |
| Keeps something, such as a [key-value cache](tensor-engine.md#a-key-value-cache) | `restart`, and build it up again from the start: the conversation's tokens so far, once more through the model. |
| Exports memory to other cards | Stop the other cards' runs, which [`finish_together`](../blade.md#the-collectives) does. Then load the group's programs again, on every card: `deactivate`, `unload` and `load`. 🧵 [PyTorch's backend](../torch-backend.md#when-a-card-fails) and [vLLM's plugin](../vllm-plugin.md#when-a-card-or-a-link-fails) do so by themselves. |
| Crashes every time | Look at the step it names. It is a bug, and the dump is there to help find it. |

- 🐧 **Under Linux both are the same**: the card's driver passes the answers on and does not read them.
- **The runtime restarts nothing by itself**, for the reason the card does not: only the user knows what was lost.
- **`sp.CrashDump.from_bytes(data)`** takes a dump apart, whoever has the bytes: the runtime, or a file. Printed, it is a page for a person, of which this is the start:

  ```text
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
  ```

  🧵 To a script it is `dump.reason`, `dump.step` and the rest of [the first 64 bytes](#what-is-in-it), and then:
  - `dump.descriptors`, the steps around the crash, each with its `number`, its `operation` and where its tensors are;
  - `dump.operands`, by the operand's number, each with its `address`, the `data` that is here and how long the `whole` of it was, and `dump.result` in the same way;
  - `dump.registers`, the engine's.

  A section of a kind it does not know is passed over. Bytes that are no dump, or not the whole of one, are a `ValueError`.
- **`card.errors()`** has the records. Printed, one of a crash is the line [above](#what-the-hosts-driver-has-to-do), from `error 7:` on.
- **`card.crash_dumps`** has the last four dumps, as bytes, the oldest first. They are on the `Card` and on no channel, since [a dump has a user's data in it](#who-may-see-it). By the time a run raises `sp.WorkloadCrashed`, its dump is there, if the card wrote one. There are four so that the first of a few crashes is not lost to those that followed from it, and no more because each may be 64 KiB and a workload can crash all day. They outlive a reset of the card. Behind the card's Linux driver the list is empty, as `records` is: the dump is [in a file of the kernel's](card-linux-driver.md#a-workload-that-crashes).

## How it is tested

**The test this milestone stands on**: two users, each with a workload on one card. spam's crashes at every run and is restarted, a hundred times over. eggs's runs all the while. Every answer of eggs's is right, and each arrives by the simulated time it would have arrived without spam, give or take a bound that is written in the test. It is done twice: once with runs of eggs's that are over at once, and once with runs that wait for a word which the host sets, so that the two really do overlap.

⚠️ That bound is not nought. The two workloads share the firmware's loop and its one [DMA engine](dma-engine.md), so eggs's answer may have to wait for one 4 KiB piece of spam's dump, or for what else the firmware does of a crash in one go. So each firmware has a bound of its own: 100 µs for 🎭 the stand-in, and 400 µs for the Zephyr firmware, whose CPU does ten instructions in a microsecond. Measured, and no promise: eggs's answers came up to 40 µs later with the stand-in, and up to 212 µs later with Zephyr. 💡 That was with the simulation in steps of 2 µs. The tests take steps of 100 µs, which round a time up or down by one.

And beside it:

- Each reason, on each firmware, and on 🎭 the stand-in with DSP engines too: the statuses, the record, and in what order they came. 💡 A DSP engine is not told how to fail. Its firmware has bugs put in it ([`accidents.c`](dsp-engine.md#building-and-testing-it)): a store to address 0, a loop with no end, one that never looks for an `ABORT`, and a count of steps that is wrong.
- A DSP engine at one step for longer than 100 ms, which is no hang, with a neighbour's runs answered meanwhile, and the other way about: a neighbour in the middle of such a step while the other engine crashes over and over. And one that has written over its own firmware: three tries, and `RETIRED` (`test_accelerator_crashes_on_dsp_engines.py`).
- What must not be taken for a crash: a `WAIT` of many simulated seconds, and a run that is under way during a big `LOAD`.
- An engine that is `broken`: three tries, `RETIRED`, `NO_ENGINE` at the restart, and `FATAL` when it was the last.
- The dump, in the QEMU guest: read from `/sys/class/devcoredump/`, taken apart by `sp.CrashDump`, and compared with the steps and the numbers that the test put there. That it has nothing of eggs's, whose program is filled with a pattern to look for (`test_qemu_guest_outlives_a_crash.py`).

## What it leaves out

- **Walls between workloads.** ⚠️ All engines share the card's memory, and nothing in the hardware keeps one to its own program. An engine that runs wild could write over a neighbour's weights before anybody notices it, and this page would not know. A real card has a memory management unit in the way.
- **Blame.** The card does not say whether the program was at fault or the engine. Somebody who sees every program crash on engine 3 can work it out from the log.
- **Banning a program that keeps crashing.** Its user may restart it for as long as they like.
- **Crashes of the firmware itself.** Those are `FATAL`, [as they were](card-errors.md#when-the-card-cannot-go-on), and have no dump.
- **Looking around in a crashed engine.** Some real drivers can be told to leave it as it lies, for a debugger. Here it is mended at once.
- **Other cards' parts.** A crash in a model that is split over several cards is dumped by the card it happened on, and no other.

## How it is cut up

Each piece builds and is tested without the next.

✅ **Every engine answers `PROGRESS` and `RESET`**, the [DSP engine](dsp-engine.md) too, so a firmware may use both without asking which engine its card has. The Zephyr firmware and 🎭 its stand-in contain the crashes of both kinds, and never ask which they have. 🚧 The DSP engine has no `WAIT` and no way to other cards yet, so what this page says of those has been tried on 🎭 tensor engines only.

| | What | It needs of the engines' milestone | What its tests can say |
|---|---|---|---|
| 1 | **The contract, the words and the engine**: this page agreed; ✅ `PROGRESS`, `RESET` and `TRAPPED` on both engines, and operations that fail on purpose; ✅ the card's own words in `regs/`, and `DUMP_ROOM` in the frontend | Nothing more than its hardware, which is in | The engine's contract suite: a wait beats, a reset of one engine leaves the others alone, an empty list is refused after it, a trapped engine takes nothing. The frontend's: the room is the host's as the record's tail moves, and a host from before sees no change |
| 2 | ✅ **The stand-in firmware**, and the suite both are held to, on cards with 🎭 tensor engines and with DSP engines | The stand-in's activations, which are in, and ✅ a DSP engine that answers `PROGRESS` and `RESET` | Every sentence of [what the firmware has to do](#what-the-firmware-has-to-do), and the two workloads |
| 3 | ✅ **The runtime** | The runtime's `activate` | `sp.WorkloadCrashed`, `restart`, `sp.CrashDump`, `card.crash_dumps`, a split model that is loaded again |
| 4 | ✅ **The Zephyr firmware**, on cards with 🎭 tensor engines and with DSP engines | The Zephyr firmware's activations, and ✅ the DSP engine as for piece 2 | The suite of piece 2 |
| 5 | ✅ **The kernel's driver**, and the collector in the guest's kernel | Pieces 2 to 4 here | In the QEMU guest: the log's line, the file and what is in it, a second dump thrown away, eggs's calls untouched |
| 6 | ✅ 🧪 **[The lab](../labs/card-crashes.md)** | Piece 5 here | A workload crashed on purpose, its dump taken apart, and the workload brought back, under another's nose |

The DSP engine gets this with M80, whose row has the card's CPU notice an engine that hangs or crashes: the beat, the reset and `TRAPPED` are in ([its page](dsp-engine.md#when-the-firmware-goes-wrong)), and a section of its own for the dump is not.

## Questions for the maintainer

1. **Does the crashed workload keep its engine until its user acts?** The page says yes, so that a restart cannot fail for want of one. The price: a user who never looks keeps an engine that does nothing, until their channel is closed.
2. **May a program be restarted without loading it again?** The page says yes, unless it exports memory. Always loading again would be safer against an engine that ran wild, and slow for a big model.
3. **An engine's reset in its own block, or in one block for all, as on a real chip?** The page takes the first, which is less to build.
4. **Is it right that the engine's contract grows?** Every engine has to beat every 10 ms and look for an `ABORT` as often. For the DSP engine that is work in each long loop of its firmware.
5. **Should a user be able to read the dumps of their own workloads?** The page says not yet.
6. **Should the card, or the driver, stop somebody whose workload crashes again and again?** The page says no. The kernel's documentation leaves such a ban to a program of the machine's.

## Where this comes from

- The kernel's own source and [its interface list](https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-devices-coredump) have how devcoredump behaves. This page describes what Linux 6.18 does.
- [DRM's page on resets](https://docs.kernel.org/gpu/drm-uapi.html#device-reset) has what a driver for an accelerator owes its users: that a reset is told to the program it concerns, and that devcoredump is where the reasons go.
- [remoteproc](https://docs.kernel.org/staging/remoteproc.html), the kernel's framework for processors beside the main one, is a pattern for the rest: a crash is reported, dumped, and the processor started again, with [files](https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-remoteproc) to switch the last two off.
