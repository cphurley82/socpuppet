"""🧵 The runtime's waits for its card, played with no simulator.

The steps are handed to `scripts.play`, which answers each operation
itself, so a test sees what the runtime asks of the bus.
"""

import pytest

import socpuppet as sp
from card_programs import adding, exporting
from scripts import nothing_on_the_bus, play
from socpuppet.accelerator_host import LOOK_AGAIN, PcieCardDriver
from socpuppet.accelerator_messages import (
    HostBuffer,
    Identity,
    Request,
    Response,
)
from socpuppet.regs import accelerator_request, accelerator_response
from socpuppet.regs import accelerator_rings as rings
from socpuppet.regs.accelerator_identity import (
    INTERFACE_VERSION_FIFTH,
    INTERFACE_VERSION_FOURTH,
    INTERFACE_VERSION_SEVENTH,
    INTERFACE_VERSION_SIXTH,
)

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


class TestWhenTheRuntimeResetsACardThatOthersAreLookingAt:
    def test_a_look_begun_before_does_not_report_the_reset_it_put_right(self):
        driver = DriverThatIsSlowToSay()
        card = sp.Card(driver)

        driver.enabled_now = False  # someone else resets it
        look = card.was_reset()
        next(look)  # It has asked, and not heard yet.
        play(card.reset(), nothing_but_time)
        found_one = play(look, nothing_but_time)

        # It would have every program loaded since the reset forgotten.
        assert not found_one


class TestWhenACardDidNotStartAgain:
    """It may the next time, so whoever asks for that is let."""

    @pytest.mark.parametrize("then", [sp.Card.recover, sp.Card.reset])
    @pytest.mark.parametrize("first", [sp.Card.recover, sp.Card.reset])
    def test_it_can_be_started_again_later(self, first, then):
        driver = DriverOfACardThatDoesNotStartAtFirst()
        card = sp.Card(driver)

        def steps():
            driver.enabled_now = False  # someone else resets it
            with pytest.raises(TimeoutError):
                yield from first(card)
            yield from then(card)
            return (yield from card.was_reset())

        was_reset = play(steps(), nothing_on_the_bus)

        assert not was_reset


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


class TestWhenTheCardIsResetAsAResponseIsRead:
    def test_the_first_of_the_card_as_it_is_now_is_the_next_that_is_read(self):
        driver = PcieCardDriver(
            registers=REGISTERS,
            memory=MEMORY,
            memory_size=0x1_0000,
            interrupt=sp.MsiHost(receiver=RECEIVER).wait,
        )
        slots = []

        def bus(operation):
            """A card enabled and ready, that has always answered once more."""
            if operation.kind == "read":
                slots.append(operation.operands[0])
                return bytes(accelerator_response.SIZE)
            return {
                rings.CONTROL: rings.CONTROL_ENABLE,
                rings.STATUS: rings.STATUS_READY,
                rings.RESPONSE_TAIL: 9,
            }.get(operation.operands[0] - REGISTERS, 0)

        def steps():
            yield from driver.enable()
            yield from driver.poll()
            cut_short = driver.poll()
            yield next(cut_short)
            reading = cut_short.send(9)
            yield from driver.reset()
            answer = yield reading
            with pytest.raises(StopIteration) as end:
                cut_short.send(answer)
            assert end.value.value is None
            yield from driver.poll()

        play(steps(), bus)

        first, second, after = slots
        assert second == first + accelerator_response.SIZE
        assert after == first


class TestWhenAChannelWentWithItsCardsReset:
    def test_its_driver_touches_nothing_that_may_be_another_users_now(self):
        driver = PcieCardDriver(
            registers=REGISTERS,
            memory=MEMORY,
            memory_size=0x1_0000,
            interrupt=sp.MsiHost(receiver=RECEIVER).wait,
        )
        touched = []

        def bus(operation):
            """A card with a data channel, enabled and ready as that is."""
            touched.append(operation)
            return {
                rings.CONTROL: rings.CONTROL_ENABLE,
                rings.STATUS: rings.STATUS_READY
                | 1 << rings.STATUS_CHANNELS_SHIFT,
                rings.CHANNEL_STRIDE + rings.CHANNEL_STATUS: (
                    rings.CHANNEL_STATUS_READY
                ),
                rings.CHANNEL_STRIDE + rings.CHANNEL_RESPONSE_TAIL: 9,
            }.get(operation.operands[0] - REGISTERS, 0)

        def steps():
            yield from driver.enable()
            channel = yield from driver.open_channel()
            yield from channel.enable()
            yield from driver.reset()
            touched.clear()
            with pytest.raises(sp.CardWasReset):
                yield from channel.send(Request(opcode=0).to_bytes())
            assert (yield from channel.poll()) is None
            yield from channel.abort(1)

        play(steps(), bus)

        assert touched == []


class TestWhenACardsFirmwareIsFromBeforeThereWereChannels:
    def test_a_channel_is_refused_and_the_version_it_speaks_is_said(self):
        card = sp.Card(DriverOfACardThatSpeaks(INTERFACE_VERSION_FOURTH))

        with pytest.raises(sp.NoChannel, match="version 4"):
            play(card.open_channel(), nothing_on_the_bus)

    def test_reset_into_newer_firmware_it_gives_one(self):
        driver = DriverOfACardThatSpeaks(INTERFACE_VERSION_FOURTH)
        card = sp.Card(driver)

        def steps():
            with pytest.raises(sp.NoChannel):
                yield from card.open_channel()
            driver.speaks(INTERFACE_VERSION_FIFTH)
            yield from card.reset()
            return (yield from card.open_channel())

        assert isinstance(play(steps(), nothing_on_the_bus), sp.CardChannel)

    def test_the_channel_that_was_to_be_its_users_is_given_back(self):
        driver = DriverOfACardThatSpeaks(INTERFACE_VERSION_FOURTH)

        with pytest.raises(sp.NoChannel):
            play(sp.Card(driver).open_channel(), nothing_on_the_bus)

        assert driver.channels_in_use == []


class TestWhenACardsFirmwareIsFromBeforeThereWereActivations:
    def test_an_activate_is_refused_unsent_and_says_what_works(self):
        driver = DriverOfACardThatSpeaks(INTERFACE_VERSION_SIXTH)

        with pytest.raises(sp.AcceleratorError, match="version 6") as refusal:
            play(sp.Card(driver).activate(1), nothing_on_the_bus)

        # What the card would have answered.
        assert (
            refusal.value.status == accelerator_response.STATUS_UNKNOWN_OPCODE
        )
        assert "can still name the program" in str(refusal.value)
        assert driver.opcodes == [accelerator_request.OPCODE_IDENTIFY]

    def test_so_it_is_on_a_channel_with_nothing_asked_on_it(self):
        driver = DriverOfACardThatSpeaks(INTERFACE_VERSION_SIXTH)

        def steps():
            channel = yield from sp.Card(driver).open_channel()
            asked = list(driver.opcodes)
            # 🎭 The channel's driver cannot send: a request fails the test.
            with pytest.raises(sp.AcceleratorError, match="version 6"):
                yield from channel.activate(1)
            return asked

        assert play(steps(), nothing_on_the_bus) == driver.opcodes


class TestWhenACardIsResetIntoNewerFirmwareAsItSaysWhichItHas:
    @pytest.mark.parametrize(
        ("version", "newer", "use"),
        [
            pytest.param(
                INTERFACE_VERSION_SIXTH,
                INTERFACE_VERSION_SEVENTH,
                lambda card: card.activate(1),
                id="for an activation",
            ),
            pytest.param(
                INTERFACE_VERSION_FOURTH,
                INTERFACE_VERSION_FIFTH,
                lambda card: card.open_channel(),
                id="for a channel",
            ),
        ],
    )
    def test_what_it_said_is_not_taken_for_the_newer(self, version, newer, use):
        driver = DriverOfACardThatSpeaks(version)
        card = sp.Card(driver)

        def reset_into_newer():
            driver.speaks(newer)
            yield from card.reset()

        driver.once_it_has_said = reset_into_newer()

        # Refused, if the card were as it said.
        play(use(card), nothing_on_the_bus)


class TestWhenEachOfTheCardsChannelsIsAnothers:
    def test_a_user_is_told_there_is_none_with_nothing_asked_of_the_card(self):
        # Its firmware answers nobody while another user's run goes on.
        card = sp.Card(DriverOfACardThatIsFull())

        with pytest.raises(sp.NoChannel):
            play(card.open_channel(), nothing_on_the_bus)


class TestWhenACardHasNoRoomForAProgram:
    @pytest.mark.parametrize(
        ("detail", "says", "does_not_say"),
        [
            pytest.param(
                accelerator_response.DETAIL_NO_ROOM_IN_MEMORY,
                ["too little memory"],
                ["as many programs", "window"],
                id="memory",
            ),
            pytest.param(
                accelerator_response.DETAIL_NO_ROOM_FOR_PROGRAMS,
                ["as many programs"],
                ["too little memory", "window"],
                id="programs",
            ),
            pytest.param(
                accelerator_response.DETAIL_NO_ROOM_IN_WINDOW,
                ["one export window"],
                ["too little memory", "as many programs"],
                id="window",
            ),
            pytest.param(
                0,
                ["too little memory", "as many programs", "one export window"],
                [],
                id="firmware that does not say",
            ),
        ],
    )
    def test_its_user_is_told_of_what(self, detail, says, does_not_say):
        card = sp.Card(DriverOfACardWithNoRoom(detail))

        with pytest.raises(sp.AcceleratorError) as refusal:
            play(card.load(exporting().image()), nothing_on_the_bus)

        assert refusal.value.detail == detail
        assert all(reason in str(refusal.value) for reason in says)
        assert not any(other in str(refusal.value) for other in does_not_say)


class TestWhenACardIsTooBusyToSayItsVersionToAUserOfAChannel:
    def test_the_channel_that_was_to_be_the_users_is_given_back(self):
        # Or each time the user tried again would cost the card one more.
        driver = DriverOfACardThatDoesNotAnswer()

        with pytest.raises(TimeoutError):
            play(sp.Card(driver).open_channel(), nothing_on_the_bus)

        assert driver.channels_in_use == []


class TestWhenACardIsResetAsAChannelIsBeingOpened:
    def test_the_user_has_one_that_was_taken_since(self):
        # The one taken before went with the reset, and its memory too.
        driver = DriverOfACardResetOnceAChannelIsTaken()

        user = play(sp.Card(driver).open_channel(), nothing_on_the_bus)

        (channel,) = driver.channels_in_use
        assert channel.is_enabled
        assert channel.number == 2
        play(user.close(), nothing_on_the_bus)
        assert driver.channels_in_use == []


class TestARunThatCannotBeSent:
    def test_leaves_nothing_in_the_drivers_memory(self):
        driver = DriverOfACardThatIsGone(INTERFACE_VERSION_FIFTH)
        card = sp.Card(driver)

        def steps():
            with pytest.raises(sp.CardWasReset):
                yield from card.execute(1, b"spam", 4)

        play(steps(), nothing_on_the_bus)

        assert driver.held == []


class TestWhenTheRuntimeResetsACardThatWasLoadingAProgram:
    def test_whoever_waits_for_the_load_is_told_that_it_is_lost(self):
        card = sp.Card(DriverOfACardThatSpeaks(INTERFACE_VERSION_FIFTH))

        def steps():
            loading = yield from card.start_load(adding(1))
            yield from card.reset()
            with pytest.raises(sp.CardWasReset, match="was reset before"):
                yield from card.finish_load(loading)

        play(steps(), nothing_on_the_bus)


class DriverOfACardThatSpeaks:
    """🎭 The driver of a card whose identity says it speaks one `version` of
    the host interface, until it is told that it speaks another. It answers
    every request with that, and has a channel for whoever asks.
    `channels_in_use` has those that have not been given back, and `opcodes`
    what it was asked, in order. `once_it_has_said` is steps that come between
    its first answer's being read and its user's having it."""

    boots_from_host = False
    death = None

    def __init__(self, version):
        self._asked = 0
        self._channels_given = 0
        self.channels_in_use = []
        self.opcodes = []
        self.once_it_has_said = ()
        self.speaks(version)

    def speaks(self, version):
        self._identity = Identity(
            memory_size=0,
            memory_free=0,
            programs=0,
            most_programs=0,
            serial_number=0,
            interface_version=version,
            firmware_name="spam",
            firmware_version=1,
        )

    def reset(self):
        yield from ()

    def open_channel(self):
        yield from ()
        self._channels_given += 1
        channel = AChannel(self._channels_given, self.channels_in_use)
        self.channels_in_use.append(channel)
        return channel

    def enabled(self):
        yield from ()
        return True

    def allocate(self, length):
        return HostBuffer(MEMORY, length)

    def free(self, buffer):
        pass

    def fill(self, buffer, data):
        yield from ()

    def send(self, request):
        yield from ()
        sent = Request.from_bytes(request)
        self._asked = sent.id
        self.opcodes.append(sent.opcode)

    def receive(self):
        yield from ()
        return Response(self._asked, accelerator_response.STATUS_OK).to_bytes()

    def poll(self):
        return (yield from self.receive())

    def contents(self, buffer):
        said = self._identity.to_bytes()
        others, self.once_it_has_said = self.once_it_has_said, ()
        yield from others
        return said


class DriverOfACardThatIsFull(DriverOfACardThatSpeaks):
    """🎭 The driver of a card that has given all its channels to others, and
    is not to be asked anything."""

    def __init__(self):
        super().__init__(INTERFACE_VERSION_FIFTH)

    def open_channel(self):
        yield from ()
        raise sp.NoChannel("The card's data channels are each in use.")

    def send(self, request):
        raise AssertionError("The card was asked, and may never answer.")


class DriverOfACardWithNoRoom(DriverOfACardThatSpeaks):
    """🎭 The driver of a card that answers all it is asked with NO_ROOM, and
    `detail` for the reason."""

    def __init__(self, detail):
        super().__init__(INTERFACE_VERSION_FIFTH)
        self._detail = detail

    def receive(self):
        yield from ()
        return Response(
            self._asked,
            accelerator_response.STATUS_NO_ROOM,
            detail=self._detail,
        ).to_bytes()


class DriverOfACardThatDoesNotAnswer(DriverOfACardThatSpeaks):
    """🎭 The driver of a card that has a channel to give, and is busy with
    another user's run for longer than anybody waits."""

    def __init__(self):
        super().__init__(INTERFACE_VERSION_FIFTH)

    def receive(self):
        yield from ()
        raise TimeoutError("The card did not answer in time.")


class AChannel:
    """🎭 A channel of a card's, by the order they were taken in. It is among
    those `in_use` until it is closed."""

    def __init__(self, number, in_use):
        self.number = number
        self.is_enabled = False
        self._in_use = in_use

    def enable(self):
        yield from ()
        self.is_enabled = True

    def enabled(self):
        yield from ()
        return self.is_enabled

    def close(self):
        yield from ()
        self._in_use.remove(self)


class DriverOfACardResetOnceAChannelIsTaken(DriverOfACardThatSpeaks):
    """🎭 The driver of a card that somebody resets as soon as it has given
    its first channel."""

    def __init__(self):
        super().__init__(INTERFACE_VERSION_FIFTH)
        self._was_reset = False

    def enabled(self):
        yield from ()
        return not self._was_reset

    def enable(self):
        yield from ()
        self._was_reset = False

    def open_channel(self):
        channel = yield from super().open_channel()
        self._was_reset = channel.number == 1
        return channel


class DriverOfACardThatIsGone(DriverOfACardThatSpeaks):
    """🎭 The driver of a card that is reset just before anything is sent to
    it. `held` has the buffers that have not been given back."""

    def __init__(self, version):
        super().__init__(version)
        self.held = []

    def allocate(self, length):
        buffer = super().allocate(length)
        self.held.append(buffer)
        return buffer

    def free(self, buffer):
        self.held.remove(buffer)

    def send(self, request):
        yield from ()
        raise sp.CardWasReset("The card was reset.")


class EnablingDriver:
    """🎭 A card's driver that keeps only whether its card is enabled, and
    counts the times it is asked to enable it."""

    boots_from_host = False
    death = None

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


class DriverOfACardThatDoesNotStartAtFirst(EnablingDriver):
    """🎭 The driver of a card that is not ready in time, the first time that
    it is enabled or reset."""

    def __init__(self):
        super().__init__()
        self._has_failed = False

    def enable(self):
        self._fail_the_first_time()
        yield from super().enable()

    def reset(self):
        self._fail_the_first_time()
        yield from super().reset()

    def _fail_the_first_time(self):
        if not self._has_failed:
            self._has_failed = True
            raise TimeoutError("The card is not ready.")


class DriverThatIsSlowToSay(EnablingDriver):
    """🎭 A card's driver that says whether its card is enabled a while after
    it has looked, as one on a real bus does."""

    def enabled(self):
        was_enabled = self.enabled_now
        yield sp.wait(sp.us(1))
        return was_enabled


def nothing_but_time(operation):
    """A bus for `play` whose steps are only to wait."""
    assert operation.kind == "wait"
