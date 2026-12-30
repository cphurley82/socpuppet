"""🎭 A host's side of one of a card's data channels, on its registers.

What a driver does for one user of a card, and no more: it sets the
channel's rings up, enables it, rings its doorbell, reads its responses and
disables it (docs/models/accelerator-frontend.md). Its steps are pieces of a
host's script. A test keeps to a ring's worth of requests.
"""

import socpuppet as sp
from socpuppet.accelerator_messages import (
    HostBuffer,
    Identity,
    Request,
    Response,
)
from socpuppet.regs import (
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    accelerator_rings,
)

SLOTS = 16
#: What of the host's memory a channel has: its rings, and then a buffer.
MEMORY_SIZE = 0x1000
_RESPONSES_AT = SLOTS * accelerator_request.SIZE
_BUFFER_AT = _RESPONSES_AT + SLOTS * accelerator_response.SIZE
#: Where in the buffer a run's output goes, after room for its input.
_OUTPUT_AT = 0x100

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


def disable_the_card(registers):
    """Disable the card at `registers`, and wait for nobody."""
    yield sp.write32(registers + accelerator_rings.CONTROL, 0)


def start_on_activations(channel, count, image, input_):
    """Load the program `image` on `channel` so many times, activate each, and
    start a run of it with `input_`. The runs are not to end yet. Returns the
    runs' IDs, in order: they are 1 to three times `count`, with the requests
    before each."""
    runs = []
    for id_ in range(1, 3 * count + 1, 3):
        program = yield from channel.load(image, id_=id_)
        activation = yield from channel.activate(program.handle, id_=id_ + 1)
        yield from channel.start(activation.handle, input_, id_=id_ + 2)
        runs.append(id_ + 2)
    return runs


class ChannelHost:
    """🎭 What one user of the card at `registers` has: channel `number`.

    `memory` is where its `MEMORY_SIZE` bytes of the host's memory are. The
    card's control channel is number 0, and its `disable` waits for nothing:
    the card does not say when it has let go of that one.
    """

    def __init__(self, number, *, registers, memory):
        self._registers = registers + number * accelerator_rings.CHANNEL_STRIDE
        self._memory = memory
        #: Room for what a request has the card write.
        self.buffer = HostBuffer(memory + _BUFFER_AT, MEMORY_SIZE - _BUFFER_AT)

    def enable(self):
        """Set the rings up, enable the channel, and wait for the card."""
        yield from self.start_to_enable()
        while not (yield from self.is_ready()):
            yield sp.wait(sp.us(1))

    def start_to_enable(self):
        """Set the rings up and enable the channel, and wait for nobody."""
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

    def is_ready(self):
        """Whether the card takes requests from the channel."""
        return bool((yield from self._get("STATUS")) & READY)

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

    def slots_taken(self):
        """How many slots of the request ring the card has not given back."""
        head = yield from self._get("REQUEST_HEAD")
        return ((yield from self._get("REQUEST_TAIL")) - head) % SLOTS

    def ask(self, request):
        """Send `request`, and return the next response, waiting for it."""
        yield from self.send(request)
        return (yield from self.next_response())

    def load(self, image, *, id_):
        """Have the card load a program from the channel's buffer. Returns
        the response."""
        yield sp.write(self.buffer.address, image)
        return (
            yield from self.ask(
                Request(
                    opcode=accelerator_request.OPCODE_LOAD,
                    id=id_,
                    from_host=self.buffer._replace(length=len(image)),
                )
            )
        )

    def start(self, handle, input_, *, id_):
        """Send a run of the program `handle`, whose output is as long as its
        input. `output` is where that comes."""
        yield sp.write(self.buffer.address, input_)
        yield from self.send(
            Request(
                opcode=accelerator_request.OPCODE_EXECUTE,
                id=id_,
                handle=handle,
                from_host=HostBuffer(self.buffer.address, len(input_)),
                to_host=HostBuffer(
                    self.buffer.address + _OUTPUT_AT, len(input_)
                ),
            )
        )

    def unload(self, handle, *, id_):
        """Have the card forget the program `handle`. Returns the response."""
        return (
            yield from self.ask(
                Request(
                    opcode=accelerator_request.OPCODE_UNLOAD,
                    id=id_,
                    handle=handle,
                )
            )
        )

    def activate(self, handle, *, id_):
        """Have the card set an engine aside for the program `handle`.
        Returns the response."""
        return (
            yield from self.ask(
                Request(
                    opcode=accelerator_request.OPCODE_ACTIVATE,
                    id=id_,
                    handle=handle,
                )
            )
        )

    def deactivate(self, handle, *, id_):
        """Have the card take back the engine of the activation `handle`.
        Returns the response."""
        return (
            yield from self.ask(
                Request(
                    opcode=accelerator_request.OPCODE_DEACTIVATE,
                    id=id_,
                    handle=handle,
                )
            )
        )

    def identify(self, *, id_):
        """What the card says that it is and has."""
        response = yield from self.ask(
            Request(
                opcode=accelerator_request.OPCODE_IDENTIFY,
                id=id_,
                to_host=self.buffer._replace(length=accelerator_identity.SIZE),
            )
        )
        assert response.status == accelerator_response.STATUS_OK
        return Identity.from_bytes(
            (yield sp.read(self.buffer.address, accelerator_identity.SIZE))
        )

    @property
    def inputs(self):
        """Where in the host's memory a run's input is. An image that `load`
        sends is there too, while it is sent."""
        return range(self.buffer.address, self.buffer.address + _OUTPUT_AT)

    @property
    def outputs(self):
        """Where in the host's memory a run's output goes."""
        start = self.buffer.address + _OUTPUT_AT
        return range(start, self._memory + MEMORY_SIZE)

    def output(self, length):
        """The `length` bytes that the last run's output is."""
        return (yield sp.read(self.buffer.address + _OUTPUT_AT, length))

    def abort(self, last):
        """Have the card stop the runs of request `last` and before it."""
        yield from self._set("ABORT", last)

    def next_response(self):
        """The next response, waiting for it: only one is to come."""
        while not (responses := (yield from self.take_responses())):
            yield sp.wait(sp.us(1))
        [response] = responses
        return response

    def until_it_has(self, count):
        """Wait until `count` responses are in the ring, and leave them."""
        head = yield from self._get("RESPONSE_HEAD")
        while ((yield from self._get("RESPONSE_TAIL")) - head) % SLOTS < count:
            yield sp.wait(sp.us(1))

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
        yield from self.start_to_disable()
        while (yield from self.is_releasing()):
            yield sp.wait(sp.us(1))

    def start_to_disable(self):
        """Disable the channel, and wait for nobody."""
        yield from self._set("CONTROL", 0)

    def is_releasing(self):
        """Whether the card has yet to let go of the channel."""
        return bool((yield from self._get("STATUS")) & RELEASING)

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
