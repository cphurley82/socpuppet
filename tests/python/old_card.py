"""🎭 A card whose firmware is from before there were activations, or will not
say which version it is, for the tests of a host that asks for one.

It is the stand-in for the firmware, made to say and do as the version before
did. A reset can bring newer firmware, or older, so it is given a version for
each time the card starts. It keeps what it is asked, for a test to look at.
Nor does it know of sensors: on a card that has them, it never looks at one.
"""

from collections import defaultdict

from socpuppet.accelerator_firmware import _IDENTITY_AT, AcceleratorFirmware
from socpuppet.accelerator_messages import Response
from socpuppet.boards.accelerator_card import (
    DMA_BASE,
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    MEMORY_ERRORS_BASE,
    PORT_BASE,
)
from socpuppet.ops import write32
from socpuppet.regs import (
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    dma_engine,
)

#: The number of the channel that a card with data channels keeps for its
#: driver.
CONTROL_CHANNEL = 0
SEVENTH = accelerator_identity.INTERFACE_VERSION_SEVENTH
OF_ACTIVATIONS = (
    accelerator_request.OPCODE_ACTIVATE,
    accelerator_request.OPCODE_DEACTIVATE,
)


def firmware_that_speaks(*versions, refusals=0):
    """The firmware of a card with one engine that speaks the first of
    `versions` of the host interface, the next once it has been reset, and so
    on. The first `refusals` times that its control channel asks which, it does
    not say: it answers that it could not reach the host's memory. As with
    `scripted_firmware`, its `script` goes in the card's CPU slot. `heard` has
    the opcodes it was asked by each channel, in order, for each time the card
    started."""
    return _FirmwareThatSpeaks(versions, refusals)


class _FirmwareThatSpeaks(AcceleratorFirmware):
    """The stand-in, which speaks a version of its own each time it starts."""

    def __init__(self, versions, refusals):
        super().__init__(
            frontend=FRONTEND_BASE,
            dma=DMA_BASE,
            engines=[ENGINE_BASE],
            port=PORT_BASE,
            memory=MEMORY_BASE,
            memory_errors=MEMORY_ERRORS_BASE,
        )
        self._versions = versions
        #: How many more times it does not say. A test may change it.
        self.refusals = refusals
        self.heard = []

    def script(self):
        self.heard.append(defaultdict(list))
        yield from super().script()

    @property
    def _speaks(self):
        return self._versions[len(self.heard) - 1]

    def _identify(self, into):
        status = yield from super()._identify(into)
        # Over what the stand-in said: it is where the DMA takes it from.
        at = self._own + _IDENTITY_AT
        yield write32(at + accelerator_identity.INTERFACE_VERSION, self._speaks)
        if self._speaks < SEVENTH:
            yield write32(at + accelerator_identity.ENGINES, 0)
        yield from self._copy(
            dma_engine.COMMAND_TO_HOST,
            into._replace(length=accelerator_identity.SIZE),
            at,
        )
        return status

    def _answer(self, channel, request):
        self.heard[-1][channel.number].append(request.opcode)
        if request.opcode in OF_ACTIVATIONS and self._speaks < SEVENTH:
            return Response(
                request.id, accelerator_response.STATUS_UNKNOWN_OPCODE
            )
        if (
            request.opcode == accelerator_request.OPCODE_IDENTIFY
            and channel.number == CONTROL_CHANNEL
            and self.refusals
        ):
            self.refusals -= 1
            return Response(request.id, accelerator_response.STATUS_HOST_MEMORY)
        return (yield from super()._answer(channel, request))
