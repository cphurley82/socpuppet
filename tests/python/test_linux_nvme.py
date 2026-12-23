"""Linux meets the drive, and then two: its own NVMe driver, from the initramfs.

🐧 `defconfig` builds the NVMe driver as modules, so a kernel boots with
the initramfs `firmware/build.py` packs, whose `/init` loads them before
it mounts the root. Here the root is still 🎭 the virtio disk, and the
drive is 🎭 the behavioral NVMe stand-in behind the root complex, which
Linux finds as a generic ECAM host (`pci-host-ecam-generic`) and whose
interrupts reach it as MSI-X messages to the IMSIC. Then two drives
behind the one root complex (`host(drives=2)`), which Linux finds by
scanning the bus, each with its own place on it and its own interrupts.
And two drives each beneath a root port of its own
(`host(drives=2, root_ports=True)`), which Linux's own PCI core finds on
the buses it numbers beneath the ports. And eight drives beneath one root
port, through a PCIe switch (`pcie_switch=True`). The drive as the root is `test_linux_root_on_the_drive.py`.
"""

import re

import pytest

from console import plain
from devicetree_compiler import needs_dtc
from linux_shell import (
    a_host_with_the_initramfs,
    messages_taken,
    run_to_the_prompt,
    type_and_wait_for_the_prompt,
)
from socpuppet import linux

#: OpenSBI is handed the devicetree compiled, and dtc compiles it. A boot
#: of Linux takes minutes on the interpreter, so the tests are handed out
#: first.
pytestmark = [needs_dtc, pytest.mark.long]

#: How big the stand-in drive is, in blocks of 512 bytes: 2 MiB.
DRIVE_BLOCKS = 4096
#: What the kernel is to have to spare at the prompt, in KiB. 🐧 One build
#: of it takes a megabyte or two more than another of the same sources, and
#: a boot that only just fits fails on the day the kernel is built again.
TO_SPARE = 16 * 1024
#: The root the command line names, which the initramfs mounts.
ROOT = re.search(r"root=(\S+)", linux.BOOTARGS)[1]


@pytest.fixture(scope="class")
def linux_with_the_drive(firmware):
    """A host with the stand-in drive, booted through the initramfs to
    Linux's prompt, its root on the virtio disk."""
    board = a_host_with_the_initramfs(firmware, drive_blocks=DRIVE_BLOCKS)
    prompted = run_to_the_prompt(board)
    assert prompted, (
        "Linux never prompted. OpenSBI's console:\n"
        f"{plain(board.uart.output)[-3000:]}\nThe virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    return board


@pytest.mark.platform
class TestWhenLinuxBootsThroughTheInitramfs:
    def test_its_init_mounts_the_root_the_command_line_names(
        self, linux_with_the_drive
    ):
        # 🎓 The kernel runs /init when there is an initramfs, and
        # /sbin/init from the root it mounted itself when there is not.
        board = linux_with_the_drive

        mounts = type_and_wait_for_the_prompt(board, "cat /proc/mounts")

        said = plain(board.uart.output) + plain(board.virtio.console.output)
        assert "Run /init as init process" in said
        assert f"{ROOT} / ext4 rw," in mounts


@pytest.mark.platform(scope="class")
class TestWhenLinuxsNvmeDriverFindsTheDrive:
    # 💡 One boot for the class: its tests look at the same booted board.
    def test_the_drive_is_nvme0n1_of_the_blocks_it_was_described_with(
        self, linux_with_the_drive
    ):
        board = linux_with_the_drive

        size = type_and_wait_for_the_prompt(
            board, "cat /sys/block/nvme0n1/size"
        )

        assert size.strip() == str(DRIVE_BLOCKS)

    def test_its_admin_and_io_queues_each_take_msi_x_messages(
        self, linux_with_the_drive
    ):
        # 🎓 Linux names an NVMe queue's interrupt after the queue: nvme0q0
        # is the admin queue, nvme0q1 the first I/O queue. Each counts the
        # messages its vector brought, through the IMSIC.
        board = linux_with_the_drive

        interrupts = type_and_wait_for_the_prompt(board, "cat /proc/interrupts")

        for queue in ("nvme0q0", "nvme0q1"):
            assert re.search(rf"PCI-MSIX-.* {queue}\s*$", interrupts, re.M)
            assert messages_taken(interrupts, queue) > 0, interrupts


@pytest.fixture(scope="class")
def linux_with_two_drives(firmware):
    """A host with two stand-in drives on its root complex, booted through
    the initramfs to Linux's prompt, its root on the virtio disk."""
    board = a_host_with_the_initramfs(
        firmware, drive_blocks=DRIVE_BLOCKS, drives=2
    )
    prompted = run_to_the_prompt(board)
    assert prompted, (
        "Linux never prompted. OpenSBI's console:\n"
        f"{plain(board.uart.output)[-3000:]}\nThe virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    return board


@pytest.mark.platform(scope="class")
class TestWhenLinuxsNvmeDriverFindsTwoDrives:
    # 💡 One boot for the class: its tests look at the same booted board.
    def test_they_are_function_0_of_devices_0_and_1_on_bus_0(
        self, linux_with_two_drives
    ):
        # 🎓 A PCI function's address, domain:bus:device.function, is its
        # requester ID with the domain in front.
        board = linux_with_two_drives

        functions = type_and_wait_for_the_prompt(
            board, "ls /sys/bus/pci/devices"
        )

        assert functions.split() == ["0000:00:00.0", "0000:00:01.0"]

    def test_each_is_a_pci_express_function_with_its_link_up(
        self, linux_with_two_drives
    ):
        # 🎓 Linux makes current_link_speed a file of a device only when
        # the device has the PCI Express capability, and reads it from the
        # link's status register.
        board = linux_with_two_drives

        speeds = type_and_wait_for_the_prompt(
            board,
            "cat /sys/bus/pci/devices/0000:00:0?.0/current_link_speed",
        )

        assert speeds.count("2.5 GT/s PCIe") == 2, speeds

    def test_each_is_a_namespace_of_the_blocks_it_was_described_with(
        self, linux_with_two_drives
    ):
        board = linux_with_two_drives

        sizes = type_and_wait_for_the_prompt(
            board, "cat /sys/block/nvme0n1/size /sys/block/nvme1n1/size"
        )

        assert sizes.split() == [str(DRIVE_BLOCKS)] * 2

    def test_each_takes_msi_x_messages_on_queues_of_its_own(
        self, linux_with_two_drives
    ):
        board = linux_with_two_drives

        interrupts = type_and_wait_for_the_prompt(board, "cat /proc/interrupts")

        for queue in ("nvme0q0", "nvme0q1", "nvme1q0", "nvme1q1"):
            assert re.search(rf"PCI-MSIX-.* {queue}\s*$", interrupts, re.M)
            assert messages_taken(interrupts, queue) > 0, interrupts


@pytest.fixture(scope="class")
def linux_with_two_drives_beneath_root_ports(firmware):
    """A host with two stand-in drives, each beneath a root port of its
    own, booted through the initramfs to Linux's prompt, its root on the
    virtio disk."""
    board = a_host_with_the_initramfs(
        firmware, drive_blocks=DRIVE_BLOCKS, drives=2, root_ports=True
    )
    prompted = run_to_the_prompt(board)
    assert prompted, (
        "Linux never prompted. OpenSBI's console:\n"
        f"{plain(board.uart.output)[-3000:]}\nThe virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    return board


@pytest.mark.platform(scope="class")
class TestWhenLinuxsPciCoreFindsTwoDrivesBeneathRootPorts:
    # 💡 One boot for the class: its tests look at the same booted board.
    def test_the_ports_are_on_bus_0_and_the_drives_on_buses_1_and_2(
        self, linux_with_two_drives_beneath_root_ports
    ):
        # 🎓 Linux numbers the buses as it finds them, beneath each bridge
        # before along the bus: the root ports are devices 0 and 1 of bus
        # 0, and the drive beneath each is device 0 of bus 1 and of bus 2.
        board = linux_with_two_drives_beneath_root_ports

        functions = type_and_wait_for_the_prompt(
            board, "ls /sys/bus/pci/devices"
        )

        assert functions.split() == [
            "0000:00:00.0",
            "0000:00:01.0",
            "0000:01:00.0",
            "0000:02:00.0",
        ]

    def test_the_kernel_has_memory_to_spare(
        self, linux_with_two_drives_beneath_root_ports
    ):
        board = linux_with_two_drives_beneath_root_ports

        meminfo = type_and_wait_for_the_prompt(board, "cat /proc/meminfo")

        (available,) = re.findall(r"MemAvailable:\s+(\d+) kB", meminfo)
        assert int(available) > TO_SPARE

    def test_each_drive_is_beneath_a_root_port_of_its_own(
        self, linux_with_two_drives_beneath_root_ports
    ):
        # 💡 In sysfs a device's directory is inside its bridge's.
        board = linux_with_two_drives_beneath_root_ports

        # Short, so the console does not wrap it into what comes back.
        children = type_and_wait_for_the_prompt(
            board, "cd /sys/bus/pci/devices; ls -d */0000:*; cd /"
        )

        assert [path.split("/") for path in children.split()] == [
            ["0000:00:00.0", "0000:01:00.0"],
            ["0000:00:01.0", "0000:02:00.0"],
        ]

    def test_each_is_a_namespace_of_the_blocks_it_was_described_with(
        self, linux_with_two_drives_beneath_root_ports
    ):
        board = linux_with_two_drives_beneath_root_ports

        sizes = type_and_wait_for_the_prompt(
            board, "cat /sys/block/nvme0n1/size /sys/block/nvme1n1/size"
        )

        assert sizes.split() == [str(DRIVE_BLOCKS)] * 2

    def test_each_takes_msi_x_messages_on_queues_of_its_own(
        self, linux_with_two_drives_beneath_root_ports
    ):
        board = linux_with_two_drives_beneath_root_ports

        interrupts = type_and_wait_for_the_prompt(board, "cat /proc/interrupts")

        for queue in ("nvme0q0", "nvme0q1", "nvme1q0", "nvme1q1"):
            assert re.search(rf"PCI-MSIX-.* {queue}\s*$", interrupts, re.M)
            assert messages_taken(interrupts, queue) > 0, interrupts


#: How many drives are beneath the switch.
BENEATH_THE_SWITCH = 8


@pytest.fixture(scope="class")
def linux_with_eight_drives_beneath_a_switch(firmware):
    """A host with eight stand-in drives beneath a PCIe switch, on its one
    root port, booted through the initramfs to Linux's prompt, its root on
    the virtio disk."""
    board = a_host_with_the_initramfs(
        firmware,
        drive_blocks=DRIVE_BLOCKS,
        drives=BENEATH_THE_SWITCH,
        root_ports=True,
        pcie_switch=True,
    )
    prompted = run_to_the_prompt(board)
    assert prompted, (
        "Linux never prompted. OpenSBI's console:\n"
        f"{plain(board.uart.output)[-3000:]}\nThe virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    return board


@pytest.mark.platform(scope="class")
class TestWhenLinuxsPciCoreFindsEightDrivesBeneathAPcieSwitch:
    # 💡 One boot for the class: its tests look at the same booted board.
    def test_each_drive_is_on_a_bus_of_its_own_beneath_its_downstream_port(
        self, linux_with_eight_drives_beneath_a_switch
    ):
        # 🎓 The root port's bus is 1, with the switch's upstream port; bus 2
        # is inside the switch, with the downstream ports; and beneath each
        # of those is a drive's. 💡 In sysfs a device's directory is inside
        # its bridge's.
        board = linux_with_eight_drives_beneath_a_switch

        # Short, so the console does not wrap it into what comes back.
        children = type_and_wait_for_the_prompt(
            board, "cd /sys/bus/pci/devices; ls -d */0000:*; cd /"
        )

        assert sorted(children.split()) == [
            "0000:00:00.0/0000:01:00.0",
            *(
                f"0000:01:00.0/0000:02:{port:02x}.0"
                for port in range(BENEATH_THE_SWITCH)
            ),
            *(
                f"0000:02:{port:02x}.0/0000:{3 + port:02x}:00.0"
                for port in range(BENEATH_THE_SWITCH)
            ),
        ]

    def test_it_says_the_ports_are_a_switchs(
        self, linux_with_eight_drives_beneath_a_switch
    ):
        board = linux_with_eight_drives_beneath_a_switch

        dmesg = type_and_wait_for_the_prompt(board, "dmesg")

        assert dmesg.count("PCIe Root Port") == 1
        assert dmesg.count("PCIe Switch Upstream Port") == 1
        assert dmesg.count("PCIe Switch Downstream Port") == BENEATH_THE_SWITCH

    def test_a_block_written_to_each_reads_back_from_that_one(
        self, linux_with_eight_drives_beneath_a_switch
    ):
        board = linux_with_eight_drives_beneath_a_switch

        # Straight to the drive and back, past Linux's page cache. All are
        # written before any is read.
        for number in range(BENEATH_THE_SWITCH):
            type_and_wait_for_the_prompt(
                board,
                f"echo drive {number} |"
                f" dd of=/dev/nvme{number}n1 conv=sync oflag=direct",
            )
        read_back = [
            type_and_wait_for_the_prompt(
                board,
                f"dd if=/dev/nvme{number}n1 count=1 iflag=direct | head -n1",
            )
            for number in range(BENEATH_THE_SWITCH)
        ]

        for number, said in enumerate(read_back):
            assert f"drive {number}" in said.splitlines()

    def test_each_takes_msi_x_messages_on_queues_of_its_own(
        self, linux_with_eight_drives_beneath_a_switch
    ):
        board = linux_with_eight_drives_beneath_a_switch

        interrupts = type_and_wait_for_the_prompt(board, "cat /proc/interrupts")

        for number in range(BENEATH_THE_SWITCH):
            for queue in (f"nvme{number}q0", f"nvme{number}q1"):
                assert re.search(rf"PCI-MSIX-.* {queue}\s*$", interrupts, re.M)
                assert messages_taken(interrupts, queue) > 0, interrupts
