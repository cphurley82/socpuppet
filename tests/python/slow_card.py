"""🎭 A card that is slow to hear its users, for the tests of those who wait.

No firmware that socpuppet has keeps a user waiting while another's program
runs. Whoever waits for a card has to be ready for one that does, with a limit
to its patience: the runtime, and the card's Linux driver. So this is the
stand-in for the firmware with a fault put into it. From the start of a run it
looks at nothing else until that run has ended.
"""

import socpuppet as sp
from socpuppet.accelerator_firmware import AcceleratorFirmware
from socpuppet.boards.accelerator_card import (
    DMA_BASE,
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    MEMORY_ERRORS_BASE,
    PORT_BASE,
)


def slow_firmware():
    """The firmware of such a card, for this board's devices. As with
    `scripted_firmware`, its `script` goes in the card's CPU slot."""
    return _SlowFirmware(
        frontend=FRONTEND_BASE,
        dma=DMA_BASE,
        engines=[ENGINE_BASE],
        port=PORT_BASE,
        memory=MEMORY_BASE,
        memory_errors=MEMORY_ERRORS_BASE,
    )


class _SlowFirmware(AcceleratorFirmware):
    """The stand-in, which waits for each run that it starts."""

    def _get_on_with(self, channel):
        got_on = yield from super()._get_on_with(channel)
        [engine] = self._engines
        while engine.run is not None:
            if not (yield from self._look_at(engine, engine.run)):
                yield sp.wait(sp.us(1))
        return got_on
