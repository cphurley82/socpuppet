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
    host.take_interrupts_of(switch_function)
    fabric = sp.FabricManager(switch, cards, interrupt=host.interrupt)
    host.carry_out(fabric.bring_up(ids))
    tokens = host.carry_out(transformer.answer(cards, programs, prompt, count))

- **Registers.** Each function opened has a window of the host's address
  space for its BAR0, so the scripted host's own drivers (`PcieCardDriver`,
  `MappedFabricRegisters`) are given a place for its registers as they would be
  on the bus, and a read or a write there is the function's.
- **Memory.** `memory` is memory the functions' DMA reaches, at the
  address they reach it by: each card's driver is given a share of it for
  its rings and buffers, and a read or a write there is the memory's.
- **Waits.** A wait for simulated time is a sleep as long on the wall. A
  wait for an interrupt is a wait for any card's, or the switch's, as the
  scripted host's is for any device's: each function says it has interrupted
  on an eventfd, and the host waits on all of them at once. So a runtime waiting
  for one card sees another's, and looks at that card too: a collective
  does not wait on one card while another has failed. ⚠️ A timeout counted
  in waits, as the drivers' are, and the fabric manager's but when it
  watches by interrupt, lasts longer than it says: each look between waits
  crosses to the card.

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

import select
import time
from collections.abc import Callable, Sequence
from typing import NamedTuple, Protocol

from socpuppet.accelerator_boot import ImageSource
from socpuppet.accelerator_host import Card, PcieCardDriver, saying_which_card
from socpuppet.arena import Arena
from socpuppet.boards.accelerator_card import DEVICE_ID, VENDOR_ID
from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import MappedFabricRegisters
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.ops import Operation, Steps, wait_irq
from socpuppet.time import s

#: Where the first function's registers are in the host's address space,
#: and how far apart each function's are: far from any memory, and wider
#: than any function's BAR0.
_REGISTERS = 1 << 63
_WINDOW = 1 << 32
#: How long, in seconds, a wait for an interrupt with no timeout of its own
#: lasts before it gives up: far longer than a card takes to answer.
_PATIENCE = 60.0


class PciFunction(Protocol):
    """A PCI function's registers, as a program reaches them: its BAR0."""

    def read32(self, offset: int) -> int:
        """Read the register at `offset` in BAR0."""
        ...

    def write32(self, offset: int, value: int) -> None:
        """Write the register at `offset` in BAR0."""
        ...


class Interrupting(Protocol):
    """Something whose interrupt a program can wait for."""

    def fileno(self) -> int:
        """What to wait on: readable once an interrupt has come, until taken.

        -1 once it is closed, and will interrupt no more.
        """
        ...

    def wait_for_interrupt(self) -> None:
        """Take the function's interrupt.

        The host calls it once `fileno` is readable, so it need not wait.
        """
        ...


class InterruptingFunction(PciFunction, Interrupting, Protocol):
    """A PCI function whose interrupt a program can wait for.

    A card's, or the switch's.
    """


class IdentifiedFunction(InterruptingFunction, Protocol):
    """A function that has said who it is, as its configuration space does."""

    #: Its vendor ID, device ID and class code.
    identity: tuple[int, int, int]


class DmaMemory(Protocol):
    """Memory the functions' DMA reaches, which the program has mapped."""

    #: Where the functions reach its first byte.
    address: int
    #: The memory, as the program reaches it.
    view: memoryview


class _NoMemory:
    """No memory at all, for a host whose cards need none of its own."""

    address = 0
    view = memoryview(b"")


_NO_MEMORY = _NoMemory()


class UserSpaceHost:
    """🧵 Carries out a host's steps on functions and memory it can reach.

    `memory` is what the cards' DMA reaches (`DmaMemory`), shared out among
    the cards opened: none, for a host whose cards' driver is in its
    kernel and keeps that memory itself (`socpuppet.accel`). `sleep` is
    how a wait passes, the wall's unless it is told otherwise.
    """

    def __init__(
        self,
        memory: DmaMemory | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._memory = _NO_MEMORY if memory is None else memory
        self._shares = Arena(self._memory.address, len(self._memory.view))
        self._sleep = sleep
        self._functions: list[PciFunction] = []
        #: The functions whose interrupts end a wait for one.
        self._interrupting: list[Interrupting] = []

    def open_card(
        self,
        function: InterruptingFunction,
        *,
        memory_size: int,
        images: ImageSource | None = None,
    ) -> Card:
        """Enable the card at `function`, and return its `Card`.

        Its driver has `memory_size` bytes of the memory for its rings and
        buffers. A card that boots from its host is booted first, with
        `images`. ⚠️ Raises MemoryError if the memory has not that much left,
        and ValueError if the host has no memory at all.
        """
        if self._memory is _NO_MEMORY:
            raise ValueError(
                "This host was made with no memory for the cards' DMA, as a "
                "host whose cards have a driver in its kernel is: open such "
                "a card through its driver (socpuppet.accel.open_card), or "
                "give the host memory, UserSpaceHost(memory)."
            )
        share = self._shares.allocate(memory_size)
        if share is None:
            raise MemoryError(
                f"The memory the cards' DMA reaches has {self._shares.free} "
                f"bytes left, and a card was to be given {memory_size}. "
                "Give the host more memory, or each card less."
            )
        self.take_interrupts_of(function)
        driver = PcieCardDriver(
            registers=self.place(function),
            memory=share,
            memory_size=memory_size,
            interrupt=self.interrupt,
            images=images,
        )
        try:
            self.carry_out(driver.enable())
        except Exception:
            # So that the card can be opened again: it is disabled, and so
            # reaches none of the memory, before the memory is given back.
            self.carry_out(driver.close())
            self._functions.pop()
            self._interrupting.remove(function)
            self._shares.release(share)
            raise
        return Card(driver)

    def open_switch(self, function: PciFunction) -> MappedFabricRegisters:
        """The driver the fabric manager reaches the switch at `function` by."""
        return MappedFabricRegisters(registers=self.place(function))

    def take_interrupts_of(self, function: Interrupting) -> None:
        """Have `function`'s interrupt end a wait for one, as a card's does.

        For the switch's: ⚠️ without it, a fabric manager given `interrupt`
        never hears that a link has changed. `open_card` does it for a card.
        Once the function is closed, the host waits for it no more.
        """
        self._interrupting.append(function)

    def interrupt(self, *, timeout: int | None = None) -> Steps[int]:
        """Wait for any function's interrupt, and take each that has come.

        Steps for this host to carry out, and what a fabric manager on it is
        given to wait with (`interrupt=host.interrupt`). With `timeout`, they
        wait no longer than that. They return how many functions had
        interrupted: 0, if none did.
        """
        came: int = yield wait_irq(timeout=timeout)
        return came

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

    def registers_of(self, function: PciFunction) -> int:
        """Where the host placed `function`'s registers, once it is opened.

        For steps that reach them behind its driver's back, as a scenario's
        faults do (`socpuppet.blade_scenarios.Faults`).
        """
        return _window(self._functions.index(function))

    def place(self, function: PciFunction) -> int:
        """Give `function`'s registers a window: where it starts.

        For a function not opened here, such as a card that the kernel's
        driver has: a scenario's faults write its registers all the same.
        One opened here has its place already (`registers_of`).
        """
        self._functions.append(function)
        return _window(len(self._functions) - 1)

    def _do(self, operation: Operation) -> object:
        """Do what one operation says, and return what comes back."""
        match operation.kind, operation.operands:
            case "wait", (int() as duration,):
                self._sleep(duration / s(1))
                return None
            case "wait_irq", ():
                return self._take_the_interrupts(None)
            case "wait_irq", (int() as timeout,):
                return self._take_the_interrupts(timeout / s(1))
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
            "and writes of the memory, and waits, for a while or for an "
            "interrupt: no more."
        )

    def _take_the_interrupts(self, seconds: float | None) -> int:
        """Wait for any function's interrupt, and take each that has come.

        No longer than `seconds`, then carry on. With None, raise
        TimeoutError once `_PATIENCE` is up. Returns how many functions had
        interrupted.
        """
        self._interrupting = [
            each for each in self._interrupting if each.fileno() >= 0
        ]
        ready, _, _ = select.select(
            self._interrupting,
            [],
            [],
            _PATIENCE if seconds is None else seconds,
        )
        if not ready and seconds is None:
            raise TimeoutError(
                f"None of the {len(self._interrupting)} functions this host "
                f"takes interrupts from sent one in {_PATIENCE} s. Is each "
                "card's firmware running, "
                "and was it sent something to answer?"
            )
        for function in ready:
            function.wait_for_interrupt()
        return len(ready)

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


def _window(index: int) -> int:
    """Where the registers of the function opened `index`th start."""
    return _REGISTERS + index * _WINDOW


def _offset_of(address: int) -> int:
    """Where `address` is in its function's registers."""
    return (address - _REGISTERS) % _WINDOW


class Blade(NamedTuple):
    """🧵 The blade's cards and switch, opened, and the host driving them."""

    #: What carries out the cards' and the switch's drivers' steps.
    host: UserSpaceHost
    #: The cards, in the order their functions were given.
    cards: list[Card]
    #: The switch's driver, which the fabric manager reaches it by.
    switch: MappedFabricRegisters
    #: Where the host placed each card's registers, in the cards' order.
    registers: list[int]


def open_the_blade(
    host: UserSpaceHost,
    functions: Sequence[IdentifiedFunction],
    *,
    memory_per_card: int,
    images: ImageSource | None = None,
) -> Blade:
    """Open the cards and the switch among `functions`, by who each is.

    Each of the puppet's accelerator cards is opened and enabled, its
    driver given `memory_per_card` bytes of `host`'s memory, and the
    scale-up switch is opened for the fabric manager: as the scripted
    host's `bring_up_the_cards` and `bring_up_the_switch` do
    (`socpuppet.boards.accelerator`). The host takes the switch's interrupt
    as it does the cards', for a fabric manager given `host.interrupt`.
    `images` is what the host boots each card with, for cards with no flash.
    ⚠️ Raises ValueError unless there is a card and exactly one switch, and
    the CardBootError of the first card that does not boot, whose `card` is
    its place among the cards.
    """
    cards = [each for each in functions if _is(each, DEVICE_ID)]
    switches = [each for each in functions if _is(each, SWITCH_DEVICE_ID)]
    if not cards or len(switches) != 1:
        raise ValueError(
            f"A blade has cards and 1 switch, and these functions have "
            f"{len(cards) or 'no'} card{'' if len(cards) == 1 else 's'} and "
            f"{len(switches)} switch{'' if len(switches) == 1 else 'es'}. "
            "Serve the cards with their switch: "
            "guest_accelerator(cards=..., scale_up=True)."
        )
    host.take_interrupts_of(switches[0])
    return Blade(
        host,
        _open_each(host, cards, memory_per_card, images),
        host.open_switch(switches[0]),
        [host.registers_of(card) for card in cards],
    )


class Grid(NamedTuple):
    """🧵 A grid's cards, opened, and the host that is their head node."""

    #: What carries out the cards' drivers' steps.
    host: UserSpaceHost
    #: The cards, in the order their functions were given: row by row.
    cards: list[Card]
    #: Each card's forwarder's registers, which the grid's fabric manager
    #: reaches it by, in the same order.
    forwarders: list[MappedFabricRegisters]


def open_the_grid(
    host: UserSpaceHost,
    functions: Sequence[InterruptingFunction],
    *,
    memory_per_card: int,
    images: ImageSource | None = None,
) -> Grid:
    """Open the cards at `functions`, and find each one's forwarder.

    Each card is opened and enabled, its driver given `memory_per_card`
    bytes of `host`'s memory, as a grid's scripted head node does
    (`socpuppet.boards.grid`), and `images` what the host boots each with,
    for cards with no flash. ⚠️ Raises LookupError for a card with no
    forwarder, which is no card of a grid, and the CardBootError of the first
    card that does not boot, whose `card` is its place among them.
    """
    cards = _open_each(host, functions, memory_per_card, images)
    forwarders = [
        host.carry_out(forwarder_of(host.registers_of(function)))
        for function in functions
    ]
    return Grid(host, cards, forwarders)


def _open_each(
    host: UserSpaceHost,
    functions: Sequence[InterruptingFunction],
    memory_per_card: int,
    images: ImageSource | None,
) -> list[Card]:
    """Open the card at each of `functions`, in their order.

    Raises the CardBootError of the first that does not boot, naming it.
    """
    cards = []
    for number, function in enumerate(functions):
        with saying_which_card(number):
            cards.append(
                host.open_card(
                    function, memory_size=memory_per_card, images=images
                )
            )
    return cards


def _is(function: IdentifiedFunction, device_id: int) -> bool:
    """Whether `function` says it is the puppet's device `device_id`."""
    vendor, device, _ = function.identity
    return (vendor, device) == (VENDOR_ID, device_id)
