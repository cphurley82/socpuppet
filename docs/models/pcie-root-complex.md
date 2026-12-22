# PCIe root complex

`sp.PcieRootComplex(devices=1, root_ports=False)` · C++ `socpuppet::PcieRootComplex` · registry name `pcie_root_complex`

## What it stands for

The host's end of PCI Express. 🎓 PCIe is how a computer talks to its plug-in devices: graphics cards, network cards, and NVMe drives. A device is not at a fixed address. The host finds it, asks what it is, and gives its registers a place in memory. The root complex is the piece of the host that makes this possible: a bridge between the host's ordinary memory-mapped bus and the PCIe links to its devices. [pcie.md](../pcie.md) has the whole path, from here to the function and back.

## What it does

```python
rc = io.add("rc", sp.PcieRootComplex())
bus.map(rc.ecam, base=0x3000_0000, size=0x10_0000)   # configuration window
bus.map(rc.mmio, base=0x4000_0000, size=0x10_0000)   # memory window
platform.connect(rc.dma, bus.add_input())            # what the device sends
platform.connect(rc.to_device, endpoint.from_host)   # the link, down
platform.connect(endpoint.to_host, rc.from_device)   # the link, up
```

```mermaid
flowchart LR
    subgraph hostbus["the host's bus"]
        direction TB
        cpu["the host's CPU"]
        mem["the host's memory"]
    end
    subgraph rc["sp.PcieRootComplex"]
        direction TB
        ecam["ecam:<br/>configuration accesses"]
        mmio["mmio:<br/>memory accesses, to devices' BARs"]
        dma["dma:<br/>the devices' own accesses"]
    end
    dev["the links:<br/>to_device, to_device1, ...<br/>from_device, from_device1, ..."]
    cpu --> ecam
    cpu --> mmio
    ecam == "to_device n" ==> dev
    mmio == "to_device n" ==> dev
    dev == "from_device n" ==> dma
    dma --> mem
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    class ecam,mmio,dma pcie
```

How to read it: the root complex is the host's end of every PCIe link. Two windows of the host's address map lead down to the devices, one for configuration and one for their registers, and one path leads back up, for a device reading or writing the host's memory and for its interrupt messages.

The host sees two windows in its address map.

- **The configuration window, `ecam`.** Every function a bus could hold gets 4 KiB of it, laid out by bus, device and function number. 🎓 This layout is called ECAM, the enhanced configuration access mechanism. Reading the first register of each slot is how a host finds out what it has: an empty slot reads as all ones, with no error.
- **The memory window, `mmio`.** The host places each device's registers somewhere inside it, by writing an address to the device's base address register (BAR). An access to the window goes down a link, and the device answers it if the address is one it was given.
- **What goes down a link is the root complex's own transaction**, flat or beneath a root port, by transport or a debugger's, as a real one ends the host's access and makes a PCIe transaction (a TLP) for the link: the access's command, address, bytes, byte enables and streaming width, and its configuration marker. What the host's side put on its access for its own bus stays there: DBT-RISE puts its hart's number on each one, and a PCIe link carries no such thing (nor can a [process bridge](process-bridge.md) in its place). The device's answer is the access's.
- **What comes up a link** goes out of `dma` onto the host's bus, untouched: a device's DMA into host memory (direct memory access: its own reads and writes of the host's memory), and its interrupts, which on PCIe are small writes too. What takes those is the [IMSIC](imsic.md) on a host that runs firmware, and the [MSI receiver](msi-receiver.md) on a scripted one.

💡 The root complex has to know where the host sees the memory window, because a bus hands a target offsets into its window and the device compares addresses on the host's bus. It works that out from where `mmio` is mapped, through routers and links, so there is nothing to tell it. A description that leaves `mmio` unmapped is refused when it is built, before the simulation exists.

### More than one device

`devices` is how many devices are on the root complex's bus, 1 to 32, each on a link of its own and each function 0 of its device: device 0, the one there always is, on `to_device` and `from_device`, as before there could be more, and each after it on ports with its number.

```python
rc = io.add("rc", sp.PcieRootComplex(devices=2))
add_behavioral_drive(platform, rc, blocks=2048, group=platform.group("ssd"))             # device 0
add_behavioral_drive(platform, rc, blocks=2048, group=platform.group("ssd1"), device=1)  # device 1: to_device1, from_device1
```

This is the flat bus, the default. With `root_ports=True` each device is beneath a [root port](pcie-root-port.md) of its own instead, a bridge on bus 0 with a bus beneath it, and the root complex routes by the ports' registers rather than offering an access round.

`sp.PcieRootComplex.link_ports(device)` names a device's two ports, and `socpuppet.boards.drive.connect_the_link` connects an endpoint to them.

- **Configuration** goes down the link of the device it is addressed to, marked with that device's requester ID: bus 0, its device number, function 0. The endpoint learns who it is from that, as a real function learns its bus and device numbers from the configuration writes it is sent. Function 1 to 7 of a device, a device past the last link, and any bus but the first are empty slots.
- **A memory access** is offered down each link in turn, and the device whose BAR it falls in claims it. 🎓 This is how devices on a shared PCI bus decide whose an access is: each decodes the address against its own BARs, and the root complex keeps no copy of them. A device an access is not for answers with an address error, in no time, and does nothing else, and the next device is offered the access as the host sent it; if every device refuses, the host gets the address error.
- **What comes up** any link goes out of `dma` alike, and the requester ID the endpoint marked it with says which device sent it: device 1's DMA arrives as `0x0008`. `rc.requester_id(device)` gives it.

## In a devicetree

```dts
io_rc: pcie@10100000 {
	compatible = "socpuppet,pcie";
	reg = <0x0 0x10100000 0x0 0x100000>;
	device_type = "pci";
	#address-cells = <3>;
	#size-cells = <2>;
	bus-range = <0 0>;
	ranges = <0x2000000 0x0 0x11200000 0x0 0x11200000 0x0 0x100000>;
};
```

`reg` is the configuration window, and `bus-range` how many buses it has room for, at 1 MiB each. `ranges` is the memory window: `0x2000000` says 32-bit memory space, and the address appears twice because it is the same on the PCIe bus as on the CPU's. A root complex with only one of its windows in a bus master's reach has no node.

💡 The compatible is socpuppet's own. Zephyr has a generic driver for a root complex like this one, and it cannot deliver a message-signalled interrupt on RISC-V, so socpuppet's Zephyr module brings a driver ([upstream.md](../upstream.md) has the story).

In Linux's dialect the compatible is `pci-host-ecam-generic`, Linux's driver for any root complex whose configuration window is laid out as ECAM, the standard layout, and has nothing more to it. This one is, so Linux needs no driver of ours: 🐧 with its root on the drive, Linux's `pci-host-generic` found the drive behind it, placed its registers itself, and took its interrupts as MSI-X messages to the IMSIC, by the node's `msi-parent` (`tests/python/test_linux_root_on_the_drive.py`). EDK2 reads the same node, with its FDT host bridge.

## What it leaves out

- **The link itself.** No packets, lanes, training, flow control or errors. The link is a pair of ordinary TLM sockets (🎓 TLM, transaction-level modeling, is how blocks here talk: a whole read or write handed over as one function call), and a transaction on it is marked only with whether it is a configuration access and for which function, and, on its way up, with which function sent it (its requester ID).
- **A tree, on the flat bus.** There the devices sit on bus 0, each function 0 of its device, and an access is offered round. 🎓 A server puts each device behind a root port of its own, a bridge with its own bus, whose registers tell the root complex which addresses are whose, so it routes an access instead: that is `root_ports=True` ([pcie-root-port.md](pcie-root-port.md)), and its page says what it leaves out. Beneath a root port there may be a [PCIe switch](pcie-switch.md), with more devices beneath it. Offering an access round has two costs:
  - ⚠️ **One device's fault can hide another.** Any answer but an address error claims the access, even another error: if device 0 answers an access in device 1's BAR with an error of its own, the host gets that error and device 1 never sees the access.
  - ⚠️ **Each refusal is a round trip.** It costs nothing in one SystemC kernel, and would cost a crossing for each device that refuses it once a device is in another process.
- **Checking who sent it.** What comes up the link names its sender, and the root complex passes it up untouched; confining a device to its own memory is the [IOMMU](iommu.md)'s job, behind `dma`.
- **Translation.** An address means the same on the link as on the host's bus.
- **Legacy.** No I/O ports and no interrupt pins.
- **DMI.** The direct memory interface does not cross the link. A debugger's look does: `platform.peek` and GDB see the device's registers through the memory window, and its configuration space through the other.

## Under the hood

`src/socpuppet/models/pcie_root_complex.h`, and `src/socpuppet/models/pcie_link.h` for what a transaction on the link carries. `tests/cpp/contracts/pcie_root_complex_contract.h` is what a host and a device rely on of it, held by the flat bus and by root ports alike.

⚠️ This is modelled from public sources: the PCI specifications are not free to read. The layouts follow what open drivers expect (Zephyr's `drivers/pcie`), and the model makes no claim to conform to the specifications. socpuppet looked at borrowing the PCI model of VCML (MachineWare's SystemC modelling library) first and decided to write its own. [pcie-spike.md](../history/pcie-spike.md) says why.
