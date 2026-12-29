"""🎭 The part of a host's firmware that finds PCIe devices and sets them up.

Before a driver can talk to a device, something has to find the device and
give it a place in the host's address map. On a real system that is the
firmware's or the operating system's PCI code. This stands in for it, as
steps a script hands over to with `yield from`:

    def script():
        pci = sp.PcieHost(ecam=0x3000_0000)
        (drive,) = yield from pci.scan()

The layout of configuration space is written from public descriptions of
it (the register definitions in Zephyr's `drivers/pcie` headers among
them).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from socpuppet.errors import PcieError
from socpuppet.ops import Steps, read32, read64, write32, write64

if TYPE_CHECKING:
    from socpuppet.msi_host import MsiHost

# Offsets in a function's configuration space, and bits in the registers
# there.
_IDS = 0x00
# The command register is the lower half of this word and the status
# register the upper half.
_COMMAND_AND_STATUS = 0x04
_MEMORY_DECODING = 1 << 1
_BUS_MASTERING = 1 << 2
_HAS_CAPABILITIES = 1 << 20
_REVISION_AND_CLASS = 0x08
# The header type is the third byte of this word, and its low seven bits
# say how the rest of the first 64 bytes are laid out: 1 for a bridge.
_HEADER_TYPE_WORD = 0x0C
_BRIDGE_HEADER = 0x01
_BAR0 = 0x10
# A bridge's bus numbers, a byte each from the lowest: the bus it is on
# (primary), the bus beneath it (secondary), and the last bus anywhere
# beneath it (subordinate).
_BUS_NUMBERS = 0x18
# A bridge's memory window: its base in the low half of the word and its
# limit in the high half, each giving address bits 31:20 in its bits 15:4,
# so the window is whole MiBs. The limit is the last MiB inside it.
_MEMORY_BASE_AND_LIMIT = 0x20
_WINDOW_STEP = 1 << 20
# The low three bits of a BAR that is memory, with a 64-bit address.
_MEMORY_64_BIT = 0x4
_FIRST_CAPABILITY = 0x34

# The MSI-X capability: its identifier, the enable bit in its first word,
# and the size of an entry of its table.
_MSIX = 0x11
_MSIX_ENABLE = 1 << 31
_MSIX_ENTRY_SIZE = 16

# What a read of the first register gives when no function is there.
_NOBODY = 0xFFFF_FFFF
# How many devices a bus has room for, and the last bus there can be.
_DEVICES = 32
_LAST_BUS = 0xFF


@dataclass(frozen=True)
class PcieFunction:
    """A function found on the bus: where it is, and what it says it is.

    `class_code` is what kind of device it is, as three bytes: class,
    subclass and programming interface (0x010802 for an NVMe drive, and
    0x060400 for a bridge, such as a root port). A bridge has a bus beneath
    it, `secondary_bus`, which the host numbered as it scanned; anything
    else has none.
    """

    bus: int
    device: int
    function: int
    vendor_id: int
    device_id: int
    class_code: int
    secondary_bus: int | None = None

    def __str__(self) -> str:
        """Its address as PCI tools print it: bus:device.function."""
        return f"{self.bus:02x}:{self.device:02x}.{self.function}"


class PcieHost:
    """🎭 Stand-in for the host's PCI code.

    `ecam` is where the root complex's configuration window is in the
    host's address map.
    """

    def __init__(self, *, ecam: int) -> None:
        self._ecam = ecam

    def scan(self) -> Steps[list[PcieFunction]]:
        """Look in every slot of every bus, and return what is there.

        🎓 This is enumeration. Nothing tells a host which devices it has.
        It reads the first register of every possible device, and a slot
        with nobody in it reads as all ones. A bridge, such as a root port,
        has a bus beneath it, which the host numbers and looks in before it
        goes on along the bus it is on: so the buses are numbered in the
        order they are found, and what is found comes back in that order,
        each bridge just before what is beneath it.
        """
        found: list[PcieFunction] = []
        yield from self._scan_bus(0, found)
        return found

    def _scan_bus(self, bus: int, found: list[PcieFunction]) -> Steps[int]:
        """Look in every slot of `bus` and beneath, adding to `found`.

        Returns the last bus numbered beneath it, which is `bus` itself if
        it has no bridge on it.
        """
        last = bus
        for device in range(_DEVICES):
            ids = yield read32(self._configuration(bus, device, 0, _IDS))
            if ids == _NOBODY:
                continue
            revision_and_class = yield read32(
                self._configuration(bus, device, 0, _REVISION_AND_CLASS)
            )
            header_type = yield read32(
                self._configuration(bus, device, 0, _HEADER_TYPE_WORD)
            )
            # A bridge's bus beneath is the next number not yet given.
            is_bridge = (header_type >> 16) & 0x7F == _BRIDGE_HEADER
            secondary_bus = last + 1 if is_bridge else None
            found.append(
                PcieFunction(
                    bus=bus,
                    device=device,
                    function=0,
                    vendor_id=ids & 0xFFFF,
                    device_id=ids >> 16,
                    class_code=revision_and_class >> 8,
                    secondary_bus=secondary_bus,
                )
            )
            if secondary_bus is None:
                continue
            # Until the host knows what is beneath the bus beneath, every
            # bus after it may be beneath too.
            numbers = self._configuration(bus, device, 0, _BUS_NUMBERS)
            yield write32(numbers, bus | secondary_bus << 8 | _LAST_BUS << 16)
            last = yield from self._scan_bus(secondary_bus, found)
            yield write32(numbers, bus | secondary_bus << 8 | last << 16)
        return last

    def open_window(
        self, bridge: PcieFunction, *, base: int, size: int
    ) -> Steps[None]:
        """Have a bridge pass on what falls in `size` bytes from `base`.

        🎓 A bridge, such as a root port, passes a memory access down to
        the bus beneath it only if it falls in the bridge's window, so the
        registers of anything beneath have to be placed inside it. And it
        passes up what comes from beneath (DMA, and interrupts) only once
        it is a bus master. This switches both on, as `place` does for a
        function. A window is whole MiBs, at a multiple of a MiB, and below
        4 GiB.
        """
        if (
            base % _WINDOW_STEP
            or size <= 0
            or size % _WINDOW_STEP
            or base + size > 1 << 32
        ):
            raise PcieError(
                f"The bridge at {bridge} cannot have a window of {size:#x} "
                f"bytes at {base:#x}: a bridge's memory window is whole "
                "MiBs, starts at a multiple of a MiB, and ends below 4 GiB."
            )
        limit = base + size - _WINDOW_STEP
        yield write32(
            self._at(bridge, _MEMORY_BASE_AND_LIMIT),
            (base >> 16) & 0xFFF0 | ((limit >> 16) & 0xFFF0) << 16,
        )
        yield from self._switch_on(bridge)

    def place(self, function: PcieFunction, address: int) -> Steps[None]:
        """Put a function's registers at `address`, and switch it on.

        🎓 A function asks for a piece of the host's address map with a
        base address register (BAR), and the host answers by writing an
        address into it. This function's BAR is the first, and 64 bits
        wide, in two registers. Nothing behind it answers until memory
        decoding is switched on in the command register, and the function
        may not start accesses of its own (DMA, interrupts) until it is
        made a bus master there.
        """
        # The BAR's low four bits say what kind it is, and the host cannot
        # change them: bit 0 clear for memory, and bits 2 and 1 saying
        # how wide the address is. This host places the 64-bit kind only.
        kind = (yield read32(self._at(function, _BAR0))) & 0xF
        if kind & 0x7 != _MEMORY_64_BIT:
            raise PcieError(
                f"The first base address register of the function at "
                f"{function} is not a 64-bit memory BAR, the one kind this "
                f"host places: its low four bits read {kind:#x}."
            )
        yield from write64(self._at(function, _BAR0), address)
        # The address bits below the BAR's size cannot be set, so an
        # address that is not a multiple of the size does not stick.
        now_at = yield from self._where_bar0_is(function)
        if now_at != address:
            raise PcieError(
                f"The registers of the function at {function} cannot "
                f"be placed at {address:#x}: its base address register "
                f"reads back as {now_at:#x}. A function's registers go at a "
                "multiple of its size."
            )
        yield from self._switch_on(function)

    def route_interrupts(
        self, function: PcieFunction, *, to: MsiHost
    ) -> Steps[None]:
        """Have every interrupt of a function sent to the host's `to`.

        Call it after `place()`.

        🎓 A PCIe function has no interrupt wire. It has a table (MSI-X)
        with an entry for each of its interrupt vectors, and the host
        writes into an entry the address and the 32 bits of data that the
        function is to write there when the vector fires. What the address
        and the data should be is for whatever takes the messages to say,
        which here is `to`.
        """
        capability = yield from self._msix_of(function)
        vectors = yield from self._vectors_at(function, capability)
        # The capability's second word says where the table is: which BAR it
        # is behind (the low three bits, and this host knows only the first)
        # and at what offset.
        table = (yield read32(self._at(function, capability + 4))) & ~0x7
        table += yield from self._where_bar0_is(function)
        for vector in range(vectors):
            entry = table + vector * _MSIX_ENTRY_SIZE
            yield from write64(entry, to.address)
            yield write32(entry + 8, to.data_for(vector))
            # The fourth word's lowest bit masks the vector, and it starts
            # out set.
            yield write32(entry + 12, 0)
        yield write32(self._at(function, capability), _MSIX_ENABLE)

    def interrupt_vectors(self, function: PcieFunction) -> Steps[int]:
        """How many interrupt vectors a function has: its MSI-X table's size.

        So a host with several devices can give each numbers of its own at
        its `MsiHost`'s receiver.
        """
        capability = yield from self._msix_of(function)
        return (yield from self._vectors_at(function, capability))

    def _vectors_at(
        self, function: PcieFunction, capability: int
    ) -> Steps[int]:
        """How many vectors the MSI-X capability at `capability` says."""
        # The capability's first word holds the table's size, counted from
        # zero, in bits 26 to 16.
        control: int = yield read32(self._at(function, capability))
        return ((control >> 16) & 0x7FF) + 1

    def _msix_of(self, function: PcieFunction) -> Steps[int]:
        """Where a function's MSI-X capability is."""
        capability = yield from self._find_capability(function, _MSIX)
        if capability is None:
            raise PcieError(
                f"The function at {function} has no MSI-X "
                "capability, so its interrupts cannot be routed this way."
            )
        return capability

    def _find_capability(
        self, function: PcieFunction, wanted: int
    ) -> Steps[int | None]:
        """Where one of a function's capabilities is, if it has it.

        🎓 Features beyond the basics are capabilities, in a linked list. A
        status bit says there is a list, a register says where its first
        entry is, and each entry starts with its identifier and the offset
        of the next.
        """
        status = yield read32(self._at(function, _COMMAND_AND_STATUS))
        if not status & _HAS_CAPABILITIES:
            return None
        first: int = yield read32(self._at(function, _FIRST_CAPABILITY))
        offset = first & 0xFC
        been: set[int] = set()
        while offset:
            # A list that comes back to where it has been would be walked
            # for ever.
            if offset in been:
                raise PcieError(
                    f"The capability list of the function at {function} "
                    f"loops: it comes back to offset {offset:#x}."
                )
            been.add(offset)
            header: int = yield read32(self._at(function, offset))
            if header & 0xFF == wanted:
                return offset
            offset = (header >> 8) & 0xFC
        return None

    def _switch_on(self, function: PcieFunction) -> Steps[None]:
        """Switch memory decoding and bus mastering on in `function`.

        The command register's other bits are left as they are.
        """
        # The upper half of the word is the status register, whose bits
        # clear when a 1 is written to them, so it is written as zeros.
        command = yield read32(self._at(function, _COMMAND_AND_STATUS))
        yield write32(
            self._at(function, _COMMAND_AND_STATUS),
            (command & 0xFFFF) | _MEMORY_DECODING | _BUS_MASTERING,
        )

    def _where_bar0_is(self, function: PcieFunction) -> Steps[int]:
        bar0 = yield from read64(self._at(function, _BAR0))
        # The low four bits say what kind of BAR it is, not where.
        return bar0 & ~0xF

    def _at(self, function: PcieFunction, offset: int) -> int:
        return self._configuration(
            function.bus, function.device, function.function, offset
        )

    def _configuration(
        self, bus: int, device: int, function: int, offset: int
    ) -> int:
        # The window gives every function 4 KiB, laid out by bus, then
        # device, then function (ECAM, the enhanced configuration access
        # mechanism).
        return self._ecam + (bus << 20 | device << 15 | function << 12) + offset
