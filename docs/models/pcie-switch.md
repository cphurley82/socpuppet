# PCIe switch

`sp.PcieSwitch(devices=n)` · C++ `socpuppet::PcieSwitch` · registry name `pcie_switch` · board `host(drive_blocks=..., drives=8, root_ports=True, pcie_switch=True)`

## What it stands for

A box of ports that lets many devices share one PCIe link of the host's. 🎓 PCIe is how a computer talks to its plug-in devices, and a PCIe link joins two things and no more. A host has only so many places for a link to start, its [root ports](pcie-root-port.md), so a server with dozens of drives or accelerators puts switches between: one link goes in, and one comes out for each device. Broadcom's and Microchip's switch chips are what a server has.

💡 A switch is no new kind of thing. It is made of *bridges*, and so is this model: a bridge is a function with a bus above it and a bus beneath, which passes down only what the host has told it is beneath. A root port is one. A switch has one that faces the host, the *upstream port*, then a bus inside the switch, and on that bus a *downstream port* for each device, each with a bus of its own beneath it.

It is not the [scale-up switch](scale-up-switch.md), where accelerator cards meet to reach each other's memory without the host.

## What it does

```mermaid
flowchart TB
    rc["root complex"] --> rp["root port<br/>00:00.0"]
    rp == "link<br/>bus 1" ==> up
    subgraph sw["sp.PcieSwitch"]
        up["upstream port<br/>01:00.0"]
        d0["downstream port 0<br/>02:00.0"]
        d1["downstream port 1<br/>02:01.0"]
        d2["downstream port 2<br/>02:02.0"]
        up -- "bus 2" --> d0
        up -- "bus 2" --> d1
        up -- "bus 2" --> d2
    end
    d0 == "link<br/>bus 3" ==> a["a drive<br/>03:00.0"]
    d1 == "link<br/>bus 4" ==> b["a drive<br/>04:00.0"]
    d2 -. "link<br/>bus 5" .-> c["nothing"]
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    classDef way fill:#bbf7d0,stroke:#15803d,color:#000
    class rc,d0,d2 pcie
    class rp,up,d1,b way
```

How to read it: an address like `04:00.0` is bus, device and function, and thick arrows are PCIe links. The green boxes are the way to the drive on bus 4, for both kinds of access:

- **A configuration access**, the host reading who is at `04:00.0`, is routed by its bus number. The root port has been told that buses 1 to 5 are beneath it, the upstream port that 2 to 5 are, and downstream port 1 that bus 4 is. Until then the access is marked *type 1*, for a bridge to pass on; downstream port 1, right above bus 4, makes it *type 0*, for the device at the end of its link.
- **A memory access**, the host reading one of that drive's registers, is routed by its address. The root port's window (the range of addresses the host gave it) holds the address, the upstream port's does, and so does downstream port 1's and no other's. The other drives are never asked.

```python
rc = platform.add("rc", sp.PcieRootComplex(root_ports=True))
switch = platform.add("switch", sp.PcieSwitch(devices=3))
connect_the_link(platform, rc, switch, device=0)            # the switch's own link
add_behavioral_drive(platform, switch, blocks=64, group=platform.group("ssd"), device=0)
add_behavioral_drive(platform, switch, blocks=64, group=platform.group("ssd1"), device=1)
```

A switch's links to its devices are named as a root complex's are, so whatever goes on a root complex's link, a drive or an [accelerator card](accelerator-card.md), goes on a switch's by the same function (`socpuppet.boards.drive`, `socpuppet.boards.accelerator_card`).

- **Found as a switch.** Each port says it is a bridge from one PCI bus to another (class `0x060400`, header type 1), made by socpuppet (vendor `0x5350`), the upstream port as device `0x5355` and a downstream port as `0x5344`. Its one capability is PCI Express, saying upstream port (5) or downstream port (6), which is how a host tells a switch from other bridges.
- **Bus numbers and windows from the host.** The host writes them into every port, as it does into a [root port](pcie-root-port.md#what-it-does): three bus numbers, and a window of whole MiBs. The upstream port's have to hold all of its downstream ports'.
- **An access nobody is there for.** A configuration access to a place on the inside bus past the last port, to the bus beneath a port with nothing on it, or to a bus the upstream port was not told of, reads as empty: all ones. A memory access outside the upstream port's window, or outside every downstream port's, reaches no device and gets an address error.
- **What a device sends** (its DMA, meaning its own reads and writes of the host's memory, and its interrupts, which are writes too) goes up as it came, marked with the requester ID that says which function sent it: the drive on bus 4 is `0x0400`. So an [IOMMU](iommu.md) knows a device beneath a switch as it knows any other. It passes only once the host has made both bridges on the way *bus masters*, and is refused with an error until then.
- **A debugger's look** goes both ways, by the same routes.

🧵 `sp.PcieHost`'s `scan()` numbers the buses, beneath each bridge before along the bus, and `open_window` opens each port's window: the root port's and the upstream port's with room for everything beneath, then each downstream port's inside them ([pcie-host.md](pcie-host.md#eight-drives-beneath-a-switch)). For accelerator cards `bring_up_the_cards()` does all of it, however many switches are above them.

🐧 Linux needs nothing of socpuppet's. Its PCI core finds a `PCIe Switch Upstream Port` and a `PCIe Switch Downstream Port` for each device, numbers the buses, opens every window itself (8 MiB in the root port and the upstream port, 1 MiB in each downstream port), and its NVMe driver uses eight drives beneath one root port, on buses 3 to 10, each with interrupts of its own (`tests/python/test_linux_nvme.py`).

## How many

- **Downstream ports: 1 to 32.** They are the devices of the bus inside the switch, and a bus has room for 32.
- **Switches beneath switches**, by a switch's own link to a downstream port of another. The contract suite holds one two deep. Nothing limits the depth but bus numbers.
- **Buses: 256**, for a whole root complex. Each switch takes two, the one its link is on and the one inside it, and each device one. Each bus takes 1 MiB of the root complex's configuration window, and each device at least 1 MiB of the memory window. 64 cards beneath two switches of 32, each beneath a root port, are 69 buses: that is [the grid](../grid.md) at 8 by 8, whose host has windows for all 256.
- **On the host board: 13** devices beneath the one switch ([address-map.md](../address-map.md)).

## On the host board

`host(drive_blocks=4096, drives=8, root_ports=True, pcie_switch=True, ram=128 * 1024 * 1024)` has one root port, the switch beneath it (`io.pcie_switch`, `board.pcie_switch`), and the drives beneath the switch. The RAM is for Linux, which runs out with drives in the board's usual 64 MiB ([linux.md](../linux.md#ram-for-a-host-with-drives)). Beside the drives or instead of them, `cards=` puts accelerator cards beneath the switch, and `scale_up=True` the management function of the cards' scale-up switch, which takes one of the thirteen places. The devicetree says no more than for root ports, since a host finds a switch by scanning: only the two windows differ. ⚠️ For Linux only: socpuppet's Zephyr driver for the root complex knows the flat bus.

## What it leaves out

- **Peer to peer.** 🎓 A real switch can send one device's access straight across to another beneath it. Here everything a device sends goes up to the root complex, which is what a real switch does when the host switches on ACS (access control services) so that an IOMMU sees every access. The switch has no ACS capability to say so with.
- **Hot-plug, link-down and reset.** Every link is always up, a downstream port says nothing of a slot, and there is no secondary bus reset. A port with nothing beneath it is one whose bus reads as empty.
- **Speed, width and time.** No link speed or width is negotiated, the link registers read as zero (🐧 so Linux remarks on `0.000 Gb/s available PCIe bandwidth` for each drive, and carries on), and passing through a switch takes no simulated time: no queues, no credits, no arbitration between ports.
- **AER and power management**: no advanced error reporting, no low-power states, and no interrupts of the ports' own.
- **I/O and prefetchable windows**, as on the root port: everything beneath has its registers below 4 GiB.
- **A management port.** Many real switches have a function of their own to configure them by. This one has only its bridges.
- **A flat root complex above.** It has no bridge, so a host would find the upstream port and nothing beneath it. Give the root complex `root_ports=True`.

## Its tests

`tests/cpp/contracts/pcie_switch_contract.h` is what a host and the devices beneath rely on, held by a switch beneath a root port and by one beneath another switch:

```bash
uv run ctest --preset fast -R PcieSwitch
uv run pytest tests/python/test_pcie_switch.py
```

The second has the Python host find eight drives and use each, and two accelerator cards answer from beneath a switch. Linux's turn takes a minute and a half: `uv run pytest tests/python/test_linux_nvme.py -k Switch`, and behind the IOMMU `uv run pytest tests/python/test_iommu.py -k Switch`.

## Under the hood

`src/socpuppet/models/pcie_switch.h` is a `PcieBridgeRegisters` for the upstream port and a `PcieBusOfBridges` for the downstream ports (`src/socpuppet/core/pcie_bridge_registers.h`, `pcie_bus_of_bridges.h`): the classes the root complex's root ports are.

⚠️ This is modelled from public sources, Linux's `include/uapi/linux/pci_regs.h` and its PCI core among them, and makes no claim to conform to the PCI specifications. socpuppet looked for an open switch to borrow first. Of the projects in the build and their siblings, VCML and AMD's libsystemctlm-soc have no switch; QEMU's, which QBox could wrap, is GPL and needs QEMU's object model, so it cannot be in the wheel; and gem5 has bridges and switch ports, under a BSD licence, that are objects of gem5's own simulator and speak its ports and packets, not TLM. Two SystemC models on GitHub, `tlmer/pcie_switch` and `Pufferfish/tlm-of-a-pcie-rootcomplex-systemc`, carry no licence, and the first ships its model as a binary. The bridge was here already, so the switch is made of it.
