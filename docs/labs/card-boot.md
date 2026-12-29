# Lab: a card boots from its host 🧪

Boot an AI accelerator card that has nothing in it but a tiny program, by handing it the rest; then break the boot on purpose, one way after another, and read what the card and its host's software say of each. It is how work on a new card's software starts, since nothing else can run until the card boots. Each step is a command and a few things to look at; the why is a link away. Plan on half an hour.

🌱 The words this lab leans on:

- The **card** is an AI accelerator, a small computer of its own that plugs into a bigger one, its **host**. The program the card's CPU runs to do its work is its **firmware**.
- This card has no **flash**, the memory that keeps its contents with the power off. All it has when the power comes on is its **ROM**, a small program fixed when the chip was made.
- So the host hands it two programs, at power-on and after every reset. The ROM takes the **loader**, a small program whose one job is to fetch bigger ones, and the loader asks the host for the firmware.
- Each crosses as a **boot image**: the program's bytes behind a short header, which says where they go and has a **CRC**, a sum that shows up damage.
- How far the card has got is its **stage** (`STARTING`, `ROM`, `LOADER`, `FIRMWARE`), and what its ROM and its loader say on the way is its **boot log**.

🎓 Real accelerators for datacentres are made this way, so that a card's firmware is a file on its host, and updating it is a reset ([what it stands for](../models/accelerator-card.md#a-boot-from-the-host)).

Every command is run from the top of a checkout. 🎭 Steps 2 to 5 run on a stand-in (a simplified model that holds a block's place): a Python script plays the card's ROM, loader and firmware, so they need nothing built but the simulator. Step 6 swaps the real programs in. Each run takes about a second or less on a 24-core Intel desktop.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. Boot a card, and read what it said

```sh
PYTHONPATH=python uv run python examples/card_boot.py
```

The script, `examples/card_boot.py`, plays the host. It brings the card up, prints the boot log, and gives the card a small job:

```text
The card's boot log:
  rom: stand-in loader: 25 bytes to 0x40001000, jumping to 0x40001000
  loader: stand-in firmware: 27 bytes to 0x40001100, jumping to 0x40001100
The card answers: [12. 15. 18. 21.]
It took 0.0 ms of simulated time.
```

| Look at | What you are looking at |
|---|---|
| `rom:` and then `loader:` | Who is speaking. The ROM says what it made of the loader, and then the loader says what it made of the firmware. The firmware says nothing here: once it runs, the card is like any other |
| `stand-in loader: 25 bytes to 0x40001000` | The image's name and size, and where in the card's memory it was copied to. All three are in the image's header. 🎭 The stand-in's images are a sentence of text each, since a script runs no instructions |
| `jumping to 0x40001000` | The last thing a program says before the next one takes over: the address the card's CPU goes on from |
| `The card answers: [12. 15. 18. 21.]` | The card multiplied a row of three ones by a 3 by 4 matrix, which adds up each column. The example checks it against numpy |
| `0.0 ms of simulated time` | **Simulated time** is the time that passes inside the simulation, for the card. Here only a CPU's instructions take any, and a stand-in has no CPU |

🧵 In the file, the whole boot is one line, `bring_up_the_card(images=good)`, and the log is `card.boot_log`.

## 3. Hand it something bad

First, firmware with one bit wrong, as a bad copy or a failing disk leaves it:

```sh
PYTHONPATH=python uv run python examples/card_boot.py --scenario "damaged firmware"
```

| Look at | What you are looking at |
|---|---|
| `CardBootRefused: image firmware, reason BAD_CRC` | The error the host's software raises, `sp.CardBootRefused`, says which image the card refused and why. The reason is the card's own, read from one of its registers ([all of them](../models/accelerator-frontend.md#the-hosts-registers), under `IMAGE_RESULT`) |
| `rom: … jumping to 0x40001000` | The error ends with the boot log so far. The ROM was content: the loader was fine |
| `loader: stand-in firmware: bad CRC: its header says 0x4092591b, and its bytes come to 0x3795698d` | The card's own sentence. The loader added up the bytes it had copied in, and they are not the ones the header was made for |
| `Mended`, and then a boot log and an answer | The same card, brought up again with a good image. A refusal does the card no harm |

Then a loader that is not a boot image at all. The example hands over the word `spam`, a hundred times. The usual way to meet this one is to hand over the file the linker wrote, an ELF file, without [making an image of it](../models/boot-image.md#making-one).

```sh
PYTHONPATH=python uv run python examples/card_boot.py --scenario "not a loader"
```

| Look at | What you are looking at |
|---|---|
| `image loader, reason NOT_AN_IMAGE` | This time it is the other image, and another reason |
| `rom: what the host has is not an image` | Only the ROM speaks: there was never a loader to say anything. A boot image starts with the four bytes `SOCP`, and this did not. It has no name to give, because the name would be in the header |

💡 Read a boot log from the bottom. The last line is the program that stopped the boot, and the lines above it are the ones that worked.

Things to try, each a change to one line of `examples/card_boot.py`. Guess the reason first:

- In `damaged_firmware`, hand over `firmware=good.firmware[:-1]`, which is all of it but the last byte: `CUT_SHORT`.
- There too, `firmware=None`, a host that has no firmware to give: `MISSING`, and the loader says `the host has no image 1`. The loader asks for images by number, and the firmware is number 1.
- In `not_a_loader`, one `spam` and not a hundred: `loader=b"spam"`. It is `CUT_SHORT` now. Four bytes are less than a header, so the ROM never gets as far as looking at what they say.

## 4. A card that says nothing

```sh
PYTHONPATH=python uv run python examples/card_boot.py --scenario "silent card"
```

A card that refuses is easy to help. This one never says a word: both images are good, and nobody asks for them.

| Look at | What you are looking at |
|---|---|
| `CardBootStalled: stage STARTING` | Another error, `sp.CardBootStalled`, since nothing was refused. It names the stage the card had got to, which is where to look: `STARTING` is a card whose ROM has not spoken |
| `Is that stage's program there, and running?` | The question to ask next. At `STARTING` the images are not the suspects, because the card has not looked at them |
| `It said nothing.` | Where the boot log would be |
| `It took 5000.0 ms of simulated time` | The host gave the card 5 s of simulated time before it gave up. On the wall it is still under a second: a simulator has nothing to do while nothing happens |

🎭 This is the shortest part in the show. The stand-in has no lines, and it is word perfect.

## 5. Reset a card that works

```sh
PYTHONPATH=python uv run python examples/card_boot.py --scenario "reset"
```

| Look at | What you are looking at |
|---|---|
| The two lines of the boot log, before `Reset.` and again after it | A reset takes the card back to its ROM, and all that the host gave it is gone. So `card.reset()` boots it again, with the images the host's software kept |
| `StaleHandle`, and `Handle 1 was given before the card was last reset` | When a program is loaded into the card, the card gives back a number for it, a **handle**. The reset card has forgotten the program, so the example's old handle means nothing, and the host's software refuses it before the card is asked ([what a card forgets](../models/accelerator-card.md#a-reset)) |
| `The card answers`, the second time | The program was loaded again, and the new handle works |

## 6. The real programs

Now the card has a RISC-V CPU, simulated instruction by instruction, and it runs the real [ROM and loader](../../firmware/accelerator_boot/README.md), about 2 KB each, and then the card's real firmware, an application of [Zephyr](https://zephyrproject.org), a small operating system for such chips:

```sh
PYTHONPATH=python uv run python examples/card_boot.py --real
```

The three programs are fetched the first time, a few hundred kilobytes, if you have built no firmware here. To build them yourself, or if the example says there is none in `build/firmware` ([where images come from](../boot-your-firmware.md#1-get-the-firmware)):

```sh
uv run firmware/build.py rom zephyr      # the boot ROMs and the Zephyr images, the card's among them: a while, the first time
```

It prints:

```text
The card's boot log:
  rom: loader_accelerator: 2145 bytes to 0x2003d000, jumping to 0x2003d000
  loader: accelerator_socpuppet_accelerato: 20700 bytes to 0x20000000, jumping to 0x20000000
The card answers: [12. 15. 18. 21.]
It took 43.0 ms of simulated time.
```

| Look at | What you are looking at |
|---|---|
| The same two lines, about other programs | The stand-in and the real programs are held to the same sentences by the same tests, so what you learned to read in steps 2 to 5 is what you read here |
| `accelerator_socpuppet_accelerato` | Not a slip: a name in a header has room for 32 characters, and this one is longer |
| `0x2003d000`, and then `0x20000000` | The loader is put near the end of the small memory beside the CPU, so that the firmware has room at its start ([where everything goes](../../firmware/accelerator_boot/README.md#where-everything-goes)) |
| `43.0 ms` | It is simulated time, so it is the same on any machine. Nearly all of it is the card's CPU adding up the firmware's CRC. |

Now have the real ROM refuse something:

```sh
PYTHONPATH=python uv run python examples/card_boot.py --real --scenario "not a loader"
```

It is step 3's refusal again, to the letter: `image loader, reason NOT_AN_IMAGE`, and `rom: what the host has is not an image`. This time the sentence came from machine code in a ROM.

The other scenarios take `--real` too. With `reset`, look at the last line: two boots, 86.2 ms. With `silent card`, the ROM holds two instructions, "sleep" and "go back to sleep".

## 7. The tests behind all this

```sh
uv run pytest tests/python/test_accelerator_host_boot.py -q
uv run pytest tests/python/test_accelerator_host_boots_real_firmware.py -q
```

- The first is the host's software against the stand-in: every refusal, a card that stops at each stage, one that starts again by itself half way, and a reset.
- The second is the same with the real programs. It is skipped, and says so, where they are neither built nor to be fetched.
- `tests/python/bad_images.py` is the list both are held to: eleven bad images, and the sentence the card says of each.

## 8. With Linux as the host 🐧

On a real machine the host's part is played by the card's driver, in the Linux kernel, and the two images are files in `/lib/firmware`. The driver puts the card's lines in the kernel's log, keeps the boot log in a file for root to read, and names a file that is missing. [The driver's page](../models/card-linux-driver.md#a-card-that-boots-from-its-host) shows each of those, and [what each failure looks like](../models/card-linux-driver.md#when-a-boot-fails).

Here that Linux is in a QEMU **guest**: QEMU, an open emulator, plays a whole second computer, and the simulated card sits in one of its slots. It needs an x86-64 Linux machine, and what [setup, step 8](../setup.md#8-vfio-user-optional) builds. Then, with step 6's three programs built or fetched:

```sh
PYTHONPATH=python uv run python examples/card_boot_linux.py
```

It takes about 2 seconds on a 24-core Intel desktop, of which the guest is one. ⚠️ Without KVM, the part of Linux that lets a guest run on the machine's own CPU, it is about 9 seconds. After a few lines of the guest's own as it starts, there is a session as you would type it, `#` at the shell and `>>>` in Python. `program` is a program for the card, a matrix multiply, `x` is one of the two matrices, and a `host` carries out what is asked of the card:

```text
>>> host = UserSpaceHost()
>>> card = open_card("/dev/accel/accel0")
>>> handle = host.carry_out(card.load(program.image()))
>>> struct.unpack("<4f", host.carry_out(card.run(handle, x, 16)))
(11.0, 14.0, 8.0, 10.0)
# dmesg | grep socpuppet_accel
[    0.465018] socpuppet_accel: loading out-of-tree module taints kernel.
[    0.466958] [drm] Initialized socpuppet_accel 0.0.0 for 0000:00:01.0 on minor 0
[    0.468892] socpuppet_accel 0000:00:01.0: the card says: rom: loader_accelerator: 2145 bytes to 0x2003d000, jumping to 0x2003d000
[    0.480509] socpuppet_accel 0000:00:01.0: the card says: loader: accelerator_socpuppet_accelerato: 20700 bytes to 0x20000000, jumping to 0x20000000
# cat /sys/kernel/debug/accel/0000:00:01.0/boot_log
rom: loader_accelerator: 2145 bytes to 0x2003d000, jumping to 0x2003d000
loader: accelerator_socpuppet_accelerato: 20700 bytes to 0x20000000, jumping to 0x20000000
# dmesg -c > /dev/null
# mv /lib/firmware/socpuppet/accelerator_firmware.img /accelerator_firmware.img
>>> host.carry_out(card.reset())
[    0.812202] socpuppet_accel 0000:00:01.0: cannot boot the card: its firmware, socpuppet/accelerator_firmware.img, could not be read from /lib/firmware: -ENOENT
CardBootError: The accelerator card has no firmware to boot with: its file is missing from /lib/firmware/socpuppet. Put it there, and open the card again. The kernel's log says more: dmesg. It said nothing.
# dmesg | grep socpuppet_accel
[    0.812202] socpuppet_accel 0000:00:01.0: cannot boot the card: its firmware, socpuppet/accelerator_firmware.img, could not be read from /lib/firmware: -ENOENT
# mv /accelerator_firmware.img /lib/firmware/socpuppet/accelerator_firmware.img
>>> host.carry_out(card.reset())
>>> handle = host.carry_out(card.load(program.image()))
>>> struct.unpack("<4f", host.carry_out(card.run(handle, x, 16)))
(11.0, 14.0, 8.0, 10.0)
```

| Look at | What you are looking at |
|---|---|
| `card = open_card("/dev/accel/accel0")`, and `(11.0, 14.0, 8.0, 10.0)` | The program in the guest has only opened a device file, and the card answers. It handed no image over: the driver boots the card, as Linux starts |
| `the card says: rom: …`, then `loader: …` | The two lines of step 6, in the kernel's log, `dmesg`. The driver puts its own name and the card's PCI address before each: `0000:00:01.0` is the first card |
| `cat /sys/kernel/debug/…/boot_log` | The same two lines with nothing before them, as the card said them. The folder is debugfs, where Linux's drivers let root look inside them |
| `mv …`, and then `host.carry_out(card.reset())` | The firmware's file is put out of the way, and the card reset. The driver reads its files again at every boot, so now there is one it cannot find |
| `cannot boot the card: its firmware, …: -ENOENT` | The kernel names the file. `ENOENT` is Linux's "no such file". It is there twice: the kernel says an error on the console as it happens, and `dmesg` has it afterwards |
| `CardBootError: … its file is missing` | What the program is told, by the same `sp.CardBootError` as ever. The errors of steps 3 and 4 are kinds of it. Python would print a traceback before it, which is left out here |
| The last answer | The file is back, and another reset boots the card, which has forgotten its program and is given it again. Updating a card's firmware is the same two moves: put a new file there, and reset |

🧵 What runs in the guest is `tools/guest/look_at_a_boot.py`, a page of Python. Something to try there: have the file cut short in place of missing, by changing the line that moves it away to `shell(f"mv {FIRMWARE} {AWAY} && head -c 1000 {AWAY} > {FIRMWARE}")`. Guess which program refuses it, and why, before you look.

## Where next

- [The accelerator card](../models/accelerator-card.md#a-boot-from-the-host) has the same boot as a program of your own would do it, and every error it can raise.
- [The frontend](../models/accelerator-frontend.md#a-boot-from-the-host) is the mechanism: the registers the two sides pass notes through, drawn step by step.
- [The ROM and the loader](../../firmware/accelerator_boot/README.md) are two short C programs, with a table of every line they can say.
- 🧪 [Several users share a card](channels.md) is what a booted card's host has to get right next.
- 🧪 [The blade's lab](blade.md) puts four cards to work together.
