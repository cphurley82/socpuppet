"""🎭 The least firmware that has a card's data channels, played by a script.

What the frontend's channels ask of a card's firmware, and next to nothing
of what a card is for (docs/models/accelerator-frontend.md): it hears what
the host does to each channel, takes one request from each in turn, and
answers it on the channel it came by. The requests it knows are those that
need no program: `IDENTIFY`, on any channel, and `ASSIGN_ID`, on the control
channel alone.
"""

from socpuppet import command_device
from socpuppet.accelerator_messages import Identity, Request, Response
from socpuppet.ops import read, read32, wait_irq, write, write32
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    dma_engine,
)

#: Where in the card's memory a request, a response and the card's identity
#: pass through.
REQUEST_AT = 0x000
RESPONSE_AT = 0x040
IDENTITY_AT = 0x080

ENABLED = accelerator_frontend.CHANNEL_STATUS_ENABLED
DISABLED = accelerator_frontend.CHANNEL_STATUS_DISABLED
DOORBELL = accelerator_frontend.CHANNEL_STATUS_DOORBELL


class FirmwareWithChannels:
    """🎭 A card's firmware, of `channels` as its frontend says.

    `frontend` and `dma` are where the two devices' registers are on the
    card's bus, and `memory` where the card's memory starts.
    """

    def __init__(self, *, frontend, dma, memory):
        self._frontend = frontend
        self._dma = dma
        self._memory = memory
        #: Where the rings of each channel that is enabled are, and how many
        #: slots they have, by the channel's number.
        self._rings = {}
        self._accelerator_id = None

    def script(self):
        """What the firmware does, for ever."""
        count = yield read32(self._frontend + accelerator_frontend.CHANNELS)
        for channel in range(1 + count):
            yield from self._set(
                channel, "INTERRUPT_ENABLE", ENABLED | DISABLED | DOORBELL
            )
        while True:
            yield from self._hear_what_the_host_did()
            took = False
            for channel in list(self._rings):
                took |= yield from self._take_one_from(channel)
            if not took:
                yield wait_irq()

    def _hear_what_the_host_did(self):
        interrupting = yield read32(
            self._frontend + accelerator_frontend.INTERRUPTING
        )
        for channel in range(interrupting.bit_length()):
            if not interrupting >> channel & 1:
                continue
            done = yield from self._get(channel, "STATUS")
            # Where its rings are is all it holds for a channel.
            if done & DISABLED:
                if channel == 0:
                    # The card is disabled, and every channel with it. One
                    # acknowledgement will do for them all.
                    self._rings.clear()
                self._rings.pop(channel, None)
            yield from self._set(channel, "STATUS", done)
            if done & ENABLED:
                yield from self._open(channel)

    def _open(self, channel):
        self._rings[channel] = (
            (yield from self._address(channel, "REQUEST_BASE")),
            (yield from self._get(channel, "REQUEST_SLOTS")),
            (yield from self._address(channel, "RESPONSE_BASE")),
            (yield from self._get(channel, "RESPONSE_SLOTS")),
        )
        yield from self._set(
            channel, "CONTROL", accelerator_frontend.CHANNEL_CONTROL_READY
        )

    def _take_one_from(self, channel):
        """Answer the channel's next request. Whether there was one."""
        requests, request_slots, responses, response_slots = self._rings[
            channel
        ]
        head = yield from self._get(channel, "REQUEST_HEAD")
        if head == (yield from self._get(channel, "REQUEST_TAIL")):
            return False
        yield from self._copy(
            dma_engine.COMMAND_FROM_HOST,
            requests + head * accelerator_request.SIZE,
            REQUEST_AT,
            accelerator_request.SIZE,
        )
        request = Request.from_bytes(
            (yield read(self._memory + REQUEST_AT, accelerator_request.SIZE))
        )
        status = yield from self._do(channel, request)
        yield write(
            self._memory + RESPONSE_AT, Response(request.id, status).to_bytes()
        )
        # The host of a test leaves room for every response.
        tail = yield from self._get(channel, "RESPONSE_TAIL")
        yield from self._copy(
            dma_engine.COMMAND_TO_HOST,
            responses + tail * accelerator_response.SIZE,
            RESPONSE_AT,
            accelerator_response.SIZE,
        )
        yield from self._set(
            channel, "RESPONSE_TAIL", (tail + 1) % response_slots
        )
        yield from self._set(
            channel, "REQUEST_HEAD", (head + 1) % request_slots
        )
        return True

    def _do(self, channel, request):
        """Do what `request` asks. Returns the status."""
        if request.opcode == accelerator_request.OPCODE_IDENTIFY:
            yield write(
                self._memory + IDENTITY_AT, (yield from self._identity())
            )
            yield from self._copy(
                dma_engine.COMMAND_TO_HOST,
                request.to_host.address,
                IDENTITY_AT,
                accelerator_identity.SIZE,
            )
            return accelerator_response.STATUS_OK
        if request.opcode == accelerator_request.OPCODE_ASSIGN_ID:
            if channel != 0:
                return accelerator_response.STATUS_CONTROL_CHANNEL_ONLY
            self._accelerator_id = request.accelerator_id
            return accelerator_response.STATUS_OK
        return accelerator_response.STATUS_UNKNOWN_OPCODE

    def _identity(self):
        return Identity(
            memory_size=0,
            memory_free=0,
            programs=0,
            most_programs=0,
            serial_number=(
                yield read32(
                    self._frontend + accelerator_frontend.SERIAL_NUMBER
                )
            ),
            interface_version=accelerator_identity.INTERFACE_VERSION_FIFTH,
            firmware_name="spam",
            firmware_version=1,
            accelerator_id=self._accelerator_id,
        ).to_bytes()

    def _copy(self, direction, host_address, at, length):
        assert (
            yield from command_device.copy(
                self._dma,
                direction,
                host_address=host_address,
                local_address=self._memory + at,
                length=length,
            )
        ), "The card could not reach the host's memory."

    def _address(self, channel, name):
        low = yield from self._get(channel, f"{name}_LOW")
        high = yield from self._get(channel, f"{name}_HIGH")
        return high << 32 | low

    def _get(self, channel, register):
        """What a channel's register reads as, by its name."""
        return (yield read32(self._at(channel, register)))

    def _set(self, channel, register, value):
        yield write32(self._at(channel, register), value)

    def _at(self, channel, register):
        # The control channel is channel 0: its registers are at the same
        # offsets as a data channel's.
        return (
            self._frontend
            + channel * accelerator_frontend.CHANNEL_STRIDE
            + getattr(accelerator_frontend, f"CHANNEL_{register}")
        )
