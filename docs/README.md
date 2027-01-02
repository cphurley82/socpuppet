# The docs 🧦

The map of socpuppet's documentation. Start where you stand; every page says what it is for in its first line.

## 🌱 Never seen a chip from the inside?

Start with [Your first show](first-show.md): a chip that answers when you type at it, in a dozen lines of Python, with the four words you need and the line to change. Then the [README](../README.md), which boots a whole chip and then runs a smaller show with no CPU at all, and 🧪 [the labs](labs/README.md), sessions of commands to run with a line under each saying what to look at.

## 🎓 Learning how a chip boots, or building a first virtual platform

- 🧪 [The labs](labs/README.md): sessions at the keyboard, the first of them [Linux end to end](labs/linux-tour.md): boot it, `ssh` in, swap the CPU and the 🎭 stand-ins, and poke at the logs and a debugger.
- [How socpuppet is put together](architecture.md): the parts, the words used for them (TLM, DMI, the quantum), and why they are shaped the way they are. Its list of models links to a page for each block, which says what real hardware it stands for and what it leaves out.
- [A PCIe device and its hosts](pcie.md): how a device is modelled, how PCIe lands on SystemC and Python pulls its strings, with [root ports](models/pcie-root-port.md) and a [PCIe switch](models/pcie-switch.md) for more than one, and with the host played in the simulation or by 🐧 this machine's own Linux through pciem, and a command to run each.
- [Why socpuppet exists](vision.md): who it is for, the aims, and how choices get made.
- [The address map](address-map.md): what answers at which address, on each board, generated from the boards themselves.
- [How it got here](history/README.md): the decisions and their reasons, the lessons, and the spike reports.

## 🧦 Learning how AI accelerators share a model, or testing the software that makes them

- 🌱 [Scale-up, from the start](scale-up.md): what a scale-up link is, the whole cast in one picture, every word defined, an order to read the pages in, and what you can test, with the command for each.
- 🧪 [Lab: the blade and its scale-up link](labs/blade.md): bring four cards up on the link, add a tensor across it, break a link and watch it mended, and answer a prompt two ways on one core and on five.
- 🧪 [Lab: the grid](labs/grid.md): chips joined in rows and columns with no switch; watch one reach another through the chip between, share a model among sixteen, take a link down and follow the detour.
- [The scale-up link](models/scale-up-link.md), with its [switch](models/scale-up-switch.md), its [port](models/scale-up-port.md), and the [forwarder](models/scale-up-forwarder.md) that joins cards with no switch: how a fabric comes up, one access end to end, the refusals, and what the fabric manager does when a link changes.
- 🧪 [Lab: a card boots from its host](labs/card-boot.md): hand a card with no flash its loader and its firmware, read its boot log, and break the boot on purpose to learn what each failure looks like.
- 🧪 [Lab: several users share a card](labs/channels.md): two programs use one card at once, one leaves, one asks for what the card has no room for, and the card is reset under both; then the same under 🐧 Linux and beside vLLM.
- 🧪 [Lab: a card of several engines](labs/card-engines.md): two programs run on one card at the same moment, an engine to each, a third is refused one, and an engine fails beside the other's run; then the same under 🐧 Linux.
- 🧪 [Lab: a card says what went wrong inside it](labs/card-errors.md): have a card's memory go bad, its firmware hang and its cable pulled out, and read what its host does about each and what its users are told; then the same under 🐧 Linux.
- 🧪 [Lab: a workload crashes, and its neighbour does not notice](labs/card-crashes.md): crash one program's engine on purpose, take its crash dump apart to find out why, and bring the program back, while another's runs go on; then the same under 🐧 Linux.
- 🧪 [Lab: a card gets too hot, and its users go on](labs/card-telemetry.md): warm a card up a degree at a time under a program's runs, past the limit where it warns and the one where it stops, and break its sensors; then the same under 🐧 Linux, which has it in hwmon's files.
- [The accelerator card](models/accelerator-card.md): what a card is, how a host loads and runs a program, and the hosts that can drive it, a script, a Python program on this machine, or 🐧 Linux with [its driver](models/card-linux-driver.md) in [a QEMU guest](models/vfio-user-host.md).
- 🧦 [The blade](blade.md): a host and four accelerator cards on a scale-up link share a small transformer, split layer by layer or as a pipeline, with collectives of our own, in one kernel or placed onto cores.
- 🧦 [The grid](grid.md): accelerator chips in rows and columns with no switch, each forwarding for the others, from 2 by 2 to 8 by 8 and past it, with the fabric manager that finds the wiring out and writes every chip's table, a small transformer the chips share, the way round a link that is down or a chip that is reset, and 🐧 Linux, PyTorch and vLLM on top.
- 🧵 [PyTorch on the cards](torch-backend.md): a backend for `torch.compile` turns a PyTorch model into the cards' programs, and SmolLM2-135M answers on one card or four with PyTorch's tokens.
- 🧵 [vLLM on the cards](vllm-plugin.md): a platform plugin of ours, and vLLM serves a model from the blade's four cards or a 4 by 4 grid's sixteen through its own Python API, with the tokens it gives on the CPU, several requests at a time, from a key-value cache the cards keep in the blocks vLLM's scheduler hands out and with a prompt in one run, and comes through a card's reset.
- 🐧 [vLLM on Linux, driving the blade](vllm-in-the-guest.md): vLLM on Linux in a QEMU guest, through the plugin, the card's driver and the runtime, serves the same from the four cards and from the grid's sixteen, and one request is followed from vLLM down to a register and across the scale-up link.

## 🧵 Bringing your own firmware

- [Boot your firmware here](boot-your-firmware.md): from a fresh checkout to Zephyr's hello world on the host, then your own application, typing on the console, and a debugger.
- [The boards, and the bigger shows](boards.md): the SSD's controller and the IO die's manager, the host with the SSD and across the link, all three firmwares at once, booting from flash, OpenSBI, UEFI, Linux, and the watchdog.
- [Run Zephyr's tests on the puppet](twister.md): Zephyr's own suites, and yours, on every board.
- [A board on a budget of cores](placement.md): a board of several SoCs described once, placed onto the cores it may use, a process for each place, and run as one.
- [Booting Linux](linux.md): 🐧 a stock kernel on OpenSBI, with your terminal at its shell (`socpuppet linux`) or Python typing at it, the virtio cast, a shared directory, and what to do when it does not boot.

## 🔧 Working on socpuppet

- [Setting up a machine](setup.md): from a bare install to every test passing, QBox and pciem included.
- [Building and testing](development.md): the everyday loop, the tests, coverage, sanitizers, CI's jobs, the firmware, the package.
- 🌙 [What CI runs, and when](ci.md): the tiers, the badges, and starting the nightly by hand.
- [Style, and the tools that hold us to it](style.md).
- [What we owe upstream](upstream.md): every fix we carry for the projects we borrow from, ready to send.
- [The roadmap](roadmap.md): phases, milestones, what is next, open decisions and loose ends.
