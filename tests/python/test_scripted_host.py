"""🎭 The scripted host: a script in the CPU's place, with a PCIe link.

The least a host can be and still use a device over PCIe
(`socpuppet.boards.scripted_host`).
"""

import pytest

import socpuppet as sp
from socpuppet.boards.drive import NVME_CLASS, add_behavioral_drive
from socpuppet.boards.scripted_host import (
    ROOT_PORTS_ECAM_BASE,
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
