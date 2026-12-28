"""🧵 The runtime's waits for its card, played with no simulator.

The steps are handed to `scripts.play`, which answers each operation
itself, so a test sees what the runtime asks of the bus.
"""

import socpuppet as sp
from scripts import nothing_on_the_bus, play
from socpuppet.accelerator_host import LOOK_AGAIN, PcieCardDriver
from socpuppet.regs import accelerator_rings as rings

#: Where the card's registers, the driver's memory and the host's MSI
#: receiver are said to be: anywhere will do, as nothing is there.
REGISTERS = 0x4000_0000
MEMORY = 0x8000_0000
RECEIVER = 0x0200_0000
#: The registers that carry a boot from the host along, and the reset it
#: starts with.
BOOT_REGISTERS = {
    rings.RESET,
    rings.BOOT_STAGE,
    rings.BOOT_STATUS,
    rings.BOOT_INTERRUPT_ENABLE,
    rings.BOOT_LOG_SIZE,
    rings.LOADER_LENGTH,
    rings.LOADER_RESULT,
    rings.IMAGE_ASK,
    rings.IMAGE_ANSWER,
}


class TestWhenTheRuntimeWaitsForItsCardToInterrupt:
    def test_it_waits_no_longer_than_a_while_before_it_looks_again(self):
        card = sp.Card(
            PcieCardDriver(
                registers=REGISTERS,
                memory=MEMORY,
                memory_size=0x1_0000,
                interrupt=sp.MsiHost(receiver=RECEIVER).wait,
            )
        )
        waits = []

        def bus(operation):
            if operation.kind == "wait_irq":
                waits.append(operation.operands)
            return 0

        play(card.interrupted(), bus)

        assert waits == [(LOOK_AGAIN,)]


class TestWhenTheRuntimeResetsACardSomeoneElseHadReset:
    def test_it_does_not_enable_the_card_again_afterwards(self):
        driver = EnablingDriver()
        card = sp.Card(driver)

        def steps():
            driver.enabled_now = False  # someone else resets it
            yield from card.check(0)
            yield from card.reset()
            yield from card.recover()

        play(steps(), nothing_on_the_bus)

        assert driver.enables == 0


class TestWhenTheRuntimeEnablesACardThatBootsItself:
    def test_the_only_boot_register_it_reaches_is_the_stage_once(self):
        driver = PcieCardDriver(
            registers=REGISTERS,
            memory=MEMORY,
            memory_size=0x1_0000,
            interrupt=sp.MsiHost(receiver=RECEIVER).wait,
        )
        reached = []

        def bus(operation):
            """A card enabled and ready, whose other registers read 0."""
            register = operation.operands[0] - REGISTERS
            if register in BOOT_REGISTERS:
                reached.append(operation)
            return {
                rings.CONTROL: rings.CONTROL_ENABLE,
                rings.STATUS: rings.STATUS_READY,
            }.get(register, rings.BOOT_STAGE_BOOTS_ITSELF)

        def steps():
            yield from driver.enable()
            return (yield from driver.enabled())

        assert play(steps(), bus)
        # Once, because every register read is a round trip on a real bus,
        # and the runtime looks whether its card is enabled before each
        # request.
        assert reached == [sp.read32(REGISTERS + rings.BOOT_STAGE)]


class EnablingDriver:
    """🎭 A card's driver that keeps only whether its card is enabled, and
    counts the times it is asked to enable it."""

    boots_from_host = False

    def __init__(self):
        self.enabled_now = True
        self.enables = 0

    def enabled(self):
        yield from ()
        return self.enabled_now

    def enable(self):
        yield from ()
        self.enabled_now = True
        self.enables += 1

    def reset(self):
        yield from ()
        self.enabled_now = True
