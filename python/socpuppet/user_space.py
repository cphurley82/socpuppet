"""🧵 A host's scripts, carried out from a program in user space.

The host's software is written as steps that yield operations
(`socpuppet.ops`): the runtime's `Card`, the fabric manager, the
collectives' `run_together` and the transformer's `answer`. In the
simulation a 🎭 scripted host carries each out on its bus. A program
outside the simulation, in this machine's Python or in a QEMU guest's,
reaches the same cards through their PCI functions instead, from user
space as a driver there does, and `UserSpaceHost` carries out the same
steps against them:

    host = UserSpaceHost(memory)
    cards = [host.open_card(function, memory_size=...) for function in ...]
    switch = host.open_switch(switch_function)
    fabric = sp.FabricManager(switch, cards)
    host.carry_out(fabric.bring_up(ids))
    tokens = host.carry_out(transformer.answer(cards, programs, prompt, count))

- **Registers.** Each function opened has a window of the host's address
  space for its BAR0, so the scripted host's own drivers (`PcieCardDriver`,
  `PcieSwitchDriver`) are given a place for its registers as they would be
  on the bus, and a read or a write there is the function's.
- **Memory.** `memory` is memory the functions' DMA reaches, at the
  address they reach it by: each card's driver is given a share of it for
  its rings and buffers, and a read or a write there is the memory's.
- **Waits.** A wait for simulated time is a sleep as long on the wall, and
  a wait for a card's interrupt is a wait for its function's. ⚠️ So a
  timeout counted in waits, as the drivers' and the fabric manager's are,
  lasts longer than it says: each look between waits crosses to the card.

💡 Why a host that carries out steps, rather than a driver of its own for
each kind of host: the steps are the host's software, written once, and
what differs between hosts is only how an operation reaches the card. So
the runtime, the fabric manager, the collectives and the model run here
unchanged, as they do in the simulation, and cannot drift apart.

Nothing here knows how a function is reached. 🐧 Through vfio-user, this
machine's Python is a client as QEMU is (`socpuppet.vfio_user`); in a
Linux of its own, through VFIO (`socpuppet.vfio`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from socpuppet.accelerator_host import Card, PcieCardDriver
from socpuppet.arena import Arena
from socpuppet.fabric_manager import PcieSwitchDriver
from socpuppet.ops import Operation, Steps
from socpuppet.time import s

#: Where the first function's registers are in the host's address space,
#: and how far apart each function's are: far from any memory, and wider
#: than any function's BAR0.
_REGISTERS = 1 << 63
_WINDOW = 1 << 32


class PciFunction(Protocol):
    """A PCI function's registers, as a program reaches them: its BAR0."""

    def read32(self, offset: int) -> int:
        """Read the register at `offset` in BAR0."""
        ...

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0."""
        ...


class CardFunction(PciFunction, Protocol):
    """The card's PCI function: its registers, and its interrupt."""

    def wait_for_interrupt(self) -> None:
        """Wait for the card's interrupt: its response ring's vector."""
        ...


class DmaMemory(Protocol):
    """Memory the functions' DMA reaches, which the program has mapped."""

    #: Where the functions reach its first byte.
    address: int
    #: The memory, as the program reaches it.
    view: memoryview


class UserSpaceHost:
    """🧵 Carries out a host's steps on functions and memory it can reach.

    `memory` is what the cards' DMA reaches (`DmaMemory`), shared out among
    the cards opened. `sleep` is how a wait passes, the wall's unless it
    is told otherwise.
    """

    def __init__(
        self,
        memory: DmaMemory,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._memory = memory
        self._shares = Arena(memory.address, len(memory.view))
        self._sleep = sleep
        self._functions: list[PciFunction] = []

    def open_card(self, function: CardFunction, *, memory_size: int) -> Card:
        """Enable the card at `function`, and return its `Card`.

        Its driver has `memory_size` bytes of the memory for its rings and
        buffers. ⚠️ Raises MemoryError if the memory has not that much left.
        """
        share = self._shares.allocate(memory_size)
        if share is None:
            raise MemoryError(
                f"The memory the cards' DMA reaches has {self._shares.free} "
                f"bytes left, and a card was to be given {memory_size}. "
                "Give the host more memory, or each card less."
            )

        def interrupt() -> Steps[int]:
            yield from ()
            function.wait_for_interrupt()
            return 0

        driver = PcieCardDriver(
            registers=self._place(function),
            memory=share,
            memory_size=memory_size,
            interrupt=interrupt,
        )
        self.carry_out(driver.enable())
        return Card(driver)

    def open_switch(self, function: PciFunction) -> PcieSwitchDriver:
        """The driver the fabric manager reaches the switch at `function` by."""
        return PcieSwitchDriver(registers=self._place(function))

    def carry_out[Result](self, steps: Steps[Result]) -> Result:
        """Carry out `steps`, each operation in turn: what they return."""
        answer: object = None
        while True:
            try:
                operation = steps.send(answer)
            except StopIteration as finished:
                result: Result = finished.value
                return result
            answer = self._do(operation)

    def _place(self, function: PciFunction) -> int:
        """Give `function`'s registers a window: where it starts."""
        self._functions.append(function)
        return _REGISTERS + (len(self._functions) - 1) * _WINDOW

    def _do(self, operation: Operation) -> object:
        """Do what one operation says, and return what comes back."""
        match operation.kind, operation.operands:
            case "wait", (int() as duration,):
                self._sleep(duration / s(1))
                return None
            case "read32", (int() as address,) if address >= _REGISTERS:
                return self._function_at(address).read32(_offset_of(address))
            case "write32", (int() as address, int() as value) if (
                address >= _REGISTERS
            ):
                self._function_at(address).write32(_offset_of(address), value)
                return None
            case "read", (int() as address, int() as length):
                start = self._in_memory(address, length)
                return bytes(self._memory.view[start : start + length])
            case "write", (int() as address, bytes() as data):
                start = self._in_memory(address, len(data))
                self._memory.view[start : start + len(data)] = data
                return None
        raise ValueError(
            f"A script asked the host for {operation.kind}"
            f"{operation.operands}, and a host in user space carries out "
            "reads and writes of 32 bits in a function's registers, reads "
            "and writes of the memory, and waits: no more."
        )

    def _function_at(self, address: int) -> PciFunction:
        """The function whose registers' window `address` is in."""
        return self._functions[(address - _REGISTERS) // _WINDOW]

    def _in_memory(self, address: int, length: int) -> int:
        """Where `length` bytes at `address` start in the memory's view.

        Raises ValueError if any of them is not in the memory.
        """
        start = address - self._memory.address
        if start < 0 or start + length > len(self._memory.view):
            raise ValueError(
                f"A script reached {length} bytes at {address:#x}, and the "
                f"memory is {len(self._memory.view):#x} bytes from "
                f"{self._memory.address:#x}: nothing else is there."
            )
        return start


def _offset_of(address: int) -> int:
    """Where `address` is in its function's registers."""
    return (address - _REGISTERS) % _WINDOW
