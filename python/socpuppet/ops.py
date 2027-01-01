"""The operations a script can yield to its bus master.

A script is a generator. It yields one operation at a time and the bus
master carries it out; a read sends its value back into the generator:

    def script():
        yield sp.write32(0x1000, 0xC0FFEE)
        value = yield sp.read32(0x1000)

A read or write that the bus refuses, because nothing is mapped at the
address or the target would not take it, stops the run with BusError.
"""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Operation:
    """One thing for a bus master to do. Make these with the functions below."""

    kind: str
    operands: tuple[int | bytes, ...] = ()


#: A piece of a script that can be handed over to with `yield from`: a
#: generator of operations, which returns a `Result` when it is done.
type Steps[Result] = Generator[Operation, Any, Result]


def read32(address: int) -> Operation:
    """Read a 32-bit value. The value is sent back into the script."""
    return Operation("read32", (address,))


def write32(address: int, value: int) -> Operation:
    """Write a 32-bit value."""
    return Operation("write32", (address, fits_32_bits(value)))


def read64(address: int) -> Steps[int]:
    """Read a 64-bit value, as two 32-bit reads with the low half first.

    These are steps, not one operation: hand over with `yield from`, and
    the value is what comes back.
    """
    low: int = yield read32(address)
    high: int = yield read32(address + 4)
    return high << 32 | low


def write64(address: int, value: int) -> Steps[None]:
    """Write a 64-bit value, as two 32-bit writes with the low half first.

    These are steps, like `read64`: hand over with `yield from`.
    """
    if not 0 <= value < 2**64:
        shown = f"{value:#x}" if value >= 0 else str(value)
        raise ValueError(f"{shown} does not fit in 64 bits.")
    yield write32(address, value & 0xFFFF_FFFF)
    yield write32(address + 4, value >> 32)


def read(address: int, length: int) -> Operation:
    """Read `length` bytes in one access. They are sent back into the script."""
    if length < 0:
        raise ValueError(f"Cannot read {length} bytes: a length is 0 or more.")
    return Operation("read", (address, length))


def write(address: int, data: bytes) -> Operation:
    """Write the bytes of `data` in one access."""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise TypeError(
            f"sp.write() writes bytes, and was given {data!r}. To write a "
            "number, use sp.write32(address, value), or turn it into bytes "
            'first with value.to_bytes(length, "little").'
        )
    return Operation("write", (address, bytes(data)))


def expect32(address: int, value: int) -> Operation:
    """Read a 32-bit value, and stop the run if it is not `value`.

    The run stops with ExpectationFailed.
    """
    return Operation("expect32", (address, fits_32_bits(value)))


def wait(duration: int) -> Operation:
    """Let `duration` of simulated time pass (see `ns`, `us`)."""
    return Operation("wait", (duration,))


def wait_irq(*, timeout: int | None = None) -> Operation:
    """Wait until the master's interrupt line is high.

    With `timeout`, wait no longer than that much simulated time: a script
    that must look again every so often whether or not anything
    interrupts. It cannot tell which ended the wait, and looks.
    """
    if timeout is None:
        return Operation("wait_irq")
    return Operation("wait_irq", (timeout,))


def now() -> Operation:
    """Ask for the simulated time, in the unit of `ns` and `us`.

    It is the time as the operation is carried out, counted from the start of
    the simulation, and it is sent back into the script. 🎭 It stands for the
    timer that a CPU has.
    """
    return Operation("now")


def to_native(yielded: object) -> tuple[str | int | bytes, ...]:
    """What the simulator needs to carry out something a script yielded.

    That is (kind, *operands).
    """
    if not isinstance(yielded, Operation):
        raise TypeError(
            f"A script yielded {yielded!r}, which is not a bus operation. "
            "Yield operations such as sp.write32(address, value), "
            "sp.read(address, length) or sp.wait(sp.ns(10))."
        )
    return (yielded.kind, *yielded.operands)


def fits_32_bits(value: int) -> int:
    """`value`, or a ValueError if a 32-bit register cannot hold it."""
    if not 0 <= value < 2**32:
        shown = f"{value:#x}" if value >= 0 else str(value)
        raise ValueError(f"{shown} does not fit in 32 bits (0 to 0xffffffff).")
    return value
