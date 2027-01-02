# The accelerator card's telemetry

✅ **All of this is built.** The card's side is in the Zephyr firmware and in 🎭 its stand-in, a script in the place of the card's CPU: the registers, the sensors on their bus, what the messages say of them, and a firmware that looks at them. 🐧 The kernel's driver reads what it says, and 🧵 the runtime has it from there, or from the card's registers where it works them itself. 🧪 [A lab](../labs/card-telemetry.md) warms a card up and breaks its sensors. [How it is cut up](#how-it-is-cut-up) has each piece. This page is the contract for an [accelerator card](accelerator-card.md) that says how hot it is and how much power it draws, written before the rest of the code so that it can be argued with: what is measured, how the host reads it, what a limit is and what the card does past one, and what the card's firmware and the host's driver each have to do. Where there was a choice, the page says what it recommends and what it turned down. [The questions for the maintainer](#questions-for-the-maintainer) are at the end.

## What it stands for

**Telemetry** is what a machine measures about itself and sends to whoever looks after it. A card in a data centre turns some hundreds of watts into heat in a slot where the air may be bad, and nobody is there to touch it. So it has **sensors**, small parts that measure a temperature or a power, and software far away draws the graphs, sends the alarms and moves the work elsewhere. That software is what a card with telemetry lets you try, and here you can have a card overheat with no smell of burning.

🎓 On a real card three things are kept apart, and so they are here. The sensors measure. The card's own firmware looks at them all the time, since it has to save the card whether or not a host is awake. The host's driver only passes the readings on, in Linux through **hwmon**, the kernel's one interface for temperatures, fans and power, which every monitoring tool can read. The words and numbers on this page are socpuppet's own, and the card claims to be compatible with nobody's.

## The words

- A **reading** is a number a sensor gave: thousandths of a degree Celsius, or thousandths of a watt (milliwatts).
- A **look** is the firmware reading every sensor once. It has one ten times a second.
- The **warning limit** is where somebody should be told. The host can set it.
- The **critical limit** is where the card stops working to save itself. It is the card's own, and nobody can move it.
- The **hysteresis** is how far a reading has to fall below a limit before it counts as back. Without it, a card that sits right at a limit would cross it at every look.

```mermaid
flowchart LR
    python["🧵 Python sets<br/>how hot it is"]
    subgraph card["the card"]
        sensors["🎭 the sensors,<br/>on an I2C bus"]
        fw["the firmware:<br/>a look, ten times a second"]
        page["the telemetry page:<br/>readings, limits, states"]
        ring["the frontend's<br/>errors"]
    end
    subgraph host["the host"]
        driver["the driver"]
        files["hwmon's files<br/>temp1_input, …"]
        log["the kernel's log"]
    end
    python --> sensors --> fw --> page --> driver --> files
    fw -- "past a limit" --> ring -- "an interrupt" --> driver --> log
    files -. "a new warning limit" .-> driver -.-> page -.-> fw
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class sensors standin
    class page memory
```

How to read it: from left to right. The way through the green telemetry page is an ordinary day: a number goes from a sensor to a file, and nobody has to be asked for it. The way through the frontend's errors is a bad day: a limit is crossed, and that is [an error like any other](card-errors.md), with a record, an interrupt and a line in the log. The dotted arrows go the other way, and are the only thing the host has a say in.

## What is measured

| Number | Sensor | What it measures | Warning limit, unless the host sets it | Critical limit |
|---|---|---|---|---|
| 0 | `BOARD` | The temperature of the circuit board: the air the card gets, more or less | 70 °C | 85 °C |
| 1 | `ENGINES` | The temperature of the chip, where its engines are | 90 °C | 100 °C |
| 2 | `MEMORY` | The temperature of the memory chips | 85 °C | 95 °C |
| 3 | `POWER` | The power the whole card draws | 75 W | none |

- **One temperature for all the engines**, and not one for each. An engine cannot be cooled or slowed alone here, so sixteen readings would be sixteen ways to say one thing. There is room for eight sensors, so more can come. *Turned down*: one for each engine; and none but the board's, which on a real card can be cool while the memory cooks.
- **The numbers are ours**, picked to be believable and not taken from any card.
- **A temperature is a slow thing.** Real ones move by a few degrees a second, so ten looks a second miss nothing. Power moves in microseconds. A real power meter averages it, and a reading here stands for that average.

### What does the measuring

The card has an **I2C** bus, the two wires on which boards have their small slow chips, and a sensor is a chip on it. The [controller](i2c-controller.md) was in the build already. ✅ 🎭 The sensors are stand-ins written in 🧵 Python, [a temperature sensor and a power meter](i2c-controller.md#python-on-the-bus), and each has a number that you set:

```text
board.card.sensors.engines.celsius = 96.0       # 🧵 and now it is hot
board.card.sensors.power.watts = 80.0
board.card.sensors.memory.answers = False       # its solder joint has cracked
```

What was looked for, before proposing to write anything:

| Where | What there is |
|---|---|
| The build's own projects: SCC, VPV-Peripherals, DBT-RISE | No sensor and no power meter |
| QEMU, which QBox brings along | Models of a few temperature sensors and power controllers (`hw/sensor`), written against QEMU's own device framework and under the GPL. The default wheel takes no GPL code |
| Renode, an open emulator | Many sensors, the TMP108 for temperature and the INA228 for power among them, under the MIT licence, in C# against its own framework. They show what such a model needs: a few registers, and a number set from outside |
| RISC-V VP, an open SystemC platform | A "simple sensor" that makes up data to show interrupts with |
| Zephyr, which the card's firmware is built on | **Drivers**, under Apache-2.0, for the chips themselves: `lm75` for a temperature sensor that several makers have sold for decades, and `ina2xx` for a family of power meters |

So the controller, the bus and the drivers are all borrowed. What was left to write is two small Python classes that answer as such chips do, from their public datasheets, as `socpuppet.i2c.Ram` answers as a memory chip does. A sensor that does not answer came for free: the bus has a word for that.

A card described with `telemetry=True` has them, and Zephyr's `lm75` and `ina2xx` drivers [read them there](../../tests/python/test_zephyr_reads_a_cards_sensors.py).

*Turned down*, and worth a second opinion: **a register block of our own**, like the [memory error log](memory-error-log.md), with a word for each sensor. It is less to build, it is quick to read, and a real chip has its own temperature in a register. But it would need a driver of ours in Zephyr, and it would teach nobody anything about sensors.

⚠️ **What the bus costs.** One reading is five bytes on the wire, 0.45 ms at the 100 kHz the controller is set to, so a look at four sensors takes 1.8 ms. Zephyr's driver for the controller spends that time in a loop that asks "done yet?", with no limit on how often. So [the firmware must not wait for it](#what-the-firmware-has-to-do).

## How the host reads it

**In registers, with no request.** The host finds a second page of the [frontend](accelerator-frontend.md)'s registers in the card's BAR0, the window through which it reaches the card: the **telemetry page**. The firmware writes each reading there as it takes it, and the host reads it whenever it likes.

Why not a request on the control channel, which would need no new hardware?

- **The driver does not always have that channel.** On a card with no data channels, the program that has the card open has the control channel, and the driver could ask nothing for as long as it runs.
- **A request waits its turn.** A big `LOAD` holds up every answer, and a tool that reads thirty cards once a second should not wait for one.
- **A dead card answers nothing**, and that is when one most wants to know how hot it was. A register still has the last reading, until the reset.

*Turned down* for those reasons: a request, `TELEMETRY`; and both ways at once, which is two things to keep true. What the registers cost is that second page, since the frontend's 4 KiB are full, and that a reading can be as old as the last look.

**Who may read.** Whoever has the card's registers: the driver, or 🧵 the runtime where it works the card itself. A user of a data channel has no registers but that channel's. Under Linux the driver gives the readings to everybody, in files.

### The new registers

✅ They are built, and [the frontend's page](accelerator-frontend.md#the-telemetry-pages-registers) has the table of them, with where each is. The host finds the page as it finds a [forwarder](scale-up-forwarder.md): one register, `TELEMETRY`, says where it is, or that there is none.

- **For the whole card**: `LOOKS`, how many looks the firmware has had since the reset, so that one that stands still is a firmware that does; and `LOOK_EVERY`, how many milliseconds there are between two.
- **For each of eight sensors**: what it measures (`KIND`), how it is (`STATE`), the last reading (`READING`), and its limits: the one the host wants (`WARNING_ASKED`), the one in force (`WARNING`), the highest it can be set to (`WARNING_HIGHEST`), the critical one (`CRITICAL`), and how far below a limit is back (`HYSTERESIS`). A `STATE` has a bit for each of `VALID`, there is a reading; `WARNING` and `CRITICAL`, it is past that limit; and `FAULT`, the sensor does not answer.
- **For the errors whose source is [`SENSOR`](#past-the-warning-limit)**: `SENSOR_ERRORS`, how many there have been of each severity. The frontend counts them as the firmware reports them, and neither side writes them.

The host writes `WARNING_ASKED` and reads the rest. The card's CPU has the same page on its own side of the frontend, straight after its other registers, where it writes what the host only reads; `CONTROL.TELEMETRY` tells it whether there is one. The frontend keeps the words and understands only one: a write of `WARNING_ASKED` interrupts the card's CPU, by a bit of the same name in its `STATUS`, so that a new limit does not wait for the next look. A reset of the card clears the page, and disabling the card does not. After a `FATAL` it stays as it was, since the frontend drops what a dead card's CPU writes.

*Turned down*: a bit in `STATUS` beside `ERRORS`. `TELEMETRY` says the same, and where to look as well.

### The new words in the messages

✅ They are in `regs/`. None changes a message's size. Their numbers follow on from those of [the card's crashes](card-crashes.md#the-new-words-and-numbers), which are in the same registers and messages.

| Where | Name | Value |
|---|---|---|
| A response's `STATUS` | `TOO_HOT` | 19: the card is past a critical limit, and does no runs |
| Its `DETAIL` | `NOT_STARTED` | of a `TOO_HOT`, as of a `CRASHED`: the request was refused, and nothing of it was done |
| An error's source | `SENSOR` | 5 |
| An [error's record](card-errors.md#what-a-record-says) | `WHERE` | for a `SENSOR`, the sensor's number |
| | `READING` | for a `SENSOR`, the word at `0x1C`: what it said, or `0x80000000` if it said nothing. For an `ENGINE` the same word is [`DUMP`](card-crashes.md#what-the-card-says). |
| The identity's `INTERFACE_VERSION` | ✅ `NINTH` | 9. It says as well that the firmware does all that `EIGHTH` does. The Zephyr firmware says it, and so does 🎭 its stand-in |

`NINTH` says that the firmware knows these words, and it says so on every card. Whether the card has sensors is for `TELEMETRY` to say. Firmware from before leaves every `KIND` at `NONE` and the host sees no sensors, which is the truth: nobody is looking at them.

💡 A card with telemetry always [reports its errors](card-errors.md) too. Asking for `telemetry=True` without `errors=True` is refused with a sentence that says so. *Turned down*: letting one go without the other, for a fourth kind of card to test everything on and no use for it.

## Limits

- **The host can set the warning limit of each sensor**, by writing `WARNING_ASKED`. It is the host's, because how early to worry depends on the room the machine is in.
- **The critical limits are the card's**, fixed in its firmware. Software on the host that has gone wrong must not be able to let the card burn.
- **A limit that makes no sense becomes the nearest one that does.** The highest is a hysteresis below the critical limit, so that a warning always comes first, and for power it is what the card is built for, 100 W. The lowest is 1 °C or 1 W. This is what hwmon asks of a driver for a limit like this. *Turned down*: refusing it, which a register has no way to say.
- **Whoever works the card's registers brings a limit into range first, and the card does so again.** The 🧵 runtime does it where it works the registers itself, and 🐧 the kernel's driver does it under Linux, where the runtime only writes hwmon's file. Each takes the highest from the card, in `WARNING_HIGHEST`. Then it writes `WARNING_ASKED`, and waits until `WARNING` says the same, which it never would for a limit that the card then changed. The card's firmware relies on neither, since any program with the registers can write anything there, and puts in `WARNING` the nearest limit that makes sense.
- **The limit that is read back is the card's word**: `WARNING`, which only the card writes. It is what `card.telemetry()` and `temp2_max` say, and `card.set_warning()` returns a limit once `WARNING` has it. ⚠️ While the card is down `WARNING` is 0, and `temp2_max` is then the driver's word for the limit that there will be.
- **A reset forgets them**, as it forgets everything the host has set, and the card is back at its own. Whoever set them sets them again: the driver, or the runtime. *Turned down*: keeping them through a reset. Then a card could come up with a limit from a host that is long gone.
- **The hysteresis is the card's**: 5 °C for a temperature, and 5 W for the power.

⚠️ **A limit on power is a warning and not a cap.** A power cap is a promise that the card will not draw more, and a real card keeps it by running slower. Work takes no simulated time on this card, so there is nothing to slow down. Linux is strict about the difference: its `power1_cap` file may be there only if the hardware enforces the cap. So this card has a highest power, `power1_max`, and says when it is passed.

*Turned down*: holding runs back while the card draws too much. The power here is what Python says it is, and does not fall when runs stop, so they might wait for ever. A gentler form, one run at a time, can lock up two models that are split over the same two cards: each card may pick a different one to go first, and each waits for its other half.

## What the card does past a limit

A reading has crossed a limit once it has reached it, and is back once it has fallen below the limit by the hysteresis.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Well
    Well --> Warm: reaches the warning limit<br/>a CORRECTED error
    Warm --> Well: 5 °C below it
    Warm --> TooHot: reaches the critical limit<br/>a CONTAINED error
    TooHot --> Warm: 5 °C below it
    Warm: Warm<br/>works as ever
    TooHot: Too hot<br/>no runs
```

How to read it: the life of one temperature. Going right, each arrow is one error with one record. Going left is quiet: only the sensor's `STATE` changes. A card that jumps from well to too hot between two looks has both errors.

### Past the warning limit

**The card goes on as before, and says so once**: an error whose source is `SENSOR` and whose severity is `CORRECTED`.

- **`SENSOR` is a new source.** The four there are name the part an error arose in, and none of them is right: a hot chip is not a fault of its engine's, nor of its firmware's. *Turned down*: two new sources, `THERMAL` and `POWER`. The record says which sensor, so the source need not. ⚠️ The [counts in the frontend's first page](card-errors.md#from-the-card-to-the-hosts-log) have no room for a fifth source, which is why this one's are in the telemetry page.
- **`CORRECTED` answers the question the severities are for**: who has to stop? Nobody. It is not quite the word, since nothing has been put right. *Turned down*: a fourth severity, which every driver and tool would have to learn for one case.
- **One record for each crossing.** *Turned down*: one at each look, ten a second for as long as the card is warm; and one more when it is back, which would count good news as an error.

💡 **What keeps this from being a storm** is the hysteresis. A card that sits at the limit has crossed it once. A sensor that has gone mad, and jumps across at every other look, makes five records a second, and the driver's [rate limit](card-linux-driver.md#the-cards-errors) sees to those.

### Past a critical limit

**The card stops its runs and takes no more until it has cooled.** Programs and activations stay in its memory, and everything but an `EXECUTE` is answered as ever.

- **Runs under way are stopped**, as an `ABORT` stops them, and end with `TOO_HOT`. `DETAIL` is the step they had got to. An engine that does not stop [has crashed](card-crashes.md), and its run ends with `CRASHED` instead: to cool would not mend it.
- **An `EXECUTE` that comes meanwhile is refused** with `TOO_HOT`, before anything of it is done: its `DETAIL` is `NOT_STARTED`. One that could not run on a cool card either, because its handle is wrong, say, is refused for that: waiting would not help it.
- **It is one `CONTAINED` error with one record**, before any of those answers. As with [a link that goes down](card-engines.md#when-something-goes-wrong), if it stopped several runs the record names that of the lowest-numbered engine's, and if it stopped none, the record names no run. The refusals after it are not errors of their own.
- **It takes runs again once every temperature is back** below its critical limit by the hysteresis. The user sends the run again, and nothing has to be loaded again, unless [the program works with other cards'](#a-model-split-over-several-cards).

🎓 A real card has more steps than this. It first runs slower, which is called throttling, then a lot slower, and in the end it switches itself off, and only taking its power away and giving it back brings it round. Here time does not pass for arithmetic, so slower would look like nothing at all, and stopping is the first step that software can see.

*Turned down*:

- **Dying with `FATAL`.** The driver would do what it does for every dead card: reset it at once and boot it again. A reset does not cool anything. The card would come up as hot as before, die twice more, and be left down with every user's programs gone, when all it needed was a minute's rest.
- **Holding runs back instead of refusing them.** The user would see a run that takes very long, and could not tell why.

#### A model split over several cards

⚠️ **It stops everywhere.** The other cards' runs wait for this one's, which will not come. Their host stops them, as it does when any card of a group fails.

**Load every card's program again before the group runs again**, the hot card's and the others', as [after an abort](accelerator-card.md#when-a-run-is-stopped). The others had begun, and had sent each other their parts of the work, before their host heard that the hot card does nothing. Each has counted a part that it never took. If the programs are run again as they are, one takes that for the part of a card that is late: four cards that were to add up 2222 did so, and one answered 1222, with no error to say so.

### A sensor that does not answer

It is an error, `SENSOR` and `CORRECTED`, once, with no reading. Its line in a log names the chip and not what it measures, `the power meter does not answer`: the meter's label is `card`, and a card that does not answer is another matter. `STATE` has `FAULT` and not `VALID`, its limits count as not crossed, and the card goes on. Once it answers again, `FAULT` clears and nothing is said, unless it has been silent since the firmware started. *Turned down*: stopping the card, as if a silent sensor were a hot one. That is safer for silicon and there is none here, and one bad joint would take a healthy card out of service. It is a fair thing to argue about.

**A sensor that is silent when the firmware starts stays at `FAULT` until the card is reset**, even if it answers later. 🎓 A driver sets its chip up once, as it starts: it writes the power meter's calibration then, and a meter without one reads 0 W. A chip that was not there to be set up may come back and answer, and what it says cannot be believed. The reset starts the firmware again, and with it the drivers.

## What the firmware has to do

✅ Both firmwares, the Zephyr one and 🎭 its stand-in, do this, and are held to it by one suite of tests, `tests/python/test_accelerator_telemetry_contract.py`, as they are to the errors.

1. **Say it can**: `INTERFACE_VERSION` is `NINTH`. On a card whose frontend has no telemetry page, touch neither the page nor the bus.
2. **Fill the page in before it says it is ready**: `LOOK_EVERY`, and each sensor's `KIND` and its limits, `WARNING` last, with `VALID` clear until there is a reading. All of it comes before the first look is counted, so before `LOOKS` leaves 0. A reset clears the page, and a host tells by either that the firmware has started: a sensor whose `WARNING` is not 0 has its `KIND` and its other limits too, and once `LOOKS` is not 0 every sensor has. 🐧 A program in Linux sees neither, and goes by `update_interval`, which is `LOOK_EVERY`.
3. **Look at every sensor ten times a second**, whether or not runs are under way and whether or not a host has enabled the card.
4. **Never wait for the bus.** The one loop that answers requests, stops runs and feeds the [watchdog](watchdog.md) takes the readings that are there and goes on. Zephyr's firmware has them fetched by a thread of its own, of lower priority than the loop, so the loop interrupts it and not the other way round. The stand-in, a single script, sends one byte each time round, and takes the bus to be stuck if a byte is not over in a millisecond: every sensor it has yet to ask in that look has missed it. Zephyr's loop gives a look up once it has slept for 30 ms of it. Only the loop's sleep counts, because that is all the time that the other thread gets. So a sensor is not taken to be silent because the loop was busy: a `LOAD` of a big program can hold it up for longer than a look takes. 💡 A host that always has another request waiting would leave the other thread no time at all. So once a look has gone on for 10 ms, the loop sleeps each time round until it is over: for a tenth of the time that it was at work since it last slept, but at least a tick of the kernel's, 100 µs, and at most 10 ms. Nothing that the host does ends that sleep.
5. **Give up on a sensor after three looks without an answer.** It then has a `FAULT`. Until then it keeps its last reading. A look that hears nothing from anybody is a look all the same, and `LOOKS` counts it. ⚠️ So has every sensor on the bus, if the bus itself is stuck. One that did not answer in the first look keeps its `FAULT` [until the card is reset](#a-sensor-that-does-not-answer), and one that answered then and fell silent later has a reading again as soon as it answers.
6. **In each look, and in this order**: write `READING`, then `STATE`, then report what was crossed, then stop the runs if a critical limit was, and last add one to `LOOKS`. So a host that has heard of an error finds the page saying the same.
7. **Take a new `WARNING_ASKED` at its interrupt**: work out the nearest limit that makes sense, write it to `WARNING`, and compare the last reading with it at once. A reading that is past the new limit and was not past the old one has crossed it, and is reported. One that was past the old limit and is below the new is back only if it is below by the hysteresis.
8. **Look before the first run.** A card that is reset while it is too hot must not start work because it has not looked yet: an `EXECUTE` that comes before the first look is over waits for it. If its host stops it meanwhile, it ends with `ABORTED` as ever.

💡 The watchdog is fed by the loop, as before, and knows nothing of sensors. A stuck bus is a `FAULT` and no hang.

⚠️ **While the firmware is at one request, it does not look.** A `LOAD` that has it clear 16 MB is 0.6 s with no look, in which the card may get as hot as it likes. The loop is the only one that decides, and it is busy. With several such requests in a row it looks between two of them.

⚠️ Two things about Zephyr's drivers, and what the firmware does about them:

- **They would touch the bus before the firmware can ask.** The board's devicetree has the bus and the sensors, because one image runs on every card, and a Zephyr driver sets its chip up before `main`. On a card with no sensors nothing is there to be set up. Zephyr's `zephyr,deferred-init` property leaves it until the firmware calls `device_init`, which it does once it has read `CONTROL.TELEMETRY`. The property is in the firmware's own overlay, a file that adds to the board's devicetree, so that other programs for the board find the sensors ready.
- **A chip that is silent as its driver sets it up stays lost.** Zephyr marks a device as initialized whether or not that worked, and refuses to do it a second time. So a sensor that answers later is not seen by its driver, and a power meter that lost its calibration, which the driver writes only then, reads 0 W. So the firmware notices which drivers could not set their chips up, and believes nothing that those sensors say later: they [stay at `FAULT` until the card is reset](#a-sensor-that-does-not-answer).

## What the kernel's driver has to do

✅ It does, and [the driver's page](card-linux-driver.md#how-hot-the-card-is) shows how it looks. The driver registers the card with hwmon, and hwmon makes the files, in `/sys/class/hwmon/hwmon0` or whichever number is free. They have the kernel's own names and units, so `sensors`, the command most Linux systems have for this, shows the card without having heard of it.

| File | What it is | Where it comes from |
|---|---|---|
| `name` | `socpuppet_accel` | the driver |
| `temp1_label`, `temp2_label`, `temp3_label` | `board`, `engines`, `memory` | the sensor's number |
| `temp1_input` | the temperature, in thousandths of a degree | `READING` |
| `temp1_max` | the warning limit, which root may write | `WARNING` |
| `temp1_max_hyst` | the temperature at which it is back, which is what hwmon wants here and not the distance | `WARNING` less `HYSTERESIS` |
| `temp1_crit`, `temp1_crit_hyst` | the critical limit, read only, and where that is back | `CRITICAL`, `HYSTERESIS` |
| `temp1_max_alarm`, `temp1_crit_alarm` | 1 while the reading is past the limit | `STATE` |
| `temp1_fault` | 1 while the sensor does not answer. Then `temp1_input` fails with `ENODATA`, and the alarms are 0 | `STATE` |
| `power1_label` | `card` | |
| `power1_input` | the power, in millionths of a watt | `READING` times 1000 |
| `power1_max`, `power1_max_alarm` | the warning limit, which root may write, and whether it is passed | as above |
| `update_interval` | 100, in milliseconds, read only | `LOOK_EVERY` |

⚠️ hwmon counts from 1 and the card from 0, so `temp1` is sensor 0.

- **Reading a file reads the card's registers**, and the driver keeps no copy of a reading. It reads the sensor's `STATE` before the `READING` and after it, so that a reset in between is no reading and not 0. A reading is at most as old as the last look, a tenth of a second. *Turned down*: a value the driver keeps and refreshes, which is what a driver needs when each reading is a request or a slow bus. Here the firmware's look is that already.
- **The driver compares nothing itself.** The alarms are the card's word, as hwmon's rules ask. A comparison in the driver would miss what happens between two reads.
- **Writing a limit** has the driver bring it into range, write `WARNING_ASKED` and wait until `WARNING` says the same, which takes an interrupt and a few instructions of the card's CPU. So a limit read back is the one that is in force. If the card does not take it in a second, the write fails with `ETIMEDOUT`.
- **While the card is down or being booted**, a reading fails with `ENODATA`, "no data available", and so do the alarms and `temp1_fault`. It never says 0, which is a temperature. The limits can still be read and written: the driver says what it will set, or the card's own if nobody has asked for another.
- **After every reset, the driver sets the limits again**: its own, a user's, or the one that mends a dead card. It writes each `WARNING_ASKED` straight after the reset, before the card's firmware is up, so no run starts without them. After somebody else's reset, which nobody tells it of, it does so before it next enables the card. They last as long as the driver has the card, and no longer.
- **An error whose source is `SENSOR`** is a line in the log like the others, and the driver tells hwmon, which wakes any program that is waiting on that alarm's file (`hwmon_notify_event`). A sensor that falls silent is news of its `temp1_fault`. When a reading is back nobody is told: a program that waits for that has to look. The counts are three more files in `errors/` and three in `errors_total/`: `sensor_corrected`, `sensor_contained`, `sensor_fatal`.

```text
socpuppet_accel 0000:00:04.0: error 1: SENSOR CORRECTED, engines at 91.5 C, its warning limit is 90.0 C
socpuppet_accel 0000:00:04.0: error 2: SENSOR CONTAINED, engines at 100.0 C, its critical limit is 100.0 C, hit channel 1, failed request 7 on engine 0
socpuppet_accel 0000:00:04.0: error 3: SENSOR CORRECTED, the memory's sensor does not answer
```

- **Which cards hwmon hears of.** The driver waits until `LOOKS` is not 0, which says that the firmware has looked, and takes each sensor whose `KIND` is the one in [the table](#what-is-measured). It looks for five seconds after it has taken the card over, and again after each reset of its own. On a card with data channels it then enables the control channel too, and with it [the event ring](card-errors.md#the-event-ring), for a card can get hot with nobody using it, and a program that waits for an alarm is to be woken all the same. Firmware that speaks less than `NINTH` never looks, so its card has no files, as a card with no telemetry page has none. *Turned down*: asking the card for its `INTERFACE_VERSION`. It takes a request on the control channel, which is not always the driver's, and the card would have to be enabled for it when nobody uses it.

🎓 hwmon can also make each temperature a **thermal zone**, the kernel's own way to turn fans up or slow a processor down by it. This driver does not ask for that: the card saves itself, and the host has no fan of the card's to turn.

## 🧵 From Python

```text
board = accelerator(host=host, firmware=..., errors=True, telemetry=True)
board.card.sensors.engines.celsius = 91.5             # 🎭 what the sensor will say

now = yield from card.telemetry()                     # an sp.CardTelemetry; sp.NoTelemetry if it has none
now.engines.celsius                                   # 91.5, or None if there is no reading
now.engines.silent                                    # False: the sensor answers
now.engines.past_warning                              # True
now.engines.warning, now.engines.critical             # 90.0, 100.0
now.power.watts                                       # 41.0

in_force = yield from card.set_warning("engines", 80.0)   # what the card made of it: 80.0

try:
    output = yield from card.run(handle, x, 4)
except sp.CardTooHot:                                 # an sp.AcceleratorError
    ...                                               # wait, and run it again
```

`examples/card_too_hot.py` has a card warm up and cool again, and gives it the same small job each time. 🧪 [The card telemetry lab](../labs/card-telemetry.md) walks through it, and through what else it can do:

```bash
uv run python examples/card_too_hot.py
```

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

How to read it: at 82 °C the card only says so, and the job is done. At 100 °C it does none of it. At 96 °C it still does not, though that is below the limit: 5 °C below is where it is back.

- ✅ **`card.telemetry()`** is for whoever has the card, and no channel has it. It reads registers and sends the card nothing, so a card that is too busy to answer says how hot it is all the same. `now.board`, `now.engines` and `now.memory` are each an `sp.CardTemperature` and `now.power` is an `sp.CardPower`, with every number in degrees or watts; `now.looks` is how many looks the card has had since it was reset. Whether a reading is past a limit is the card's word, which the hysteresis is part of.
- **`sp.NoTelemetry`** says why there is nothing to read: the card has no sensors, its firmware is from before there was telemetry, it was reset and nobody has brought it up yet, or, under Linux, hwmon has no files of it yet. 💡 Where there is no reading, the page has a 0. The runtime looks at `STATE` both before and after it reads one, so that neither a reset nor the card's first look in between makes that 0 a temperature.
- ✅ **`card.errors()`** has the errors, with a fifth source: `counts.sensor.corrected`. A record prints as the driver's line does. The limit in it is the one in force when the record was read, since the record itself has none.
- ✅ **`card.set_warning(sensor, limit)`** returns once the limit is in force. A limit that makes no sense becomes the nearest one that does, and that is what it returns. To have the card's own back, ask for what `telemetry()` said before.
- ✅ **The runtime does the driver's part** where it works the card's registers itself. Whoever reset the card, and whatever it died of, the runtime writes the limits again before it enables it, so no run starts without them. It writes one for every sensor: of one that it was not asked to change it asks for the card's own, since a program that was there before and was killed may have left a limit behind. They last as long as the program has the card.
- ✅ **Under Linux** `card.telemetry()` reads [hwmon's files](#what-the-kernels-driver-has-to-do), so it works for any user. `card.set_warning()` writes them, which takes root: without, it raises `PermissionError` and says so. ⚠️ The limit is then the driver's, which sets it again after each reset for as long as it has the card, and so it outlives the program that asked.
- **What hwmon has no file for is `None` there**: `now.looks`, each `highest_warning`, and `now.power.hysteresis`. So whether the firmware still looks cannot be told from here. The highest limit is what comes back when you ask for a higher one. *Turned down*: reading them from the card's registers beside the driver, which takes root, and files of the driver's own for them, which no monitoring tool would know.
- ✅ **`sp.CardTooHot`** has `was_refused`, for a run that the card did nothing of, and `step`, where one that was under way was stopped.
- **The runtime does not run a job again by itself** once the card has cooled. How long to wait is the user's to say.

## What it leaves out

- **Heat.** There is no thermal model: the card is as hot as Python says, and work neither warms it nor cools it by stopping. A program can set the sensors by what the engines do, and that would be an example and not a part of the card.
- **Slowing down**, and with it a power cap that is kept. Both want a card on which work takes time.
- **Switching itself off.** Past a third, still higher limit a real card cuts its own power. A card here can only refuse to work.
- **Fans.** Cards for data centres often have none, and the server blows the air. Nobody here turns one up.
- **Voltages, currents, clocks and energy.** hwmon has files for most of them, and each would be one more sensor of the same kind.
- **Who used how much.** The power is the whole card's, and no user is told a share.
- **The way round the host.** On a real server a small management computer on the main board reads the card's temperature over wires of its own, even with the host switched off. Here the only way in is PCIe.

🚧 Two corners are open yet, in how a hot card's errors say whose work it was:

- **A run that its engine has just finished.** If a critical limit is crossed after an engine is done and before the firmware has looked, nobody has settled whether that run was stopped or had ended.
- **A run whose crash is still being told.** A sensor's record could name a run that [a crash](card-crashes.md) had ended already, if the card gets too hot while the firmware is still writing that crash down.

## How it is cut up

Each piece builds and is tested without the next.

| | What | What its tests can say |
|---|---|---|
| 1 | **The contract, the words and the hardware**: this page agreed; ✅ the registers in `regs/`, the frontend's second page, the bus with 🎭 its two kinds of sensor on the card, for `telemetry=True`, and the [new words in the messages](#the-new-words-in-the-messages) | What each side may read and write in the page, that a reset clears it and a death does not; and that Zephyr's own `lm75` and `ina2xx` drivers read the sensors, which says that they answer as such chips do |
| 2 | ✅ **The stand-in**, and the suite both firmwares are held to | Every sentence of [what the firmware has to do](#what-the-firmware-has-to-do): crossings, the hysteresis, a sensor that is silent, a stuck bus, a limit out of range, runs stopped and refused |
| 3 | ✅ **The runtime** | `card.telemetry()`, `card.set_warning()`, `sp.CardTooHot`, limits that come back after a reset, a model on four cards when one is too hot; and in the QEMU guest the first three again, by hwmon's files |
| 4 | ✅ **The Zephyr firmware** | The same suite again; that a load, a run and an abort take no longer while the bus is stuck; and that neither a card with a request always waiting nor one that is long at a single request takes a sensor to be silent |
| 5 | ✅ **The kernel's driver** | In the QEMU guest: each file, a limit written and read back, `ENODATA` while the card is down, limits set again after a death, the log's lines, an alarm that wakes a program |
| 6 | ✅ 🧪 **[The lab](../labs/card-telemetry.md)** | A card warmed up a degree at a time under a user's runs, on stand-ins and then with 🐧 Linux's `hwmon` files beside it |

It needs [the card's errors](card-errors.md) and [the card's engines](card-engines.md), and its words and numbers follow on from those of [the card's crashes](card-crashes.md). All three are in.

## Questions for the maintainer

Until they are answered, what gets built is what the page recommends.

1. **Sensors on an I2C bus, or a register block of our own?** The page recommends the bus: the controller and Zephyr's drivers are there to be borrowed, and only two small Python classes are ours. What the borrowed parts lack is a limit on how long Zephyr's driver waits, and speed. A block of our own is less work and closer to a chip's own temperature sensor.
2. **Too hot: stop and refuse, or die?** The page recommends `TOO_HOT`, with programs kept. Dying with `FATAL` would try the reset and the boot again, which M73's tests do already.
3. **Is a power limit that only warns enough for this milestone?** The roadmap's row says "its limits set". A cap that is kept has to wait for work that takes time, and `power1_cap` with it.
4. **Should a silent sensor stop the card?** The page says no.
5. **Is a second page of registers in the frontend all right?** The first is full. It moves a grid card's forwarder further up BAR0, which software finds by a register and so does not notice.
6. **Is a third limit wanted**, past which the card is dead until its power is taken away? There is no way to do that to a card here yet, and the machine's software would have to learn it.

## Where this comes from

- [hwmon's interface](https://docs.kernel.org/hwmon/sysfs-interface.html), and [the kernel's list of its files](https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-hwmon), have the names, the units, who may write, that a limit out of range is brought into it, that a driver compares nothing itself, and when a `cap` file may be there.
- [hwmon's interface for drivers](https://docs.kernel.org/hwmon/hwmon-kernel-api.html) has how a driver registers and how it says that an alarm has changed.
- That a card slows down first and shuts itself down later, and that its power limit has a lowest and a highest, is what the public manuals of data-centre cards say, [nvidia-smi's](https://docs.nvidia.com/deploy/nvidia-smi/index.html) for one. Nothing of any vendor's is copied.
