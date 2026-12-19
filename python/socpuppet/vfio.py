"""🐧 The accelerator card from a program in user space, through VFIO.

🎓 VFIO is Linux's way to give a program a PCI function of its own: the
function's registers, its interrupts as eventfds, and, with an IOMMU, a
say in which memory its DMA may reach. In a QEMU guest with no IOMMU,
VFIO's no-IOMMU mode gives the program the function all the same, and its
DMA reaches physical memory unchecked: the program hands the card physical
addresses, of memory that stays put, as DPDK does without an IOMMU.

`VfioCardDriver` is the card's `CardDriver` there. It speaks the card's
ring protocol as the scripted host does, with the same code
(`PcieCardDriver`), and carries out each of that driver's register reads
and writes on the function and each of its memory reads and writes on the
program's own memory, so a program drives the card with `Card` as a
script in the simulation does:

    driver = VfioCardDriver(function, memory)
    finish(driver.enable())
    card = Card(driver)
    handle = finish(card.load(program.image()))
    output = finish(card.run(handle, input_bytes, output_length))

Its steps need no simulated time, so they yield nothing, and `finish`
(`socpuppet.ops`) runs them to their end. ⚠️ A wait of the scripted
driver's, while it polls the card, becomes a sleep of at least as long on
the wall, between register reads that each cross to the simulation: so
its timeouts, counted in its waits, last far longer than they say.
"""

from __future__ import annotations

import time
from typing import Protocol

from socpuppet.accelerator_host import PcieCardDriver
from socpuppet.accelerator_messages import HostBuffer
from socpuppet.ops import Operation, Steps
from socpuppet.time import s

#: Where the scripted driver is told the card's registers are. Nothing in
#: memory is there, so an access is to one or the other.
_REGISTERS = 1 << 63


class CardFunction(Protocol):
    """The card's PCI function, as the driver reaches it."""

    def read32(self, offset: int) -> int:
        """Read the register at `offset` in BAR0."""
        ...

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0."""
        ...

    def wait_for_interrupt(self) -> None:
        """Wait for the card's interrupt: its response ring's vector."""
        ...


class DmaMemory(Protocol):
    """Memory the card's DMA reaches, which the program has mapped."""

    #: Where the card reaches its first byte: its physical address.
    address: int
    #: The memory, as the program reaches it.
    view: memoryview


class VfioCardDriver:
    """🐧 The card's driver from user space: its function and some memory.

    `function` is the card's PCI function (`CardFunction`), and `memory` is
    memory its DMA reaches (`DmaMemory`), for the rings and the buffers.
    Call `enable` before anything else.
    """

    def __init__(self, function: CardFunction, memory: DmaMemory) -> None:
        self._function = function
        self._memory = memory
        self._scripted = PcieCardDriver(
            registers=_REGISTERS,
            memory=memory.address,
            memory_size=len(memory.view),
            interrupt=self._interrupt,
        )

    def enable(self) -> Steps[None]:
        """Tell the card where the rings are, enable it, and wait for it."""
        return (yield from self._carried_out(self._scripted.enable()))

    def send(self, request: bytes) -> Steps[None]:
        """Put a request in the ring, once there is room, and ring."""
        return (yield from self._carried_out(self._scripted.send(request)))

    def receive(self) -> Steps[bytes]:
        """Take the next response, waiting for the card's interrupt."""
        return (yield from self._carried_out(self._scripted.receive()))

    def allocate(self, length: int) -> HostBuffer:
        """A buffer of `length` bytes of the memory."""
        return self._scripted.allocate(length)

    def fill(self, buffer: HostBuffer, data: bytes) -> Steps[None]:
        """Put `data` in `buffer`."""
        return (yield from self._carried_out(self._scripted.fill(buffer, data)))

    def contents(self, buffer: HostBuffer) -> Steps[bytes]:
        """What is in `buffer`."""
        return (yield from self._carried_out(self._scripted.contents(buffer)))

    def free(self, buffer: HostBuffer) -> None:
        """Give `buffer` back to the memory."""
        self._scripted.free(buffer)

    def close(self) -> Steps[None]:
        """Disable the card."""
        return (yield from self._carried_out(self._scripted.close()))

    def _interrupt(self) -> Steps[int]:
        """The scripted driver's wait for the interrupt, carried out."""
        yield from ()
        self._function.wait_for_interrupt()
        return 0

    def _carried_out[Result](self, steps: Steps[Result]) -> Steps[Result]:
        """`steps` of the scripted driver's, each operation carried out."""
        yield from ()
        answer: object = None
        while True:
            try:
                operation = steps.send(answer)
            except StopIteration as finished:
                result: Result = finished.value
                return result
            answer = self._carry_out(operation)

    def _carry_out(self, operation: Operation) -> object:
        """Do what one of the scripted driver's operations says."""
        kind, operands = operation.kind, operation.operands
        if kind == "wait":
            (duration,) = operands
            assert isinstance(duration, int)
            time.sleep(duration / s(1))
            return None
        address = operands[0]
        assert isinstance(address, int)
        if address >= _REGISTERS:
            return self._register(kind, address - _REGISTERS, operands[1:])
        return self._memory_access(kind, address, operands[1:])

    def _register(
        self, kind: str, offset: int, operands: tuple[int | bytes, ...]
    ) -> int | None:
        if kind == "read32":
            return self._function.read32(offset)
        if kind == "write32":
            (value,) = operands
            assert isinstance(value, int)
            self._function.write32(offset, value)
            return None
        raise ValueError(
            f"The card's driver asked for a {kind} of its register at "
            f"{offset:#x}, and its registers are read and written 32 bits "
            "at a time."
        )

    def _memory_access(
        self, kind: str, address: int, operands: tuple[int | bytes, ...]
    ) -> bytes | None:
        start = address - self._memory.address
        view = self._memory.view
        if kind == "read":
            (length,) = operands
            assert isinstance(length, int)
            return bytes(view[start : start + length])
        if kind == "write":
            (data,) = operands
            assert isinstance(data, bytes)
            view[start : start + len(data)] = data
            return None
        raise ValueError(
            f"The card's driver asked for a {kind} of its memory at "
            f"{address:#x}, which it does not do."
        )
