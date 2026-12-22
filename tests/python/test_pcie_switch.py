"""Eight NVMe drives beneath one root port, through a PCIe switch.

host ─▶ bus ─┬─▶ ram
 ▲      ▲    ├─▶ msi receiver ──▶ host's interrupt
 │      └────┴─▶ root complex
 │                 └ root port ══ switch ─┬ port 0 ══ drive 0
 │                                        ├ port 1 ══ drive 1
 │                                        └ ...       ... drive 7

🎭 The host is the Python stand-in. Linux finds the same eight in
`test_linux_nvme.py`, and the switch's contract, with a debugger's look and
a switch beneath a switch, is `tests/cpp/contracts/pcie_switch_contract.h`.
"""

import pytest

import socpuppet as sp
from socpuppet.boards.accelerator import bring_up_the_cards
from socpuppet.boards.accelerator_card import (
    add_accelerator_behind_an_endpoint,
    add_scripted_accelerator,
    card_group,
    scripted_firmware,
)
from socpuppet.boards.drive import (
    NVME_CLASS,
    add_behavioral_drive,
    connect_the_link,
)
from socpuppet.boards.scripted_host import (
    WINDOWS_FOR_EVERY_BUS,
    add_scripted_host,
)

DRIVES = 8
RAM_BASE = 0x8000_0000
RAM_SIZE = 0x10_0000
MSI_BASE = 0x2000_0000
#: Configuration space for eleven buses: the root complex's own, the switch's
#: upstream port's, the one inside the switch, and one beneath each of its
#: eight downstream ports.
ECAM_BASE = 0x3000_0000
ECAM_SIZE = 11 * 0x10_0000
#: A MiB for each drive, the least a bridge's window can be, and one more,
#: which the root port and the upstream port are given too and no downstream
#: port is.
MIB = 0x10_0000
WINDOW_BASE = 0x4000_0000
WINDOW_SIZE = (DRIVES + 1) * MIB
#: What a bridge says it is, from one PCI bus to another.
PCI_TO_PCI_BRIDGE = 0x06_04_00


def host_with_eight_drives(script, *, trace=False):
    """A scripted host with a root port, a switch beneath it, and eight
    drives beneath that. It is built. With `trace`, what the drives send up
    is recorded."""
    platform = sp.Platform()
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script))
    bus = platform.add("bus", sp.Router())
    ram = platform.add("ram", sp.Memory(size=RAM_SIZE))
    msi = platform.add("msi", sp.MsiReceiver())
    rc = platform.add("rc", sp.PcieRootComplex(root_ports=True))
    switch = platform.add("switch", sp.PcieSwitch(devices=DRIVES))
    platform.connect(cpu.socket, bus.target)
    bus.map(ram.socket, base=RAM_BASE)
    bus.map(msi.socket, base=MSI_BASE)
    bus.map(rc.ecam, base=ECAM_BASE, size=ECAM_SIZE)
    bus.map(rc.mmio, base=WINDOW_BASE, size=WINDOW_SIZE)
    platform.connect(rc.dma, bus.add_input(), trace=trace)
    platform.connect(msi.irq, cpu.irq)
    connect_the_link(platform, rc, switch, device=0)
    for number in range(DRIVES):
        add_behavioral_drive(
            platform,
            switch,
            blocks=64,
            group=platform.group(f"ssd{number}"),
            device=number,
        )
    platform.build()
    return platform


def bring_up_the_drives():
    """What the host does before it uses the drives: finds them, gives the
    root port and the upstream port the whole window and each downstream
    port a MiB of it, places each drive in its port's, has its interrupts
    sent with two numbers of its own, and enables it. Returns the drives'
    drivers, each with an eighth of the RAM to work in."""
    pci = sp.PcieHost(ecam=ECAM_BASE)
    found = yield from pci.scan()
    for bridge in the_root_port_and_the_upstream_port(found):
        yield from pci.open_window(bridge, base=WINDOW_BASE, size=WINDOW_SIZE)
    drivers = []
    share = RAM_SIZE // DRIVES
    for number, drive in enumerate(drives_in(found)):
        registers = WINDOW_BASE + number * MIB
        [port] = [f for f in found if f.secondary_bus == drive.bus]
        yield from pci.open_window(port, base=registers, size=MIB)
        yield from pci.place(drive, registers)
        msi = sp.MsiHost(receiver=MSI_BASE, first=number * 2)
        yield from pci.route_interrupts(drive, to=msi)
        nvme = sp.NvmeHost(
            registers=registers,
            memory=RAM_BASE + number * share,
            memory_size=share,
            interrupt=msi.wait,
        )
        yield from nvme.enable()
        drivers.append(nvme)
    return drivers


def the_root_port_and_the_upstream_port(found):
    """The root port, on bus 0, and the switch's upstream port, on bus 1."""
    return [f for f in found if f.bus < 2]


def drives_in(found):
    """The drives among the functions a scan found, in bus order."""
    return [f for f in found if f.class_code == NVME_CLASS]


@pytest.mark.platform
class TestAPcieSwitchWithMorePortsThanItsBusHasRoomFor:
    @pytest.mark.parametrize("devices", [0, 33])
    def test_is_refused_saying_how_to_have_more(self, devices):
        with pytest.raises(ValueError, match="a switch beneath a switch"):
            sp.PcieSwitch(devices=devices)


@pytest.mark.platform
class TestWhenTheHostScansARootPortWithASwitchOfEightDrivesBeneath:
    def test_it_finds_each_drive_on_a_bus_of_its_own_beneath_its_port(self):
        # 🎓 Beneath each bridge before along the bus: the root port's bus is
        # 1, the one inside the switch 2, and then each downstream port's.
        found = []

        def script():
            pci = sp.PcieHost(ecam=ECAM_BASE)
            found.extend((yield from pci.scan()))

        platform = host_with_eight_drives(script)

        platform.run()

        bridge, drive = PCI_TO_PCI_BRIDGE, NVME_CLASS
        assert [(str(f), f.class_code) for f in found] == [
            ("00:00.0", bridge),
            ("01:00.0", bridge),
            *(
                each
                for port in range(DRIVES)
                for each in (
                    (f"02:{port:02x}.0", bridge),
                    (f"{3 + port:02x}:00.0", drive),
                )
            ),
        ]


@pytest.mark.platform
class TestWhenTheHostDrivesEightDrivesBeneathASwitch:
    def test_a_block_written_to_each_reads_back_from_that_one(self):
        blocks = [bytes([number]) * 512 for number in range(DRIVES)]
        read_back = []

        def script():
            drivers = yield from bring_up_the_drives()
            for nvme, block in zip(drivers, blocks, strict=True):
                yield from nvme.write_blocks(first=0, data=block)
            for nvme in drivers:
                read_back.append(
                    (yield from nvme.read_blocks(first=0, count=1))
                )

        platform = host_with_eight_drives(script)

        platform.run()

        assert read_back == blocks

    def test_each_sends_its_interrupts_as_the_numbers_it_was_given(self):
        def script():
            for nvme in (yield from bring_up_the_drives()):
                yield from nvme.write_blocks(first=0, data=bytes(512))

        platform = host_with_eight_drives(script, trace=True)

        platform.run()

        # Each drive has two numbers, and the driver's queues both use the
        # first.
        sent = {
            int.from_bytes(record.data, "little")
            for record in platform.trace
            if record.address == MSI_BASE
        }
        assert sent == set(range(0, 2 * DRIVES, 2))

    def test_an_access_in_no_downstream_ports_window_is_a_bus_error(self):
        # The last MiB of the window is the root port's and the upstream
        # port's to pass on, and no downstream port's.
        past_the_drives = WINDOW_BASE + DRIVES * MIB

        def script():
            yield from bring_up_the_drives()
            yield sp.read32(past_the_drives)

        platform = host_with_eight_drives(script)

        with pytest.raises(sp.BusError, match=f"{past_the_drives:#x}"):
            platform.run()


@pytest.mark.platform
class TestWhenTheHostHasTwoAcceleratorCardsBeneathASwitch:
    def test_each_says_it_is_the_card_on_its_downstream_port(self):
        serial_numbers = []

        def script():
            for card in (yield from bring_up_the_cards()):
                identity = yield from card.identify()
                serial_numbers.append(identity.serial_number)

        platform = host_with_two_cards(script)

        platform.run_until(lambda: len(serial_numbers) == 2, timeout=sp.ms(100))

        assert serial_numbers == [0, 1]


def host_with_two_cards(script):
    """The scripted host board with a switch beneath its root port, and two
    accelerator cards beneath that, their firmware 🎭 the stand-in. It is
    built."""
    platform = sp.Platform()
    host = add_scripted_host(platform, script, root_ports=True)
    switch = platform.add("switch", sp.PcieSwitch(devices=2))
    connect_the_link(platform, host.root_complex, switch, device=0)
    for number in range(2):
        add_scripted_accelerator(
            platform,
            switch,
            group=card_group(platform, number),
            device=number,
        )
    platform.build()
    return platform


@pytest.mark.platform
class TestWhenTheHostHasMoreCardsThanItsMsiReceiverHasNumbers:
    def test_every_one_still_answers(self):
        # That is more than one switch has ports, too.
        cards = sp.MsiReceiver.NUMBERS + 1
        serial_numbers = []

        def script():
            for card in (
                yield from bring_up_the_cards(
                    ecam=WINDOWS_FOR_EVERY_BUS.ecam,
                    window=WINDOWS_FOR_EVERY_BUS.memory,
                )
            ):
                identity = yield from card.identify()
                serial_numbers.append(identity.serial_number)

        platform = host_with_two_switches_of_cards(script, cards)

        platform.run_until(
            lambda: len(serial_numbers) == cards, timeout=sp.ms(100)
        )

        assert serial_numbers == list(range(cards))


def host_with_two_switches_of_cards(script, cards):
    """The scripted host board with a full switch of accelerator cards
    beneath its first root port and the rest of them beneath a second's,
    their firmware 🎭 the stand-in. Card n's serial number is n. It is
    built."""
    platform = sp.Platform()
    host = add_scripted_host(
        platform,
        script,
        root_ports=True,
        devices=2,
        windows=WINDOWS_FOR_EVERY_BUS,
    )
    full = 32
    for number, devices in enumerate((full, cards - full)):
        switch = platform.add(f"switch{number}", sp.PcieSwitch(devices=devices))
        connect_the_link(platform, host.root_complex, switch, device=number)
        for device in range(devices):
            serial_number = number * full + device
            card = add_accelerator_behind_an_endpoint(
                platform,
                group=card_group(platform, serial_number),
                firmware=scripted_firmware().script,
                serial_number=serial_number,
            )
            connect_the_link(platform, switch, card.endpoint, device=device)
    platform.build()
    return platform
