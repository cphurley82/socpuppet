# What a card with no flash boots with 🧦

An accelerator card can be made with no flash, the memory that keeps its contents with the power off. All such a card has at power-on is the small program in its ROM, and its host, the computer it is plugged into, has to hand it the rest. Here are the two programs that see to that, each a start in assembly and a page or two of C with no Zephyr under it:

| Program | Where | What it is for |
|---|---|---|
| **The ROM**, `rom_accelerator.elf`, about 2 KB | `rom/` | Runs first, at power-on and after every reset. It takes one thing from the host, the loader, and starts it. |
| **The loader**, `loader_accelerator.elf`, about 2 KB | `loader/` | Fetches the card's [firmware](../accelerator/README.md) from the host, and starts that. |

🎓 Why two, when one could fetch the firmware? Because a ROM is made with the chip and can never be corrected, so it does as little as it can. All that is likely to change goes in the loader, which is a file on the host.

## What both do first

Before anything else, each switches off every interrupt its CPU could be woken by, in the CPU's `mie` register ("machine interrupt enable"), and later enables the one it wants, the frontend's.

🎓 Why, when the CPU has just been reset? Because `mie` survives a reset: RISC-V's specification lists the few registers a reset sets, and this is not one of them. A card that is reset while its firmware runs starts its ROM with the firmware's timer interrupt still enabled, and once that timer is due, a CPU told to sleep would wake at once, again and again. A boot program takes nothing for granted about what the program before it left. The watchdog, below, is the same story.

## What the ROM does

1. **Switches the card's [watchdog](../../docs/models/watchdog.md) off.** A watchdog resets a CPU whose firmware has stopped feeding it, and the card's firmware switches it on. The host's reset of the card does not reach it, so it would go on counting while the ROM waits for a host that takes its time, and end a card that is well.
2. **Says it is there**: `BOOT_STAGE = ROM`, in the registers of [the card's frontend](../../docs/models/accelerator-frontend.md#a-boot-from-the-host), which is what the host sees of the card.
3. **Sleeps until the host offers a loader.** The CPU stops at a `wfi` instruction, "wait for interrupt", and the frontend's interrupt wakes it.
4. **Reads the header.** A loader is a [boot image](../../docs/models/boot-image.md): 72 bytes that say what the program is and where it goes, and then the program. The card's DMA engine, the part of it that reads and writes its host's memory (DMA is direct memory access), copies them in.
5. **Copies the rest to where the header says**, if that is in the card's SRAM (the small memory beside its CPU), and checks its CRC, the sum that shows up damage.
6. **Tells the host the result** in `LOADER_RESULT`, and jumps to the loader. A loader it cannot start it refuses, and goes back to step 3.

## What the loader does

1. **Says it is there**: `BOOT_STAGE = LOADER`.
2. **Asks the host for image 1**, the firmware: the header first, and then the rest a piece at a time. The host answers each time with where in its memory those bytes are, and the DMA engine copies them.
3. **Checks the firmware** exactly as the ROM checked the loader: they share the code.
4. **Tells the host the result**, then that it is done, and jumps to the firmware. If it cannot start the firmware it stops, still at the stage `LOADER`, and the host has to reset the card.

💡 A piece is at most 4096 bytes, and never crosses from one 4096 bytes of the image into the next. That is the size of a page, the unit an operating system hands out memory in. A driver that has read a file has it in pages which can be anywhere in memory, so it can say where one page is, and not where two in a row are. Zephyr for the card is 24 KB, which is a header and six pieces.

## Where everything goes

The card's SRAM is 256 KiB, from `0x20000000`:

| From | What | Who puts it there |
|---|---|---|
| `0x20000000` | The firmware, up to 244 KiB | the loader |
| `0x2003D000` | The loader, up to 8 KiB | the ROM, which copies a loader to wherever its header says: this is what ours says |
| `0x2003F000` | 4 KiB for the line being said, and for the stack of whichever of the two is running | each of them |

Once the firmware runs, all of it is the firmware's. A program that would not fit is refused before a byte of it is copied. The addresses are in `board.h`, but for the loader's, which is in `loader/loader.ld`, and `tests/python/test_rom_firmware.py` holds the first to the board and the second to the first.

🎓 Why not in the card's big memory, which has megabytes to spare? On a real card that is DRAM, which does not work until a program has set up the controller in front of it, and that program is the loader.

## What they say

Each line starts with the program's name, `rom:` or `loader:`, and goes to two places: the card's console, which is a UART, a serial port, that nobody outside the card can see, and the **boot log**, which is text in the host's memory, at a place the host picked. It is there before the result is, so a host that reads a refusal already has the sentence that explains it.

| The line | The result the host reads |
|---|---|
| `rom: loader_accelerator: 2145 bytes to 0x2003d000, jumping to 0x2003d000` | ✅ `ACCEPTED`. All is well. |
| `rom: what the host has is not an image` | ❌ `NOT_AN_IMAGE`: it does not start with the four bytes `SOCP`. |
| `rom: spam is a 64-bit image, and this is a 32-bit CPU` | ❌ `WRONG_WIDTH` |
| `rom: spam: no room for 176 bytes at 0x0` | ❌ `TOO_BIG`: it would go past the end of its place in SRAM, or is not for the SRAM at all. |
| `rom: spam: bad CRC: its header says 0x031fc435, and its bytes come to 0x7418f4a3` | ❌ `BAD_CRC`: the bytes are not the ones the header was made for. |
| `rom: the host has less of the image than there is` | ❌ `CUT_SHORT`: the header says there are more bytes than the host has. |
| `rom: the host's memory could not be read at 0x1_80040000` | ❌ `HOST_MEMORY`: the DMA failed. The address is written in two halves, since it has 64 bits and the card's CPU 32. |
| `loader: the host has no image 1` | ❌ `MISSING`. Only the loader says it. |
| `rom: stopped by a trap: mcause 0x2, mepc 0x2003d000, mtval 0x0` | ❌ None, or an `ACCEPTED` from before it. The CPU came to an instruction it could not carry out, and stopped, in the ROM or in a program that has no trap handler of its own yet. [The ROM of a CPU with a flash](../rom/README.md#what-it-says) says what the three numbers are. |

The loader has the same sentences for the firmware.

## Build them

`firmware/build.py` builds both with its boot ROMs, and `socpuppet boot-image` makes the file a host offers from the loader:

```sh
uv run firmware/build.py rom
PYTHONPATH=python uv run python -m socpuppet boot-image build/firmware/loader_accelerator.elf -o loader.img
```

| File | What is in it |
|---|---|
| `rom/main.c`, `loader/main.c` | What each program does that the other does not. |
| `host.c`, `host.h` | What they share: waiting for the host, the DMA, the boot log, and taking an image. |
| `board.h` | Where things are on the card. |
| `../boot` | What these share with [the ROM of a CPU with a flash](../rom/README.md). |

💡 That other ROM is not used here because a ROM is made for its chip. It runs on the SSD's controller too, which has no frontend to say `BOOT_STAGE` to. A card that does have a flash, `boot=from_rom`, uses it.

## What they leave out

🎓 They stand for the first two programs of an accelerator in a datacentre, whose driver hands it a loader and then answers what the loader asks for. The real ones do more:

- **Signatures.** A CRC catches damage and nothing else: these start whatever program the host hands them. A real ROM starts a loader only if its maker signed it, and the loader treats the firmware the same.
- **Setting the hardware up.** A real loader starts the DRAM and the clocks, which here work from the start.
- **More than one image.** A real loader may ask for a dozen, for the parts of the chip that have processors of their own.
- **Time.** The copies take none. A boot is about 50 ms of the card's time, and nearly all of that is its CPU working out the firmware's CRC, half a byte at a time.
