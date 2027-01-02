# Lab: a card gets too hot, and its users go on 🧪

Warm an AI accelerator card up a degree at a time while a program uses it, and see what the card says, what it does to save itself, and what the program is told. Then break the parts that do the measuring. A card in a data centre turns hundreds of watts into heat, and the software that watches it is hard to try on a real one: nobody wants to cook a card to see whether an alarm goes off. Here you can, with no smell of burning. Each step is a command and a few things to look at; the why is a link away. Plan on twenty minutes.

🌱 The words this lab leans on:

- The **card** is an AI accelerator, a small computer of its own that plugs into a bigger one, its **host**. The program that the card's own CPU runs is its **firmware**.
- The **engines** are the parts of the card that do the arithmetic, and get the hottest. This card has two.
- The **users** are programs on the host that share the card. Here they are spam and eggs. A **run** is one piece of work that a user has the card do.
- A **sensor** is a small chip on the card that measures one thing: the temperature of the board, of the engines or of the memory, or the power that the card draws. They all hang on one **bus**, the pair of wires by which the firmware asks them.
- A **look** is the firmware asking every sensor once. It has one ten times a second, whether or not anybody uses the card.
- The **warning limit** is where the card says that it is warm, and works on. The host sets it.
- The **critical limit** is where the card stops work to save itself. Nobody can move it.

```mermaid
sequenceDiagram
    participant py as 🧵 Python,<br/>the weather
    participant s as 🎭 the engines'<br/>sensor
    participant fw as the card's<br/>firmware
    participant host as whoever looks<br/>after the card
    participant spam as 🧵 spam,<br/>a user

    py->>s: celsius = 80
    fw->>s: a look
    s-->>fw: 80 °C
    Note over fw: past the<br/>warning limit
    fw->>host: a record: card.errors()
    spam->>fw: a run
    fw-->>spam: its answer
    py->>s: celsius = 100
    fw->>s: a look
    s-->>fw: 100 °C
    Note over fw: past the<br/>critical limit
    fw->>host: another record
    spam->>fw: a run
    fw-->>spam: TOO_HOT: sp.CardTooHot
```

How to read it: time runs down the page, and an arrow goes from whoever acts to whoever it is done to. The upper half is a warm card: whoever looks after it is told once, in a **record**, a line about what went wrong, and spam notices nothing. The lower half is a card that is too hot: now spam is told as well, because its run is refused.

Every command is run from the top of a checkout. 🎭 Three things are stand-ins, simplified models that hold a block's place: a Python script plays the host, and others the card's firmware and its sensors. So steps 2 to 6 need nothing built but the simulator. Step 7 has the real firmware look at the sensors, and step 9 has 🐧 Linux as the host.

💡 How do you heat a card that is not there? You tell its sensor what to say, in Python. Work does not warm this card, and a rest does not cool it:

```python
board.card.sensors.engines.celsius = 80.0
```

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. A card warms up, and cools again

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py
```

The host asks for a warning at 80 °C, and then gives the card the same small job at each of five temperatures:

```text
The host would like to hear of it at 80.0 °C.
 45.0 °C: well.
          2 x 21 = 42.
 82.0 °C: warm.
          2 x 21 = 42.
100.0 °C: too hot.
          2 x 21 is refused.
 96.0 °C: too hot.
          2 x 21 is refused.
 95.0 °C: warm.
          2 x 21 = 42.
What the card said of it meanwhile:
  error 1: SENSOR CORRECTED, engines at 82.0 C, its warning limit is 80.0 C
  error 2: SENSOR CONTAINED, engines at 100.0 C, its critical limit is 100.0 C
```

| Look at | What you are looking at |
|---|---|
| `82.0 °C: warm.`, and `2 x 21 = 42.` under it | Past the warning limit the card works as ever. The warning is for people, or for the software that moves work elsewhere |
| `2 x 21 is refused.` | Past the critical limit it does nothing. The job is not lost in the card, it was never begun |
| `96.0 °C: too hot.` | It is below 100 °C again, and still refuses. A card is back from a limit when it is 5 degrees below it. That distance is the **hysteresis**, and step 3 shows what it is good for |
| `95.0 °C: warm.` | It works again. The program was still loaded, and nobody had to reset anything |
| `SENSOR CORRECTED`, `SENSOR CONTAINED` | The card's two records. `SENSOR` is where the error arose, and the other word is how bad it was: **corrected** stopped nobody, and **contained** stopped some runs but not the card. 🧪 [The errors lab](card-errors.md) has the other kinds |

One thing to try: change `DEGREES`, near the top of the example, to `(45.0, 100.0)`, a card that goes from well to too hot between two looks. Guess first how many records it writes.

## 3. A warning, a degree at a time

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --scenario warning
```

Now it goes up by one degree at a time, past the limit, down again, and up once more. spam has a run at each:

```text
The card is to warn at 80.0 °C.
78 °C: well. spam has 2 x 1 = 2.
79 °C: well. spam has 2 x 2 = 4.
80 °C: warm. spam has 2 x 3 = 6.
  error 1: SENSOR CORRECTED, engines at 80.0 C, its warning limit is 80.0 C
81 °C: warm. spam has 2 x 4 = 8.
80 °C: warm. spam has 2 x 5 = 10.
79 °C: warm. spam has 2 x 6 = 12.
78 °C: warm. spam has 2 x 7 = 14.
77 °C: warm. spam has 2 x 8 = 16.
76 °C: warm. spam has 2 x 9 = 18.
75 °C: well. spam has 2 x 10 = 20.
79 °C: well. spam has 2 x 11 = 22.
80 °C: warm. spam has 2 x 12 = 24.
  error 2: SENSOR CORRECTED, engines at 80.0 C, its warning limit is 80.0 C
```

| Look at | What you are looking at |
|---|---|
| `error 1`, at 80 °C | A limit is passed when it is reached |
| `81 °C`, and no `error 2` | One record for each time the limit is passed, and not one for each look: that would be ten a second |
| `79 °C: warm.`, on the way down | The hysteresis. Without it, a card that hovers between 79 and 80 degrees would pass the limit again and again, and fill the log |
| `75 °C: well.`, and no record | Good news is not an error, so nobody is told. Whoever wants to know asks: `card.telemetry()` |
| `error 2` | It had been back, so this is a second time |
| `spam has 2 x …`, on every line | spam never notices any of it |

One thing to try: in `warning`, leave the `75` out of `down`, and guess what becomes of `error 2`.

## 4. Too hot, with a run under way

In step 2 the card was idle as it passed its critical limit. Here eggs has a run on one engine, which waits for another card, and spam works on the other:

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --scenario "too hot"
```

```text
eggs has a run under way, which waits for another card.
98 °C: warm.
  error 1: SENSOR CORRECTED, engines at 98.0 C, its warning limit is 90.0 C
  spam has 2 x 1 = 2.
99 °C: warm.
  spam has 2 x 2 = 4.
100 °C: too hot.
  error 2: SENSOR CONTAINED, engines at 100.0 C, its critical limit is 100.0 C,
  hit channel 2, failed request 2 on engine 0
eggs waits for its answer:
  CardTooHot:
    The accelerator card stopped run 2 at step 0, because it is too hot
    (TOO_HOT). Every program and activation is still there, so run it again
    once the card has cooled: its telemetry() says how hot it is, and past
    which limits. But if it works together with programs on other cards,
    load them all again first, this one too: what each has counted of the
    others' steps is no longer right. And what the program keeps in the
    card's memory from run to run may be half written, so put that back.
spam asks for 2 x 3:
  CardTooHot:
    The accelerator card refused run 4, and did none of it: it is too hot
    (TOO_HOT). Every program and activation is still there, so run it again
    once the card has cooled: its telemetry() says how hot it is, and past
    which limits. But if it works together with programs on other cards,
    load them all again first, this one too: what each has counted of the
    others' steps is no longer right.
99 °C: too hot. spam is refused.
98 °C: too hot. spam is refused.
97 °C: too hot. spam is refused.
96 °C: too hot. spam is refused.
95 °C: warm. spam has 2 x 3 = 6.
```

| Look at | What you are looking at |
|---|---|
| `its warning limit is 90.0 C` | The card's own. Nobody has asked for another in this one |
| `hit channel 2, failed request 2 on engine 0` | The record names the run that the card stopped. A **channel** is a user's own way to the card, and eggs has number 2 |
| `stopped run 2 at step 0` | eggs is told that its run had begun, and how far it had got: `error.step` says it too |
| `refused run 4, and did none of it` | spam's came too late to begin. That is the difference that matters to a program, and `error.was_refused` has it: a run that was refused can simply be sent again |
| `99 °C` down to `96 °C` | Refused each time. No record comes of that: the card has said that it is too hot |
| `95 °C: warm.` | `2 x 3 = 6`, from the program that spam loaded at the start |

🎓 A real card has steps in between. It runs slower first, and if nothing helps it switches itself off. Arithmetic takes no simulated time here, so slower would look like nothing at all. Why the card does not reset itself is on [its page](../models/card-telemetry.md#past-a-critical-limit): a reset cools nothing.

## 5. A sensor falls silent

Solder joints crack, and then a chip answers nobody. Here it is the memory's sensor:

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --scenario silent
```

```text
The memory is at 50 °C, and its sensor answers no more.
Look 1: 50.0 °C. spam has 2 x 1 = 2.
Look 2: 50.0 °C. spam has 2 x 2 = 4.
Look 3: no reading. spam has 2 x 3 = 6.
  error 1: SENSOR CORRECTED, the memory's sensor does not answer
Look 4: no reading. spam has 2 x 4 = 8.
It answers again, and the memory is at 55 °C.
The next look: 55.0 °C.
```

| Look at | What you are looking at |
|---|---|
| `Look 1: 50.0 °C.`, and `Look 2` | ⚠️ The sensor says nothing by now. The card keeps the last reading for two looks, in case it was only a hiccup, so a reading can be a little old |
| `Look 3: no reading.` | At the third look in a row with no answer the card gives up on the sensor. In Python the reading is `None`, and never 0, which would be a temperature |
| `SENSOR CORRECTED, the memory's sensor does not answer` | Once, as with a limit |
| `spam has 2 x 3 = 6.` | The card works on. One bad joint is no reason to take a healthy card away from everybody |
| `The next look: 55.0 °C.` | It is believed again at once, and as with a card that has cooled, nobody is told |

One thing to try: in `silent`, have the sensor answer again before the third look, by making `(1, 2, 3, 4)` into `(1, 2)`. Guess whether there is a record.

## 6. A limit that makes no sense

Software has bugs, and one day something asks for a warning at 200 °C, far past where the card stops work:

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --scenario limits
```

```text
The engines are at 25.0 °C. They warn at 90.0 °C, and stop at 100.0 °C.
engines: 200 °C asked for, 95.0 °C in force.
power: 250 W asked for, 100.0 W in force.
engines: 0 °C asked for, 1.0 °C in force.
  error 1: SENSOR CORRECTED, engines at 25.0 C, its warning limit is 1.0 C
engines: 80 °C asked for, 80.0 °C in force.
```

| Look at | What you are looking at |
|---|---|
| `200 °C asked for, 95.0 °C in force` | The limit is now the nearest that makes sense: 5 degrees below the critical one, so that a warning always comes first. `card.set_warning()` raises no error for it, so look at what it returns: the limit in force |
| `power: 250 W asked for, 100.0 W in force` | The power has a warning limit as well, and the card is built for 100 W. It has no critical one: [a limit on power is a warning and not a cap](../models/card-telemetry.md#limits) |
| `1.0 °C in force`, and `error 1` | The lowest there is. The card was at 25 °C all along, and that is now past the limit, so it says so at once |

There is no call for the critical limit. Software on the host that has gone wrong must not be able to let the card burn.

## 7. The same with the real firmware

The card's own CPU can run the real thing: an application of [Zephyr](https://zephyrproject.org), a small operating system for such chips, which asks the sensors with Zephyr's own drivers for chips of their kind. Each scenario takes `--real`:

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --real --scenario warning
```

It prints what step 3 shows, word for word, and so do the others with their steps. So where is the difference? In how each waits. To ask the four sensors takes 1.8 ms, in which the firmware must not stand about, because the users want their answers. 🎭 The stand-in sends the sensors a byte each time it comes round to them. Zephyr's firmware has a second **thread**, a program within the program, which does nothing but ask sensors, and steps aside whenever there is work for a user.

The way to see it is to break the bus. A sensor that has gone wrong can hold on to the wires that all four share, and then nobody is heard:

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --scenario "stuck bus"
```

```text
The bus is well, for three looks.
  In 300 ms spam had 30 runs, the slowest in 0 us.
The board's sensor holds on to the bus.
  In 300 ms spam had 30 runs, the slowest in 0 us.
  error 1: SENSOR CORRECTED, the board's sensor does not answer
  error 2: SENSOR CORRECTED, the engines' sensor does not answer
  error 3: SENSOR CORRECTED, the memory's sensor does not answer
  error 4: SENSOR CORRECTED, the power meter does not answer
It lets go.
The engines' sensor: 25.0 °C.
```

```sh
PYTHONPATH=python uv run python examples/card_too_hot.py --real --scenario "stuck bus"
```

```text
The bus is well, for three looks.
  In 299 ms spam had 29 runs, the slowest in 300 us.
The board's sensor holds on to the bus.
  In 331 ms spam had 32 runs, the slowest in 500 us.
  error 1: SENSOR CORRECTED, the board's sensor does not answer
  error 2: SENSOR CORRECTED, the engines' sensor does not answer
  error 3: SENSOR CORRECTED, the memory's sensor does not answer
  error 4: SENSOR CORRECTED, the power meter does not answer
It lets go.
The engines' sensor: 25.0 °C.
```

These are times on the simulated clock, so they are the same on every machine, however busy it is. Another build of the firmware has others.

| Look at | What you are looking at |
|---|---|
| `The bus is well`, and how long the slowest run took | 🎭 The stand-in is a script, and takes no simulated time to think. The real firmware takes some hundreds of microseconds to notice a run, have an engine do it and answer |
| `The board's sensor holds on to the bus.`, and the slowest run after it | About the same as before. A stuck bus costs a user nothing worth mentioning, and that is what the second thread is for |
| `In … ms` | Three looks, as with a silent sensor, 100 ms apart by the card's own clock, and it takes the real firmware a little longer to be sure. It gives up on a look once it has slept for 30 ms of it, and the script does after a byte that is late by a millisecond |
| Four records | One broken chip, and not one sensor is heard. The card itself is well, and has just said so |
| `The engines' sensor: 25.0 °C.` | All of them are heard again once the one lets go |

⚠️ While no sensor is heard, nobody knows how hot the card is, and it works on all the same. [Whether it should](../models/card-telemetry.md#a-sensor-that-does-not-answer) is a fair thing to argue about.

⚠️ The firmware has to be one that looks at sensors. If you have built none here, the card's programs are fetched the first time, and the ones of a release from before this lab never look: then the example ends in Python's traceback, with `NoTelemetry`. To build them from this checkout ([where images come from](../boot-your-firmware.md#1-get-the-firmware)):

```sh
uv run firmware/build.py rom zephyr      # the boot ROMs and the Zephyr images, the card's among them: a while, the first time
```

With images of your own in another folder, name it: `SOCPUPPET_FIRMWARE_DIR=/where/they/are`, before the command.

## 8. The tests behind all this

```sh
uv run pytest tests/python/test_accelerator_host_telemetry.py -q
uv run pytest tests/python/test_accelerator_telemetry_contract.py -q
uv run pytest tests/python/test_zephyr_reads_a_cards_sensors.py -q
```

- The first is the side of the 🧵 **runtime**, the library on the host that works the card: what it says of the readings, the limits and the errors, and what a user is told.
- The second is what any firmware owes its host about how hot the card is, asked of 🎭 the stand-in and of the real Zephyr firmware.
- The third has Zephyr's own drivers read the sensors, which says that they answer as the real chips do.

What needs the real firmware is skipped, and says so, where that is neither built nor to be fetched.

## 9. Linux has it in files 🐧

On a real machine nobody writes a program to ask a card how hot it is. The card's **driver**, the part of the Linux kernel that works the card, hands the readings to **hwmon** (hardware monitoring), the kernel's one interface for temperatures, fans and power. hwmon makes a file of each number, with the same names for every device, and every tool that watches machines reads those.

⚠️ From here on you need the **guest**: a whole second computer with a Linux of its own, played by QEMU, an open emulator, with the simulated card in one of its slots. It needs an x86-64 Linux machine, and what [setup, step 8](../setup.md#8-vfio-user-optional) builds, in short:

```sh
uv run tools/build_vfio_user.py          # what joins the card to QEMU
uv run cmake --preset vfio-user && uv run cmake --build --preset vfio-user
uv run tools/build_guest.py              # the guest's Linux, and the card's driver: a while, the first time
```

If you built a guest before this lab was written, run the last one again: its kernel needs hwmon, and its driver the card's sensors. The card's firmware is the stand-in, so nothing else.

```sh
PYTHONPATH=python uv run python examples/card_too_hot_linux.py
```

After a few lines of the guest's own as it starts, there is a session as you would type it, `#` at the shell and `>>>` in Python. ⚠️ The lines that start with `simulation>` are not the guest's to run: nobody in a machine can set how hot its card is. The example reads them off the guest's console, and does what they say to the card outside. `do` carries out what is asked of the card, `doubles` is spam's program, and `twenty_one` is 21:

```text
# dmesg -n 1
# cd /sys/class/hwmon/hwmon0 && grep . name temp*_label temp*_input power1_input
name:socpuppet_accel
temp1_label:board
temp2_label:engines
temp3_label:memory
temp1_input:25000
temp2_input:25000
temp3_input:25000
power1_input:0
# cd /sys/class/hwmon/hwmon0 && echo 80000 > temp2_max && cat temp2_max
80000
>>> spam = open_card("/dev/accel/accel0")
>>> handle = do(spam.load(doubles))
simulation> card.sensors.engines.celsius = 79
# cd /sys/class/hwmon/hwmon0 && grep . temp2_input temp2_max_alarm
temp2_input:79000
temp2_max_alarm:0
>>> struct.unpack("<f", do(spam.run(handle, twenty_one, 4)))
(42.0,)
simulation> card.sensors.engines.celsius = 80
# cd /sys/class/hwmon/hwmon0 && grep . temp2_input temp2_max_alarm
temp2_input:80000
temp2_max_alarm:1
>>> struct.unpack("<f", do(spam.run(handle, twenty_one, 4)))
(42.0,)
# dmesg | grep -o "error [0-9].*"
error 1: SENSOR CORRECTED, engines at 80.0 C, its warning limit is 80.0 C
simulation> card.sensors.engines.celsius = 100
>>> struct.unpack("<f", do(spam.run(handle, twenty_one, 4)))
CardTooHot: The accelerator card refused run 4, and did none of it: it is too hot (TOO_HOT). Every program and activation is still there, so run it again once the card has cooled: its telemetry() says how hot it is, and past which limits. But if it works together with programs on other cards, load them all again first, this one too: what each has counted of the others' steps is no longer right.
>>> do(spam.telemetry()).engines.past_critical
True
# cd /sys/class/hwmon/hwmon0 && grep . temp2_crit temp2_crit_hyst temp2_crit_alarm
temp2_crit:100000
temp2_crit_hyst:95000
temp2_crit_alarm:1
simulation> card.sensors.engines.celsius = 95
>>> struct.unpack("<f", do(spam.run(handle, twenty_one, 4)))
(42.0,)
# cd /sys/class/hwmon/hwmon0 && echo 200000 > temp2_max && cat temp2_max
95000
simulation> card.sensors.memory.answers = False
>>> open("/sys/class/hwmon/hwmon0/temp3_input").read()
OSError: [Errno 61] No data available
# dmesg | grep -o "error [0-9].*"
error 1: SENSOR CORRECTED, engines at 80.0 C, its warning limit is 80.0 C
error 2: SENSOR CONTAINED, engines at 100.0 C, its critical limit is 100.0 C
error 3: SENSOR CORRECTED, the memory's sensor does not answer
```

| Look at | What you are looking at |
|---|---|
| `temp1`, `temp2`, `temp3`, `power1` | The card's four sensors, with a `label` that says which is which. ⚠️ hwmon counts from 1, so the engines, the card's sensor number 1, are `temp2` |
| `temp2_input:25000` | The engines' temperature, in thousandths of a degree. `power1_input` is in millionths of a watt, and says 0 because nobody has told 🎭 the power meter anything else. The names and the units are the kernel's |
| `echo 80000 > temp2_max` | Root may set the warning limit, and nobody else. Reading it back says what the card made of it |
| `temp2_max_alarm:1` | The card is past the limit, and that is the card's own word: the driver compares nothing. A program can [sleep until this file changes](../models/card-linux-driver.md#how-hot-the-card-is) |
| `(42.0,)` | spam's runs go on, as in step 3 |
| `error 1: SENSOR CORRECTED, …` | The record of step 3, as a line in the kernel's log |
| `CardTooHot: …` | The same error as in step 4: the card refused, and the driver passed it on |
| `past_critical`, `True` | 🧵 The runtime's `telemetry()`, which reads hwmon's files here. This one is `temp2_crit_alarm`, which says 1 a few lines on |
| `temp2_crit_hyst:95000` | How cool the engines have to be before the card works again. There is no writing this one or `temp2_crit` |
| `95000`, after `echo 200000` | Step 6 again. The write succeeds, so read the file to know what you got |
| `No data available` | The memory's sensor is silent, and reading its file fails. `temp3_fault` would say 1. A tool that took the failure for 0 would draw a very cold card |
| The last `dmesg` | One line for each of the three things that happened, and nothing for what got better |

`dmesg -n 1` keeps the kernel's lines off this console; they are in its log all the same.

It took 2 s on a 24-core Intel desktop, with other work on every core, so take that as a rough figure.

🧵 What runs in the guest is `tools/guest/look_at_a_cards_heat.py`. [The driver's page](../models/card-linux-driver.md#how-hot-the-card-is) has what else it promises, and `tools/guest/watch_a_cards_heat.py` tries each of those, for the tests:

```sh
uv run pytest -n 0 tests/python/test_qemu_guest_watches_a_cards_heat.py -q
```

## Where next

- [The card's telemetry](../models/card-telemetry.md) is the page behind this lab: what is measured, where each limit comes from, and what the firmware and the driver each have to do.
- [When one card of several is too hot](../models/card-telemetry.md#a-model-split-over-several-cards): a model split over four cards stops on all of them, and has to be loaded again.
- 🧪 [A card says what went wrong inside it](card-errors.md) has the other kinds of error, and 🧪 [A workload crashes, and its neighbour does not notice](card-crashes.md) a program that takes its engine down.
