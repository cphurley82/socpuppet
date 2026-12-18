"""🎭 Two accelerator cards on a scale-up link, and a scripted host.

    host ══ root port 0 ══ card 0 ─ port ═══╗
         ══ root port 1 ══ card 1 ─ port ═══╬══ 🎭 switch
         ══ root port 2 ══ the switch's management function

Each card's firmware brings its link up. The host finds the switch's
management function by scanning, as it finds the cards, and through it
sees each card's link and writes the routes (docs/models/scale-up-link.md).
"""

import pytest

import socpuppet as sp
from socpuppet.boards.accelerator import (
    PORT_BASE,
    accelerator,
    bring_up_the_switch,
)
from socpuppet.boards.scripted_host import idle_host
from socpuppet.regs import scale_up_port, scale_up_switch


def training_firmware(serial_number):
    """A firmware that brings its card's link up, saying it is
    `serial_number`, and does nothing else."""

    def firmware():
        yield sp.write32(PORT_BASE + scale_up_port.SERIAL_NUMBER, serial_number)
        yield sp.write32(
            PORT_BASE + scale_up_port.CONTROL, scale_up_port.CONTROL_TRAIN
        )

    return firmware


def run_as_the_host(steps, *, cards=2, firmware=None):
    """Runs `steps(switch)` as the host, with the switch's function open,
    and returns what they return."""
    returned = []

    def host():
        switch = yield from bring_up_the_switch()
        returned.append((yield from steps(switch)))

    board = accelerator(
        host=host,
        cards=cards,
        scale_up=True,
        firmware=firmware
        or [training_firmware(0x5E00 + card) for card in range(cards)],
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(100))
    assert returned, "The host's script did not get to its end."
    (value,) = returned
    return value


def wait_for_every_link(switch):
    """Steps that wait until every port of the switch is up."""
    ports = yield from switch.read(scale_up_switch.PORTS)
    for port in range(ports):
        while not (
            (yield from switch.read(scale_up_switch.PORT_STATUS + 4 * port))
            & scale_up_switch.PORT_STATUS_UP
        ):
            yield sp.wait(sp.us(1))
    return ports


@pytest.mark.platform
class TestTwoCardsOnAScaleUpLink:
    def test_the_host_sees_each_link_come_up_and_which_card_is_on_it(self):
        def steps(switch):
            ports = yield from wait_for_every_link(switch)
            far_ends = []
            for port in range(ports):
                far_ends.append(
                    (
                        yield from switch.read(
                            scale_up_switch.PORT_FAR_END + 4 * port
                        )
                    )
                )
            return far_ends

        assert run_as_the_host(steps) == [0x5E00, 0x5E01]


class TestAScaleUpBoard:
    def test_with_more_cards_than_root_ports_left_for_them_is_refused(self):
        with pytest.raises(ValueError, match=r"5 cards.*switch"):
            accelerator(host=idle_host, cards=6, scale_up=True)
