"""PCIe: the root complex, an endpoint's front, the hosts outside, the IOMMU."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, ClassVar, override

from socpuppet.components.base import (
    Component,
    DeviceNode,
    Dialect,
    PortSpec,
    cells,
    initiator,
    target,
    wire_in,
    wire_out,
)
from socpuppet.placed import PlacedPciemHost, PlacedVfioUserHost

if TYPE_CHECKING:
    from socpuppet.address_map import Reached
    from socpuppet.platform import Platform


class PcieFunctionFront(Component):
    """What stands in front of a PCIe function, as the host sees it.

    `PcieEndpoint` and `PciemHost` both put a function, such as
    `BehavioralNvme`, before a host, and say the same of it.
    `vendor_id` and `device_id` say who made the device and which device it
    is, and `class_code` what kind of device it is, as three bytes: class,
    subclass and programming interface (0x010802 for an NVMe drive).
    `function_size` is how many bytes the function's register block takes,
    and `vectors` how many interrupt lines it has.
    """

    vendor_id: int
    device_id: int
    class_code: int
    function_size: int
    vectors: int

    def __post_init__(self) -> None:
        if not 1 <= self.vectors <= 2048:
            raise ValueError(
                f"A PCIe function has 1 to 2048 interrupt vectors, which is "
                f"what an MSI-X table can hold, and {self.vectors} were "
                "asked for."
            )


class PcieEndpoint(PcieFunctionFront):
    """What stands between a PCIe link and a function that knows no PCIe.

    The function, such as `BehavioralNvme`, has a register block, a DMA
    port and interrupt lines. The endpoint puts PCIe around them: it says
    what the device is, lets the host place the register block in its
    address map, and passes the function's DMA up the link. Its parameters
    are `PcieFunctionFront`'s.
    """

    implementation = "pcie_endpoint"

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """The link, the function's three kinds of port, one line per vector."""
        down, up = self.link_ports()
        return (
            target(down),
            initiator(up),
            initiator("bar0"),
            # A function that does no DMA, such as a switch's management
            # function, leaves it unconnected.
            target("dma", required=False),
            *(wire_in(f"irq{vector}") for vector in range(self.vectors)),
        )

    @staticmethod
    def link_ports() -> tuple[str, str]:
        """The ports of its link: down from the host, then up to it.

        They are `from_host` and `to_host`, the root complex's
        `link_ports` seen from the other end.
        """
        return "from_host", "to_host"


class PciemHost(PcieFunctionFront):
    """🐧 This machine's own Linux, as the host of a PCIe function.

    It stands where a `PcieEndpoint`, its link and a root complex would,
    and hands the function to this machine through pciem, a Linux kernel
    module that lets a program be a PCIe device: the host's driver finds
    the function on its own bus and uses it as it would a card in a slot.
    The host's register writes reach the function out of `bar0`, the
    function's DMA comes in on `dma` and goes on to the host's memory, and
    a rising `irq` line sends the host that vector.

    Its parameters are `PcieFunctionFront`'s, as a `PcieEndpoint`'s are.
    Only a build of socpuppet with pciem has it (tools/build_pciem.py),
    because pciem is GPL-2.0-only and is never in the wheel, and it runs
    only on a machine whose Linux has pciem loaded (docs/setup.md).
    """

    implementation = "pciem_host"

    @override
    def place(self, platform: Platform, path: str) -> PlacedPciemHost:
        return PlacedPciemHost(platform, path, self)

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """The function's three kinds of port, one line per vector."""
        return (
            initiator("bar0"),
            target("dma"),
            *(wire_in(f"irq{vector}") for vector in range(self.vectors)),
        )


class VfioUserHost(PcieFunctionFront):
    """🐧 A QEMU guest, as the host of a PCIe function, through vfio-user.

    It stands where a `PcieEndpoint`, its link and a root complex would,
    and serves the function to a QEMU virtual machine over a UNIX socket,
    by the vfio-user protocol, through libvfio-user: QEMU's `vfio-user-pci`
    device connects to the socket, and the guest's Linux finds the function
    on its PCI bus as it would a card in a slot. The guest's register reads
    and writes reach the function out of `bar0`, the function's DMA comes
    in on `dma` and goes on to the guest's memory, and a rising `irq` line
    sends the guest that vector, as an MSI-X message.

    Its parameters are `PcieFunctionFront`'s, as a `PcieEndpoint`'s are.
    Nothing is served until `listen` says where. Only a build of socpuppet
    with libvfio-user has it (tools/build_vfio_user.py), on Linux.
    """

    implementation = "vfio_user_host"

    @override
    def place(self, platform: Platform, path: str) -> PlacedVfioUserHost:
        return PlacedVfioUserHost(platform, path, self)

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """The function's three kinds of port, one line per vector."""
        return (
            initiator("bar0"),
            # A function that does no DMA, such as a switch's management
            # function, leaves it unconnected.
            target("dma", required=False),
            *(wire_in(f"irq{vector}") for vector in range(self.vectors)),
        )


class PcieRootComplex(Component):
    """Where a host's bus meets PCIe links, one for each device.

    The host reaches the devices on the links through two windows that are
    mapped onto its bus: `ecam`, the configuration window, and `mmio`, the
    memory window. Whatever a device sends up its link (DMA, and
    interrupts as messages) comes out of `dma`.

    `devices` is how many devices it has, 1 to 32, each function 0 of its
    device. Device 0's link is `to_device` (down) and `from_device` (up),
    and each after it has its number: `to_device1`, `from_device1`.
    `link_ports(device)` names them.

    On the flat bus, the default, each device is that device of the root
    complex's own bus, bus 0. With `root_ports`, each device is beneath a
    root port of its own instead: device n of bus 0 is a root port, a
    bridge, and device n's link is to the bus beneath it, which the host
    numbers. A host has to number the buses and open each port's memory
    window before it can reach what is beneath.

    💡 The root complex has to know the address at which the host sees the
    start of the memory window, because a bus hands a target offsets into
    its window, and the device compares addresses on the host's bus. It
    works that out from where the window is mapped, so there is nothing to
    tell it.
    """

    implementation = "pcie_root_complex"

    devices: int = 1
    root_ports: bool = False

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """The two windows, the way up, and each device's link."""
        links = []
        for device in range(self.devices):
            down, up = self.link_ports(device)
            links += [initiator(down), target(up)]
        return (target("ecam"), target("mmio"), initiator("dma"), *links)

    @staticmethod
    def link_ports(device: int) -> tuple[str, str]:
        """The ports of device `device`'s link: down to it, then up from it.

        Device 0's are `to_device` and `from_device`, as they were when a
        root complex had room for one device, and each after it has its
        number.
        """
        number = str(device) if device else ""
        return f"to_device{number}", f"from_device{number}"

    def requester_id(self, device: int) -> int:
        """Who device `device` is on its link: its requester ID.

        That is its bus, its device and function 0, packed as bus << 8 |
        device << 3 | function. It is the device's ID at an IOMMU too. On
        the flat bus it is that device of bus 0. With root ports it is
        device 0 of the bus beneath its port, and that bus is n + 1 for
        port n: the number a host gives it scanning as Linux and
        `PcieHost` do, beneath each bridge before along the bus. That is
        with a device on every link: a `PcieSwitch` takes a bus more for
        itself and one for each of its ports, and what is beneath it is on
        those.
        """
        if self.root_ports:
            return (device + 1) << 8
        return device << 3

    @override
    def located_parameters(
        self, path: str, address_of: Callable[[str], int | None]
    ) -> dict[str, int]:
        mmio_base = address_of("mmio")
        if mmio_base is None:
            raise ValueError(
                f"The PCIe root complex at {path} needs to know where the "
                f"host sees its memory window, and no bus master can reach "
                f"{path}.mmio. Map it onto the host's bus with map(<the "
                "root complex>.mmio, base=..., size=...), and connect a "
                "bus master to that bus."
            )
        return {"mmio_base": mmio_base}

    @override
    def device_node(
        self, reached: Mapping[str, Reached], *, dialect: Dialect
    ) -> DeviceNode | None:
        ecam = reached.get("ecam")
        mmio = reached.get("mmio")
        # Firmware can do nothing with one window and not the other.
        if ecam is None or mmio is None:
            return None
        # With both in reach there is a router on the way to each, and a
        # router's range has a size.
        assert ecam.limit is not None
        assert mmio.limit is not None
        # Each bus has 1 MiB of the configuration window: 32 devices of 8
        # functions, with 4 KiB of registers each.
        buses = ecam.limit >> 20
        if buses == 0:
            raise ValueError(
                f"The configuration window at {ecam.port.path} is "
                f"{ecam.limit:#x} bytes, and a devicetree can only describe "
                "whole buses, which take 1 MiB each (0x100000). Map it with "
                "size=0x100000 or more."
            )
        return DeviceNode(
            "pcie",
            ((ecam.address, ecam.limit),),
            (
                # Zephyr's own ECAM driver delivers messages through an
                # interrupt controller of ARM's only, so it has a driver of
                # ours. Linux's generic one is all this root complex needs.
                'compatible = "socpuppet,pcie";'
                if dialect == "zephyr"
                else 'compatible = "pci-host-ecam-generic";',
                'device_type = "pci";',
                # An address on a PCIe bus is three cells: what kind of
                # space it is in, then the address, high half first.
                "#address-cells = <3>;",
                "#size-cells = <2>;",
                f"bus-range = <0 {buses - 1}>;",
                # The memory window. 0x2000000 says 32-bit memory space,
                # and a device's address there is the CPU's address for
                # it: the root complex does not translate.
                f"ranges = <0x2000000 {cells(mmio.address)} "
                f"{cells(mmio.address)} {cells(mmio.limit)}>;",
            ),
            chosen=("zephyr,pcie-controller",),
            # A PCIe device's interrupt is a message, which comes out of
            # `dma` with the device's other writes.
            messages="dma",
            accesses="dma",
        )

    @override
    def iommu_properties(
        self, iommu: str, *, dialect: Dialect
    ) -> tuple[str, ...]:
        # A device behind the root complex is known to the IOMMU by its
        # requester ID, its bus, device and function numbers. Linux maps a
        # range of requester IDs to the IOMMU's device IDs: all 65536 of
        # them, to the same numbers. socpuppet's binding for Zephyr names
        # each ID the IOMMU will see in a list, one for each device.
        if dialect == "linux":
            return (f"iommu-map = <0x0 &{iommu} 0x0 0x10000>;",)
        behind = ", ".join(
            f"<&{iommu} {self.requester_id(device):#x}>"
            for device in range(self.devices)
        )
        return (f"iommus = {behind};",)


class PcieSwitch(Component):
    """A PCIe switch: many devices beneath one port of the host's.

    🎓 It is made of bridges, as a root port is one: an *upstream port*
    towards the host, a bus inside the switch, and on that bus a
    *downstream port* for each device, with a bus beneath it. The host
    numbers those buses and opens each port's memory window as it finds
    them, and an access goes down only where a window holds it.

    `devices` is how many downstream ports it has, 1 to 32, which are the
    devices a bus has room for. Downstream port 0's link is `to_device`
    (down) and `from_device` (up), and each after it has its number, as a
    `PcieRootComplex`'s are: `link_ports(device)` names them. So whatever is
    connected to a device's link of a root complex is connected to a
    switch's the same way. A port may be left with nothing beneath it.

    `from_host` and `to_host` are its own link, to a root port or to a
    downstream port of another switch. ⚠️ Not to a flat root complex, which
    has no bridge: a host would find the upstream port there and nothing
    beneath it.
    """

    implementation = "pcie_switch"
    #: The most downstream ports it has: the devices a bus has room for.
    MOST_DEVICES: ClassVar[int] = 32

    devices: int

    def __post_init__(self) -> None:
        if not 1 <= self.devices <= self.MOST_DEVICES:
            raise ValueError(
                f"A PCIe switch has 1 to {self.MOST_DEVICES} downstream "
                "ports, which is what "
                f"the bus inside it has room for, and {self.devices} were "
                "asked for. Put a switch beneath a switch for more."
            )

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """The link to the host, and each downstream port's."""
        down, up = PcieEndpoint.link_ports()
        links = []
        for device in range(self.devices):
            to_device, from_device = self.link_ports(device)
            links += [
                initiator(to_device, required=False),
                target(from_device, required=False),
            ]
        return (target(down), initiator(up), *links)

    @staticmethod
    def link_ports(device: int) -> tuple[str, str]:
        """The ports of downstream port `device`'s link: down, then up.

        They are named as a `PcieRootComplex`'s are.
        """
        return PcieRootComplex.link_ports(device)


class Iommu(Component):
    """A RISC-V IOMMU: it confines each device to the memory it was given.

    🎓 An IOMMU (input-output memory management unit) is to a device what
    the MMU is to a program. Every address a device uses goes through page
    tables the operating system owns, and an access that is not mapped is
    refused and reported. This one follows the RISC-V IOMMU specification:
    a device context says which page tables a device's addresses go
    through, found in a device directory by the device's ID, and two rings
    in memory carry commands in and fault records out.

    Put it between a device and memory: what the device sends comes in at
    `target`, and what was translated goes out at `initiator`, with the
    IOMMU's own reads of its tables and writes of its records. A device's
    ID is its PCIe requester ID, which a PCIe endpoint marks its accesses
    with. Firmware reaches its registers at `socket`. `irq` is its
    interrupt, a line for an interrupt controller's source.

    It has what drivers use: a directory of one to three levels, one stage
    of translation through Sv39 page tables, the two queues and a wired
    interrupt. The model is socpuppet's own, written for VPV-Peripherals.
    """

    implementation = "iommu"
    port_specs = (
        target("socket"),
        target("target"),
        initiator("initiator"),
        wire_out("irq", required=False),
    )
    #: Its registers, a page.
    mapped_size = 0x1000

    @override
    def device_node(
        self, reached: Mapping[str, Reached], *, dialect: Dialect
    ) -> DeviceNode:
        return DeviceNode(
            "iommu",
            ((reached["socket"].address, self.mapped_size),),
            (
                'compatible = "riscv,iommu";',
                # A device is named to it by one number, its device ID.
                "#iommu-cells = <1>;",
            ),
            # Zephyr's Kconfig sees the short form only.
            short_interrupts=True,
        )

    @override
    def translates(self, port: str) -> bool:
        return port == "target"

    @override
    def routes(self, port: str) -> Iterable[tuple[str, int, int | None]]:
        # What comes in is translated, and goes out at an address only the
        # device's page tables say. A walk of the address map, which is how
        # the devicetree finds where a device's interrupt messages go,
        # takes that address to be the same: ⚠️ firmware that puts a
        # device's messages through page tables has to map the page they
        # go to at its own address.
        return (("initiator", 0, None),) if port == "target" else ()
