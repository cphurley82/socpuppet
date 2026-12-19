"""🧵 The runtime's waits for its card, played with no simulator.

The steps are handed to `scripts.play`, which answers each operation
itself, so a test sees what the runtime asks of the bus.
"""

import socpuppet as sp
from scripts import play
from socpuppet.accelerator_host import LOOK_AGAIN, PcieCardDriver

#: Where the card's registers, the driver's memory and the host's MSI
#: receiver are said to be: anywhere will do, as nothing is there.
REGISTERS = 0x4000_0000
MEMORY = 0x8000_0000
RECEIVER = 0x0200_0000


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
