# The accelerator card's Linux driver

`drivers/accel/socpuppet/` · the 🧵 runtime over it is `socpuppet.accel`

This page is about the kernel module that lets Linux drive the [accelerator card](accelerator-card.md): what it does, the user API a program reaches it by, and how the runtime's `sp.Card` runs over it unchanged.

## What it stands for

🐧 A Linux driver is the part of the kernel that owns a device: it takes the card when Linux finds it on the PCI bus, sets up the card's queues (the rings) in memory the card's DMA reaches, takes its interrupt, and gives programs a device file to reach it by. 🎓 Linux's compute accelerator subsystem (`CONFIG_DRM_ACCEL`, part of DRM, the graphics drivers' framework) is where drivers of AI accelerators live: Qualcomm's Cloud AI 100 is driven by `qaic`, Intel's NPU by `ivpu`, AMD's by `amdxdna`. Each card becomes `/dev/accel/accelN`, and a program opens it, makes buffers with the driver, and hands the card work through ioctls (a call on a device file that carries a command and a struct).

`socpuppet_accel` is such a driver for the puppet's card, in the subsystem's shape, written from the subsystem's documentation and the card's register map; `qaic` was read for its shape only. It is the same kind of program a real card's vendor ships, and it is built and loaded the way theirs are, but it claims nothing of any vendor's: no code of theirs is in it, and it speaks only the puppet's card's interface.

```mermaid
flowchart TB
    subgraph user["a program in user space"]
        direction TB
        card["🧵 the runtime: sp.Card"]
        drv["AccelCardDriver<br/>(socpuppet.accel)"]
        bufs["its buffers: BOs it has mapped<br/>a program's image, an input, an output"]
        card --> drv
        drv --> bufs
    end
    subgraph kernel["🐧 the kernel: socpuppet_accel"]
        direction TB
        check["checks each request:<br/>its opcode, its buffers, its ID"]
        rings["the request ring and the response ring<br/>of each channel, in DMA memory of the driver's own"]
        bos["the BOs: contiguous DMA memory"]
        irqh["the handler of each channel's MSI-X vector:<br/>a response is waiting there.<br/>Vector 0 is news of a boot too"]
        check --> rings
    end
    subgraph cardg["the card"]
        fe["the frontend and the firmware"]
    end
    drv -- "ioctl on /dev/accel/accelN:<br/>SEND · RECEIVE · ENABLE · ABORT · RESET" --> check
    bufs <-. "mmap" .-> bos
    rings -- "REQUEST_TAIL: the doorbell" --> fe
    fe -- "DMA: requests in, responses out,<br/>and the BOs' contents" --> rings
    fe -. "MSI-X" .-> irqh
    irqh -. "poll says POLLIN" .-> drv
    classDef memory fill:#bbf7d0,stroke:#15803d,color:#000
    class bufs,bos,rings memory
```

How to read it: three layers, top to bottom. The program lays each request out itself and hands it to the kernel with an ioctl; the kernel checks it, puts it in the ring and rings the card's doorbell; the card fetches the request and the buffers it names by DMA, and interrupts when it has answered. Green boxes are memory, and the two the dotted `mmap` arrow joins are the same memory seen from two sides.

## Getting it

The QEMU guest builds it: `uv run tools/build_guest.py` ([setup, step 8](../setup.md#8-vfio-user-optional)) builds the module against the guest's kernel, with every warning an error, and puts it in the guest's initramfs at `/lib/modules/<release>/extra/socpuppet_accel.ko`. The guest's init loads it, and it binds each card:

```text
guest: bound 0000:00:01.0 to socpuppet_accel as accel0
```

On any other Linux, it builds as any module built apart from the kernel does, against that kernel's build tree, into a folder of its own so the source stays clean:

```sh
mkdir -p build/socpuppet_accel
make -C /lib/modules/$(uname -r)/build M=$PWD/drivers/accel/socpuppet MO=$PWD/build/socpuppet_accel
sudo modprobe uio   # insmod loads nothing a module needs
sudo insmod build/socpuppet_accel/socpuppet_accel.ko
```

That kernel needs `CONFIG_DRM_ACCEL=y`, and UIO, `CONFIG_UIO`, built in or as a module ([what for](#-the-switch-its-interrupt-is-the-kernels-its-registers-a-programs)), and for a card that boots from its host the firmware loader, `CONFIG_FW_LOADER`, which nearly every kernel has. For the simulated RISC-V host, `uv run tools/build_host_driver.py` builds the module, and beside it UIO's and the DRM module with the accelerator subsystem on, against the firmware's Linux, as the next section says.

## What it does

### 🧵 The runtime over it

`socpuppet.accel.open_card("/dev/accel/accel0")` opens a card through the driver and enables it, and gives back the runtime's `sp.Card`, the same class a script in the simulation and a program through VFIO drive a card with:

```python
from socpuppet.accel import open_card
from socpuppet.user_space import UserSpaceHost

host = UserSpaceHost()                       # no DMA memory of its own: the driver has it
card = open_card("/dev/accel/accel0")
handle = host.carry_out(card.load(program.image()))
output = host.carry_out(card.run(handle, spam, program.output_length))
host.carry_out(card.close())
```

The seam is the `CardDriver` protocol in `socpuppet.accelerator_host`: `Card` asks its driver to send a request, to receive a response, to make a buffer, fill it and read it, to enable, abort and reset the card. `PcieCardDriver` does each with the card's registers and memory of its own; `AccelCardDriver` does each with an ioctl or an `mmap`. Above the seam nothing changes: `sp.FabricManager`, `run_together` (`socpuppet.collectives`) and the transformer's `answer` take these cards as they take any.

The programs the guest runs through the driver are in `tools/guest/`, each a page of Python to copy from:

| Program | What it does |
|---|---|
| `drive_the_cards_by_their_driver.py` | Runs a job on each of four cards |
| `stop_and_reset_a_card.py` | Aborts a run, and resets a card |
| `share_a_card.py` | Has [several users share a card](#several-users-of-one-card), who come, go and get in each other's way |
| `look_at_the_users.py` | Shows two programs sharing a card at the console, as [the lab](../labs/channels.md#8-two-programs-under-linux-) has it; the second is `hold_a_card.py` |
| `look_at_the_engines.py` | Shows [an engine for each of two users](#an-engine-of-ones-own) at Python's prompt, and none for a third |
| `look_at_the_errors.py` | Shows [a card's errors](#the-cards-errors) at the console, and a card that dies, as [the lab](../labs/card-errors.md#10-linux-sees-to-it-) has it |
| `look_at_a_crash.py` | Shows [a workload that crashes](#a-workload-that-crashes) at the console, and its dump in the kernel's collector, as [the lab](../labs/card-crashes.md#8-linux-keeps-the-dump-) has it |
| `look_at_a_cards_heat.py` | Shows [how hot the card is](#how-hot-the-card-is) at the console, as [the lab](../labs/card-telemetry.md#9-linux-has-it-in-files-) has it |
| `give_a_card_its_id.py` | Gives a card [its ID beside its users](#the-cards-id-beside-its-users), and everything that can be in the way of that |
| `share_the_blade.py` | Has a fabric manager bring two cards up while a user of one has a run under way |
| `hear_a_neighbour.py` | Has a card with data channels interrupt for a link to its neighbour |
| `run_the_users_tests.py` | Runs the 🧵 runtime's own tests of a card's users and of their activations, with pytest, over this driver |
| `boot_a_card.py` | Says how [a card with no flash](#a-card-that-boots-from-its-host) booted, and how it fails with a file missing or damaged |
| `look_at_a_boot.py` | Shows a boot at the console, as [the lab](../labs/card-boot.md#8-with-linux-as-the-host-) has it |
| `outlive_a_restart.py` | Has a card's CPU start again unasked, with a run waiting |
| `find_a_card_left_enabled.py` | Has a card in use as its guest is killed, and then says how [the next guest finds it](#a-card-found-enabled) |
| `bring_up_the_blade.py` | Brings the fabric up, and has four cards add up a tensor across it |
| `answer_the_prompt.py` | Has the four cards answer [the blade's prompt](../blade.md#the-model), split both ways and on one card alone |
| `mend_the_blade.py` | Has [the blade go wrong](../blade.md#-with-linux-as-the-host), and mends it |
| `bring_up_the_grid.py` | Brings up [a grid](../grid.md#-with-linux-as-the-head-node), and every card reaches every other |
| `ask_if_the_grid_is_ready.py` | Reads each card's forwarder's `READY` as a program that has no card open, which `bring_up_the_grid.py` runs before and after |
| `mend_the_grid.py` | Has [a grid go wrong](../grid.md#-with-linux-as-the-head-node), and mends it |
| `lose_a_cards_firmware.py` | Has a blade or a grid of cards with no flash lose one to a reset and get it back, and then [lose one whose firmware's file is damaged](../blade.md#-with-linux-as-the-host) |
| `watch_the_fabric.py` | Watches a fabric's links by interrupt, and says how many registers the manager read to do it |
| `listen_to_the_links.py` | Has two listeners woken by one link, and the switch taken from its driver and given back |
| `load_a_big_program.py` | Loads a program of 32 MiB, bigger than the kernel hands out in one piece without help ([what it leaves out](#what-it-leaves-out)) |

### 💡 Where the messages are laid out

The card's requests and responses (`regs/accelerator_request.rdl`, `regs/accelerator_response.rdl`) are laid out by the runtime, in Python, from the modules generated from those maps, as they are for every other host. The driver does not lay a request out: it takes the 64 bytes the program sends, checks them, and puts them in the ring. This follows `qaic`, whose programs send the card's own messages through the driver, and it keeps one runtime: a second copy of the layout, in C, would have to be kept in step with the first (vision rule: borrow before building, and say a thing once). The driver reads the generated C headers of the same maps (`python/socpuppet/zephyr_module/include/socpuppet/regs/`) for the few fields it checks, and restates no offset.

What it checks, since a program is not trusted with the card's DMA:

- the opcode is one it knows (`IDENTIFY`, `LOAD`, `UNLOAD`, `EXECUTE`, `ASSIGN_ID`, `ACTIVATE`, `DEACTIVATE`), and for the last two, one that [the card's firmware knows too](#an-engine-of-ones-own);
- each buffer the request names (`FROM_HOST`, `TO_HOST`) lies inside a BO of the program's own, which the driver names to the card by its DMA address in the program's address's place, and keeps until the card has answered;
- the request's ID is not one the card has yet to answer on the same channel;
- on a data channel, it is not `ASSIGN_ID`, which is about the whole card and [has a way of its own](#the-cards-id-beside-its-users), and the handle it names, of a program or of an activation, is one that this file was given.

### The user API

`drivers/accel/socpuppet/uapi/drm/socpuppet_accel.h` has the structs. Each ioctl is on the card's `/dev/accel/accelN`, and DRM's own `DRM_IOCTL_GEM_CLOSE` frees a BO.

| Ioctl | Takes, gives | Does |
|---|---|---|
| `DRM_IOCTL_SOCPUPPET_CREATE_BO` | `size` in; `handle`, `address` out | Makes a buffer object (BO) of DMA memory, which the program maps with `mmap` at `address`; a request names a buffer by that address. |
| `DRM_IOCTL_SOCPUPPET_ENABLE` | nothing | Sets the file's rings up, both empty, and enables its channel, and the card first if it is not enabled: returns once the firmware says it is ready, or `ETIMEDOUT` after 10 s. Every request of the file's not yet answered is forgotten, and its programs and activations with them; other files go on as they were. For [a card that boots from its host](#a-card-that-boots-from-its-host) it waits for the boot under way first, and fails with that boot's error if it failed. `ENOTRECOVERABLE` for [a card that keeps dying](#a-card-that-dies). |
| `DRM_IOCTL_SOCPUPPET_STATE` | `flags`, `boot_error`, `boot_image`, `boot_result`, `boot_stage`, `channels`, `fatal`, `fatal_where` out | Whether the file's channel is enabled (`DRM_SOCPUPPET_STATE_ENABLED`): with a card reset behind the program's back it is not. How many data channels the card has (`channels`). Whether this driver boots it (`DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST`), which is so of [a card with no flash](#a-card-that-boots-from-its-host), whatever that card is doing. And how its last boot ended: [the errors](#when-a-boot-fails). And what the card died of (`fatal`, `fatal_where`), if [that](#a-card-that-dies) is why the file has no channel. A program built before a field was there passes a shorter struct, and gets those it knows. |
| `DRM_IOCTL_SOCPUPPET_SEND` | `request`, `length` in | Checks a request and puts it in the ring, waiting for room, then rings the doorbell. `EINVAL` for a malformed request, `EACCES` for a buffer not the program's, `EBUSY` for an ID in flight, `ETIMEDOUT` if the ring has no room for 10 s. On a data channel, `EPERM` for an `ASSIGN_ID`, `ENOENT` for a program or an activation that is not the file's, and `EINVAL` for an `ACTIVATE` or a `DEACTIVATE` that [the card's firmware does not know](#an-engine-of-ones-own), or `EREMOTEIO` if the card would not say whether it does. |
| `DRM_IOCTL_SOCPUPPET_RECEIVE` | `response`, `length`, `timeout_ms` in | Takes the next response, sleeping on the card's interrupt for up to `timeout_ms`: `EAGAIN` if none waits and `timeout_ms` is 0, `ETIMEDOUT` if none came. |
| `DRM_IOCTL_SOCPUPPET_ABORT` | `id` in | Stops the file's run of request `id` and every run of its own before it the card has not answered: each ends `ABORTED`, at the step it had reached. |
| `DRM_IOCTL_SOCPUPPET_RESET` | nothing | Resets the card as at power-on, and enables it again once its firmware has started, which for a card that boots from its host is after another boot: the card forgets its programs, and the runtime's old handles are stale. On a card with data channels it takes every user's channel, so it is `EPERM` without `CAP_SYS_ADMIN`, which root has. |

`poll` on the device says `POLLIN` once a response waits, so a program waits for any of several cards with one `select`. A card with no data channels has one pair of rings, so one program has it at a time: a second `open` gets `EBUSY`, and a program that closes the card with runs in flight has them aborted, and the card turned off, before the next can open it. A card with some is for as many programs as it has channels.

### Several users of one card

🌱 A card can be made with several **data channels** ([what they are](accelerator-frontend.md#channels)): pairs of rings, each with its own doorbell, interrupt and way to stop a run. On such a card every file opened on `/dev/accel/accelN` is a user with a channel of its own, from its `open` to its close. Two programs that know nothing of each other each open the card, enable it, load their programs and run them, as if each had it alone. 🧪 [The channels lab](../labs/channels.md#8-two-programs-under-linux-) has two, one of which is killed.

```mermaid
flowchart LR
    spam["spam's program:<br/>a file on /dev/accel/accel0"]
    eggs["eggs's program:<br/>another file on it"]
    subgraph kernel["🐧 socpuppet_accel"]
        c0["the control channel:<br/>the driver's own"]
        c1["data channel 1:<br/>spam's rings, programs, requests"]
        c2["data channel 2:<br/>eggs's rings, programs, requests"]
    end
    card["the card"]
    spam -- "ioctl" --> c1
    eggs -- "ioctl" --> c2
    c0 <-- "enable · vector 0" --> card
    c1 <-- "doorbell · vector 1" --> card
    c2 <-- "doorbell · vector 2" --> card
```

How to read it: each program's arrows meet no other's until they reach the card. The control channel at the top is no program's: disabling it would disable every other, so the driver enables it once and keeps it.

- **An `open` gets the lowest channel that is free.** With each in use it fails with `EBUSY`, and works again once a file is closed. 💡 It is `EBUSY` as on a card with no data channels, whose one file is in use: the device is busy, and trying again later is what to do.
- **What a file has is its own.** Its requests count their IDs for themselves, its `ABORT` stops its own runs, and `poll` wakes for its own answers. A program it loaded can be run and unloaded by it alone: the driver refuses the handle on any other file with `ENOENT`, before the card is asked, and does not say whether there is such a program.
- **What is the whole card's is not a user's.** `ASSIGN_ID` gets `EPERM`, since [a card's ID has a file of its own](#the-cards-id-beside-its-users), and so does `RESET` for a program without `CAP_SYS_ADMIN`. `IDENTIFY` is answered to anyone.
- **`ENABLE` returns once the card is ready for the file**, and another user's run, however long, is not in the way. A card that has not said so in 10 s is at something else that takes long, or its firmware has hung, and it is `ETIMEDOUT`. The program may try again. A card that is reset meanwhile is `EIO`. The wait holds nobody else up: a reset goes ahead, and a program that is killed in it ends.
- **A card reset, or disabled, beneath its users** takes every channel. `SEND`, `RECEIVE` and `ABORT` fail with `EIO`, and `STATE` says the file is not enabled. A `RECEIVE` that was asleep fails at once if it was a `RESET` through this driver, or a boot, that did it. After a write to a register behind the driver's back it sleeps to its timeout, [as below](#a-card-reset-behind-its-back). `ENABLE` starts the same file again, with no programs, and a file opened afterwards works.
- **When the driver lets go of the card**, every call fails with `ENODEV`, a sleeping one too. The driver resets a card that has data channels as it goes, because its memory goes too, and only a reset says that the card has let go of its control channel's rings.

⚠️ **A close waits for the card, for a second.** Until the card says that it has let go of the channel (`RELEASING` in the channel's `STATUS`), it may still be reading and writing the rings and buffers. So the driver stops the file's runs, waits, and only then gives the memory back. That is soon, whatever another user runs. If the second goes by, most likely because the firmware has hung, the close returns all the same, the memory stays where it is, nobody is given the channel, and the kernel's log says so, and says when it is over:

```text
the card has not let go of channel 1 in 1000 ms: its memory is kept until it has, or is reset
the card has let go of channel 1
```

💡 A file is closed when nothing of it is left: a program that has closed it and still has a buffer mapped has the channel still. A program that is killed leaves nothing, so its channel is given back as by a close.

`tools/guest/share_a_card.py` plays all of this in the QEMU guest, on a card with three data channels, and its test is `uv run pytest -n 0 tests/python/test_qemu_guest_shares_a_card.py`. Its first scenes, with 🎭 the stand-in for the card's firmware:

```text
guest: share: at once: spam's job right, eggs's job right
guest: share: eggs runs a job: interrupts -channel2
guest: share: spam sleeps: asleep, then woken
guest: share: one too many: EBUSY; with spam's closed [2, 3]; then [1, 2, 3], the newcomer's job right
guest: share: spam aborts: IDs the same; spam's ABORTED, eggs's right
guest: share: spam's program: eggs runs it ENOENT, unloads it ENOENT; spam's job right, once unloaded ENOENT
guest: share: the card's ID: EPERM; spam's job right
guest: share: a reset by nobody: EPERM; spam's job right
guest: share: spam is killed: channels [1], then jobs ['right', 'right', 'right']
```

`-channel2` is the end of the interrupt's name in `/proc/interrupts`, after the card's PCI address.

**From Python**, `card.open_channel()` and `card.with_channel(use)` work as they do [over PCIe](accelerator-card.md#several-users-of-one-card): each opens the card's device again. Three things differ:

- **The `Card` is a user too**, so it has one of the data channels. On a card with three, `open_card` leaves two for `open_channel()`. Once each is taken, both raise `sp.NoChannel` at once, and it says to close one.
- **`close()` never raises `TimeoutError`**: waiting for a slow card is the kernel's work.
- **`card.reset()` needs root**, and is a `PermissionError` without.

### An engine of one's own

🌱 A card can have several **engines**, the parts that do its arithmetic, and a user can **activate** a program: have the card set an idle engine aside for it, so that its runs wait for nobody else's ([the card's engines](card-engines.md)). It works here as on every other host. `examples/card_engines_linux.py` has three users in the QEMU guest and two engines, at Python's prompt, where `do` carries out what a user asks:

```text
>>> card = open_card("/dev/accel/accel0")
>>> spam, eggs, ham = [do(card.open_channel()) for user in range(3)]
>>> spams = do(spam.activate(do(spam.load(waits))))
>>> eggss = do(eggs.activate(do(eggs.load(adds_one))))
>>> spams.engines, eggss.engines
((0,), (1,))
>>> job = do(spam.execute(spams, bytes(16), 16))
>>> struct.unpack("<f", do(eggs.run(eggss, half, 4)))
(1.5,)
>>> do(spam.finished(job))
False
>>> hams = do(ham.load(adds_one))
>>> do(ham.activate(hams))
NoEngine: The accelerator card has no idle engine to set aside for the program (NO_ENGINE): each belongs to an activation, or is on a run of a program that has none. Such a run ends, so ask again in a while; or deactivate something. identify() says how many engines there are, and how many were idle when it was asked.
>>> do(spam.close())
>>> do(ham.activate(hams)).engines
(0,)
```

What to look at: `eggs` has its answer while `spam`'s run, which waits for a word that nobody writes, goes on. There is no engine for `ham` until `spam` closes its file, and nothing had to be deactivated first. The session goes on from there: one user's engine fails, and the kernel's log says which it was. 🧪 [The lab](../labs/card-engines.md#5-under-linux-) walks through all of it.

- **There is no ioctl for it.** `ACTIVATE` and `DEACTIVATE` are two more of the card's own requests, and go by `SEND` and `RECEIVE` as `LOAD` and `EXECUTE` do. The card's answer reaches the program as the card gave it, with the word that says which engine it is.
- **An activation is the file's**, as a program is. The driver notes the handle that the card answers with. On any other file it is `ENOENT`, before the card is asked, and so it is on this one once it is deactivated.
- **A close gives everything back.** The driver disables the file's channel, and the card stops its runs, makes its engines idle and unloads its programs, in that order. That is so for a program that is killed too.
- **The driver finds out by itself whether the card can.** Firmware from before there were activations knows no `ACTIVATE`. So the first time a file asks for one, the driver asks the card which version of the host interface it speaks, on the control channel, and remembers it. If that is less than `SEVENTH`, an `ACTIVATE` is `EINVAL`, as any opcode that is not known, and the card is sent nothing. After a reset it is asked again, since the reset may have brought other firmware. If the card refuses the question, as one does that cannot write its answer to the host's memory, the `ACTIVATE` or `DEACTIVATE` is `EREMOTEIO`. The card is sent nothing then either, and nothing is remembered: the next request for an activation has the driver ask again. 💡 A card with no data channels is not asked: its one pair of rings is the file's, and the card answers for itself, with `UNKNOWN_OPCODE`.

**From Python**, `card.activate(handle)` raises what it does [on any host](card-engines.md#-from-python). The runtime takes the driver's `ENOENT` for the card's own `BAD_HANDLE`, and its `EINVAL` for an `ACTIVATE` for `UNKNOWN_OPCODE`. Its `EREMOTEIO` stays an `OSError` with that `errno`, because the card has said nothing of activations: the message says to ask again, and to reset the card if it goes on. Until then a run can name the program itself.

⚠️ A program that caught `FileNotFoundError` for a handle that is not its own any more, as from a second `unload`, now gets an `sp.AcceleratorError` whose `status` is `BAD_HANDLE`, as on every other host. One that makes the ioctls itself gets `ENOENT` as before.

### The card's ID, beside its users

🌱 On a [scale-up link](scale-up-link.md) a card is known by its **accelerator ID**, a number of ten bits which the host's **fabric manager**, the program that makes the cards and their links one fabric, gives it. That is one setting of the whole card, and on a card with data channels every file is one user's. So the card's PCI function has a file for it in sysfs, where Linux keeps the settings of a device, and the driver sends the card the request on the control channel, which is its own:

```sh
echo 0x3c > /sys/bus/pci/devices/0000:00:01.0/accelerator_id
```

- **It takes no channel**, so it works with every one in use, and the users' channels, programs and runs go on as they were. A card that is not enabled yet is enabled first, and booted if this driver boots it.
- **Root may write it, and nobody may read it.** Root can give another user the right, as with any file, so a fabric manager need not be root for this. What ID a card has it tells anyone who sends it an `IDENTIFY`.
- **The write returns once the card has answered.** That is soon, whatever its users run. If the card has not answered in 10 s it is `ETIMEDOUT`. ⚠️ The card has the request still, and nothing but a reset can take it back: it does as it was asked when it gets to it, though nobody is told. Write the ID again to be sure. Two writes are taken in their order, so the last one stands.
- **Two programs at once take turns**, each waiting for its own answer, and each for up to its own 10 s once its turn has come. An answer that came too late for one write is dropped by the next, and never taken for its own.
- ⚠️ **A reset takes the ID**, as it takes everything the card held, and so does the driver's going, since it resets the card. A fabric manager gives it again: `fabric.mend()` asks each card whether it has its ID, and does. One user's closing or another's coming leaves it.

| Errno | When |
|---|---|
| `EACCES` | The program may not write the file: `open` fails |
| `ENOENT` | The card has no data channels, and no such file: `open` fails. Also a card whose boot failed because a file of its images is missing: then it is the write that fails |
| `EINVAL`, `ERANGE` | What was written is not a number, or does not fit in ten bits; or not in 32 |
| `ETIMEDOUT` | The firmware does not answer, or does not say it is ready: it may have hung |
| `EIO` | The card was reset, or disabled, while the write waited |
| `ENODEV` | The driver let go of the card while it waited |
| `EREMOTEIO` | The card refused for a reason the driver does not know |
| `EINTR` | The program was killed |
| `ENOMEM` | The kernel has no memory for the request |
| a boot's own | The card boots from its host, and its boot failed: [the errors](#when-a-boot-fails) |
| `ENOTRECOVERABLE` | The card [died too often](#a-card-that-dies) for the driver to try it again |

💡 **Why a file, and not an ioctl.** An ioctl is made on an open file, and on such a card an open file has a data channel. A manager would hold one that a user could have, and could not come in at all with each in use. debugfs would not do either: it is for looking into a driver, and a machine may be without it. The driver does wait like `ENABLE`, looking at the card every millisecond instead of sleeping until its interrupt, because a card reset behind its back interrupts nobody.

A card with no data channels has no such file. Its one file has the control channel, and sends `ASSIGN_ID` itself. ⚠️ On a card that has them, the file comes a moment after `/dev/accel/accel0` does: a program that Linux starts for a new device should wait for the PCI function's `bind` event, by which it is there.

**From Python** it is `card.assign_id(0x3c)` on any card: the runtime uses whichever way the card has, so `sp.FabricManager` brings up both kinds. For a program that has the card's device not open, `socpuppet.accel.assign_id("/dev/accel/accel0", 0x3c)` does it by itself. A program that may not is told what to do by a `PermissionError`, one whose card does not answer in time by a `TimeoutError`, and one whose card was reset by `sp.CardWasReset`.

⚠️ A fabric manager also asks each card who it is, with `IDENTIFY`, and for that its `Card` has the device open: it takes one data channel for as long as it has the cards. `fabric.let_the_cards_go()` and closing them gives those back. [vLLM's operator](../vllm-plugin.md#when-the-operator-keeps-its-cards) keeps them on cards that have a channel to spare, and gives a card that was reset its ID while the card's other users are at work.

`tools/guest/give_a_card_its_id.py` plays all of this in the QEMU guest, and `tools/guest/share_the_blade.py` has a fabric manager bring two such cards up while a user of one has a run under way. Their test is `uv run pytest -n 0 tests/python/test_qemu_guest_gives_a_card_its_id.py`, and with 🎭 the stand-in for the cards' firmware they say:

```text
guest: id: with every channel in use: nothing fails, the ID 7; a program loaded before it right
guest: id: one that is no ID: EINVAL, EINVAL, the ID 7
guest: id: by nobody: EACCES
guest: id: in a long run: nothing fails, the ID 8, the run goes on; after a reset the ID None, given again nothing fails, the ID 12
guest: shared blade: beside spam's run: ready, and the run goes on
guest: shared blade: spam's: run ends ABORTED as spam has it, the job behind it right, the same program again right
guest: shared blade: the cards: IDs as given
guest: shared blade: their all-reduce: right
```

The rest of `give_a_card_its_id.py`'s scenes need a card that is slow to hear its users, which none of socpuppet's firmwares is. For them the test puts a fault into the stand-in: it looks at nothing else while a run is under way (`tests/python/slow_card.py`). Then the driver has something to be patient with, and says:

```text
guest: id: a long run in the way: ETIMEDOUT, and with the run over the ID 8; one that is no ID then EINVAL, another nothing, the ID 9
guest: id: many at once: nothing, EINVAL, nothing, EINVAL, nothing, EINVAL; the ID one of theirs
guest: id: given up on: each killed at once, the ring full; a reset done at once
guest: id: one more, which waits for room: EIO
guest: id: after that reset: the ID None, given again nothing fails, the ID 12
guest: id: a reset by a user: EIO
guest: id: a reset beneath: EIO
guest: id: a card that is not up: nothing fails, the ID 15, eggs's job right
guest: id: the driver goes: at once, the calls ENODEV, ENODEV
guest: id: its file then: gone
guest: id: the driver is back: the ID None, given again nothing fails, the ID 17
```

### A card reset behind its back

A card can be reset by something other than its driver: a crash, or a write to its `RESET` register through sysfs, which is how the tests play one. The card does not interrupt to say so: a reset puts back every register, the one that enables its interrupts among them. So the driver is not told, and a program learns of it by asking:

- **`DRM_IOCTL_SOCPUPPET_STATE` says the card is not enabled.** This is the question to ask, and the runtime asks it before each run and every 10 ms or so while it waits for one. It then counts the card's old handles stale (`sp.StaleHandle`) and a run in flight lost (`sp.CardWasReset`).
- **`DRM_IOCTL_SOCPUPPET_RECEIVE` fails with `EIO`** if the driver had taken responses from the ring: the card's end of the ring is back at slot 0, the two no longer agree, and what is in the slots is not an answer. ⚠️ If both happen to be at slot 0, the ring looks empty, and it is `EAGAIN` or `ETIMEDOUT` as if the card were slow. And a program already asleep in it sleeps until its timeout, since no interrupt comes.
- **`DRM_IOCTL_SOCPUPPET_ENABLE` starts again**: a card that boots from its host is booted, the rings are set up afresh, and the buffers of the requests the card never answered are let go.

🎓 A real driver would do more: a watchdog on each job, as DRM's scheduler has, that resets a card that stops answering and fails its jobs, and PCIe's error reporting to hear of a card that fell off the bus. This one has a card's own word when it stops, if the card [reports its errors](#the-cards-errors).

### A card found enabled

A driver disables its card, or resets it, as it lets go. A host that is killed has no time to, and one that is powered off does not take its drivers from their devices first. Its card stays enabled, its rings in memory that is no longer the host's, and goes on with whatever it was running. In the simulation that is a QEMU that was killed, whose card the next QEMU finds at the same socket. So the driver looks as it binds the card, before it lets the card's DMA through:

- **One that is enabled is reset**, and the kernel's log says so: `the card was left enabled by whoever had it before: it is reset`. Its programs, its users' channels and its runs are gone, and the new host's first program finds it as new.
- **That costs the card [its ID](#the-cards-id-beside-its-users) and its link**, which a fabric manager brings up again, and a card that boots from its host a boot. 💡 Disabling it would cost neither, but the card does not say when it has let go of its control channel's rings, and until then it may write to memory that is now somebody else's. Only a reset says that.
- **One that has died meanwhile** is reset too, once the log has [what it died of](#a-card-that-dies).
- **One that is not enabled is left as it is**, and keeps its ID. A second program that opens a card this driver has enabled disturbs nobody: the driver looks once, as it binds.

### A card that boots from its host

A card can be made with no flash, the memory that keeps its contents with the power off, and then it has only the program in its ROM at power-on. Its host hands it the rest: a **loader**, a small program whose one job is to fetch bigger ones, and then its **firmware**, which the loader asks for. How far the card has got is its **stage** (`STARTING`, `ROM`, `LOADER`, `FIRMWARE`), and what its ROM and its loader say on the way is its **boot log**. [The frontend's page](accelerator-frontend.md#a-boot-from-the-host) has the registers the two sides do that by. This driver is that host.

```mermaid
sequenceDiagram
    autonumber
    participant files as /lib/firmware
    participant driver as 🐧 socpuppet_accel
    participant card as the card
    driver->>card: RESET.CARD
    files->>driver: the loader and the firmware
    driver->>card: where the boot log goes, and which news to interrupt for
    card-->>driver: stage ROM
    driver->>card: the loader is here
    card-->>driver: log: "rom: … jumping to …" · accepted · stage LOADER
    loop a piece at a time
        card-->>driver: where are these bytes of the firmware?
        driver->>card: here
    end
    card-->>driver: log: "loader: … jumping to …" · accepted · stage FIRMWARE
    driver->>card: no log any more, and interrupt only for a stage
```

How to read it: time runs down the page. The solid arrows are the driver's register writes and file reads, and the dotted ones the card's news, each an interrupt. The bytes themselves the card fetches by DMA.

**The files.** Each is a [boot image](boot-image.md), a program's bytes behind a short header with a CRC, a sum that shows up damage. They are read again at every boot, so installing new firmware is copying a file and resetting the card:

```text
/lib/firmware/socpuppet/accelerator_loader.img
/lib/firmware/socpuppet/accelerator_firmware.img
```

`socpuppet boot-image` makes one of an ELF file, the format a linker writes. In a checkout, with the firmware built (`uv run firmware/build.py rom zephyr`), these are the two:

```sh
PYTHONPATH=python uv run python -m socpuppet boot-image build/firmware/loader_accelerator.elf -o accelerator_loader.img
PYTHONPATH=python uv run python -m socpuppet boot-image build/firmware/accelerator_socpuppet_accelerator.elf -o accelerator_firmware.img
```

🎓 `/lib/firmware` is where Linux's firmware loader looks for every driver's files (`request_firmware`), and `modinfo socpuppet_accel.ko` lists these two, which is how a distribution knows what to put in the archive a machine boots from. To keep them somewhere else, write the folder's path to `/sys/module/firmware_class/parameters/path`, as the simulated RISC-V host does.

**When it boots a card.** Whenever it finds one whose firmware does not run:

- **as it takes the card**, unless the firmware runs already, as after the driver was unbound and bound again;
- **at `DRM_IOCTL_SOCPUPPET_RESET`**;
- **at `DRM_IOCTL_SOCPUPPET_ENABLE`, if the card was reset [behind its back](#a-card-reset-behind-its-back)**, which nothing told the driver of;
- **when the card's CPU starts again by itself**, bitten by its [watchdog](watchdog.md) say, the timer that resets a CPU whose firmware has hung. That does interrupt, since the driver leaves the interrupt for the stage on. The boot starts at once, with a reset, so the card is no longer enabled and the run that was waiting is lost (`sp.CardWasReset`), and the next job finds the card booted.

A kernel thread does it, one for each card, so four cards boot side by side and nothing else waits. `/dev/accel/accelN` is there from the start: a program that enables the card meanwhile sleeps until the boot is over. A card that boots itself is never waited for, and is driven as it always was.

**What a program is told.** `DRM_IOCTL_SOCPUPPET_STATE` has a flag for a card the driver boots, `DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST`, and `card.boots_from_host` in Python reads it. The flag says what kind of card it is, not what the card is doing, so it never changes while the driver has the card. 💡 A fabric's manager needs exactly that. A card that boots itself comes back from a reset by itself, so the manager waits for its link. This one stays in its ROM until a program enables it, so the manager does that first: `card.recover()` enables the card, and the driver boots it. [The blade](../blade.md#-with-linux-as-the-host) and [the grid](../grid.md#-with-linux-as-the-head-node) show it.

**What the kernel's log says.** The card's own lines, as the card's:

```text
socpuppet_accel 0000:00:01.0: the card says: rom: loader_accelerator: 2145 bytes to 0x2003d000, jumping to 0x2003d000
socpuppet_accel 0000:00:01.0: the card says: loader: accelerator_socpuppet_accelerato: 20700 bytes to 0x20000000, jumping to 0x20000000
```

**The boot log** is the same text, kept by the driver until the next boot, whether the boot worked or not. It is in debugfs, Linux's file system for looking inside drivers, by the card's PCI address, for root alone:

```sh
mount -t debugfs none /sys/kernel/debug    # if it is not already
cat /sys/kernel/debug/accel/0000:00:01.0/boot_log
```

💡 debugfs and not sysfs, because a sysfs file holds one value and is a promise to every program ever after, and this is several lines for a person. It is empty for a card this driver did not boot, one it found running. A kernel without `CONFIG_DEBUG_FS` still has the lines in its log.

#### When a boot fails

`ENABLE` and `RESET` fail with an errno, `STATE` has the details, and the kernel's log has a line that says what to look at, with the card's last words under it when it had any:

| Errno | What happened | `STATE` says | The kernel's log says |
|---|---|---|---|
| `ENOENT` | A file is not there. Another errno of the firmware loader's comes through as it is | `boot_image`: which | `cannot boot the card: its loader, socpuppet/accelerator_loader.img, could not be read from /lib/firmware: -ENOENT` |
| `ENOEXEC` | The card refused an image | `boot_image`: which; `boot_result`: why, the card's own `IMAGE_RESULT` | `cannot boot the card: it refused its firmware, socpuppet/accelerator_firmware.img: BAD_CRC` |
| `ETIME` | The card said nothing for 10 s | `boot_stage`: where it stopped | `cannot boot the card: it has said nothing for 10 s, at its stage STARTING` |
| `ECONNRESET` | The card started again in the middle of its boot | `boot_stage`: `ROM` | `cannot boot the card: it started again by itself in the middle of its boot` |

A card whose boot failed is reset, so that it reads and writes nothing more of the host's memory, and is left at that: `ENABLE` goes on failing with the same errno, and does not try again. Mend the file, and `RESET` boots the card, as does unbinding the driver and binding it again.

⚠️ `ETIME` is this one, a boot. `ETIMEDOUT` is a card whose firmware runs and does not say it is ready.

🎓 **What it stands for**: drivers of datacentre accelerators do this at every probe, and most of what goes wrong with a new card goes wrong here, before there is a program to blame: a file left out of the boot archive, a loader of last year's, a card that is silent. A real driver also has the card check a signature on each image, so that only its maker's firmware runs, holds the boot as a whole to a time, and gives up on a card that starts again and again after its boots. This one leaves those out: a card's images carry a checksum and no signature, its only limit is on silence, and a card whose firmware starts it again every minute is booted every minute, with a warning each time.

#### From Python

The 🧵 runtime over the driver raises what it raises [over any host](accelerator-card.md#a-boot-from-the-host), from `open_card`, `card.reset()` and `card.recover()`:

```python
import socpuppet as sp
from socpuppet.accel import open_card

try:
    card = open_card("/dev/accel/accel0")
except sp.CardBootRefused as refusal:
    print(refusal.image, refusal.reason)  # "firmware", and one of the IMAGE_RESULT_* numbers
    print(refusal.boot_log)
```

| Errno | The error |
|---|---|
| `ENOEXEC` | `sp.CardBootRefused`, with `image` and `reason` |
| `ETIME` | `sp.CardBootStalled`, with `stage` |
| `ECONNRESET`, `ENOENT` and any other a boot ends with | `sp.CardBootError` |

- **`boot_log`**, the error's and the card's, is the file in debugfs. ⚠️ Root alone may read it, so for another user, or with debugfs not mounted, it is empty, and the kernel's log is where to look.
- **Opening the card again boots it again** after a failure, as over any host: the runtime asks for a `RESET` where it finds that the last boot failed. So mend the file and open the card.
- 🎓 **A missing file is where the two hosts differ.** The runtime with no firmware to give is asked for it by the card's loader, and says so, which is a refusal. The driver looks for both files before it starts, and the card never hears of it.

### The card's errors

A card made to report its errors says when something went wrong inside it: how bad it was, **corrected** (nobody noticed), **contained** (one user's run is lost) or **fatal** (the card has died), and which part of the card it arose in, its **source**. [The card's errors](card-errors.md) is the page about that. This driver is the one the card tells. It takes the card's event interrupt, and does [the seven things a host's driver has to](card-errors.md#what-the-hosts-driver-has-to-do), whether a program has the card open or not. A card that does not report errors is as it was: no interrupt for them, and none of the files below.

**Each error is a line in the kernel's log**, which `dmesg` shows. One of each kind:

```text
socpuppet_accel 0000:00:04.0: error 1: MEMORY CORRECTED, at 0x800000
socpuppet_accel 0000:00:04.0: error 2: MEMORY CONTAINED, at 0x1c0, hit channel 1
socpuppet_accel 0000:00:04.0: error 3: ENGINE CONTAINED, step 0, hit channel 2, failed request 3 on engine 1
socpuppet_accel 0000:00:04.0: error 4: LINK CONTAINED, the switch's port 0
socpuppet_accel 0000:00:04.0: error 5: MEMORY FATAL, at 0x10
```

The number is the card's own, from 1 at each reset. A corrected error is a warning to the kernel, a contained one an error and a fatal one critical, so `dmesg --level crit,err` leaves out what nobody has to act on. Errors that the card had no room to write a record of are a gap in the numbers, `(4 before it have no record)`, and a line that says how many there are. The line of a run that failed says which of the card's [engines](card-engines.md#when-something-goes-wrong) it was on, whatever its source, and so does that of any error of an engine's.

⚠️ The card's word for where its last record is, `EVENT_TAIL`, is not trusted. If the ring has no such slot, the driver says so once, reads no record until the tail is one that it has, and shows the counts as before.

💡 **A storm does not fill the log.** A memory chip on its way out corrects errors by the thousand. The driver uses the kernel's own rate limit: ten lines in five seconds, and then the kernel says how many it left out (`callbacks suppressed`). Each severity has a limit of its own, so a thousand corrected errors do not hide the one that was not. The counts have them all.

**The counts are files in sysfs**, in the card's folder there, a number in each, for anyone to read:

```text
$ cd /sys/class/accel/accel0/device
$ grep . errors/memory_* errors_total/memory_*
errors/memory_contained:0
errors/memory_corrected:1000
errors/memory_fatal:0
errors_total/memory_contained:1
errors_total/memory_corrected:1002
errors_total/memory_fatal:0
```

| Folder | Has |
|---|---|
| `errors/` | How many since the card was last reset, from its registers: a file for each source (`memory`, `link`, `engine`, `firmware`, and `sensor` on a card that has [sensors](#how-hot-the-card-is)) and severity (`corrected`, `contained`, `fatal`), and `without_record`, how many of them no record was written of |
| `errors_total/` | The same, but for the last, for as long as this driver has had the card: it reads the counts just before each reset of its own. ⚠️ What a card had just before somebody else's reset is lost |

🎓 PCI Express has the same in Linux, for a link's errors: `aer_dev_correctable` and its two siblings, in the same folder. Those have a line for each kind of error. Here it is one number a file, which is sysfs's own rule, and what a program that collects such counts likes best.

**From Python**, `card.errors()` gives these counts as an [`sp.CardErrors`](card-errors.md#reading-them-from-python), whoever the program runs as. ⚠️ Its `records` are empty here. A card has one event ring and may have many users, and a record that one of them took would be lost to the rest, so the log is where they go.

#### A card that dies

A card that has had a fatal error has stopped, and only a reset mends it. The driver does that by itself, at once:

1. It logs the error, and the death, on a line that no rate limit holds back: `the card died: MEMORY, at 0x10. It is reset, and its users' programs are gone`. A firmware that hangs has nothing to say, so the card's watchdog says it: `the card died: FIRMWARE, which hung, and its watchdog bit`.
2. It ends every request in flight. `SEND`, `RECEIVE` and `ABORT` fail with `EIO` and `poll` wakes, as after [any reset](#several-users-of-one-card), on a card with no data channels too. What is different is that `STATE` says why: `fatal` and `fatal_where` are what the card died of, until the file is enabled again.
3. It adds the counts to the totals, resets the card, and [boots it](#a-card-that-boots-from-its-host) if it boots from its host. One that dies in the middle of a boot is booted from the start.

A program sees what it sees [over any host](card-errors.md#reading-them-from-python): its run raises `sp.CardWasReset`, or `sp.ChannelLost` on a channel, whose `death` says what of. `card.recover()`, or the next request, has the use of the card again, and its programs have to be loaded again.

**A card that keeps dying is left down.** After three deaths running, with no request answered in between, the driver says so and brings it up no more: `ENABLE` fails with `ENOTRECOVERABLE`, which the runtime raises as `sp.CardKeepsDying`. A `RESET`, `card.reset()`, tries again. On a card with data channels that takes root.

🚧 **Not here yet**: a tracepoint for each error, which is how the kernel's RAS (reliability, availability and serviceability) tools, such as `rasdaemon`, collect errors as data and not as lines of text. 🎓 The kernel's EDAC subsystem counts memory errors too, but those of the host's own memory controllers, which a card's memory is not behind.

`tools/guest/read_a_cards_errors.py` has all of this happen in the QEMU guest, and its test is `uv run pytest -n 0 tests/python/test_qemu_guest_reads_a_cards_errors.py`.

#### A workload that crashes

One of the card's engines can crash or hang by the work it is given, and the rest of the card goes on. [The card's crashes](card-crashes.md) is the page about that: the card stops the workload, resets that engine alone, and says so. The driver's part is small, because nothing has to be mended:

- **The user whose run it was** has the answer `CRASHED` to it, by `RECEIVE`, like any other answer. No call fails, and `card.restart()` has the workload back ([from Python](card-crashes.md#-from-python)). Nobody else notices. It is not one of the card's deaths.
- **The log** says which engine, how, and at which step:

```text
socpuppet_accel 0000:00:04.0: error 1: ENGINE CONTAINED, engine 0 trapped at step 1, hit channel 1, failed request 4; its dump has 400 bytes
```

- **The dump** is what the card saved of the engine just before the reset: its registers, the steps around the crash and the start of the numbers it was working on. The driver gives the card 64 KiB of the host's memory to write it in, right behind the ring of its errors, and hands a copy to 🐧 **devcoredump**, the kernel's collector of such dumps. That makes a file of it, which root alone may read:

```text
# ls /sys/class/devcoredump/
devcd1  disabled
# cp /sys/class/devcoredump/devcd1/data crash.bin
# python3 -c 'import socpuppet as sp; print(sp.CrashDump.from_bytes(open("crash.bin", "rb").read()))'
Crash dump: engine 0 trapped at step 1, of 3 steps
...
# echo seen > /sys/class/devcoredump/devcd1/data
```

⚠️ **The collector keeps one dump for each card**, until somebody writes to the file, as the last line does, or for five minutes. Another that comes meanwhile is thrown away, and the log's line does not know. ⚠️ A dump has a user's numbers in it, so the log says how long it is and nothing of what is in it.

💡 **When there is no dump**, the line in the log ends before "its dump". The card's firmware may be from before there were any (`INTERFACE_VERSION` less than `EIGHTH`), the kernel may be built without the collector, there may have been no memory for the room, or a second engine crashed before the driver had taken the first one's.

🧪 [The card crashes lab](../labs/card-crashes.md#8-linux-keeps-the-dump-) does this at the guest's console. `tools/guest/outlive_a_crash.py` has all of this happen in the QEMU guest, and its test is `uv run pytest -n 0 tests/python/test_qemu_guest_outlives_a_crash.py`.

### How hot the card is

A card made with sensors says how hot it is and how much power it draws, and what it does when that is too much. [The card's telemetry](card-telemetry.md) is the page about that. 🐧 Linux has one interface for such numbers, **hwmon** (hardware monitoring), which a computer's own temperatures and fans are in too. This driver gives hwmon the card, and hwmon makes the files, for anyone to read:

```text
$ cd /sys/class/accel/accel0/device/hwmon/hwmon*
$ grep . temp2_* power1_input
temp2_crit:100000
temp2_crit_alarm:0
temp2_crit_hyst:95000
temp2_fault:0
temp2_input:45500
temp2_label:engines
temp2_max:90000
temp2_max_alarm:0
temp2_max_hyst:85000
power1_input:60000000
```

The engines are at 45.5 °C, and the card draws 60 W: hwmon counts in thousandths of a degree and in millionths of a watt. [The table of them all](card-telemetry.md#what-the-kernels-driver-has-to-do) says what each one is. Every monitoring tool knows these names, so `sensors`, the usual command for it, needs no word of the puppet's.

- **`temp2_max` is the limit that root may set**, past which the card warns. `echo 80000 > temp2_max` has the engines' be 80 °C. What it reads back is what the card made of it: a limit that makes no sense becomes the nearest that does. The driver sets it again after every reset, and the card has its own again once the driver lets go of it. If the card's firmware does not take it in a second, the write fails with `ETIMEDOUT`.
- **A card that is down says nothing of how hot it is**: `temp2_input` fails with `ENODATA`, and so does every alarm. Its limits can be read and set all the same. ⚠️ A card that [keeps dying](#a-card-that-dies) is down only if it boots from its host. One with its firmware in flash or ROM has started again with the last reset, and though nobody may use it, it goes on saying how hot it is.
- **Past a limit, the card has an error**, whose source is `SENSOR`, and it is a line in the log and a count like any other:

```text
socpuppet_accel 0000:00:04.0: error 1: SENSOR CORRECTED, engines at 91.5 C, its warning limit is 90.0 C
socpuppet_accel 0000:00:04.0: error 2: SENSOR CONTAINED, engines at 100.0 C, its critical limit is 100.0 C, hit channel 1, failed request 7 on engine 0
socpuppet_accel 0000:00:04.0: error 3: SENSOR CORRECTED, the memory's sensor does not answer
```

**From Python** it is `card.telemetry()`, in degrees and watts, and it works for any user. `card.set_warning("engines", 80.0)` sets a limit, for root, and returns what the card made of it; anyone else has a `PermissionError` that says so. hwmon has no file for three of the things that the runtime can say of a card whose registers it works itself, and here [each is `None`](card-telemetry.md#-from-python).

**A program can sleep until an alarm goes off.** It reads the alarm's file, and waits for news of it with `poll`:

```python
import select

with open("/sys/class/accel/accel0/device/hwmon/hwmon0/temp2_max_alarm") as alarm:
    alarm.read()                                    # what it says by now is no news
    waiting = select.poll()
    waiting.register(alarm, select.POLLPRI)
    waiting.poll()                                  # asleep, until the engines are too warm
    alarm.seek(0)
    print(alarm.read())                             # 1
```

⚠️ Nobody is woken when it has cooled: the card does not say, so a program that waits for that looks now and then. And an error with no record wakes nobody either: one that the card had no room for, or one from the first moment after a reset, when a limit is passed before the driver has set up the ring that the records go in. Both are counted, and the alarm's file says 1.

💡 **Nobody has to use the card for it to be watched.** Once the firmware of a card with sensors is up, after the driver has taken it and after each reset, the driver enables the card's control channel by itself, and sets up the ring for its errors. ⚠️ A card with no [data channels](accelerator-frontend.md#channels) has only the one channel, which is for the program that opens it. So while no program has it enabled, its files say how hot it is, but an alarm wakes nobody and is no line in the log.

💡 **When the files come.** The driver gives hwmon the card once its firmware has looked at the sensors for the first time, a moment after it has come up. So on a card that boots from its host they come after the boot. A card with no sensors, or with firmware from before there were any, has no files. If a `RESET` boots newer firmware, they come then.

🧪 [The card telemetry lab](../labs/card-telemetry.md#9-linux-has-it-in-files-) does this at the guest's console. `tools/guest/watch_a_cards_heat.py` has all of this happen in the QEMU guest, and its test is `uv run pytest -n 0 tests/python/test_qemu_guest_watches_a_cards_heat.py`. It runs them on the card's Zephyr firmware and on 🎭 the stand-in for it, each started from the card's ROM and booted by the driver. What the real firmware never does, such as not taking a limit, is played by the stand-in alone.

### 🎭 The switch: its interrupt is the kernel's, its registers a program's

The scale-up switch's management function (device 0x5CA1) has registers and one interrupt, which says that a link has changed. The program that knows what to do about that, the fabric manager, is in user space. 🎓 NVIDIA's Fabric Manager is a daemon in user space that reaches NVSwitch through a management interface, and UALink's switch agents are the same. So the work is split between the program and the kernel:

- **The registers are the program's.** It maps the function's BAR0 through sysfs, Linux's own `/sys/bus/pci/devices/<address>/resource0`, with `socpuppet.sysfs.SysfsFunction`, and `UserSpaceHost.open_switch` gives the fabric manager its switch driver over it.
- **The interrupt is the kernel's to take**, since sysfs hands a program none. The module has a second, small driver for the switch, `socpuppet_switch`, which takes it and wakes whoever waits.

They meet in **UIO** (userspace I/O), Linux's framework for a device whose driver is a program. The switch becomes a file, `/dev/uio0` say, that `select` and `poll` find readable once the switch has interrupted, and `socpuppet.link_interrupts.LinkInterrupts` is that file for a `UserSpaceHost` to wait on.

```mermaid
flowchart TB
    subgraph user["a program in user space"]
        direction TB
        fm["🧵 sp.FabricManager"]
        cards["sp.Card × 4<br/>over AccelCardDriver"]
        sysfs["SysfsFunction<br/>(socpuppet.sysfs)"]
        links["LinkInterrupts<br/>(socpuppet.link_interrupts)"]
        fm --> cards
        fm --> sysfs
        links -. "wakes" .-> fm
    end
    subgraph kernel["🐧 the kernel"]
        direction TB
        accel["socpuppet_accel<br/>owns each card"]
        pci["Linux's own PCI core:<br/>/sys/bus/pci/devices/…/resource0"]
        uio["socpuppet_switch, by UIO:<br/>/dev/uio0"]
    end
    cards -- "ioctl" --> accel
    sysfs -- "mmap of BAR0" --> pci
    uio -. "readable" .-> links
    accel --> c["the four cards"]
    pci --> sw["🎭 the switch's management function<br/>device 0x5CA1: registers, and one interrupt"]
    sw -. "MSI-X: a link has changed" .-> uio
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class sw standin
```

How to read it: the solid arrows are the program reaching the hardware, and the dotted ones the hardware reaching the program. The fabric manager reaches the cards through their driver, because they have DMA to be owned, and the switch's registers straight from sysfs. When a link changes, the switch sends its one message, the switch's driver takes it, and UIO wakes the manager, which reads in the switch's registers which link it was.

```python
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.sysfs import SysfsFunction, functions

# host is the UserSpaceHost and cards the four sp.Card of the section above, and sp is socpuppet.
(address,) = functions(device=SWITCH_DEVICE_ID)
with SysfsFunction(address) as switch, LinkInterrupts(address) as links:
    host.take_interrupts_of(links)
    manager = sp.FabricManager(host.open_switch(switch), cards, interrupt=host.interrupt)
    host.carry_out(manager.bring_up([0x10, 0x11, 0x12, 0x13]))
```

- **The driver touches no register**, not even to acknowledge: the switch sends a message once for however many links have changed, and what changed stays in its registers until the manager clears it ([the rules](scale-up-switch.md#what-it-does)).
- **Any number of programs may be woken**, each told of what came since it opened the file. ⚠️ But whether a link interrupts at all is the switch's `INTERRUPT_ENABLE`, and that is one fabric manager's to write: two that watch would turn it off for each other.
- **When the driver lets go of the switch**, a program that waits is woken and told so, by an `OSError`, and does not sleep on.
- ⚠️ **UIO's number is not the switch's**: `/dev/uio0` is whichever function came first. `LinkInterrupts` takes a PCI address, and looks the file up in the function's own folder in sysfs, `uio/`.

### The forwarder is shared the same way

A chip of the [grid](../grid.md) has a [forwarder](scale-up-forwarder.md), and its registers are not a function of their own: they are in the card's BAR0, at the offset its `FORWARDER` register says, and the driver has that BAR. The grid's fabric manager reaches them through sysfs all the same, mapping `resource0` beside the driver, as root:

```python
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.sysfs import SysfsFunction

# host is a UserSpaceHost, and accel0 the card at this address.
with SysfsFunction("0000:00:01.0") as function:
    forwarder = host.carry_out(forwarder_of(host.place(function)))
```

It is safe because the two never meet. The driver touches the frontend's registers and none of the forwarder's, the manager touches the forwarder's alone, and a forwarder does no DMA. Its interrupt, a link to a neighbour having changed, is the MSI-X vector after those of the card's channels, which is the second on a card with no [data channels](accelerator-frontend.md#channels): the card's driver takes it too, and hands it on by UIO exactly as the switch's is, so a grid's manager has a `LinkInterrupts` for each card, whichever program has the card open. The registers are one manager's to write: `ROUTE_ID` and `ROUTE` are a pair, so two programs writing tables at once would mix them. Any number may read `READY`, which is one register.

- ⚠️ **It needs root, and a kernel built without `CONFIG_IO_STRICT_DEVMEM`**, which keeps every program out of registers a driver has. It is off by default, a distribution's kernel may have it on, and `tools/guest/linux.config` holds the guest's kernel to having it off.
- 🎓 **A production driver would own these registers**, and offer a fabric manager a narrow way in: calls to read a chip's links and write its table, for a process with the right privilege, with the kernel making each table's writes one step. That is worth having for a manager that does not run as root. Today a call would only pass a register's number through, and the driver would be the longer for it.

### On the simulated RISC-V host

The simulated RISC-V host is the one that verifies: Linux, the driver, the 🧵 runtime, the fabric manager and the cards' firmware are in one simulation there (one SystemC kernel, which is the simulator's scheduler and nothing to do with Linux's kernel), with one clock and no socket between them. The [blade](../blade.md)'s work runs on it as in the QEMU guest: the driver binds the four cards, the fabric manager brings the fabric up through the switch's management function, and the cards answer the small transformer's prompt, split both ways and on one card, with the tokens numpy gives.

```mermaid
flowchart TB
    subgraph kernel["one SystemC kernel"]
        direction TB
        subgraph hostg["the host: host(cards=4, root_ports=True, scale_up=True)"]
            direction TB
            hart["RISC-V hart: QBox's, or the interpreter<br/>🐧 Linux · socpuppet_accel · Python · 🧵 the runtime"]
            rp["root ports 0 to 3"]
            rp4["root port 4"]
            hart --> rp
            hart --> rp4
        end
        cards["the four cards<br/>🎭 the stand-in for their firmware,<br/>or Zephyr on a CPU of each card's own"]
        fn["the switch's management function"]
        sw["🎭 the scale-up switch"]
        rp -- "PCIe" --> cards
        rp4 -- "PCIe" --> fn
        fn --> sw
        cards <== "scale-up links" ==> sw
    end
    share["a directory of this machine<br/>the modules, Python and numpy,<br/>the guest's own programs"]
    share -. "9p" .-> hart
    classDef standin fill:#fde68a,stroke:#b45309,color:#000
    class sw standin
```

How to read it: the large box is one simulation, in one process. Linux reaches the cards and the switch beneath root ports, by PCIe (thin lines), and the cards reach each other across the switch (the thick line), with the host on no part of that road. The dotted line is the one thing from outside: the share, a directory of this machine's that Linux mounts (by 9p, a protocol for serving files, over virtio).

**Building it.** `uv run tools/build_host_driver.py` builds what the host needs and lays it out in the share. Four things go in:

- **The kernel's accelerator subsystem.** The Linux that socpuppet's firmware builds for the simulated RISC-V host leaves it out, and builds DRM, the kernel's graphics subsystem that the accelerator one is part of, as a module. The tool builds that module again with the subsystem in.
- **UIO**, a module by itself, which the driver wakes a fabric manager by.
- **This driver**, beside them. All three are built against the firmware's own build of Linux and with the same compiler (LLVM), so they load into the released kernel unchanged.
- **Python and numpy for riscv64**, from Alpine, the small Linux distribution the host's root filesystem is. 🎓 Python's package index has numpy built for x86-64 on Alpine's C library (musl) and not for riscv64, so numpy comes from Alpine itself, with the three libraries it links to: OpenBLAS, `libstdc++` and `libgcc`.

The tool compiles all the Python to bytecode on this machine, which saves the host about three minutes of doing so on the interpreter.

**Running it.** On QBox's hart (QEMU's CPU inside SystemC, [its page](qbox-cpu.md)), in a build with it, or on the interpreter in any build, where the test takes over half as long again:

```sh
uv run tools/build_host_driver.py
SOCPUPPET_CPU=qbox_cpu uv run pytest tests/python/test_linux_card_driver.py    # QBox's hart
uv run pytest tests/python/test_linux_card_driver.py                           # the interpreter
```

The last of its tests has a card that boots from its host. Its two files are on the share too, in `firmware/`, which Linux is told to look in before the driver's module is loaded, so the root filesystem is as it was.

The programs are the QEMU guest's own, unchanged: `tools/guest/answer_the_prompt.py` brings the fabric up and has the cards answer. By hand, at Linux's prompt with the share mounted at `/mnt` and the modules loaded, as the test does it:

```text
# LD_LIBRARY_PATH=/mnt/usr/lib PYTHONHOME=/mnt/usr /mnt/usr/bin/python3 /mnt/programs/answer_the_prompt.py
guest: fabric of 4 cards through the switch: ready; left out none
guest: tokens tensor parallel: em?kkkkk
guest: tokens pipeline parallel: em?kkkkk
guest: tokens one card: em?kkkkk
```

**How long it takes**, in seconds on the wall of a 24-core desktop, with other work running (the simulation itself is one thread):

| Part | QBox's hart, 🎭 the stand-in | QBox's hart, Zephyr | The interpreter, Zephyr |
|---|---|---|---|
| Linux to its prompt, and the modules loaded | 17 | 17 | 69 |
| Python started, socpuppet and numpy imported, the fabric up | 84 | 82 | 116 |
| Eight tokens, tensor parallel | 3.3 | 3.7 | 4.1 |
| Eight tokens, pipeline parallel | 0.3 | 0.4 | 1.2 |
| Eight tokens, one card | 0.1 | 0.1 | 0.5 |

💡 Nearly all of it is Python importing modules; the job itself is seconds, and the four Zephyr CPUs add under a second to it, since each sleeps until its card has work. ⚠️ These are this machine's times, and say nothing of a real card's.

⚠️ **A register has to be read whole.** Python's `memoryview` reads a 32-bit item a byte at a time on RISC-V, which the switch's registers refuse and x86-64 hides, so `SysfsFunction` makes each access with a call of CPython's that is one load or one store ([upstream.md](../upstream.md#cpython)).

A BO there is 4 MiB at most (below). The transformer's programs fit with room to spare, the largest 148 KB; the quarters of stories42M, the language model [vLLM serves](../vllm-plugin.md#the-model), are 40 MB each and do not, so vLLM's model stays with the QEMU guest.

## What it leaves out

- **Big programs, past 4 MiB, without CMA.** A BO is one stretch of memory the card reaches in one DMA, since a request names one buffer and the card has no scatter list. 🎓 An IOMMU is the part of a computer that gives a device addresses of its own for the host's memory; without one, a BO is memory physically in one piece, which the kernel's page allocator hands out at most 4 MiB of.
  - **In the QEMU guest** the kernel sets aside 128 MiB of its 512 for the contiguous memory allocator (CMA) at boot, so its BOs can be that big, and `tools/guest/load_a_big_program.py` loads a program of 32 MiB. A model of hundreds of megabytes, such as SmolLM2-135M's 538 MB, needs a guest with more memory and a bigger CMA.
  - ⚠️ **On the simulated RISC-V host** the kernel is the firmware's own, which has no CMA, and only DRM's module and UIO's are built beside it, so a BO there is 4 MiB at most.
  - 🚧 **With an IOMMU**, the driver could pin the program's own pages and map them to one stretch of the card's addresses, with no copy and no limit but the IOMMU's. That, or a card that loads a program in pieces, is the way to a model of hundreds of megabytes.
- **A file for a power meter that does not answer.** hwmon has none, as it has `temp1_fault` for a temperature, so a meter that falls silent wakes whoever waits for `power1_max_alarm`, and then `power1_input` fails with `ENODATA` and the kernel's log says why.
- 🚧 **A tracepoint for each of the card's errors**, and with it the kernel's RAS tools, [as above](#a-card-that-dies).
- **Fairness between users, and walls.** Each has a turn at the card, and [no more](accelerator-card.md#what-it-leaves-out): a user with long runs holds up the others that have no [engine of their own](#an-engine-of-ones-own), and one can fill the card's memory.
- **Which link changed, from the kernel.** A program is woken, and reads the registers to find out. A real switch's driver reads its own event registers, counts the events by kind and may slow down a link that will not settle; this one only passes the interrupt on.
- **Hot-plug.** A card that goes away is unplugged from DRM, and a program waiting on it wakes; a card that comes back is not tested.
- **Power management.** A card is on, or being reset.
- **Signed firmware, and a limit on a card that starts again and again**, [as above](#when-a-boot-fails).

## Under the hood

- `drivers/accel/socpuppet/` is the module, `socpuppet_accel.ko`: `card.c` is the card's driver, `channel.c` a channel's rings, `boot.c` its boots, `errors.c` its errors, `telemetry.c` what its sensors say, `switch.c` the switch's, and `links.c` what both do with a link's interrupt. `uapi/drm/socpuppet_accel.h` is its user API, and `Kbuild` how it builds. The kernel's own style holds there, not the C++'s ([style.md](../style.md#c-for-linux)): `scripts/checkpatch.pl --strict` is clean, and it builds with `W=1` and every warning an error.
- 🎓 Its licence is `GPL-2.0-only OR MIT`, the user API's the same with the syscall note: a module must be GPL-compatible to use the kernel's own exports, and MIT keeps it open to the rest of socpuppet's licence.
- `python/socpuppet/accel.py` is the runtime's driver over it, `python/socpuppet/sysfs.py` has the registers of the switch and of a card's forwarder, and `python/socpuppet/link_interrupts.py` their interrupts.
- `tests/python/test_qemu_guest.py` boots the QEMU guest with the module, on both firmwares, `tests/python/test_qemu_guest_boots_cards.py` with cards that boot from their host, `tests/python/test_qemu_guest_shares_a_card.py` with a card that several users share, `tests/python/test_qemu_guest_gives_a_card_its_id.py` with one that is given its ID beside them, `tests/python/test_qemu_guest_reads_a_cards_errors.py` with one that has errors and dies, `tests/python/test_qemu_guest_outlives_a_crash.py` with one whose workloads crash, `tests/python/test_qemu_guest_watches_a_cards_heat.py` with one that gets hot, on both firmwares, and `tests/python/test_linux_card_driver.py` the simulated RISC-V host. `tests/python/test_accel.py` compiles the user API's header and holds `socpuppet.accel`'s ioctl numbers and flags to it.
