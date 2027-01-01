"""An accelerator card's sensors, and the page its host reads them in.

What each side may read and write in the page is held in C++
(`tests/cpp/unit/accelerator_frontend_logic_test.cpp`), and how a sensor
answers in `test_i2c.py`. These tests are of a card that has both.
"""

import pytest

import socpuppet as sp
from socpuppet.boards.accelerator import (
    FRONTEND_BASE,
    accelerator,
    add_accelerator,
    bring_up_the_card,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.accelerator_card import (
    BOARD_SENSOR,
    ENGINES_SENSOR,
    MEMORY_SENSOR,
    POWER_SENSOR,
    SENSORS_BASE,
    SENSORS_SOURCE,
)
from socpuppet.boards.scripted_host import add_scripted_host, idle_host
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_rings,
    accelerator_telemetry,
    scale_up_forwarder,
)
from wiring import what_drives

#: A card's registers, as its host finds them.
BAR0 = card_registers(0)
#: The sensor for its engines' temperature, and its reading.
ENGINES = 1
READING = (
    accelerator_telemetry.SENSOR
    + ENGINES * accelerator_telemetry.SENSOR_STRIDE
    + accelerator_telemetry.SENSOR_READING
)
#: The stand-in for a card's firmware is ready in well under a millisecond.
#: This leaves room and still ends a run whose host never finds out.
LONG_ENOUGH = sp.ms(10)


class TestACardWithTelemetry:
    def test_has_three_temperature_sensors_and_a_power_meter_on_a_bus(self):
        card = accelerator(host=idle_host, errors=True, telemetry=True).card

        assert card.i2c.component.devices == {
            BOARD_SENSOR: card.sensors.board,
            ENGINES_SENSOR: card.sensors.engines,
            MEMORY_SENSOR: card.sensors.memory,
            POWER_SENSOR: card.sensors.power,
        }

    def test_its_cpu_finds_the_buss_controller_and_is_interrupted_by_it(self):
        board = accelerator(host=idle_host, errors=True, telemetry=True)
        card = board.card

        [mapped] = [
            each
            for each in board.platform.address_map(via=card.cpu.socket)
            if each.component == card.i2c.path
        ]
        assert mapped.address == SENSORS_BASE
        assert what_drives(
            board.platform,
            getattr(card.cpu_kit.plic, f"source{SENSORS_SOURCE}"),
        ) == [card.i2c.irq.path]

    def test_has_its_buss_controller_reset_when_the_card_is(self):
        board = accelerator(host=idle_host, errors=True, telemetry=True)
        card = board.card

        assert what_drives(board.platform, card.i2c.reset) == [
            card.frontend.card_reset.path
        ]

    def test_is_refused_unless_it_reports_its_errors_too(self):
        with pytest.raises(ValueError, match=r"telemetry=True.*errors=True"):
            accelerator(host=idle_host, telemetry=True)

    def test_each_card_of_a_board_has_sensors_of_its_own(self):
        board = accelerator(
            host=idle_host, cards=2, errors=True, telemetry=True
        )
        one, other = board.cards

        one.sensors.engines.celsius = 96.0

        assert other.sensors.engines.celsius != 96.0


@pytest.mark.platform
class TestWhenTheCpuOfACardWritesAReadingInItsTelemetryPage:
    def test_the_host_reads_it_where_the_cards_register_says_the_page_is(self):
        stand_in = scripted_firmware()
        read = []

        def firmware():
            page = FRONTEND_BASE + accelerator_frontend.SIZE
            yield sp.write32(page + READING, 91_500)
            yield from stand_in.script()

        def host():
            yield from bring_up_the_card()
            page = yield sp.read32(BAR0 + accelerator_rings.TELEMETRY)
            read.append((yield sp.read32(BAR0 + page + READING)))

        board = accelerator(
            host=host, firmware=firmware, errors=True, telemetry=True
        )
        board.platform.build()
        board.platform.run_until(lambda: read, timeout=LONG_ENOUGH)

        assert read == [91_500]


@pytest.mark.platform
class TestACardWithNeighbours:
    @pytest.mark.parametrize(
        ("telemetry", "where"),
        [
            (False, accelerator_rings.SIZE),
            (True, accelerator_rings.SIZE + accelerator_telemetry.SIZE),
        ],
    )
    def test_has_its_forwarder_after_the_pages_and_where_its_register_says(
        self, telemetry, where
    ):
        found = []

        def host():
            yield from bring_up_the_card()
            forwarder = yield sp.read32(BAR0 + accelerator_rings.FORWARDER)
            ports = yield sp.read32(BAR0 + forwarder + scale_up_forwarder.PORTS)
            found.append((forwarder, ports))

        platform = a_card_with_two_neighbours(host, telemetry=telemetry)
        platform.build()
        platform.run_until(lambda: found, timeout=LONG_ENOUGH)

        # Port 0 is the card's own, and there is one for each neighbour.
        assert found == [(where, 3)]


class TestACardWithoutTelemetry:
    def test_has_no_sensors_and_no_bus_for_them(self):
        card = accelerator(host=idle_host, errors=True).card

        assert card.sensors is None
        assert card.i2c is None

    def test_has_no_room_for_a_telemetry_page_in_its_bar0(self):
        card = accelerator(host=idle_host, errors=True).card

        assert card.bar0_size == accelerator_rings.SIZE


def a_card_with_two_neighbours(host, *, telemetry):
    """A platform of 🎭 a `host` and a card with links for two neighbours,
    which are not there."""
    platform = sp.Platform()
    scripted_host = add_scripted_host(
        platform, host, group=platform.group("host"), root_ports=True
    )
    add_accelerator(
        platform,
        scripted_host.root_complex,
        group=platform.group("card"),
        firmware=scripted_firmware().script,
        neighbours=2,
        errors=True,
        telemetry=telemetry,
    )
    return platform
