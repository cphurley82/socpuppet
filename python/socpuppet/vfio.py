"""🐧 A PCI function and memory for a program in a Linux of its own, by VFIO.

🎓 VFIO is Linux's way to give a program a PCI function of its own: the
function's registers, its interrupts as eventfds, and, with an IOMMU, a
say in which memory its DMA may reach. In a QEMU guest with no IOMMU,
VFIO's no-IOMMU mode gives the program the function all the same, and its
DMA reaches physical memory unchecked: the program hands the card physical
addresses, of memory that stays put, as DPDK does without an IOMMU.

A `VfioFunction` is the card's function (`InterruptingFunction`) and a
`HugePage` memory its DMA reaches (`DmaMemory`), so a program drives the
card with the runtime's `Card`, as a script in the simulation does, through
`socpuppet.user_space.UserSpaceHost`:

    with VfioFunction("0000:00:01.0") as function, HugePage() as memory:
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=len(memory.view))
        handle = host.carry_out(card.load(program.image()))
        output = host.carry_out(card.run(handle, input_bytes, length))

⚠️ No-IOMMU mode is as unsafe as it sounds on a real machine: a function
whose driver gets an address wrong writes over whatever is there. Linux
offers it only when booted with `vfio.enable_unsafe_noiommu_mode=1`, and
taints itself when it is used. In a QEMU guest of one's own it harms
nothing but the guest.
"""

from __future__ import annotations

import contextlib
import fcntl
import mmap
import os
import select
import struct
from pathlib import Path
from types import TracebackType
from typing import Self

# 🎓 VFIO's ioctls and the numbers in them, from Linux's
# include/uapi/linux/vfio.h: each request is _IO(';', 100 + n).
_VFIO_GET_API_VERSION = 0x3B64
_VFIO_CHECK_EXTENSION = 0x3B65
_VFIO_SET_IOMMU = 0x3B66
_VFIO_GROUP_GET_STATUS = 0x3B67
_VFIO_GROUP_SET_CONTAINER = 0x3B68
_VFIO_GROUP_GET_DEVICE_FD = 0x3B6A
_VFIO_DEVICE_GET_REGION_INFO = 0x3B6C
_VFIO_DEVICE_GET_IRQ_INFO = 0x3B6D
_VFIO_DEVICE_SET_IRQS = 0x3B6E
_VFIO_API_VERSION = 0
_VFIO_NOIOMMU_IOMMU = 8
_VFIO_GROUP_FLAGS_VIABLE = 1 << 0
#: A PCI function's regions and interrupts, as VFIO numbers them.
_BAR0 = 0
_CONFIG = 7
_MSIX = 2
_IRQ_SET_DATA_EVENTFD = 1 << 2
_IRQ_SET_ACTION_TRIGGER = 1 << 5
#: struct vfio_region_info: argsz, flags, index, cap_offset, size, offset.
_REGION_INFO = struct.Struct("<IIIIQQ")
#: struct vfio_irq_info: argsz, flags, index, count.
_IRQ_INFO = struct.Struct("<IIII")
#: struct vfio_irq_set: argsz, flags, index, start, count, then the data.
_IRQ_SET = struct.Struct("<IIIII")
#: The command register in a function's configuration space, and its bits
#: that let it answer at its BARs and master the bus, as its DMA does.
_COMMAND = 0x04
_MEMORY_AND_BUS_MASTER = 0x0006
#: How many seconds a wait for an interrupt lasts before it gives up: far
#: longer than a card takes to answer, which is well under a second.
_PATIENCE = 60.0
#: Where Linux lists PCI functions, and binds a driver to one by name.
_DEVICES = Path("/sys/bus/pci/devices")
_PROBE = Path("/sys/bus/pci/drivers_probe")


class VfioFunction:
    """🐧 A PCI function, from user space through VFIO's no-IOMMU mode.

    `address` is the function's, as Linux names it (`0000:00:01.0`). It is
    taken from the driver it has, if it has one, and given to VFIO's
    driver for PCI, `vfio-pci`, and the program then
    reaches its BAR0's registers, and its interrupts as one eventfd: every
    MSI-X vector it has, a card's response ring's and, with neighbours, its
    forwarder's. 💡 The program does not learn which vector came, and need
    not: whoever waits looks at its own registers or ring. It needs root,
    and Linux booted with `vfio.enable_unsafe_noiommu_mode=1`. 💡 The
    function stays bound to `vfio-pci` after `close`, for the next program
    that takes it.
    """

    def __init__(self, address: str) -> None:
        self._interrupts = 0
        device = _DEVICES / address
        # Taken from whichever driver has it, as the card's own may.
        if (device / "driver").exists():
            (device / "driver" / "unbind").write_text(address)
        (device / "driver_override").write_text("vfio-pci")
        _PROBE.write_text(address)
        group = Path(os.readlink(device / "iommu_group")).name
        self._container = os.open("/dev/vfio/vfio", os.O_RDWR)
        self._group = self._device = self._eventfd = -1
        try:
            self._open(address, group)
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def read32(self, offset: int) -> int:
        """Read the register at `offset` in BAR0."""
        return int.from_bytes(
            os.pread(self._device, 4, self._bar0 + offset), "little"
        )

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0."""
        os.pwrite(
            self._device, value.to_bytes(4, "little"), self._bar0 + offset
        )

    def fileno(self) -> int:
        """The eventfd the function's interrupt triggers: for select()."""
        return self._eventfd

    def wait_for_interrupt(self) -> None:
        """Wait for any of the function's MSI-X vectors."""
        ready, _, _ = select.select([self._eventfd], [], [], _PATIENCE)
        if not ready:
            raise TimeoutError(
                f"No interrupt came from the card in {_PATIENCE} s. Is "
                "the simulation running, with the card's host pumped?"
            )
        self._interrupts += os.eventfd_read(self._eventfd)

    def interrupts(self) -> int:
        """How many times any of the function's MSI-X vectors has come."""
        with contextlib.suppress(BlockingIOError):
            self._interrupts += os.eventfd_read(self._eventfd)
        return self._interrupts

    def close(self) -> None:
        """Let go of the function, its group and the container."""
        for descriptor in (
            self._eventfd,
            self._device,
            self._group,
            self._container,
        ):
            if descriptor >= 0:
                os.close(descriptor)
        self._group = self._device = self._eventfd = self._container = -1

    def _open(self, address: str, group: str) -> None:
        if fcntl.ioctl(self._container, _VFIO_GET_API_VERSION) != (
            _VFIO_API_VERSION
        ) or not fcntl.ioctl(
            self._container, _VFIO_CHECK_EXTENSION, _VFIO_NOIOMMU_IOMMU
        ):
            raise OSError(
                "VFIO here has no no-IOMMU mode. Boot Linux with "
                "vfio.enable_unsafe_noiommu_mode=1, with VFIO's no-IOMMU "
                "mode built in (CONFIG_VFIO_NOIOMMU)."
            )
        self._group = os.open(f"/dev/vfio/noiommu-{group}", os.O_RDWR)
        status = bytearray(struct.pack("<II", 8, 0))
        fcntl.ioctl(self._group, _VFIO_GROUP_GET_STATUS, status)
        if not struct.unpack("<II", status)[1] & _VFIO_GROUP_FLAGS_VIABLE:
            raise OSError(
                f"VFIO's group for {address} is not viable: a function in "
                "it has a driver other than vfio-pci."
            )
        fcntl.ioctl(
            self._group,
            _VFIO_GROUP_SET_CONTAINER,
            bytearray(struct.pack("<i", self._container)),
        )
        fcntl.ioctl(self._container, _VFIO_SET_IOMMU, _VFIO_NOIOMMU_IOMMU)
        self._device = fcntl.ioctl(
            self._group,
            _VFIO_GROUP_GET_DEVICE_FD,
            bytearray(address.encode() + b"\0"),
        )
        self._bar0 = self._region(_BAR0)
        config = self._region(_CONFIG)
        command = int.from_bytes(
            os.pread(self._device, 2, config + _COMMAND), "little"
        )
        os.pwrite(
            self._device,
            (command | _MEMORY_AND_BUS_MASTER).to_bytes(2, "little"),
            config + _COMMAND,
        )
        self._eventfd = os.eventfd(0, os.EFD_NONBLOCK)
        info = bytearray(_IRQ_INFO.pack(_IRQ_INFO.size, 0, _MSIX, 0))
        fcntl.ioctl(self._device, _VFIO_DEVICE_GET_IRQ_INFO, info)
        vectors: int = _IRQ_INFO.unpack(info)[3]
        irqs = bytearray(
            _IRQ_SET.pack(
                _IRQ_SET.size + 4 * vectors,
                _IRQ_SET_DATA_EVENTFD | _IRQ_SET_ACTION_TRIGGER,
                _MSIX,
                0,
                vectors,
            )
            + struct.pack("<i", self._eventfd) * vectors
        )
        fcntl.ioctl(self._device, _VFIO_DEVICE_SET_IRQS, irqs)

    def _region(self, index: int) -> int:
        """Where the region `index` is in the device's file."""
        info = bytearray(
            _REGION_INFO.pack(_REGION_INFO.size, 0, index, 0, 0, 0)
        )
        fcntl.ioctl(self._device, _VFIO_DEVICE_GET_REGION_INFO, info)
        offset: int = _REGION_INFO.unpack(info)[5]
        return offset


#: Where hugetlbfs is mounted, as Linux's own tools expect it.
_HUGETLBFS = Path("/dev/hugepages")
#: How big a huge page is, on x86_64 as Linux sets them aside by default.
_HUGE_PAGE = 2 * 1024 * 1024
#: The size of a page in /proc/self/pagemap's reckoning, and of an entry.
_PAGE = 4096
_PAGEMAP_ENTRY = 8
#: An entry's bits: whether the page is in memory, and which frame it is.
_PRESENT = 1 << 63
_FRAME = (1 << 55) - 1


class HugePage:
    """🐧 A huge page of memory, which stays put: its `address` is physical.

    🎓 A huge page is 2 MiB that Linux maps as one, so it is in one piece
    of physical memory, and Linux never moves it or swaps it out. Its
    physical address is in `/proc/self/pagemap`, which shows it only to
    root. Linux sets huge pages aside when booted with `hugepages=N`, and
    this takes one from hugetlbfs, mounted at /dev/hugepages.
    """

    def __init__(self) -> None:
        path = _HUGETLBFS / f"socpuppet-{os.getpid()}-{id(self):x}"
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.ftruncate(descriptor, _HUGE_PAGE)
            self._map = mmap.mmap(descriptor, _HUGE_PAGE)
            # Touched, so that Linux gives it a page to find.
            self._map[0] = 0
            self.address = _physical_address(_mapped_at(path))
        finally:
            os.close(descriptor)
            path.unlink()
        self.view = memoryview(self._map)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.view.release()
        self._map.close()


def _mapped_at(path: Path) -> int:
    """Where this process has `path` mapped, from /proc/self/maps."""
    for line in Path("/proc/self/maps").read_text().splitlines():
        if line.endswith(f" {path}"):
            return int(line.split("-", 1)[0], 16)
    raise OSError(f"{path} is not mapped in this process.")


def _physical_address(virtual: int) -> int:
    """The physical address of the page at `virtual`, from the pagemap."""
    with open("/proc/self/pagemap", "rb") as pagemap:
        pagemap.seek(virtual // _PAGE * _PAGEMAP_ENTRY)
        entry = int.from_bytes(pagemap.read(_PAGEMAP_ENTRY), "little")
    if not entry & _PRESENT or not entry & _FRAME:
        raise OSError(
            "/proc/self/pagemap does not say where the huge page is: it says "
            "so only to root."
        )
    return (entry & _FRAME) * _PAGE + virtual % _PAGE
