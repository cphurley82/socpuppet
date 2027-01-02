"""Zephyr's own drivers read an accelerator card's sensors.

🎭 The sensors are stand-ins, and these tests say that they answer as the
chips they stand for do: Zephyr's `lm75` and `ina2xx` drivers were written
for the chips, and know nothing of socpuppet. What asks them is Zephyr's
`samples/sensor/sensor_shell`, built for the card as `firmware/build.py`
builds it, with nothing of socpuppet's in the application.
"""

import re

import pytest

import socpuppet as sp
from cast import SHELL_PROMPT
from socpuppet.boards.accelerator import accelerator
from socpuppet.boards.accelerator_card import (
    BOARD_SENSOR,
    ENGINES_SENSOR,
    MEMORY_SENSOR,
    POWER_SENSOR,
    SENSORS_BASE,
)
from socpuppet.boards.scripted_host import idle_host
from socpuppet.regs import i2c_controller

SENSOR_SHELL = "sensor_shell_socpuppet_accelerator.elf"
#: Zephyr starts in a few milliseconds and answers a line in less. This
#: leaves room and still ends a run that never answers.
LONG_ENOUGH = sp.ms(200)
#: The devices' names in Zephyr, which are their nodes' in the devicetree.
BOARD = f"temperature-sensor@{BOARD_SENSOR:x}"
ENGINES = f"temperature-sensor@{ENGINES_SENSOR:x}"
MEMORY = f"temperature-sensor@{MEMORY_SENSOR:x}"
POWER = f"power-monitor@{POWER_SENSOR:x}"
#: What the shell says a channel's reading is, in the channel's own unit.
READING = re.compile(r"channel type=\d+\((\w+)\).*\((-?[\d.]+)\)")


@pytest.mark.platform
class TestWhenZephyrReadsACardsTemperatureSensor:
    @pytest.mark.parametrize(
        ("sensor", "node", "celsius"),
        [
            ("board", BOARD, -12.5),
            ("engines", ENGINES, 91.5),
            ("memory", MEMORY, 40.125),
        ],
    )
    def test_it_is_as_hot_as_python_says(self, firmware, sensor, node, celsius):
        board = a_card_running_the_shell(firmware)
        getattr(board.card.sensors, sensor).celsius = celsius

        said = ask(board, f"sensor get {node} ambient_temp")

        assert readings_in(said) == {"ambient_temp": celsius}, said


@pytest.mark.platform
class TestWhenZephyrReadsACardsPowerMeter:
    def test_it_draws_what_python_says_from_a_supply_of_12_volts(
        self, firmware
    ):
        board = a_card_running_the_shell(firmware)
        board.card.sensors.power.watts = 75.0

        said = ask(board, f"sensor get {POWER} voltage current power")

        # The meter's steps are 1.25 mA of current, and 31 mW of power.
        read = readings_in(said)
        assert read["voltage"] == 12.0, said
        assert read["current"] == pytest.approx(75.0 / 12.0, abs=0.00125), said
        assert read["power"] == pytest.approx(75.0, abs=0.032), said


@pytest.mark.platform
class TestWhenZephyrReadsASensorThatDoesNotAnswer:
    @pytest.mark.parametrize(
        ("sensor", "node", "channel"),
        [
            ("engines", ENGINES, "ambient_temp"),
            ("power", POWER, "power"),
        ],
    )
    def test_the_driver_says_it_failed_and_gives_no_reading(
        self, firmware, sensor, node, channel
    ):
        board = a_card_running_the_shell(firmware)
        getattr(board.card.sensors, sensor).answers = False

        said = ask(board, f"sensor get {node} {channel}")

        assert "Read failed" in said
        assert readings_in(said) == {}, said

    def test_the_bus_is_free_again(self, firmware):
        board = a_card_running_the_shell(firmware)
        board.card.sensors.engines.answers = False

        ask(board, f"sensor get {ENGINES} ambient_temp")

        status = board.platform.peek32(
            SENSORS_BASE + i2c_controller.STATUS, via=board.card.cpu.socket
        )
        assert not status & i2c_controller.STATUS_BUSY


def a_card_running_the_shell(firmware):
    """A card with telemetry and Zephyr's sensor shell for its firmware, run
    until the shell prompts."""
    board = accelerator(host=idle_host, errors=True, telemetry=True)
    board.platform.build()
    board.platform.load_elf(firmware(SENSOR_SHELL), via=board.card.cpu.socket)
    wait_for_a_prompt(board)
    return board


def ask(board, command):
    """Type `command` at the shell, and return what it answers."""
    asked = len(board.card.cpu_kit.uart.output)
    board.card.cpu_kit.uart.write(command + "\n")
    wait_for_a_prompt(board, after=asked + len(command))
    return board.card.cpu_kit.uart.output[asked:]


def wait_for_a_prompt(board, after=0):
    """Run until the shell prompts, `after` so much of its output."""
    uart = board.card.cpu_kit.uart
    board.platform.run_until(
        lambda: SHELL_PROMPT in uart.output[after:], timeout=LONG_ENOUGH
    )


def readings_in(said):
    """What the shell said each channel's reading is, by the channel."""
    return {channel: float(value) for channel, value in READING.findall(said)}
