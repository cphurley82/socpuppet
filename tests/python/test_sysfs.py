"""🐧 A PCI function's registers through sysfs, as socpuppet.sysfs has them.

Here sysfs is 🎭 a folder of the test's own, laid out as Linux lays out
/sys/bus/pci/devices: each function a folder, with its `vendor`, `device`,
`class` and `enable`, and its BAR0 as `resource0`, which a plain file of
4 KiB stands in for: mapping it reaches its bytes as mapping the real one
reaches the registers. ⚠️ A file takes a byte at a time as gladly, and a
register does not: that each access is one of 32 bits is shown by Linux on
the RISC-V host (test_linux_card_driver.py).
"""

import pytest

from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
)
from socpuppet.boards.scale_up import SWITCH_CLASS, SWITCH_DEVICE_ID
from socpuppet.sysfs import SysfsFunction, functions

BAR0_SIZE = 4096
SWITCH_AT = "0000:00:05.0"
CARD_AT = "0000:00:01.0"


def a_function(devices, address, device, class_code, *, enabled=False):
    """Lay out a function at `address`, as sysfs shows it."""
    folder = devices / address
    folder.mkdir(parents=True)
    (folder / "vendor").write_text(f"{VENDOR_ID:#06x}\n")
    (folder / "device").write_text(f"{device:#06x}\n")
    (folder / "class").write_text(f"{class_code:#08x}\n")
    (folder / "enable").write_text(f"{int(enabled)}\n")
    (folder / "resource0").write_bytes(bytes(BAR0_SIZE))
    return folder


@pytest.fixture
def devices(tmp_path):
    devices = tmp_path / "devices"
    a_function(devices, CARD_AT, DEVICE_ID, ACCELERATOR_CLASS)
    a_function(devices, SWITCH_AT, SWITCH_DEVICE_ID, SWITCH_CLASS)
    return devices


class TestWhenAProgramOpensAFunctionThroughSysfs:
    def test_it_says_who_it_is(self, devices):
        with SysfsFunction(SWITCH_AT, devices=devices) as function:
            assert function.identity == (
                VENDOR_ID,
                SWITCH_DEVICE_ID,
                SWITCH_CLASS,
            )

    def test_a_register_written_is_in_its_bar0(self, devices):
        with SysfsFunction(SWITCH_AT, devices=devices) as function:
            function.write32(0x10, 0x5EA)

        bar0 = (devices / SWITCH_AT / "resource0").read_bytes()
        assert bar0[0x10:0x14] == (0x5EA).to_bytes(4, "little")

    def test_a_register_read_is_what_its_bar0_holds(self, devices):
        resource0 = devices / SWITCH_AT / "resource0"
        bar0 = bytearray(resource0.read_bytes())
        bar0[0x20:0x24] = (0xE665).to_bytes(4, "little")
        resource0.write_bytes(bar0)

        with SysfsFunction(SWITCH_AT, devices=devices) as function:
            assert function.read32(0x20) == 0xE665

    @pytest.mark.parametrize("offset", [BAR0_SIZE, -4, 0x12])
    def test_a_register_that_is_not_in_its_bar0_is_refused(
        self, devices, offset
    ):
        with (
            SysfsFunction(SWITCH_AT, devices=devices) as function,
            pytest.raises(IndexError, match=f"{BAR0_SIZE:#x} bytes"),
        ):
            function.read32(offset)

    def test_a_value_wider_than_a_register_is_refused(self, devices):
        with (
            SysfsFunction(SWITCH_AT, devices=devices) as function,
            pytest.raises(ValueError, match="32 bits"),
        ):
            function.write32(0x10, 1 << 32)

    def test_it_is_enabled_while_open_and_not_after(self, devices):
        enable = devices / SWITCH_AT / "enable"

        with SysfsFunction(SWITCH_AT, devices=devices):
            assert enable.read_text().strip() == "1"
        assert enable.read_text().strip() == "0"

    def test_once_closed_its_registers_are_refused(self, devices):
        with SysfsFunction(SWITCH_AT, devices=devices) as function:
            pass

        with pytest.raises(IndexError):
            function.write32(0x10, 1)


class TestWhenAProgramOpensAFunctionAlreadyEnabled:
    def test_it_is_left_enabled_after(self, tmp_path):
        devices = tmp_path / "devices"
        a_function(
            devices, SWITCH_AT, SWITCH_DEVICE_ID, SWITCH_CLASS, enabled=True
        )

        with SysfsFunction(SWITCH_AT, devices=devices):
            pass

        assert (devices / SWITCH_AT / "enable").read_text().strip() == "1"


class TestWhenAProgramLooksForTheSwitch:
    def test_it_finds_the_switch_alone_by_its_ids(self, devices):
        assert functions(device=SWITCH_DEVICE_ID, devices=devices) == [
            SWITCH_AT
        ]
