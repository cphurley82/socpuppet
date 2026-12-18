"""Linux on the host finds four accelerator cards in its PCIe slots.

    host ══ root port 0 ══ card 0      🎭 each card's firmware is the
         ══ root port 1 ══ card 1         stand-in, which answers once a
         ══ root port 2 ══ card 2         driver enables the card: no
         ══ root port 3 ══ card 3         driver here does

Each card is beneath a root port of its own (`host(cards=4,
root_ports=True)`). Linux's PCI core numbers the buses beneath the ports,
places each card's registers in its port's window and leaves the card
alone: no driver of Linux's knows the card yet. What the tests read is
sysfs, which shows every function the scan found, bound to a driver or
not.
"""

import pytest

from console import plain
from devicetree_compiler import needs_dtc
from linux_shell import (
    a_host_with_the_initramfs,
    run_to_the_prompt,
    type_and_wait_for_the_prompt,
)
from socpuppet.boards.accelerator import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
)

#: OpenSBI is handed the devicetree compiled, and dtc compiles it. A boot
#: of Linux takes minutes on the interpreter.
pytestmark = [needs_dtc, pytest.mark.long]

CARDS = 4
#: Where sysfs shows every PCI function, by its bus, device and function.
DEVICES = "/sys/bus/pci/devices"
#: Where the cards are, once Linux has numbered the buses: device 0 of
#: the bus beneath each root port.
CARDS_AT = [f"0000:0{bus}:00.0" for bus in range(1, CARDS + 1)]
#: The root ports above them, on bus 0.
PORTS_AT = [f"0000:00:0{port}.0" for port in range(CARDS)]
#: PCIe's number for an MSI-X capability, in a function's list of them.
MSI_X = 0x11


@pytest.fixture(scope="class")
def linux_with_four_cards(firmware):
    """A host with four cards beneath root ports, booted through the
    initramfs to Linux's prompt, its root on the virtio disk."""
    board = a_host_with_the_initramfs(firmware, cards=CARDS, root_ports=True)
    prompted = run_to_the_prompt(board)
    assert prompted, (
        "Linux never prompted. OpenSBI's console:\n"
        f"{plain(board.uart.output)[-3000:]}\nThe virtio console:\n"
        f"{plain(board.virtio.console.output)[-3000:]}"
    )
    return board


@pytest.mark.platform(scope="class")
class TestWhenLinuxFindsFourCardsBeneathRootPorts:
    # 💡 One boot for the class: its tests look at the same booted board.
    def test_each_is_on_a_bus_of_its_own_beneath_its_port(
        self, linux_with_four_cards
    ):
        # 💡 In sysfs a device's directory is inside its bridge's. One to a
        # line: in columns, `ls` would list them down each column.
        (children,) = in_sysfs(linux_with_four_cards, DEVICES, "ls -1d */0*")

        assert [path.split("/") for path in children.split()] == [
            [port, card] for port, card in zip(PORTS_AT, CARDS_AT, strict=True)
        ]

    def test_each_says_it_is_the_card_by_its_ids_and_class(
        self, linux_with_four_cards
    ):
        for card in CARDS_AT:
            (said,) = in_sysfs(
                linux_with_four_cards,
                f"{DEVICES}/{card}",
                "cat vendor device class",
            )

            assert said.split() == [
                f"{VENDOR_ID:#06x}",
                f"{DEVICE_ID:#06x}",
                f"{ACCELERATOR_CLASS:#08x}",
            ], card

    def test_no_driver_is_bound_to_any(self, linux_with_four_cards):
        # Each function with a driver, then a word that says `ls` is done.
        (said,) = in_sysfs(
            linux_with_four_cards,
            DEVICES,
            "ls -1d */driver 2>/dev/null; echo end",
        )

        *bound, end = said.split()
        assert end == "end"
        assert not {path.split("/")[0] for path in bound} & set(CARDS_AT)

    def test_each_has_its_registers_placed_in_its_ports_window(
        self, linux_with_four_cards
    ):
        for port, card in zip(PORTS_AT, CARDS_AT, strict=True):
            # 💡 Each line of a function's `resource` is a range it has, its
            # BARs and then, for a bridge, its windows: where it starts,
            # ends, and its flags. A card's first is its BAR0.
            port_has, card_has = in_sysfs(
                linux_with_four_cards,
                f"{DEVICES}/{port}",
                "cat resource",
                f"head -n1 {card}/resource",
            )
            # The port has no BARs, so what it has is its windows.
            windows = [
                (start, end)
                for start, end in map(start_and_end, port_has.splitlines())
                if start
            ]
            bar_start, bar_end = start_and_end(card_has)

            assert bar_start, card
            assert any(
                start <= bar_start < bar_end <= end for start, end in windows
            ), card

    def test_each_has_an_msi_x_capability(self, linux_with_four_cards):
        for card in CARDS_AT:
            dumped = type_and_wait_for_the_prompt(
                linux_with_four_cards,
                f"od -An -tx1 -v -N256 /sys/bus/pci/devices/{card}/config",
            )
            configuration = bytes.fromhex("".join(dumped.split()))

            assert MSI_X in capabilities(configuration), card


def in_sysfs(board, directory, *commands):
    """What the shell says to each of `commands`, typed in `directory`.

    ⚠️ The console is 80 columns wide, and a command typed past the edge
    comes back in two pieces, one of them in the answer: so each command
    is typed where it can be short.
    """
    type_and_wait_for_the_prompt(board, f"cd {directory}")
    said = [
        type_and_wait_for_the_prompt(board, command) for command in commands
    ]
    type_and_wait_for_the_prompt(board, "cd /")
    return said


def start_and_end(resource):
    """Where a line of a `resource` file in sysfs says something starts and
    ends: the first two of its three numbers."""
    start, end, _flags = (int(number, 16) for number in resource.split())
    return start, end


def capabilities(configuration):
    """The numbers of a function's capabilities, from its configuration
    space: a list linked from offset 0x34, each a number and the offset of
    the next, which is 0 for the last."""
    found = []
    at = configuration[0x34]
    while at:
        found.append(configuration[at])
        at = configuration[at + 1]
    return found


def test_the_capabilities_of_a_configuration_space_are_its_list():
    configuration = bytearray(256)
    configuration[0x34] = 0x40
    configuration[0x40:0x42] = bytes([0x10, 0x50])
    configuration[0x50:0x52] = bytes([MSI_X, 0x00])

    assert capabilities(bytes(configuration)) == [0x10, MSI_X]
