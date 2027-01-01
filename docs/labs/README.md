# The labs 🧪

A lab is a session at the keyboard: a short page of commands to run, in order, with a line under each saying what to look at, and a link for the why. Where the other docs explain, a lab has you do; read one beside a terminal, not instead of one.

| Lab | What you do |
|---|---|
| [Linux, end to end](linux-tour.md) | 🐧 Boot a stock Linux kernel on the whole cast, type at its shell and `ssh` into it, swap the CPU for QEMU's, swap 🎭 stand-ins (simplified models that hold a block's place) for the real models and watch what changes, and poke at the logs, the traces and a debugger |
| [A card boots from its host](card-boot.md) | 🧦 Boot an AI accelerator card that has nothing in it but its ROM, read what it says, then break the boot on purpose: damaged firmware, a loader that is not an image, a card that says nothing, a reset. On 🎭 stand-ins, then with the real ROM, loader and firmware, and last with 🐧 Linux's driver doing the booting |
| [Several users share a card](channels.md) | 🧦 Have two programs use one card at once, each on a channel of its own; have one leave in the middle of a run, ask for what the card has no room for, and reset the card under both. On stand-ins, one card and then a blade's four, and last with 🐧 Linux, where a program is killed, and beside vLLM |
| [A card of several engines](card-engines.md) | 🧦 Have two programs run on one card at the same moment, an engine to each, and a third be refused one; then have an engine fail beside the other's run, and read which it was. On stand-ins, and then with 🐧 Linux, whose log names the engine |
| [A card says what went wrong inside it](card-errors.md) | 🧦 Have a card's memory go bad, its firmware hang and its cable pulled out, and read what the card says of each, what its host does, and what the card's users are told. On stand-ins, once with the real firmware, and last with 🐧 Linux's driver, which logs the errors and mends the card |
| [The blade and its scale-up link](blade.md) | 🧦 Bring four AI accelerator cards up on a scale-up link, have them add a tensor up between them, break a link and watch the host's software mend it, and have the whole blade answer a prompt, split two ways, on one core and on five. On stand-ins, so it needs nothing but the build |
| [The grid](grid.md) | 🧦 Join accelerator chips in rows and columns with no switch, watch one reach another through the chip between, have sixteen share a model, take a link down and follow the detour, and reset a chip in the middle of a job. On stand-ins too |

## How a lab is kept

- **Every command runs as pasted**, from the top of a checkout, and was run before the lab landed. A number on a page is a measurement from that run, and says what machine it was.
- 🧵 **A step that needs Python is a file in [`examples/`](../../examples/)**, run by `ctest` like the other examples, so that it keeps working. The card's, the blade's and the grid's take a second or so each and run with the rest on every push. The ones that boot Linux at the console carry the label `qbox` and run on QBox's hart (a *hart* is RISC-V's word for one CPU core as software sees it; QBox wraps QEMU's as a SystemC model), where a boot takes seconds: `ctest --preset dev` leaves them out, and `ctest --preset qbox` runs them, every night; the one with a 🔌 cable to this machine's network carries `nightly` and runs on the interpreter (the project's own CPU model, which executes instructions one by one) in the nightly `ctest --preset dev`, since ssh to QBox's hart under the pump (the loop that keeps the simulated clock to the wall's) is a loose end ([development.md](../development.md)). The four that boot Linux in a QEMU guest, `card_boot_linux`, `card_users_linux`, `card_engines_linux` and `card_errors_linux`, carry `nightly` too, and are skipped where there is no guest.
- **A lab links out for the why.** The mechanism lives on the page that owns it: a board on [boards.md](../boards.md), a block on its page under [models/](../models/), Linux on [linux.md](../linux.md).

🧦 The labs sit between the [README](../../README.md), which runs a show in a dozen lines, and the pages written for each reader in [the docs' map](../README.md).
