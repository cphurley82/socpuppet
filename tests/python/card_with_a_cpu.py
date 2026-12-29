"""A card with no flash whose CPU runs real firmware, and its scripted host.

    host ─▶ host_bus ─┬─▶ ram                 the card, as a board has it:
     ▲        ▲       └─▶ card.bar0           its CPU starts in its ROM
     │        └────────── card.dma.host
     └─────────────────── card.frontend.irq0

The host is flashless_card.py's, 🎭 a script, at the same addresses, with no
PCIe between the two. The card is `add_accelerator_function`'s, which boots
from its host: its ROM is given its program, and nothing else on it is given
anything.
"""

import re
from typing import Any, NamedTuple

import socpuppet as sp
from flashless_card import NOWHERE, RAM_BASE, RAM_SIZE, REGISTERS
from socpuppet.boards.accelerator_card import (
    AcceleratorCard,
    add_accelerator_function,
    real_images,
    scripted_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.boards.cpu_kit import SRAM_BASE
from socpuppet.boot_image import BootImage
from socpuppet.placed import Placed

#: The programs such a card boots with (firmware/accelerator_boot): its
#: ROM's, and the loader its host offers.
ROM = "rom_accelerator.elf"
LOADER = "loader_accelerator.elf"
#: And what the loader starts: the card's Zephyr application.
FIRMWARE = "accelerator_socpuppet_accelerator.elf"
#: The line it starts with, whole.
FIRST_WORDS = re.compile(
    r"socpuppet accelerator firmware: (?P<bytes>\d+) bytes for programs\r?\n"
)

#: Where those two keep the line they are saying, in the card's SRAM, with
#: its length first.
BOOT_RAM_BASE = 0x2003_F000


def boots_from_its_host(firmware, runs):
    """What a board is given for cards with no flash that run `runs`: 🎭 the
    stand-in for their firmware, or "Zephyr", whose image the board finds
    the ROM and the loader beside. A test is skipped without the three."""
    if runs == "the stand-in":
        return {"boots_from_host": True}
    for program in (ROM, LOADER):
        firmware(program)
    return {
        "boots_from_host": True,
        "card_image": str(firmware(FIRMWARE)),
    }


def images_for(firmware, runs):
    """What such cards' host boots them with, when it is not the board's."""
    if runs == "the stand-in":
        return scripted_images()
    return real_images(find=firmware)


def an_image(payload, *, at=SRAM_BASE, xlen=32):
    """A boot image of `payload`, to be loaded and entered at `at`."""
    return BootImage(
        name="spam", xlen=xlen, load_address=at, entry=at, payload=payload
    ).to_bytes()


def damaged(image):
    """`image`, with a bit of its last byte turned over."""
    return image[:-1] + bytes([image[-1] ^ 1])


def leave_it(_):
    """An answer to what a loader asks that is none: no steps at all."""
    yield from ()


#: Where the ROM and the loader say `NOWHERE` is, as they write an address
#: of the host's.
NOWHERE_IS_AT = f"{NOWHERE >> 32:#x}_{NOWHERE & 0xFFFF_FFFF:08x}"


def sleeps(platform):
    """Whether the card's CPU sleeps, and through its timer's interrupt too.

    A step goes to the next moment anything is due. For a CPU that runs that
    is a quantum away, for ever, so the steps are counted. For one asleep it
    is when its firmware last set the timer for, which may be minutes away, and
    after that nothing is due at all.
    """
    return not all(platform.step() for _ in range(100))


class Played(NamedTuple):
    """What came of a host's steps, and the card they were played opposite."""

    returned: Any
    platform: sp.Platform
    #: 🎭 The host's bus master, to look at the host's memory through.
    host: Placed
    card: AcceleratorCard

    @property
    def console(self):
        """What the card's CPU has said on its UART."""
        return self.card.cpu_kit.uart.output


def a_card_with_its_rom(host_script, firmware):
    """The host, which plays `host_script`, and the card, built.

    `firmware` is the fixture that finds an image by its file's name.
    """
    platform = sp.Platform()
    host = platform.add("host", sp.ScriptedBusMaster(host_script))
    host_bus = platform.add("host_bus", sp.Router())
    ram = platform.add("ram", sp.Memory(size=RAM_SIZE))
    card = add_accelerator_function(
        platform, group=platform.group("card"), boot=from_host
    )
    platform.connect(host.socket, host_bus.target)
    host_bus.map(ram.socket, base=RAM_BASE)
    host_bus.map(card.bar0, base=REGISTERS)
    platform.connect(card.frontend.irq0, host.irq)
    platform.connect(card.dma.host, host_bus.add_input())
    platform.build()
    platform.load_elf(firmware(ROM), via=card.cpu.socket)
    return platform, host, card


def play(steps, firmware, *, timeout):
    """Plays `steps`, the host's, to their end, opposite the card.

    `timeout` is how much simulated time they may take.
    """
    returned = []

    def script():
        returned.append((yield from steps))

    platform, host, card = a_card_with_its_rom(script, firmware)
    platform.run_until(lambda: bool(returned), timeout=timeout)
    assert returned, (
        "The host's script did not get to its end. The card's console: "
        f"{card.cpu_kit.uart.output!r}"
    )
    return Played(returned[0], platform, host, card)
