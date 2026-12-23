"""🐧 What tells a program under Linux that a scale-up link has changed.

The driver's device for it is one of UIO's, /dev/uio<n>, which sysfs lists
under the function. Here a FIFO plays it: like it, it is readable once
there is news, and hands over four bytes of it. The driver itself is held to
the same by test_qemu_guest.py, in a Linux that has it.
"""

import os
import sys

import pytest

import socpuppet as sp
from socpuppet.link_interrupts import LinkInterrupts
from socpuppet.user_space import UserSpaceHost

if sys.platform != "linux":
    pytest.skip(
        "🐧 the driver is Linux's, and so is what plays it here",
        allow_module_level=True,
    )

SWITCH_AT = "0000:00:05.0"


@pytest.fixture
def linux(tmp_path):
    """🎭 Where Linux lists its functions and has its devices, the switch
    among them and with no driver: what a `LinkInterrupts` is given."""
    places = {"functions": tmp_path / "sys", "devices": tmp_path / "dev"}
    (places["functions"] / SWITCH_AT).mkdir(parents=True)
    places["devices"].mkdir()
    return places


@pytest.fixture
def driver(linux):
    """The driver's end of the switch's device: `interrupt` writes to it."""
    (linux["functions"] / SWITCH_AT / "uio" / "uio3").mkdir(parents=True)
    device = linux["devices"] / "uio3"
    os.mkfifo(device)
    descriptor = os.open(device, os.O_RDWR)
    yield descriptor
    os.close(descriptor)


def interrupt(driver):
    """Have the switch interrupt: the driver says so, by a count."""
    os.write(driver, (1).to_bytes(4, sys.byteorder))


class TestWhenAHostTakesTheLinksInterrupts:
    def test_one_ends_a_wait(self, driver, linux):
        host = UserSpaceHost()
        with LinkInterrupts(SWITCH_AT, **linux) as links:
            host.take_interrupts_of(links)
            interrupt(driver)

            assert host.carry_out(host.interrupt(timeout=sp.ms(1))) == 1

    def test_one_that_ended_a_wait_does_not_end_the_next(self, driver, linux):
        host = UserSpaceHost()
        with LinkInterrupts(SWITCH_AT, **linux) as links:
            host.take_interrupts_of(links)
            interrupt(driver)
            host.carry_out(host.interrupt(timeout=sp.ms(1)))

            assert host.carry_out(host.interrupt(timeout=sp.ms(1))) == 0

    def test_once_closed_they_are_waited_for_no_more(self, driver, linux):
        host = UserSpaceHost()
        with LinkInterrupts(SWITCH_AT, **linux) as links:
            host.take_interrupts_of(links)
        interrupt(driver)

        assert host.carry_out(host.interrupt(timeout=sp.ms(1))) == 0


class TestWhenTheDriverHasNoDeviceForAFunction:
    def test_it_is_refused_saying_what_would_have_one(self, linux):
        with pytest.raises(FileNotFoundError, match="socpuppet_accel"):
            LinkInterrupts(SWITCH_AT, **linux)
