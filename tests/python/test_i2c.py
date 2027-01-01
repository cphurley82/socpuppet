"""Python's devices for an I2C bus (`socpuppet.i2c`), with no platform."""

import math

import pytest

from socpuppet.i2c import PowerMeter, Ram, TemperatureSensor


def write(ram, address, data):
    """A write to `ram` as Zephyr's test makes it: the address, then data."""
    ram.start(read=False)
    for byte in (address >> 8, address & 0xFF, *data):
        assert ram.write(byte)
    ram.stop()


def read(ram, address, count):
    """A read from `ram`: the address written, then a start again to read."""
    ram.start(read=False)
    ram.write(address >> 8)
    ram.write(address & 0xFF)
    ram.start(read=True)
    got = [ram.read(last=index == count - 1) for index in range(count)]
    ram.stop()
    return bytes(got)


class TestARam:
    def test_acknowledges_its_address(self):
        assert Ram().start(read=False)

    def test_reads_back_what_was_written_from_where_it_was_written(self):
        ram = Ram()

        write(ram, 0x0102, b"spam")

        assert read(ram, 0x0102, 4) == b"spam"

    def test_starts_again_at_its_first_byte_past_its_last(self):
        ram = Ram(size=0x100)

        write(ram, 0x00FF, b"ab")

        assert read(ram, 0x0000, 1) == b"b"

    def test_of_a_size_that_is_no_power_of_two_writes_where_it_is_told(self):
        ram = Ram(size=1000)

        write(ram, 3, b"spam")
        write(ram, 5, b"e")

        assert read(ram, 3, 4) == b"spem"


def write_register(sensor, pointer, data):
    """A write to a sensor's register: the pointer to it, then the data."""
    sensor.start(read=False)
    for byte in (pointer, *data):
        assert sensor.write(byte)
    sensor.stop()


def read_register(sensor, pointer, count=2):
    """A read of a sensor's register as a driver makes it: the pointer
    written, then a start again to read."""
    sensor.start(read=False)
    sensor.write(pointer)
    return read_on(sensor, count)


def read_on(sensor, count):
    """A read with no pointer written first."""
    sensor.start(read=True)
    got = [sensor.read(last=index == count - 1) for index in range(count)]
    sensor.stop()
    return bytes(got)


@pytest.mark.parametrize("make", [TemperatureSensor, PowerMeter])
class TestASensor:
    #: One of each sensor's registers that is not the one its pointer starts
    #: at, and does not read as that one does.
    LATER_REGISTER = 2

    def test_acknowledges_its_address_until_it_stops_answering(self, make):
        sensor = make()
        assert sensor.start(read=True)

        sensor.answers = False

        assert not sensor.start(read=True)
        assert not sensor.start(read=False)

    def test_reads_the_register_its_pointer_was_left_at(self, make):
        sensor = make()

        first = read_register(sensor, self.LATER_REGISTER)

        assert read_on(sensor, len(first)) == first


class TestATemperatureSensor:
    TEMPERATURE, CONFIGURATION, HYSTERESIS, LIMIT = range(4)

    # The pairs are the ones an LM75B's datasheet has in its table.
    @pytest.mark.parametrize(
        ("celsius", "register"),
        [
            (125.0, "7d00"),
            (25.0, "1900"),
            (0.125, "0020"),
            (0.0, "0000"),
            (-0.125, "ffe0"),
            (-55.0, "c900"),
        ],
    )
    def test_says_its_temperature_as_an_lm75b_does(self, celsius, register):
        sensor = TemperatureSensor()

        sensor.celsius = celsius

        assert read_register(sensor, self.TEMPERATURE).hex() == register

    def test_says_a_temperature_between_two_steps_as_the_nearer(self):
        sensor = TemperatureSensor()

        sensor.celsius = 91.55

        assert read_register(sensor, self.TEMPERATURE).hex() == "5b80"

    @pytest.mark.parametrize("celsius", [-55.1, 125.1, math.nan])
    def test_refuses_a_temperature_it_could_not_measure(self, celsius):
        sensor = TemperatureSensor()

        with pytest.raises(ValueError, match="from -55 to 125"):
            sensor.celsius = celsius

    def test_starts_with_an_lm75bs_limits(self):
        sensor = TemperatureSensor()

        assert read_register(sensor, self.HYSTERESIS).hex() == "4b00"
        assert read_register(sensor, self.LIMIT).hex() == "5000"

    def test_keeps_what_is_written_to_its_other_registers(self):
        sensor = TemperatureSensor()

        write_register(sensor, self.CONFIGURATION, [0x02])
        write_register(sensor, self.HYSTERESIS, [0x55, 0x00])
        write_register(sensor, self.LIMIT, [0x5A, 0x80])

        assert read_register(sensor, self.CONFIGURATION, 1).hex() == "02"
        assert read_register(sensor, self.HYSTERESIS).hex() == "5500"
        assert read_register(sensor, self.LIMIT).hex() == "5a80"

    def test_takes_no_notice_of_a_write_of_its_temperature(self):
        sensor = TemperatureSensor(celsius=25.0)

        write_register(sensor, self.TEMPERATURE, [0x7D, 0x00])

        assert read_register(sensor, self.TEMPERATURE).hex() == "1900"


class TestAPowerMeter:
    CONFIGURATION, SHUNT, BUS, POWER, CURRENT, CALIBRATION = range(6)
    MAKER, DIE = 0xFE, 0xFF
    #: For a current register in steps of 1 mA with a shunt of 2 mΩ, by the
    #: INA226's formula: 0.00512 / (0.001 * 0.002).
    ONE_MILLIAMP = bytes.fromhex("0a00")

    def test_says_who_it_is_as_an_ina226_does(self):
        meter = PowerMeter()

        assert read_register(meter, self.MAKER) == b"TI"
        assert read_register(meter, self.DIE).hex() == "2260"

    def test_starts_with_an_ina226s_configuration(self):
        meter = PowerMeter()

        assert read_register(meter, self.CONFIGURATION).hex() == "4127"

    def test_measures_the_current_that_makes_the_power_at_12_volts(self):
        meter = PowerMeter()
        write_register(meter, self.CALIBRATION, self.ONE_MILLIAMP)

        meter.watts = 120.0

        # 10 A through 2 mΩ is 20 mV, in steps of 2.5 µV; 12 V is in steps
        # of 1.25 mV, and the power in steps of 25 mA's worth of a volt.
        assert int.from_bytes(read_register(meter, self.SHUNT)) == 8000
        assert int.from_bytes(read_register(meter, self.BUS)) == 9600
        assert int.from_bytes(read_register(meter, self.CURRENT)) == 10_000
        assert int.from_bytes(read_register(meter, self.POWER)) == 4800

    def test_says_no_current_and_no_power_until_it_is_calibrated(self):
        meter = PowerMeter(watts=120.0)

        assert read_register(meter, self.CURRENT) == bytes(2)
        assert read_register(meter, self.POWER) == bytes(2)

    def test_takes_no_notice_of_a_write_of_what_it_measures(self):
        meter = PowerMeter(watts=120.0)

        write_register(meter, self.BUS, [0, 0])

        assert int.from_bytes(read_register(meter, self.BUS)) == 9600

    @pytest.mark.parametrize("watts", [-1.0, 492.0, math.nan])
    def test_refuses_a_power_it_could_not_measure(self, watts):
        meter = PowerMeter()

        with pytest.raises(ValueError, match="from 0 to 491"):
            meter.watts = watts
