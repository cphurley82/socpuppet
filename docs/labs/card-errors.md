# Lab: a card says what went wrong inside it 🧪

Have an AI accelerator card's memory go bad, its cable pulled out and its firmware hang, and each time read what the card says of it, what its host does about it and what the programs that share the card are told. A machine room has thousands of such cards, so one of them is always unwell, and the software around them is judged by how it copes. Each step is a command and a few things to look at; the why is a link away. Plan on half an hour.

🌱 The words this lab leans on:

- The **card** is an AI accelerator, a small computer of its own that plugs into a bigger one, its **host**. The program that the card's own CPU runs is its **firmware**.
- An **error** here is something that went wrong *inside* the card, and that the card itself noticed. Its **source** is the part of the card it arose in: `MEMORY`, `LINK`, `ENGINE` (the part that does the arithmetic) or `FIRMWARE`.
- Its **severity** is who has to stop for it. For a `CORRECTED` one it is nobody, for a `CONTAINED` one a single user, and for a `FATAL` one everybody.
- The card **counts** each error in its registers, small memory cells that its host can read at any time, and writes a **record** of it, which says more, into a piece of the host's memory. The records' place there is the **event ring**, and it has room for 31.
- The **users** are programs on the host that share the card, spam and eggs, each on a **channel** of its own. 🧪 [The channels lab](channels.md) is about those, and comes before this one.

```mermaid
flowchart LR
    wrong["something goes wrong<br/>🧵 Python has it happen"] --> card["the card's firmware:<br/>who has to stop?"]
    card -- "CORRECTED" --> nobody["nobody:<br/>counted and recorded"]
    card -- "CONTAINED" --> one["one user:<br/>its run fails, the others go on"]
    card -- "FATAL" --> all["everybody:<br/>the card stops, and its host<br/>resets it and boots it again"]

    classDef mild fill:#dcfce7,stroke:#16a34a,color:#111
    classDef bad fill:#fef3c7,stroke:#d97706,color:#111
    classDef worst fill:#fee2e2,stroke:#dc2626,color:#111
    class nobody mild
    class one bad
    class all worst
```

How to read it: from left to right, an error happens, the firmware sorts it, and it ends in one of three boxes. Steps 2 and 4 are the green box, 3 and 8 the yellow, and 5, 6 and 7 the red.

Every command is run from the top of a checkout. 🎭 Most steps run on a stand-in (a simplified model that holds a block's place): a Python script plays the card's firmware, so they need nothing built but the simulator. Step 7 runs the real firmware, and step 10 has 🐧 Linux as the host. Each run of steps 2 to 8 takes under a second on a 24-core Intel desktop.

⚠️ What is modelled is the telling, not the damage: the bytes in the card's memory stay as they were, and its memory only says that they went bad.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. An error that nobody minds

```sh
PYTHONPATH=python uv run python examples/card_errors.py
```

The script, `examples/card_errors.py`, plays the host. The card is described with `errors=True`, and spam has a program on it that adds 1. Then Python has the card's memory go wrong, with `memory_errors.inject(0x80_0000, corrected=True)`, and spam runs its program on 0.5:

```text
spam is answered: 1.5
The card has said:
  error 1: MEMORY CORRECTED, at 0x800000
  counted since its last reset: 1
  counted in all: 1
```

| Look at | What you are looking at |
|---|---|
| `spam is answered: 1.5` | The right answer. spam was told nothing, since there was nothing to tell |
| `error 1` | The record, as `card.errors()` gave it to the script. The card numbers its errors from 1 |
| `MEMORY CORRECTED, at 0x800000` | Where, how bad, and where exactly: the address is counted from the start of the card's memory |
| `counted since its last reset: 1` | The number in the card's register. It and the record are two things, and step 4 has them differ |

🎓 A real memory chip keeps a few bits more than it was asked to for each word, an error-correcting code. When one bit flips, from a stray particle or from old age, the code says which, and the memory flips it back. One such error is weather. Thousands from one chip mean that it is on its way out, which is why somebody counts.

One thing to try: in `corrected`, inject the error with `corrected=False`. Guess the answer, and the severity, before you look. Nobody has a program at that address.

## 3. One user's program goes bad

```sh
PYTHONPATH=python uv run python examples/card_errors.py --scenario contained
```

Now two bits of one word flip, more than the code can put right, and the word is in the middle of spam's program:

```text
spam is answered: 1.5
Two bits flip in spam's program, at 0x10f0.
spam runs it again:
  CardMemoryError:
    The accelerator card ended request 3: the memory of the program it names
    had an error that could not be corrected, so the card will not run it
    again. Load the program again, which writes its memory afresh, and
    unload this one.
eggs is answered: 10.5
spam loads it again.
spam is answered: 1.5
The card has said:
  error 1: MEMORY CONTAINED, at 0x10f0, hit channel 1
  counted since its last reset: 1
  counted in all: 1
```

| Look at | What you are looking at |
|---|---|
| `CardMemoryError` | spam's run is refused, before any of it is done. A wrong answer that looks like a right one would be far worse |
| `Load the program again` | The error says what to do. Loading writes the program's memory afresh, so the same card is good for it |
| `eggs is answered: 10.5` | eggs has a program on the same card, at another address, and never notices. That is what `CONTAINED` means |
| `hit channel 1` | The card knows whose program is at that address, and the record says so. spam's channel is number 1 |

## 4. A storm

```sh
PYTHONPATH=python uv run python examples/card_errors.py --scenario storm
```

The memory puts a thousand errors right in a moment, while the host is looking elsewhere:

```text
1000 corrected errors at once, and the card has counted:
  corrected, in the memory: 1000
  with a record: 31
  with none: 969
One more, now that the host has read the records:
  error 1001: MEMORY CORRECTED, at 0x800000 (969 before it have no record)
```

| Look at | What you are looking at |
|---|---|
| `corrected, in the memory: 1000` | The count has every one. When the two disagree, it is the one to believe |
| `with a record: 31` | The event ring was full after so many. The firmware does not wait for room: a card held up by its own complaints would be a poor thing |
| `with none: 969` | The card counts those too, so the host knows how much of the story it has missed |
| `error 1001`, and `969 before it have no record` | The host read the ring empty, so the next error has a record again. Its number jumps from 31 to 1001, and the gap is the 969 |

One thing to try: `STORM = 31`, and then `STORM = 32`.

## 5. The card dies

```sh
PYTHONPATH=python uv run python examples/card_errors.py --scenario death
```

spam has a run under way, and eggs a program and nothing to do. Two bits flip again, this time where the firmware keeps its own notes, so nothing the card says from now on could be trusted:

```text
Two bits flip where the firmware keeps its own notes.
The card's FATAL register says MEMORY.
spam waits for its run:
  ChannelLost:
    The card died (MEMORY, at 0x10), and this channel went with it, its
    programs and its runs. Once the card is up again, open another with its
    open_channel(), and load them again.
eggs, which had none, asks the card who it is:
  ChannelLost:
    The card died (MEMORY, at 0x10), and this channel went with it, its
    programs and its runs. Once the card is up again, open another with its
    open_channel(), and load them again.
spam opens a channel again, and loads a program.
spam is answered: 1.5
The card has said:
  error 1: MEMORY FATAL, at 0x10
  counted since its last reset: 0
  counted in all: 1
```

| Look at | What you are looking at |
|---|---|
| `FATAL register says MEMORY` | On a card that is well it says `NONE`, so with one read a host can tell a dead card from a busy one. The card's hardware sees to it, and lets the firmware say no more |
| `ChannelLost`, twice | Everybody has to stop, eggs too, which had done nothing at all. Each is told what the card died of, at its own next move |
| `spam opens a channel again` | By then the card is up. The 🧵 **runtime**, the library on the host that works the card, saw that it was dead, reset it, and handed it its firmware again, since this card [boots from its host](card-boot.md). All that is left to a user is to open a channel and load its program again |
| `since its last reset: 0`, and `in all: 1` | The reset set the card's own counts back to zero. The runtime had read them just before, and keeps a total |

## 6. The card that keeps dying

```sh
PYTHONPATH=python uv run python examples/card_errors.py --scenario "keeps dying"
```

A reset mends a card whose firmware lost its way. It does not mend a broken one. Here the same error comes back each time the card is up:

```text
The card died, and is up again.
The card died, and is up again.
  CardKeepsDying:
    The accelerator card has died 3 times running without answering a
    request in between, the last time of an error of its MEMORY, at 0x10.
    The runtime has reset it each time, and will not try again by itself.
    The card's errors() says what it has had, and its reset() tries again.
    It said:
    rom: stand-in loader: 25 bytes to 0x40001000, jumping to 0x40001000
    loader: stand-in firmware: 27 bytes to 0x40001100, jumping to 0x40001100
Somebody resets it, and this time it lives.
spam opens a channel again, and loads a program.
spam is answered: 1.5
The card has said:
  error 1: MEMORY FATAL, at 0x10
  error 1: MEMORY FATAL, at 0x10
  error 1: MEMORY FATAL, at 0x10
  counted since its last reset: 0
  counted in all: 3
```

| Look at | What you are looking at |
|---|---|
| `is up again`, twice | The host's software brings the card back, as in step 5 |
| `CardKeepsDying`, the third time | It has died three times with no request answered in between, and the runtime stops trying. This card is no more, and somebody should look at it |
| `It said: rom: … loader: …` | What the card said as it last booted. It booted well, so the trouble comes later |
| `Somebody resets it`, and `1.5` | `card.reset()` always tries once more: whoever asks for it may have mended something |
| `error 1`, three times | Each reset starts the numbers again. The total has all three |

## 7. The firmware hangs

So far the card could say what was wrong with it. Firmware that is stuck says nothing. For this one the card needs a CPU, and the real firmware on it, an application of [Zephyr](https://zephyrproject.org), a small operating system for such chips:

```sh
PYTHONPATH=python uv run python examples/card_errors.py --real --scenario hang
```

The card's programs are fetched the first time, a few hundred kilobytes, if you have built no firmware here. To build them yourself, or if the example says there is none in `build/firmware` ([where images come from](../boot-your-firmware.md#1-get-the-firmware)):

```sh
uv run firmware/build.py rom zephyr      # the boot ROMs and the Zephyr images, the card's among them: a while, the first time
```

Once the card is up, Python writes over the firmware in its CPU's memory with one instruction, again and again: "jump to where you are". It prints:

```text
The firmware is stuck. spam asks the card who it is:
  ChannelLost:
    The card died (FIRMWARE, which hung, and its watchdog bit), and this
    channel went with it, its programs and its runs. Once the card is up
    again, open another with its open_channel(), and load them again.
That took 1000 ms of simulated time.
spam opens a channel again, and loads a program.
spam is answered: 1.5
The card has said:
  nothing
  counted since its last reset: 0
  counted in all: 1
```

| Look at | What you are looking at |
|---|---|
| `FIRMWARE, which hung, and its watchdog bit` | A [watchdog](../models/watchdog.md) is a counter in hardware that firmware has to keep setting back to zero. Firmware that is stuck does not, and the watchdog declares the card dead in its place |
| `1000 ms of simulated time` | How long this firmware told its watchdog to wait. The run takes about half that on the wall: a CPU that jumps to itself is soon simulated |
| `The card has said: nothing`, and yet `in all: 1` | There is a count, and no record: the one who would have written it is the one that hung |

The other scenarios take `--real` too, and say the same as on the stand-in, but for the names of the programs in step 6's boot log. The tests hold them to that.

## 8. A cable is pulled out

```sh
PYTHONPATH=python uv run python examples/card_errors.py --scenario link
```

Now there are two cards, joined by a **scale-up link**, the fast link cards share a model across ([Scale-up, from the start](../scale-up.md)). spam has a run on card 0 that waits for card 1 to write to it, and card 0's link goes down:

```text
spam's run waits for card 1, and card 0's cable is pulled out.
  AcceleratorError:
    The accelerator card answered request 2 (opcode 4) with status 10
    (LINK_DOWN), detail 0. What each status means is in
    docs/models/accelerator-card.md.
Card 0:
The card has said:
  error 1: LINK CONTAINED, the switch's port 0, hit channel 1, failed request 2 on engine 0
  counted since its last reset: 1
  counted in all: 1
Card 1:
The card has said:
  nothing
  counted since its last reset: 0
  counted in all: 0
```

| Look at | What you are looking at |
|---|---|
| `LINK_DOWN` | The run ends, where it would have waited for ever: what it waits for can no longer come |
| `the switch's port 0` | The cards meet at a **switch**, and this says which cable to go and look at |
| `hit channel 1, failed request 2 on engine 0` | Whose work it hit, which run, and which of the card's [engines](../models/card-engines.md), its parts that do the arithmetic, the run was on. This card has one, number 0 |
| `Card 1`, and `nothing` | An error is reported by the card it is in, and by no other. Card 1's own link is up |

💡 It is `CONTAINED`: the card is well and still answers, and a program that needs no other card runs on it. Mending the link is the fabric manager's work, and 🧪 [the blade's lab](blade.md) does it.

## 9. The tests behind all this

```sh
uv run pytest tests/python/test_accelerator_host_errors.py -q
uv run pytest tests/python/test_accelerator_errors_contract.py -q
uv run pytest tests/python/test_accelerator_firmware_fails.py -q
```

- The first is the runtime's side: every step of this lab but the last, and what happens when two things go wrong at once.
- The second is what any firmware owes its host, asked of 🎭 the stand-in and of the real Zephyr firmware.
- The third gives the real firmware bugs, crashes and a hang among them, and reads what the card says it died of.

What needs the real firmware is skipped, and says so, where that is neither built nor to be fetched.

## 10. Linux sees to it 🐧

On a real machine the card tells its **driver**, the part of the Linux kernel that works it, whether any program is using the card or not. Whoever looks after the machine reads the errors there: each is a line in the kernel's log, and the counts are files.

⚠️ From here on you need the **guest**: a whole second computer with a Linux of its own, played by QEMU, an open emulator, with the simulated card in one of its slots. It needs an x86-64 Linux machine, and what [setup, step 8](../setup.md#8-vfio-user-optional) builds. The card's firmware is the stand-in again, so nothing else.

```sh
PYTHONPATH=python uv run python examples/card_errors_linux.py
```

It takes about a second on a 24-core Intel desktop. After a few lines of the guest's own as it starts, there is a session as you would type it, `#` at the shell and `>>>` in Python. `program` adds 1 to a number, `waits_for_ever` is a program that never ends, `half` is 0.5, and a `host` carries out what is asked of the card. The two lines that start with `simulation>` are not the guest's: nobody inside a machine can have its card's memory go wrong, so the script outside reads those lines and does it:

```text
# dmesg -n 1
>>> host = UserSpaceHost()
>>> spam = open_card("/dev/accel/accel0")
>>> handle = host.carry_out(spam.load(program.image()))
simulation> card.memory_errors.inject(0x80_0000, corrected=True)
# dmesg | grep -o "error [0-9].*\|the card died.*"
error 1: MEMORY CORRECTED, at 0x800000
# cd /sys/class/accel/accel0/device && grep . errors/memory_* errors_total/memory_*
errors/memory_contained:0
errors/memory_corrected:1
errors/memory_fatal:0
errors_total/memory_contained:0
errors_total/memory_corrected:1
errors_total/memory_fatal:0
>>> struct.unpack("<f", host.carry_out(spam.run(handle, half, 4)))
(1.5,)
>>> waits = host.carry_out(spam.load(waits_for_ever))
>>> job = host.carry_out(spam.execute(waits, bytes(16), 16))
simulation> card.memory_errors.inject(0x10, corrected=False)
>>> host.carry_out(spam.wait(job))
CardWasReset: The card died (MEMORY, at 0x10) before it answered request 4, and has forgotten it. Load the program again, and run it again.
# dmesg | grep -o "error [0-9].*\|the card died.*"
error 1: MEMORY CORRECTED, at 0x800000
error 2: MEMORY FATAL, at 0x10
the card died: MEMORY, at 0x10. It is reset, and its users' programs are gone
# cd /sys/class/accel/accel0/device && grep . errors/memory_* errors_total/memory_*
errors/memory_contained:0
errors/memory_corrected:0
errors/memory_fatal:0
errors_total/memory_contained:0
errors_total/memory_corrected:1
errors_total/memory_fatal:1
>>> host.carry_out(spam.recover())
>>> handle = host.carry_out(spam.load(program.image()))
>>> struct.unpack("<f", host.carry_out(spam.run(handle, half, 4)))
(1.5,)
```

| Look at | What you are looking at |
|---|---|
| `dmesg -n 1` | It keeps the kernel's lines off this console, where the bad ones would turn up in the middle of the session. They are in its log all the same |
| `dmesg \| grep -o …` | The kernel's log. `grep -o` leaves out the start of each line, which has the time and says which card it is |
| `error 1: MEMORY CORRECTED, at 0x800000` | Step 2's record, in the same words. No program asked for it |
| `errors/memory_corrected:1` | The counts, a file for each source and severity. Here `grep .` shows each file with its name |
| `CardWasReset: The card died …` | What spam is told. It is step 5's error: a `ChannelLost` is one kind of `CardWasReset` |
| `the card died: … It is reset` | The driver did that by itself, at once. In step 5 it was the runtime's work |
| `errors/` and `errors_total/`, the second time | `errors/` is what the card has counted since its reset, and `errors_total/` what the driver has seen in all |
| `spam.recover()` | It has the use of the card again, through the file that spam already had open. The program has to be loaded again, as ever |

🧵 What runs in the guest is `tools/guest/look_at_the_errors.py`. [The driver's page](../models/card-linux-driver.md#the-cards-errors) has what else it promises: a storm that does not fill the log, and a card that keeps dying and is left down.

## Where next

- [The card's errors](../models/card-errors.md) is the page behind this lab: the registers, a record's fields, and what a firmware and a driver each have to do.
- [Reading them from Python](../models/card-errors.md#reading-them-from-python) has a program of your own to start from.
- 🧪 [The blade's lab](blade.md) breaks a link among four cards, and mends it.
