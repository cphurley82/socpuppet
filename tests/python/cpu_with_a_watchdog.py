"""🎭 A card's CPU that its watchdog bites when a test says so."""

import socpuppet as sp
from socpuppet.boards.accelerator import card_registers, scripted_firmware
from socpuppet.regs import accelerator_rings as rings


class ACpuWithAWatchdog:
    """🎭 A card's CPU, played by the stand-in for its firmware, which starts
    again from its ROM when it is bitten. Nothing else of the card is
    reset, as nothing is when a real watchdog bites."""

    def __init__(self):
        self._bitten = False

    def is_bitten_as_it_next_wakes(self):
        self._bitten = True

    def bitten(self, registers=None):
        """The host's steps that wake it to be bitten, with a doorbell that
        says nothing new, and wait until it is back in its ROM. Its card's
        `registers` are the first card's, unless told."""
        if registers is None:
            registers = card_registers(0)
        self.is_bitten_as_it_next_wakes()
        tail = yield sp.read32(registers + rings.REQUEST_TAIL)
        yield sp.write32(registers + rings.REQUEST_TAIL, tail)
        while (
            yield sp.read32(registers + rings.BOOT_STAGE)
        ) != rings.BOOT_STAGE_ROM:
            # Any time at all lets the card's script have its turn.
            yield sp.wait(sp.ns(1))

    def script(self):
        steps = scripted_firmware().script()
        operation = next(steps)
        while not self._bitten:
            operation = steps.send((yield operation))
        self._bitten = False
        yield from scripted_firmware().script()
