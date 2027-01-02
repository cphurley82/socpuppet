# The accelerator card's firmware 🧦

A Zephyr application for the board `socpuppet_accelerator`: what runs on the RISC-V core that controls socpuppet's accelerator card. The card's hardware keeps the heads and tails of the host's two rings, copies data and does the arithmetic, and this decides everything else: what each request means, where in the card's memory each program goes, and whether a program is one the card can run.

| File | What is in it |
|---|---|
| `src/main.c` | A word to the host that the firmware runs, and the loop: wait for the frontend to say which of the card's [channels](../../docs/models/accelerator-frontend.md#channels) (a pair of rings each, for one user of the card) has something to say, see to a disable or an enable, look at the runs that are under way, take one request from each channel that has one, in turn, and put its response in that channel's other ring. |
| `src/programs.c` | The requests: IDENTIFY, LOAD, UNLOAD and ASSIGN_ID, and the programs the card holds, each of which belongs to the channel it was loaded by. |
| `src/runs.c` | Who has each of the card's [tensor engines](../../docs/models/card-engines.md): the activations, which ACTIVATE and DEACTIVATE make and end, and the runs. Finding an EXECUTE its engine and starting it, looking at how the run goes, having it stopped if there is a reason to, and what to answer. And what becomes of a run, its activation and its engine [when the engine crashes](../../docs/models/card-crashes.md). |
| `src/crashes.c` | How an engine has crashed: two looks at its sign of life, and the time in between. And having it work again: its reset, the question whether it is well, and giving up after three tries. |
| `src/crash_dump.c` | The crash dump: what goes in it, and copying that into the host's memory a piece at a time. |
| `src/sensors.c` | How hot the card is and how much power it draws, on one that has [sensors](../../docs/models/card-telemetry.md): the thread that asks them, what goes in the telemetry page, the limits, and whether the card is too hot to run anything. |
| `app.overlay` | What this firmware adds to the board's devicetree: the sensors and their bus are left alone until `src/sensors.c` starts them. |
| `src/errors.c` | What goes wrong inside the card, on one that [reports its errors](../../docs/models/card-errors.md): sorting what the memory's log and the scale-up link say, counting each error, putting a record of it in the host's event ring, and the end of the card when it cannot go on, a crash of this firmware included. |
| `src/watchdog.c` | The watchdog, which ends the card if this firmware hangs: starting it, feeding it, and leaving it be. |
| `src/card.h` | The card's hardware as the firmware reaches it, and the parts of the firmware as they call each other. |

It reaches the hardware through five drivers in socpuppet's Zephyr module, whose headers are in `<socpuppet/drivers/>`: the frontend, the tensor engine, the scale-up port and the log of the memory's errors (`python/socpuppet/zephyr_module/drivers/accelerator/`), and the SSD's DMA engine. The watchdog, the I2C bus and the sensors on it have Zephyr's own.

💡 One image runs on every card. The board's devicetree is the biggest card's. It has the memory's error log, which only a card that reports its errors has, the sensors and their bus, which only a card with telemetry has, and sixteen tensor engines. So the firmware asks the frontend first, and leaves alone what this card has not got.

💡 There is one loop, and nothing in it waits for a tensor engine. An EXECUTE starts an engine and is a note of that engine's from then on, which the loop looks at each time round, so a run that waits for another card keeps no other user of this one waiting. An engine that crashes is no different: telling a hang takes 100 ms, and the loop only compares the time at each look. So the watchdog is fed all along, and an engine that hangs is never taken for a firmware that does. While there is a run the loop sleeps no longer than a tick of the kernel's, 100 µs, since a host's `ABORT` raises no interrupt. So it needs none from an engine to find that its run has ended.

💡 A second thread asks the sensors, because Zephyr's driver for their bus loops until each byte is over, and for ever if a chip holds the bus. Its priority is lower than the loop's, so it runs only while the loop sleeps, and the loop never waits for it. All it does is fetch readings. What they mean is for the loop to decide.

⚠️ The loop's thread has a stack of two kilobytes, the sensors' has one, and there is no heap. What there is one of for each engine, channel or program is `static`, and as big as the biggest card needs.

⚠️ Whatever is added here that can take long has to call `watchdog_feed()` as it gets on, and keeps every user waiting while it does. The watchdog waits one second of the card's time, about ten million instructions, and then the card is dead until its host resets it.

💡 `python/socpuppet/accelerator_firmware.py` is the same firmware as a Python script, section for section, but for the watchdog: a script has no crashes of its own to declare. It stands in for this one where there is no CPU, and the two are held to the same tests, `tests/python/test_accelerator_contract.py` for the control channel, which every card has, and `test_accelerator_channels_contract.py` beside it for the data channels. `test_accelerator_engines_contract.py` is the one for several engines, `test_accelerator_errors_contract.py` the one for errors, `test_accelerator_crashes_contract.py` and `test_accelerator_crash_dumps_contract.py` are the ones for an engine that crashes, `test_accelerator_telemetry_contract.py` the one for the sensors, and what only this firmware can be asked is in `test_accelerator_firmware_fails.py`, `test_accelerator_watchdog.py` and `test_accelerator_firmware_stack.py`.

Build it as any Zephyr application for the board, or with `firmware/build.py`, which builds every image the tests boot:

```sh
west build -b socpuppet_accelerator firmware/accelerator -- \
    -DZEPHYR_EXTRA_MODULES="$(socpuppet zephyr-module)"
```

💡 It is built for speed (`CONFIG_SPEED_OPTIMIZATIONS` in `prj.conf`), where Zephyr builds for size unless told. The card's CPU is simulated, so every instruction costs time on the wall, and the C library built for size clears and copies a byte at a time: a program that exports a megabyte took 0.4 s of the card's clock to load, and takes 40 ms.

[docs/models/accelerator-card.md](../../docs/models/accelerator-card.md) says what the card is, what it answers and what it leaves out.
