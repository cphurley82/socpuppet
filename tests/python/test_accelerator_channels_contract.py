"""What each user of a card with data channels can count on.

A data channel is a pair of rings of one user's own, with its own doorbell
and its own interrupt (docs/models/accelerator-frontend.md). 🎭 Scripts play
both sides on a card with two: the host brings the card up with the runtime,
which has the control channel, and is then each channel's user
(channel_host.py).

Every test runs with each firmware that has channels: 🎭 the least there can
be (firmware_with_channels.py), and 🎭 the stand-in for a card's.
"""

import pytest

import socpuppet as sp
from channel_host import MEMORY_SIZE, ChannelHost, enable_the_card
from firmware_with_channels import FirmwareWithChannels
from socpuppet.accelerator_messages import Identity, Request
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.accelerator_card import (
    DMA_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
)
from socpuppet.boards.scripted_host import MSI_BASE, RAM_BASE, RAM_SIZE
from socpuppet.msi_host import MsiHost
from socpuppet.regs import (
    accelerator_identity,
    accelerator_request,
    accelerator_response,
)

pytestmark = pytest.mark.platform

OK = accelerator_response.STATUS_OK
#: The runtime has the first half of the host's memory, for the control
#: channel, and the data channels the second.
RUNTIMES_MEMORY = RAM_SIZE // 2
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY


def least_firmware():
    """🎭 A script for the card's CPU that has channels, and little else."""
    return FirmwareWithChannels(
        frontend=FRONTEND_BASE, dma=DMA_BASE, memory=MEMORY_BASE
    ).script


def stand_in():
    """🎭 A script for the card's CPU that does all a card's firmware does."""
    return scripted_firmware().script


@pytest.fixture(params=[least_firmware, stand_in])
def a_card_with_two_channels_runs(request):
    """Runs `steps(card, one, other)` as the host, on a card that is up.

    `card` is the runtime's, and `one` and `other` its data channels 1 and 2,
    enabled, each a `ChannelHost`. Returns what the steps return, and the
    platform, which has recorded all that the card sent the host.
    """

    def run(steps):
        returned = []

        def host():
            card = yield from bring_up_the_card(memory_size=RUNTIMES_MEMORY)
            channels = [
                ChannelHost(
                    number,
                    registers=card_registers(0),
                    memory=CHANNELS_AT + number * MEMORY_SIZE,
                )
                for number in (1, 2)
            ]
            for channel in channels:
                yield from channel.enable()
            returned.append((yield from steps(card, *channels)))

        board = accelerator(
            host=host, firmware=request.param(), channels=2, trace=True
        )
        board.platform.build()
        # A second is far more than any firmware needs, and still ends a run
        # that would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        return returned[0], board.platform

    return run


def identify(channel, id_):
    """A request for the card's identity, into the buffer of `channel`."""
    return Request(
        opcode=accelerator_request.OPCODE_IDENTIFY,
        id=id_,
        to_host=channel.buffer._replace(length=accelerator_identity.SIZE),
    )


def interrupts_until(*vectors):
    """Wait until the host has been interrupted on `vectors`, or more.

    Returns every vector it was interrupted on.
    """
    seen = 0
    while any(not seen >> vector & 1 for vector in vectors):
        seen |= yield from MsiHost(receiver=MSI_BASE).wait()
    return {vector for vector in range(32) if seen >> vector & 1}


def ids_answered(channel, count):
    """The IDs of the next `count` responses, which all say `OK`."""
    responses = []
    while len(responses) < count:
        responses += yield from channel.take_responses()
        yield sp.wait(sp.us(1))
    assert all(each.status == OK for each in responses)
    return [each.id for each in responses]


def identity_by_way_of(channel, vector):
    """What the card says it is, asked on `channel`."""
    yield from channel.send(identify(channel, 11))
    yield from interrupts_until(vector)
    return Identity.from_bytes(
        (yield sp.read(channel.buffer.address, accelerator_identity.SIZE))
    )


def writes_to(platform, addresses):
    """Where in the trace the card wrote to one of the host's `addresses`."""
    return [
        place
        for place, record in enumerate(platform.trace)
        if record.command == "write" and record.address in addresses
    ]


class TestWhenTwoChannelsAreSentRequestsAtOnce:
    def test_each_is_answered_in_its_own_ring(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.send(identify(one, 11), identify(one, 12))
            yield from other.send(identify(other, 21), identify(other, 22))
            return (
                (yield from ids_answered(one, 2)),
                (yield from ids_answered(other, 2)),
            )

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == ([11, 12], [21, 22])

    def test_the_host_is_interrupted_on_the_vector_of_each(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.send(identify(one, 11))
            yield from other.send(identify(other, 21))
            return (yield from interrupts_until(1, 2))

        vectors, _ = a_card_with_two_channels_runs(steps)

        assert vectors == {1, 2}

    @pytest.mark.parametrize("busy", [0, 1])
    def test_a_request_is_answered_before_the_last_of_the_others_many(
        self, a_card_with_two_channels_runs, busy
    ):
        def steps(card, *channels):
            many, single = channels[busy], channels[1 - busy]
            yield from many.send(*(identify(many, n) for n in range(1, 9)))
            yield from single.send(identify(single, 1))
            yield from ids_answered(many, 8)
            yield from ids_answered(single, 1)
            return many.responses, single.responses

        (of_many, of_single), platform = a_card_with_two_channels_runs(steps)

        assert (
            writes_to(platform, of_single)[-1]
            < writes_to(platform, of_many)[-1]
        )


class TestWhenARequestThatIsTheCardsOwnComes:
    def test_by_a_data_channel_assigning_an_id_is_refused(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.send(
                Request(
                    opcode=accelerator_request.OPCODE_ASSIGN_ID,
                    id=11,
                    accelerator_id=3,
                )
            )
            yield from interrupts_until(1)
            return (yield from one.take_responses())

        [response], _ = a_card_with_two_channels_runs(steps)

        assert (
            response.status == accelerator_response.STATUS_CONTROL_CHANNEL_ONLY
        )

    def test_by_the_control_channel_assigning_an_id_is_done(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from card.assign_id(3)
            return (yield from identity_by_way_of(one, 1))

        identity, _ = a_card_with_two_channels_runs(steps)

        assert identity.accelerator_id == 3


class TestWhenAHostAsksWhatTheCardIsOnADataChannel:
    def test_it_is_told_there_and_that_the_card_has_channels(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            return (yield from identity_by_way_of(one, 1))

        identity, _ = a_card_with_two_channels_runs(steps)

        assert (
            identity.interface_version
            == accelerator_identity.INTERFACE_VERSION_FIFTH
        )


class TestWhenOneOfTwoChannelsIsDisabled:
    def test_the_other_goes_on_being_answered(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.send(identify(one, 11))
            yield from other.send(identify(other, 21))
            yield from one.disable()
            yield from other.send(identify(other, 22))
            return (yield from ids_answered(other, 2))

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == [21, 22]

    def test_nothing_more_is_written_to_its_memory_once_it_is_let_go(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.send(*(identify(one, n) for n in range(1, 9)))
            yield from one.disable()
            yield from one.scribble(b"\xa5")
            # The other's answers come after any more of its own would have.
            yield from other.send(*(identify(other, n) for n in range(1, 9)))
            yield from ids_answered(other, 8)
            return (yield from one.contents())

        contents, _ = a_card_with_two_channels_runs(steps)

        assert set(contents) == {0xA5}

    def test_it_can_be_enabled_again_with_empty_rings(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.send(identify(one, 11), identify(one, 12))
            yield from one.disable()
            yield from one.enable()
            yield from one.send(identify(one, 13))
            return (yield from ids_answered(one, 1))

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == [13]


class TestWhenTheWholeCardIsDisabledAndEnabledAgain:
    def test_a_channel_that_was_enabled_can_be_again(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from card.close()
            yield from enable_the_card(card_registers(0))
            yield from one.enable()
            yield from one.send(identify(one, 11))
            return (yield from ids_answered(one, 1))

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == [11]
