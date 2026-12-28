"""🎭 A host's side of one of a card's data channels, on its registers.

What a driver does for one user of a card, and no more: it sets the
channel's rings up, enables it, rings its doorbell, reads its responses and
disables it (docs/models/accelerator-frontend.md). Its steps are pieces of a
host's script. A test keeps to a ring's worth of requests.
"""

import socpuppet as sp
from socpuppet.accelerator_messages import HostBuffer, Response
from socpuppet.regs import (
    accelerator_request,
    accelerator_response,
    accelerator_rings,
)

SLOTS = 16
#: What of the host's memory a channel has: its rings, and then a buffer.
MEMORY_SIZE = 0x1000
_RESPONSES_AT = SLOTS * accelerator_request.SIZE
_BUFFER_AT = _RESPONSES_AT + SLOTS * accelerator_response.SIZE

READY = accelerator_rings.CHANNEL_STATUS_READY
RELEASING = accelerator_rings.CHANNEL_STATUS_RELEASING


def enable_the_card(registers):
    """Enable the card at `registers`, whose control channel's rings are set
    up, and wait for its firmware."""
    yield sp.write32(
        registers + accelerator_rings.CONTROL, accelerator_rings.CONTROL_ENABLE
    )
    while not (
        (yield sp.read32(registers + accelerator_rings.STATUS))
        & accelerator_rings.STATUS_READY
    ):
        yield sp.wait(sp.us(1))


class ChannelHost:
    """🎭 What one user of the card at `registers` has: channel `number`.

    `memory` is where its `MEMORY_SIZE` bytes of the host's memory are.
    """

    def __init__(self, number, *, registers, memory):
        self._registers = registers + number * accelerator_rings.CHANNEL_STRIDE
        self._memory = memory
        #: Room for what a request has the card write.
        self.buffer = HostBuffer(memory + _BUFFER_AT, MEMORY_SIZE - _BUFFER_AT)

    def enable(self):
        """Set the rings up, enable the channel, and wait for the card."""
        for register, value in {
            "REQUEST_BASE_LOW": self._memory & 0xFFFF_FFFF,
            "REQUEST_BASE_HIGH": self._memory >> 32,
            "REQUEST_SLOTS": SLOTS,
            "RESPONSE_BASE_LOW": (self._memory + _RESPONSES_AT) & 0xFFFF_FFFF,
            "RESPONSE_BASE_HIGH": (self._memory + _RESPONSES_AT) >> 32,
            "RESPONSE_SLOTS": SLOTS,
            "CONTROL": accelerator_rings.CHANNEL_CONTROL_ENABLE,
        }.items():
            yield from self._set(register, value)
        while not (yield from self._get("STATUS")) & READY:
            yield sp.wait(sp.us(1))

    def send(self, *requests):
        """Put `requests` in the ring, and ring the doorbell once."""
        tail = yield from self._get("REQUEST_TAIL")
        for request in requests:
            yield sp.write(
                self._memory + tail * accelerator_request.SIZE,
                request.to_bytes(),
            )
            tail = (tail + 1) % SLOTS
        yield from self._set("REQUEST_TAIL", tail)

    def take_responses(self):
        """The responses that are waiting, which it takes. It may be none."""
        head = yield from self._get("RESPONSE_HEAD")
        responses = []
        while head != (yield from self._get("RESPONSE_TAIL")):
            slot = yield sp.read(
                self._memory + _RESPONSES_AT + head * accelerator_response.SIZE,
                accelerator_response.SIZE,
            )
            responses.append(Response.from_bytes(slot))
            head = (head + 1) % SLOTS
            yield from self._set("RESPONSE_HEAD", head)
        return responses

    def disable(self):
        """Disable the channel, and wait for the card to let go of it."""
        yield from self._set("CONTROL", 0)
        while (yield from self._get("STATUS")) & RELEASING:
            yield sp.wait(sp.us(1))

    def scribble(self, byte):
        """Use the channel's memory for something else: all of it `byte`."""
        yield sp.write(self._memory, byte * MEMORY_SIZE)

    def contents(self):
        """All that is in the channel's memory."""
        return (yield sp.read(self._memory, MEMORY_SIZE))

    @property
    def responses(self):
        """Where its response ring is in the host's memory."""
        start = self._memory + _RESPONSES_AT
        return range(start, start + SLOTS * accelerator_response.SIZE)

    def _get(self, register):
        """The value of one of the channel's registers, by its name."""
        return (yield sp.read32(self._at(register)))

    def _set(self, register, value):
        yield sp.write32(self._at(register), value)

    def _at(self, register):
        return self._registers + getattr(
            accelerator_rings, f"CHANNEL_{register}"
        )
