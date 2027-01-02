# PCIe host (a QEMU guest, through vfio-user)

`sp.VfioUserHost(vendor_id=..., device_id=..., class_code=..., function_size=..., vectors=...)` · C++ `socpuppet::VfioUserHost` · registry name `vfio_user_host` · only in a build with libvfio-user, on Linux

## What it stands for

🐧 A QEMU virtual machine's Linux, as the host of a PCIe function: its CPU, its root complex, its PCI core and its drivers, with nothing played. Where the [PCIe endpoint](pcie-endpoint.md), its link and the puppet's [root complex](pcie-root-complex.md) would stand between a function and a simulated host, this component hands the function to a guest of this machine's own architecture, and Linux in the guest finds it on its PCI bus as it would a card in a slot. 🎓 socpuppet has one more component of this kind, [`sp.PciemHost`](pciem-host.md), which hands a function to the Linux this machine itself runs, through a kernel module called pciem. This one takes the same function by the same three ports, and its host is a virtual machine in place of this one: so it takes no root, no kernel module and no reboot.

🎓 To its host, a PCIe device is three things: registers at an address, DMA into the host's memory, and interrupts. vfio-user is a protocol QEMU speaks over a UNIX socket for each of the three, with the device in another program: QEMU's `vfio-user-pci` device (QEMU 10.1 and later) is the client, and the program is the server. It is Linux's VFIO (the kernel's way to hand a device to a program or a virtual machine) carried over a socket, message for ioctl. [libvfio-user](https://github.com/nutanix/libvfio-user) is the server's side as a library: it plays the device's configuration space, and hands the program the rest. This component is the program, and the function's three ports, `bar0`, `dma` and `irq`, are the whole interface.

```mermaid
flowchart TB
    subgraph qemu["🐧 QEMU: a virtual machine of this machine's own"]
        direction TB
        guest["the guest's Linux:<br/>its PCI core, its drivers, its programs"]
        dev["QEMU's vfio-user-pci device<br/>(the client)"]
        guest --> dev
    end
    subgraph sim["the simulation's process"]
        direction TB
        host["sp.VfioUserHost<br/>(the server, with libvfio-user)"]
        fn["the function:<br/>an accelerator card, or the switch's management function"]
        host -- "bar0: the guest's register reads and writes" --> fn
        fn -- "dma: the function's own reads and writes" --> host
        fn -. "irq: its interrupt lines" .-> host
    end
    dev == "a UNIX socket: vfio-user messages<br/>REGION_READ · REGION_WRITE · DMA_MAP · DEVICE_SET_IRQS" ==> host
    host <-. "the guest's memory, shared by a descriptor:<br/>DMA is a copy, not a message" .-> guest
    host -. "an eventfd for each vector:<br/>MSI-X in the guest" .-> dev
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    class host,dev pcie
```

How to read it: QEMU is at the top and the simulation at the bottom, two programs on this machine. A register access is a message on the socket, and QEMU waits for its answer. The other two of a device's three things take a shorter road: DMA goes straight into the guest's memory, which both programs map, and an interrupt is a write to an eventfd.

## Getting it

libvfio-user is BSD-3-Clause, and Linux's alone. It is built from source, as a static library, by a tool, and socpuppet with it by a preset of its own; QEMU comes from the machine's packages, and the guest is built by a recipe of the repo's:

```sh
uv run tools/build_vfio_user.py       # libvfio-user, at its pin, into build/vfio-user
uv run cmake --preset vfio-user       # socpuppet with it, in build/vfio-user-dev
uv run cmake --build --preset vfio-user
uv run tools/build_guest.py           # the guest: Linux, busybox, Python and numpy, into build/guest
uv run python tools/doctor.py vfio-user
```

🐧 The vLLM guest is the same kernel on a root disk of its own, with glibc, Python, PyTorch and vLLM: `uv run tools/build_vllm_guest.py` makes it, and [vLLM on Linux, driving the blade](../vllm-in-the-guest.md) says what it is for.

[setup.md](../setup.md#8-vfio-user-optional) has the packages. A build without libvfio-user still knows the name `vfio_user_host`, and refuses it with how to build one.

## What it does

```python
from socpuppet.boards.accelerator_card import scripted_firmware
from socpuppet.boards.guest_accelerator import guest_accelerator, listen, qemu_arguments
from socpuppet.pump import pump

board = guest_accelerator(cards=4, firmware=[scripted_firmware().script for _ in range(4)])
board.platform.build()
sockets = listen(board, "/tmp/spam")              # card0.sock to card3.sock
# qemu = subprocess.Popen(["qemu-system-x86_64", "-machine", "q35", ..., *qemu_arguments(sockets, memory_mib=512)])
pump(board.platform, far_ends=board.hosts, until=lambda: qemu.poll() is not None)
```

`socpuppet.boards.guest_accelerator` is the [accelerator card](accelerator-card.md)'s board for a guest: each card is a function with no PCIe around it, and in front of each is a `VfioUserHost` in the card's own group. With `scale_up=True` the cards are joined by the [scale-up switch](scale-up-switch.md), and its PCIe management function is served too, from a `VfioUserHost` of its own in the group `switch`, at the last socket. 🧵 `guest_cards` is the same board described for a budget of cores, each card and its `VfioUserHost` in one SoC, so that each can have a process, and a core, of its own ([placement.md](../placement.md#a-qemu-guests-cards-on-cores)).

⚠️ A card that computes answers QEMU when it is done, and QEMU's own patience is 5 s: past it, QEMU hangs up on the device for good, with `timed out waiting for reply` and then `Broken pipe` at every access. `qemu_arguments` has it wait a minute (`x-msg-timeout`, in milliseconds).

`guest_grid(rows=4, columns=4)` serves cards joined in rows and columns instead, with no switch, wired by the [grid](../grid.md)'s own rule. Each card's [forwarder](scale-up-forwarder.md) is in its BAR0, which is 8 KiB then where it is a page without. A guest has room for 16 cards ([why](../grid.md#-with-linux-as-the-head-node)).

`tests/python/test_qemu_guest.py` is the whole of it, in this order:

1. QEMU boots the guest with four cards, and Linux lists four of vendor 0x5350's device 0xACC0 on its bus.
2. The guest writes a register of each and reads it back.
3. The guest's init loads the card's Linux driver, a kernel module in `drivers/accel/socpuppet/`, which binds each card as a compute accelerator, `/dev/accel/accel0` to `accel3`.
4. A program in the guest drives each card from user space, as the next section says, once with 🎭 the stand-in for the cards' firmware and once with their Zephyr application.
5. Others drive the cards through their driver instead, abort a run and reset a card, and, with the switch, bring the fabric up, its management function reached through sysfs ([card-linux-driver.md](card-linux-driver.md)).
6. A program in the guest, `tools/guest/answer_the_prompt.py`, brings the fabric up as 5 does and has the four cards answer [the blade's prompt](../blade.md#the-model) with the blade's small transformer, three times: split layer by layer, split as a pipeline, and on one card alone.
   - The three say the same letters as the blade's Python host, numpy's own, once with 🎭 the stand-in for the cards' firmware and once with their Zephyr application (`TestWhenAProgramInTheGuestAnswersThePromptByItsDriver`, `TestWhenAProgramInTheGuestHasCardsRunningZephyrAnswerThePrompt`), and again with the cards placed onto one, three and five cores.
   - It is the same code that runs in the simulation and from this machine's Python: `socpuppet.transformer.answer` and `programs`, the fabric manager and the collectives, carried out by `UserSpaceHost` over the card's driver.
7. Another, `tools/guest/mend_the_blade.py`, plays [the blade's five scenarios](../blade.md#-with-linux-as-the-host), a boot each, on both firmwares: something goes wrong, the host's software mends it, and the cards answer with the same letters.
8. `tools/guest/watch_the_fabric.py` has a fabric manager watch the links [by interrupt](scale-up-link.md#waiting-for-a-change-fabricwatch), the blade's through the switch and a 2 by 2 grid's through each card's forwarder, with the cards held by their driver and by VFIO, and counts the registers it reads meanwhile: none while no link changes. `tools/guest/listen_to_the_links.py` has two listeners woken by one link ([card-linux-driver.md](card-linux-driver.md#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs)).
9. `tools/guest/bring_up_the_grid.py` brings up a 2 by 2 and a 4 by 4 [grid](../grid.md#-with-linux-as-the-head-node), on both firmwares, and every card reads and writes a word of every other's memory. A second program asks each card's forwarder whether the fabric is ready, before and after.
10. `tools/guest/mend_the_grid.py` has a link of a grid go down, a chip reset or a chip late, and [mends it](../grid.md#-with-linux-as-the-head-node): at 2 by 3 every card reaches every other, and at 4 by 4 they answer the prompt.
11. `tools/guest/load_a_big_program.py` loads a program of 32 MiB through the driver, and runs it ([what the driver leaves out](card-linux-driver.md#what-it-leaves-out)).

## A program in the guest drives a card

🧵 `socpuppet.vfio` gives a program in a Linux of its own, which is what the guest is to its cards, the card's function and memory its DMA reaches, and `socpuppet.user_space` drives the card with them. Both need only the package's pure Python, never the simulator's extension:

```python
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio import HugePage, VfioFunction

with VfioFunction("0000:00:01.0") as function, HugePage() as memory:
    host = UserSpaceHost(memory)
    card = host.open_card(function, memory_size=len(memory.view))
    handle = host.carry_out(card.load(program.image()))
    output = host.carry_out(card.run(handle, input_bytes, output_length))
```

- **The function, through VFIO.** `VfioFunction` takes the card from the driver that has it, the card's own Linux driver if the guest loaded it, gives it to Linux's `vfio-pci` driver, and takes it from VFIO: BAR0's registers by VFIO's region for it, bus mastering on, and its interrupts as one eventfd: every MSI-X vector it has, the card's response ring's and, on a grid, its forwarder's. 🎓 The guest has no IOMMU, so VFIO is in its no-IOMMU mode, which Linux offers only when booted with `vfio.enable_unsafe_noiommu_mode=1`: the card's DMA reaches physical memory unchecked. ⚠️ That is as unsafe as it sounds on a real machine; in a guest of one's own it can harm nothing but the guest.
- **Memory that stays put.** The card is handed physical addresses, so its rings and buffers are in a `HugePage`: 2 MiB from hugetlbfs, in one piece, which Linux never moves, whose physical address `/proc/self/pagemap` tells root. This is how DPDK drives a card with no IOMMU. Linux sets the pages aside when booted with `hugepages=N`.
- **The host's own steps, carried out.** `card` is the runtime's `sp.Card`, on the scripted host's own driver, `PcieCardDriver`, and every step they take is written as a script in the simulation writes it. `UserSpaceHost` carries each out: a register access on the function, a memory access on the huge page, and a wait as a sleep on the wall, so the guest's program and the scripted host cannot drift apart ([accelerator-card.md](accelerator-card.md#-a-host-in-python)).

`tools/guest/drive_the_cards.py` is such a program: for each card it loads a matrix multiply, runs it, checks the answer against one worked out by hand, and says how many times the card's interrupt came. The guest's init runs it if the guest was given it; the test adds it, with the package as it is in the checkout, as a second archive after the guest's own.

- **Served from the simulation, without blocking.** `listen(socket)` makes the socket, and from then on the host's descriptor (`fileno()`) is readable when QEMU has connected or sent a message. The pump calls `service()`, and a thread of the component's own serves what came, one message at a time, until there is nothing left, and waits again. The simulation's single thread never waits on QEMU.
- **The guest's reads and writes, as they come.** A message that reads or writes BAR0 becomes a transaction on `bar0`, made from that thread at the moment it is served, so a read returns what the function says then. QEMU waits for each answer, as the guest's CPU waits for a read on a real bus. A read the function refuses comes back as all ones and a write it refuses is dropped, as a root complex answers an access nobody claims, and each is counted (`refused_accesses`).
- **DMA, into the guest's own memory.** QEMU shares the guest's memory with the host by a descriptor, and an access the function makes on `dma` becomes a copy to or from it, at the address the guest's driver gave. ⚠️ So the guest's memory must be shareable: `-object memory-backend-memfd,id=mem,size=...,share=on -machine memory-backend=mem`, which `qemu_arguments` gives. An access anywhere the guest has not shared is a `TLM_GENERIC_ERROR_RESPONSE`.
- **A vector on each rising line.** A line of `irq` that rises sends the guest that vector, as its MSI-X message: an eventfd QEMU gave the host is written, and QEMU raises the interrupt in the guest as its table says. A vector the guest's driver has given no eventfd is not sent, as a disabled vector's message is not on a real bus.
- **A guest that goes, and another that comes.** When QEMU exits, its connection closes, and the host waits for the next on the same socket, which may be something completely different. A QEMU that is killed, or a program of this machine's, says nothing to the card, which stays enabled with the rings it was given: the next guest's driver [resets such a card](card-linux-driver.md#a-card-found-enabled) as it binds it, and the runtime of the next program disables it first. Either way the card forgets what the last had there.
- 🧵 **A far end, pumped.** The host is outside the simulation as much as in it: QEMU runs on the wall's clock and may speak at any moment. So the simulation is not run with `run_until`, but by `socpuppet.pump.pump`, a loop that runs the platform a little, serves what the far end sent, and goes round again (`sp.PciemHost` is run the same way).

## A program of this machine's drives the cards

🧵 A program in this machine's own Python can be the cards' client too, in QEMU's place, with no guest at all: `socpuppet.vfio_user` speaks vfio-user from the client's side. It is the [blade](../blade.md#-from-this-machines-python)'s host as a plain process, and the quickest way to drive the cards from outside the simulation, since it takes no guest to build and no virtual machine to boot. The simulation runs in a process of its own beside it, started by a test or by hand:

```sh
uv run python -m socpuppet.boards.guest_accelerator /tmp/spam --cards 4 --scale-up
```

It builds the board, with 🎭 the stand-in for the cards' firmware or, given `--card-image`, their Zephyr application (booting from their ROMs, with it in their flash, given `--card-rom` too, as a card that is reset needs), serves each card and the switch at a socket (`card0.sock` to `card3.sock`, then `switch.sock`), prints where as a JSON list, and runs until its standard input ends (Ctrl-D), or Ctrl-C. With `--cores 5` it runs the switch and each of the four cards in a process of its own ([placement.md](../placement.md#a-qemu-guests-cards-on-cores)). A program starts it with `serve_in_a_process`, which hands back the sockets, and stops it at the end of a `with`; and because the program's pipe is its standard input, it stops as well when the program goes without a word (`socpuppet.serving`).

🎭 **It can be told of trouble meanwhile**, a line at a time on its standard input, or with `served.tell(...)`. Whoever has the card open is not told, and finds out as they would on real hardware:

| The line | What it does |
|---|---|
| `reset 2` | Resets card 2 |
| `break 2 0` | Breaks card 2's engine 0 for good: its next run [crashes](card-crashes.md) |
| `celsius 2 100` | Has card 2's engines at 100 °C, which is [too hot to run](card-telemetry.md). It needs `--errors --telemetry`, which give the cards sensors |

```python
import socpuppet as sp
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.vfio_user import connect_to_the_blade

with (
    serve_in_a_process("/tmp/spam", cards=4, scale_up=True) as served,
    connect_to_the_blade(served.sockets, memory_per_card=1 << 20) as blade,
):
    fabric = sp.FabricManager(blade.switch, blade.cards)
    blade.host.carry_out(fabric.bring_up([0x0A, 0x2B, 0x3C, 0x4D]))
    handle = blade.host.carry_out(blade.cards[0].load(program.image()))
    output = blade.host.carry_out(blade.cards[0].run(handle, input_bytes, output_length))
```

- **The same steps, a different way in.** As in the guest, the cards are the runtime's `sp.Card`, the switch is the fabric manager's, and `UserSpaceHost` carries out their steps. Only how an operation reaches a card differs: here a `VfioUserFunction`, which is a message on the socket for each register access, where the guest's `VfioFunction` is an access to a region VFIO mapped. `socpuppet.user_space.open_the_blade` sorts the functions into cards and the switch by who each says it is, and takes either kind.
- **Memory shared by a descriptor.** The cards' rings and buffers are in a `SharedMemory`: a memfd this program maps, handed to each card's host by DMA_MAP at an address the program chooses (4 GiB up). It is any size, in one piece, and needs neither root nor huge pages, since the cards reach it by the address the program gave rather than a physical one.
- **Interrupts, as an eventfd.** Each function has one eventfd of the program's, which every MSI-X vector it has writes to: a card's responses, its neighbours' links on a grid, or the switch's ports. `UserSpaceHost` waits for an interrupt as the scripted host does, for any function's: it selects on every eventfd at once, so a runtime waiting for one card's response sees another card's too, and a collective is not stuck on one card while another has failed. 🧵 A fabric manager given `interrupt=blade.host.interrupt` [waits for a link to change](scale-up-link.md#waiting-for-a-change-fabricwatch) the same way.

🎓 **What of the protocol the client uses.** `VfioUserFunction` sends VERSION when it connects, REGION_READ of the configuration space for who the function is, DEVICE_GET_IRQ_INFO for how many MSI-X vectors it has, DEVICE_SET_IRQS with the one eventfd for each, DMA_MAP with the memfd, and REGION_READ and REGION_WRITE of BAR0, four bytes at a time. The client under it, `VfioUserClient`, also asks DEVICE_GET_INFO and DEVICE_GET_REGION_INFO, which the contract suite uses. It sends nothing else: no DMA_UNMAP (the memory goes with the connection), no DMA by message, no reset.

## What it leaves out

- **The endpoint's configuration space.** libvfio-user plays it: a conventional PCI function (not PCI Express: it has no PCIe capability) with the IDs and class code given, a BAR0 of `function_size` rounded up to a power of two and at least a page, and MSI-X with `vectors` vectors, whose table and pending bits are in a BAR2 of their own. So the endpoint's command register, its bus-master gating and its master-abort bit are not here.
- **The MSI-X table.** QEMU plays it from what the guest writes there, and the device never sees an access to it: BAR2 reads as zero to anything that does reach it.
- **The link, and its trace.** There is no link between the guest and the function, so nothing is timed for one and the [tracer](tracer.md) has nothing to show of it.
- **One clock.** The guest runs on the wall, or as fast as QEMU's translation goes, and the cards on the simulation's clock, which the pump keeps from running ahead of the wall while the cards are idle.
- **The legacy interrupt, resets, migration and dirty-page tracking.** The function says it has no legacy interrupt pin, so a guest's driver uses MSI-X or nothing. A reset of the device by QEMU is libvfio-user's alone, and the function never hears of it.
- **A guest's memory not shared by a descriptor.** libvfio-user could ask QEMU for each DMA by a message, and the component does not: an access the guest has not shared by a descriptor is refused.

🎓 **What of the protocol is exercised.** The contract suite's client, `socpuppet.vfio_user`'s, in QEMU's place, sends VERSION, DEVICE_GET_INFO, DEVICE_GET_REGION_INFO, REGION_READ and REGION_WRITE (to the configuration space and BAR0), DMA_MAP with a descriptor, and DEVICE_SET_IRQS with eventfds for MSI-X; and it hangs up and connects again. QEMU itself, in `test_qemu_guest.py`, sends what it sends to start a device and what the guest's Linux and its program make of it: configuration reads and writes while Linux finds the cards and VFIO takes them, BAR0 reads and writes, DMA_MAP for the guest's memory, and DEVICE_SET_IRQS when the program asks for MSI-X; and the cards' DMA and interrupts reach the guest. Not exercised: DMA_UNMAP, DMA_READ and DMA_WRITE (DMA by message), GET_REGION_IO_FDS, DEVICE_RESET, DEVICE_FEATURE and migration.

## Where it comes from

💡 Borrowed. The guest is QEMU's, and the server's side is [libvfio-user](https://github.com/nutanix/libvfio-user)'s, at `37491ed9` (v0.8), built by `tools/build_vfio_user.py` with two patches: its unit tests' cmocka made optional, and its headers made to compile as C++ ([upstream.md](../upstream.md#libvfio-user)). socpuppet's side is `src/socpuppet/models/vfio_user_host.h`, a SystemC module, with the calls to libvfio-user behind a small interface in `src/socpuppet/core/vfio_user_device.h`, so its tests (`tests/cpp/platform/vfio_user_host_test.cpp`) use a fake device and need neither the library nor QEMU. The calls themselves are in `src/socpuppet/core/vfio_user_device.cpp`, the one file that includes libvfio-user's headers.

What socpuppet relies on of libvfio-user is its contract suite, `tests/python/test_vfio_user_contract.py`, which runs in a build with libvfio-user, with 🎭 socpuppet's own client in QEMU's place (`socpuppet.vfio_user`): the function says who it is, BAR0 is its registers, it has MSI-X with its table in BAR2, the guest's writes reach it and its reads say what it says, a refused read is all ones, its DMA reaches the memory the guest shared, across two pieces of it as well as within one, and is refused anywhere else, a rising line triggers its vector's eventfd and no other, and a client that goes is followed by the next. The blade's software spike found the way ([history/blade-software-spike.md](../history/blade-software-spike.md)).
