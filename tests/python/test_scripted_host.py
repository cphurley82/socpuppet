"""🎭 The scripted host: a script in the CPU's place, with a PCIe link.

The least a host can be and still use a device over PCIe
(`socpuppet.boards.scripted_host`).
"""

import pytest

import socpuppet as sp
from socpuppet.boards.drive import (
    NVME_CLASS,
    add_behavioral_drive,
    connect_the_link,
)
from socpuppet.boards.scripted_host import (
    ROOT_PORTS_ECAM_BASE,
    WINDOWS_FOR_EVERY_BUS,
    add_scripted_host,
)

#: What a root port says it is: a bridge from one PCI bus to another.
PCI_TO_PCI_BRIDGE = 0x06_04_00


@pytest.mark.platform
class TestWhenTheScriptedHostHasRootPorts:
    def test_its_scan_finds_a_port_on_bus_0_and_the_device_beneath_on_bus_1(
        self,
    ):
        found = []

        def script():
            pci = sp.PcieHost(ecam=ROOT_PORTS_ECAM_BASE)
            found.extend((yield from pci.scan()))

        platform = sp.Platform()
        host = add_scripted_host(platform, script, root_ports=True)
        add_behavioral_drive(platform, host.root_complex, blocks=64)
        platform.build()

        platform.run()

        assert [(str(function), function.class_code) for function in found] == [
            ("00:00.0", PCI_TO_PCI_BRIDGE),
            ("01:00.0", NVME_CLASS),
        ]


@pytest.mark.platform
class TestWhenTheScriptedHostHasWindowsForEveryBus:
    def test_its_scan_finds_a_device_beneath_the_last_port_of_a_full_switch(
        self,
    ):
        found = []

        def script():
            pci = sp.PcieHost(ecam=WINDOWS_FOR_EVERY_BUS.ecam)
            found.extend((yield from pci.scan()))

        platform = sp.Platform()
        host = add_scripted_host(
            platform, script, root_ports=True, windows=WINDOWS_FOR_EVERY_BUS
        )
        switch = platform.add("switch", sp.PcieSwitch(devices=32))
        connect_the_link(platform, host.root_complex, switch, device=0)
        add_behavioral_drive(platform, switch, blocks=64, device=31)
        platform.build()

        platform.run()

        # The switch's link is bus 1, the bus inside it 2, and the last
        # port's 34, which is 0x22.
        drives = [str(f) for f in found if f.class_code == NVME_CLASS]
        assert drives == ["22:00.0"]
