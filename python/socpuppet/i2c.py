"""🧵 Python on an I2C bus: a device a controller talks to by its address.

🎓 I2C is a bus of two wires, a clock and a data line, which many chips
share. A transfer starts with an address, seven bits that pick one
device, and a bit for the direction. Then bytes go one way or the other,
each acknowledged by whoever received it, until a stop, or a start again.

A device here is any object with the four methods of `I2cDevice`. Hand it
to a controller by address: `sp.I2cController(devices={0x51: it})`. One that
can go wrong so that the whole bus is stuck has a `holds_the_clock` as well:
while it is True, nothing moves on the bus.
"""

from collections.abc import Mapping
from typing import ClassVar, Protocol, runtime_checkable


class I2cDevice(Protocol):
    """What a controller calls on a device on its bus."""

    def start(self, read: bool) -> bool:
        """A start, addressed to this device: `read` says which way.

        Return whether the device acknowledges.
        """
        ...

    def write(self, byte: int) -> bool:
        """A byte from the controller. Return whether it is acknowledged."""
        ...

    def read(self, last: bool) -> int:
        """A byte to the controller. `last` says it ends the read."""
        ...

    def stop(self) -> None:
        """A stop: the transfer is over."""


@runtime_checkable
class DescribedI2cDevice(I2cDevice, Protocol):
    """A device that says what it is, for the devicetree firmware is built by.

    A driver finds the device by its node there, and a device that says
    nothing of itself, such as a `Ram`, has none.
    """

    #: The node's name, before its address: what kind of chip it is.
    NODE: ClassVar[str]
    #: The node's properties, its `compatible` first.
    PROPERTIES: ClassVar[tuple[str, ...]]


class Ram:
    """A memory of `size` bytes, addressed with two bytes, high one first.

    🎓 It is the shape of the small memories boards have on I2C, a FRAM or
    an EEPROM, and what Zephyr's `i2c_ram` test writes and reads back: a
    write sends the address the bytes go to and then the bytes, and a read
    goes on from where the last write or read left off, so a read of a
    place is a write of its address alone and then a start again, to read.
    Past its last byte it goes on from its first.
    """

    #: How many bytes of address a write starts with.
    ADDRESS_BYTES = 2
    #: The bits those bytes have.
    _ADDRESS_BITS = (1 << 8 * ADDRESS_BYTES) - 1

    def __init__(self, size: int = 0x1_0000) -> None:
        self.memory = bytearray(size)
        self._address = 0
        self._address_bytes_to_come = 0

    def start(self, read: bool) -> bool:
        """A start: a write begins with the address, a read reads on."""
        self._address_bytes_to_come = 0 if read else self.ADDRESS_BYTES
        return True

    def write(self, byte: int) -> bool:
        """The next byte of the address, or of the data."""
        if self._address_bytes_to_come:
            self._address = (self._address << 8 | byte) & self._ADDRESS_BITS
            self._address_bytes_to_come -= 1
        else:
            self.memory[self._address % len(self.memory)] = byte
            self._step()
        return True

    def read(self, last: bool) -> int:
        """The byte where the RAM has got to, and on to the next."""
        byte = self.memory[self._address % len(self.memory)]
        self._step()
        return byte

    def stop(self) -> None:
        """Nothing to do: where it has got to stays for the next read."""

    def _step(self) -> None:
        self._address = (self._address + 1) % len(self.memory)


class _Sensor:
    """🎭 A sensor with a few registers, each picked by a pointer.

    🎓 It is how small measuring chips are made. The first byte of a write is
    the pointer, the number of a register. The bytes after it go into that
    register, its high byte first, and a read gives what is in it. The
    pointer stays, so firmware that reads the same register again and again
    writes it once.

    `answers` is whether it acknowledges its address. 🧵 Set it to False, and
    it is a sensor whose solder joint has cracked.

    `holds_the_clock` is whether it has gone wrong in a worse way. 🎓 A chip
    may hold the bus's clock low for a moment, to be given time. One that never
    lets go stops every transfer there is, with the other chips too.
    """

    #: How many bytes each register has, by its number, unless it is 2.
    _BYTES: ClassVar[Mapping[int, int]] = {}

    def __init__(self, registers: Mapping[int, int]) -> None:
        self.answers = True
        self.holds_the_clock = False
        #: What is in the registers that firmware may write.
        self._registers = dict(registers)
        self._pointer = 0
        self._pointer_to_come = False
        self._arrived = b""
        self._to_send = b""

    def _measured(self, register: int) -> int:
        """What a register that firmware only reads says just now."""
        raise NotImplementedError

    def start(self, read: bool) -> bool:
        """A start: a write begins with the pointer, a read needs none."""
        self._pointer_to_come = not read
        self._arrived = b""
        if read:
            # Taken once, so that both bytes are of the same reading.
            self._to_send = self._contents()
        return self.answers

    def write(self, byte: int) -> bool:
        """The pointer, or the next byte of what goes into its register."""
        if self._pointer_to_come:
            self._pointer = byte
            self._pointer_to_come = False
            return True
        self._arrived += bytes([byte])
        if self._pointer in self._registers and len(
            self._arrived
        ) == self._BYTES.get(self._pointer, 2):
            self._registers[self._pointer] = int.from_bytes(self._arrived)
        return True

    def read(self, last: bool) -> int:
        """The next byte of the register, and its first again after all."""
        byte, rest = self._to_send[0], self._to_send[1:]
        self._to_send = rest + bytes([byte])
        return byte

    def stop(self) -> None:
        """Nothing to do: the pointer stays for the next read."""

    def _contents(self) -> bytes:
        value = self._registers.get(self._pointer)
        if value is None:
            value = self._measured(self._pointer) & 0xFFFF
        return value.to_bytes(self._BYTES.get(self._pointer, 2))


class TemperatureSensor(_Sensor):
    """🎭 A temperature sensor: it is as hot as its `celsius` says.

    It stands for an LM75B, and answers as that chip's public datasheet
    says: the temperature in steps of an eighth of a degree, from -55 to 125
    degrees, and three registers to write. 🎓 Several makers have sold an
    LM75 for decades, and Zephyr's `lm75` and Linux's driver of the same
    name drive any of them.

    What is left out is its output pin, which a real one pulls when the
    temperature passes the limit in its registers, and its sleep: this one
    keeps what firmware writes about either, and does nothing with it.
    """

    NODE = "temperature-sensor"
    PROPERTIES = ('compatible = "lm75";',)
    _TEMPERATURE, _CONFIGURATION, _HYSTERESIS, _LIMIT = range(4)
    _BYTES: ClassVar[Mapping[int, int]] = {_CONFIGURATION: 1}
    #: The coldest and the hottest it can measure.
    LOWEST, HIGHEST = -55.0, 125.0

    def __init__(self, celsius: float = 25.0) -> None:
        # What an LM75B's limits are at power-on: 75 and 80 degrees.
        super().__init__(
            {
                self._CONFIGURATION: 0,
                self._HYSTERESIS: 75 << 8,
                self._LIMIT: 80 << 8,
            }
        )
        self.celsius = celsius

    @property
    def celsius(self) -> float:
        """🧵 How hot it is where the sensor sits, in degrees Celsius."""
        return self._celsius

    @celsius.setter
    def celsius(self, celsius: float) -> None:
        if not self.LOWEST <= celsius <= self.HIGHEST:
            raise ValueError(
                f"A temperature sensor was put in {celsius} °C, and it "
                f"measures from {self.LOWEST:.0f} to {self.HIGHEST:.0f} °C. "
                "Set its `celsius` to one of those."
            )
        self._celsius = celsius

    def _measured(self, register: int) -> int:
        """The temperature: eighths of a degree, from the register's bit 5."""
        if register != self._TEMPERATURE:
            return 0
        return round(self._celsius * 8) << 5


class PowerMeter(_Sensor):
    """🎭 A power meter: what it is wired into draws its `watts`.

    It stands for an INA226, and answers as that chip's public datasheet
    says. 🎓 It measures two voltages: that of the supply, and the tiny one
    across a shunt, a resistor of a known size that the whole current goes
    through. From the two it works out the current and the power, once
    firmware has told it, in its calibration register, how big the shunt is.
    Until then it says 0 for both. Zephyr's `ina2xx` and Linux's driver of
    the same name drive it.

    The supply here is always at `VOLTS`, and the shunt is `SHUNT_OHMS`.
    What is left out is its alert pin and the two registers for that, and
    the time a measurement takes: this one's numbers are always fresh.
    """

    _CONFIGURATION, _SHUNT, _BUS, _POWER, _CURRENT, _CALIBRATION = range(6)
    _MAKER, _DIE = 0xFE, 0xFF
    #: The supply's voltage, and the shunt's resistance.
    VOLTS = 12.0
    SHUNT_OHMS = 0.002
    #: What one step of each voltage's register is, in volts.
    _SHUNT_STEP = 2.5e-6
    _BUS_STEP = 1.25e-3
    #: The most it can measure: what the shunt's register has room for.
    HIGHEST = 0x7FFF * _SHUNT_STEP / SHUNT_OHMS * VOLTS
    NODE = "power-monitor"
    #: 🎓 A driver has to be told how big the shunt is, which no register says,
    #: and how big a step of the current to ask for: here as big as a step of
    #: the shunt's voltage is, so that nothing is lost in between.
    PROPERTIES = (
        'compatible = "ti,ina226";',
        f"rshunt-micro-ohms = <{round(SHUNT_OHMS * 1e6)}>;",
        f"current-lsb-microamps = <{round(_SHUNT_STEP / SHUNT_OHMS * 1e6)}>;",
    )

    def __init__(self, watts: float = 0.0) -> None:
        # What an INA226's configuration is at power-on.
        super().__init__({self._CONFIGURATION: 0x4127, self._CALIBRATION: 0})
        self.watts = watts

    @property
    def watts(self) -> float:
        """🧵 The power drawn through it, in watts."""
        return self._watts

    @watts.setter
    def watts(self, watts: float) -> None:
        if not 0 <= watts <= self.HIGHEST:
            raise ValueError(
                f"A power meter was given {watts} W to measure, and it "
                f"measures from 0 to {int(self.HIGHEST)} W. Set its `watts` "
                "to one of those."
            )
        self._watts = watts

    def _measured(self, register: int) -> int:
        """What it measures, or has worked out, or who it is."""
        amps = self._watts / self.VOLTS
        shunt = round(amps * self.SHUNT_OHMS / self._SHUNT_STEP)
        bus = round(self.VOLTS / self._BUS_STEP)
        # The two formulas, and their numbers, are the datasheet's.
        current = shunt * self._registers[self._CALIBRATION] // 2048
        return {
            self._SHUNT: shunt,
            self._BUS: bus,
            self._CURRENT: current,
            self._POWER: current * bus // 20_000,
            self._MAKER: int.from_bytes(b"TI"),
            self._DIE: 0x2260,
        }.get(register, 0)
