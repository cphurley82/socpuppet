# PCIe root port

`sp.PcieRootComplex(devices=2, root_ports=True)` · C++ `socpuppet::PcieRootPortRegisters`, inside `socpuppet::PcieRootComplex` · board `host(drive_blocks=..., drives=2, root_ports=True)`

## What it stands for

The door between a host's root complex and one PCIe link. 🎓 On a server each device is beneath a root port of its own: a bridge, which is a function on the root complex's own bus (bus 0) with a bus of its own beneath it, and registers that say which bus that is and which addresses belong beneath it. The host finds each port as it scans bus 0, gives it a bus number and a window of addresses, and then finds the device on the bus beneath. Because each port knows its window, the root complex sends a memory access down the one link it is for, instead of offering it round every device as on the flat bus ([pcie-root-complex.md](pcie-root-complex.md#more-than-one-device)).

The root port is part of the root complex, as on real hardware, where the ports are functions of the root complex itself: there is no component to add, only `root_ports=True`.

## What it does

```mermaid
flowchart LR
    host["the host's bus"] --> rc["root complex"]
    subgraph bus0["bus 0: the root complex's own"]
        direction TB
        rp0["root port<br/>00:00.0"]
        rp1["root port<br/>00:01.0"]
    end
    rc --> rp0
    rc --> rp1
    rp0 == "link" ==> d0["a device<br/>01:00.0, alone on bus 1"]
    rp1 == "link" ==> d1["a device<br/>02:00.0, alone on bus 2"]
    classDef pcie fill:#fed7aa,stroke:#c2410c,color:#000
    class rc,rp0,rp1 pcie
```

How to read it: an address like `01:00.0` is bus, device and function. Each root port is a device on bus 0, and whatever is plugged into it is device 0 of a bus of its own, so two cards never share a bus. To put many devices beneath one root port, plug a [PCIe switch](pcie-switch.md) into it.

```python
rc = io.add("rc", sp.PcieRootComplex(devices=2, root_ports=True))
bus.map(rc.ecam, base=0x3000_0000, size=0x30_0000)   # room for buses 0, 1 and 2
bus.map(rc.mmio, base=0x4000_0000, size=0x20_0000)   # a MiB for each port
```

- **Found on bus 0.** Port n is device n of bus 0, function 0. It says it is a bridge from one PCI bus to another (class `0x060400`, header type 1), made by socpuppet (vendor `0x5350`, device `0x5250`), and its one capability is PCI Express, saying root port.
- **Bus numbers from the host.** The host writes three numbers into the port: the bus it is on (primary), the bus beneath it (secondary), and the last bus anywhere beneath it (subordinate). A configuration access to device 0 of the port's secondary bus goes down its link, marked with that bus, device and function, so the device beneath learns its requester ID from it. One to a later bus, up to the subordinate, goes down too, for a switch there to pass on. Any other device on the secondary bus, or a bus no port has, reads as nobody: all ones.
- **A memory window from the host.** The host writes a base and a limit, each in whole MiBs, and switches memory decoding on in the port's command register. An access that falls wholly inside a port's window goes down that port's link and no other. One that falls in no port's window is answered by the root complex with an address error, and reaches no device. A debugger's look goes the same way.
- **Bus mastering.** What a device sends up (its DMA, and its interrupts, which are writes) passes its port only once the host has switched bus mastering on in the port's command register; until then it is refused with an error. It goes out of `dma` marked with the device's requester ID, bus first: the device beneath port 1 is `0x0200`. Behind an [IOMMU](iommu.md) that is the ID the IOMMU knows it by, which `rc.requester_id(device)` gives.

🧵 `sp.PcieHost` scans beneath each bridge before it goes on along the bus, numbering buses as it finds them, as Linux does, and `open_window(port, base=, size=)` opens a port's window and switches it on ([pcie-host.md](pcie-host.md)).

🐧 Linux's own PCI core needs nothing of socpuppet's: it finds the ports as `PCIe Root Port`, says `bridge configuration invalid ([bus 00-00]), reconfiguring` since no firmware numbered the buses before it, numbers them, opens a MiB window in each port, and finds two drives as `0000:01:00.0` and `0000:02:00.0`, each taking its MSI-X interrupts on queues of its own (`tests/python/test_linux_nvme.py`). It calls each drive a `conventional PCI endpoint`, since the [endpoint](pcie-endpoint.md) has no PCI Express capability of its own. It does the same on QBox's hart, and behind the [IOMMU](iommu.md), where it gives each drive a context at its own requester ID, `0x100` and `0x200` (`tests/python/test_iommu.py`).

## In a devicetree

The devicetree describes the root complex, not the ports or what is beneath them: a host finds those by scanning. With root ports the configuration window has room for more than one bus, and `bus-range` says how many:

```dts
bus-range = <0 7>;
```

## On the host board

`host(drive_blocks=4096, drives=2, root_ports=True)` puts each drive beneath a root port. The configuration window then has room for eight buses, at `0x1180_0000`, and the memory window is 6 MiB at `0x1120_0000`, a MiB for each of up to six ports ([address-map.md](../address-map.md)). Accelerator cards go beneath ports after the drives', and the scale-up switch's management function beneath the one after theirs: `host(cards=4, root_ports=True, scale_up=True)` ([boards.md](../boards.md#the-accelerator-card)). Without `root_ports` the host keeps the flat bus and the windows it has always had, so every image built for it is unchanged.

## What it leaves out

- **Hot-plug, link-down and reset.** A port's link is always up and its device always present: there is no slot, no presence detect, and no secondary bus reset. The link status and control registers read as zero.
- **AER and power management.** No advanced error reporting, no PME, and no interrupts of the port's own: no MSI, MSI-X or interrupt pin. 🐧 Linux's port driver, `pcieport`, probes each port (`enabling device (0000 -> 0002)`) and does not stay bound, most likely because its PME service wants an interrupt the port cannot send. It says nothing more, and the drives beneath work, since Linux makes a port a bus master when it enables the device beneath.
- **I/O and prefetchable windows.** Only the 32-bit memory window: the I/O and prefetchable base and limit read as zero, which a host takes to mean the port has neither. A device beneath a port therefore has its registers below 4 GiB.
- **Zephyr.** socpuppet's Zephyr driver for the root complex knows the flat bus only, and the Zephyr shields describe that.

## Under the hood

`src/socpuppet/core/pcie_root_port_registers.h` is the port: a bridge (`PcieBridgeRegisters`, in `pcie_bridge_registers.h` beside it) that says it is a root port, with no simulator, sharing `PcieConfigurationSpace` (`pcie_configuration_space.h`) with the endpoint's. `PcieBusOfBridges` (`pcie_bus_of_bridges.h`) is a bus of them, and decides which link an access goes down. `src/socpuppet/models/pcie_root_complex.h` sends it there. `tests/cpp/contracts/pcie_root_complex_contract.h` is what a host and a device rely on, held by the flat bus and by root ports alike.

⚠️ This is modelled from public sources, Linux's `include/uapi/linux/pci_regs.h` and Zephyr's `include/zephyr/drivers/pcie/pcie.h` for the type 1 header, and makes no claim to conform to the PCI specifications. socpuppet looked for an open bridge model to borrow first: VCML has a PCI host and endpoint but no bridge, and QEMU's `pcie-root-port`, which QBox wraps, is GPL and needs QEMU's object model, so it cannot be in the wheel.
