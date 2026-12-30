"""What each user of a card with data channels can count on.

A data channel is a pair of rings of one user's own, with its own doorbell
and its own interrupt (docs/models/accelerator-frontend.md). 🎭 Scripts play
both sides on a card with two: the host brings the card up with the runtime,
which has the control channel, and is then each channel's user
(channel_host.py).

Every test runs with each kind of card (card_kinds.py): with 🎭 the stand-in
for a card's firmware (python/socpuppet/accelerator_firmware.py) and with the
real thing, the Zephyr application in firmware/accelerator.
"""

import struct

import pytest

import socpuppet as sp
from card_kinds import CARD_KINDS, programs_of, taking_its_time
from card_programs import FLOAT, adding, exporting, taking, waiting_for_nobody
from channel_host import (
    MEMORY_SIZE,
    SLOTS,
    ChannelHost,
    disable_the_card,
    enable_the_card,
)
from socpuppet.accelerator_messages import Identity, Request
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.boards.accelerator_card import ENGINE_BASE, PORT_BASE
from socpuppet.boards.scripted_host import MSI_BASE, RAM_BASE, RAM_SIZE
from socpuppet.msi_host import MsiHost
from socpuppet.regs import (
    accelerator_identity,
    accelerator_request,
    accelerator_response,
    scale_up_port,
    tensor_engine,
)

pytestmark = pytest.mark.platform

OK = accelerator_response.STATUS_OK
NO_ROOM = accelerator_response.STATUS_NO_ROOM
BAD_HANDLE = accelerator_response.STATUS_BAD_HANDLE
ABORTED = accelerator_response.STATUS_ABORTED
#: The runtime has the first half of the host's memory, for the control
#: channel, and the data channels the second.
RUNTIMES_MEMORY = RAM_SIZE // 2
#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one that it is to stop.
LONG_ENOUGH = sp.ms(1)
CHANNELS_AT = RAM_BASE + RUNTIMES_MEMORY
#: When, after a run has started, the host does what the firmware may hear at
#: any place in its loop: over longer than the loop takes to go round.
MOMENTS_OF_A_ROUND = [sp.us(moment) for moment in range(0, 400, 20)]


@pytest.fixture(params=CARD_KINDS)
def a_card_with_two_channels_runs(request, firmware):
    """Runs `steps(card, one, other)` as the host, on a card that is up.

    `card` is the runtime's, and `one` and `other` its data channels 1 and 2,
    enabled, each a `ChannelHost`. Returns what the steps return, and the
    platform, which has recorded all that the card sent the host. The steps may
    ask `lets_other_cards_in()`: whether the card's scale-up port has its
    window on a program's memory open, and `is_running()`: whether its tensor
    engine has a run. With a `quantum`, no CPU runs further ahead of the host
    than that (`Platform.quantum`). 🎭 The stand-in takes no
    time over what it does, so what it does first does not show: with
    `takes_its_time` it takes some, as the real firmware does. Whatever else
    a test needs of its card, such as how many `engines`, goes to the board.
    """

    def run(steps, *, quantum=None, takes_its_time=False, **card):
        returned = []
        programs = programs_of(request.param, firmware)
        script = programs.script
        if script and takes_its_time:
            script = taking_its_time(script)
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=RUNTIMES_MEMORY
            )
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
            host=host,
            firmware=script,
            boot=programs.boot,
            channels=2,
            trace=True,
            **card,
        )
        if quantum is not None:
            board.platform.quantum = quantum
        run.lets_other_cards_in = lambda: bool(
            board.platform.peek32(
                PORT_BASE + scale_up_port.WINDOW_CONTROL,
                via=board.card.cpu.socket,
            )
        )
        run.is_running = lambda: bool(
            board.platform.peek32(
                ENGINE_BASE + tensor_engine.STATUS, via=board.card.cpu.socket
            )
            & tensor_engine.STATUS_BUSY
        )
        board.platform.build()
        programs.load(board.platform, board.card)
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


def unloading(handle, *, id_):
    """A request to unload the program `handle`."""
    return Request(
        opcode=accelerator_request.OPCODE_UNLOAD, id=id_, handle=handle
    )


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def start_a_run_that_never_ends(channel, *, id_):
    """Load a program that waits for nobody on `channel`, and start a run of
    it, request `id_`. When these steps end the card is in the middle of it."""
    loaded = yield from channel.load(waiting_for_nobody(), id_=1)
    yield from channel.start(loaded.handle, bytes(16), id_=id_)
    yield sp.wait(LONG_ENOUGH)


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


def identity_by_way_of(channel):
    """What the card says it is, asked on `channel`."""
    yield from channel.ask(identify(channel, 11))
    return Identity.from_bytes(
        (yield sp.read(channel.buffer.address, accelerator_identity.SIZE))
    )


def slot_of(responses, number):
    """Where slot `number` of the ring `responses` is in the host's memory."""
    start = responses.start + number * accelerator_response.SIZE
    return range(start, start + accelerator_response.SIZE)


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
            return (yield from identity_by_way_of(one))

        identity, _ = a_card_with_two_channels_runs(steps)

        assert identity.accelerator_id == 3


class TestWhenAHostAsksWhatTheCardIsOnADataChannel:
    def test_it_is_told_there_and_that_the_card_has_channels(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            return (yield from identity_by_way_of(one))

        identity, _ = a_card_with_two_channels_runs(steps)

        assert (
            identity.interface_version
            >= accelerator_identity.INTERFACE_VERSION_FIFTH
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


class TestWhenAChannelsHostLeavesItsResponsesUnread:
    def test_the_other_is_answered_and_then_all_of_its_own_are(
        self, a_card_with_two_channels_runs
    ):
        # One more than its response ring has room for.
        sent = list(range(1, SLOTS + 1))

        def steps(card, one, other):
            yield from one.send(*(identify(one, n) for n in sent[:-1]))
            yield from one.until_it_has(SLOTS - 1)
            yield from one.send(identify(one, sent[-1]))
            yield sp.wait(LONG_ENOUGH)
            others = yield from other.ask(identify(other, 21))
            return others.id, (yield from ids_answered(one, len(sent)))

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == (21, sent)

    def test_the_request_whose_response_had_no_room_is_done_once(
        self, a_card_with_two_channels_runs
    ):
        # Their responses fill the ring, and then a program is to be loaded.
        sent = list(range(1, SLOTS))
        image = adding(1)

        def steps(card, one, other):
            yield from one.send(*(identify(one, n) for n in sent))
            yield from one.until_it_has(SLOTS - 1)
            yield sp.write(one.buffer.address, image)
            yield from one.send(
                Request(
                    opcode=accelerator_request.OPCODE_LOAD,
                    id=SLOTS,
                    from_host=one.buffer._replace(length=len(image)),
                )
            )
            yield sp.wait(LONG_ENOUGH)
            yield from ids_answered(one, SLOTS)
            return (yield from identity_by_way_of(other)).programs

        programs, _ = a_card_with_two_channels_runs(steps)

        assert programs == 1


class TestWhenTwoChannelsEachLoadAndRunAProgram:
    def test_each_gets_the_output_of_its_own(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            ones = yield from one.load(adding(1), id_=1)
            others = yield from other.load(adding(10), id_=1)
            yield from one.start(ones.handle, a_float(0.5), id_=2)
            yield from other.start(others.handle, a_float(0.25), id_=2)
            yield from ids_answered(one, 1)
            yield from ids_answered(other, 1)
            return (
                (yield from one.output(FLOAT)),
                (yield from other.output(FLOAT)),
            )

        outputs, _ = a_card_with_two_channels_runs(steps)

        assert outputs == (a_float(1.5), a_float(10.25))


class TestWhenAProgramIsNamedOnAChannelItWasNotLoadedOn:
    @pytest.mark.parametrize(
        "opcode",
        [
            accelerator_request.OPCODE_EXECUTE,
            accelerator_request.OPCODE_UNLOAD,
        ],
        ids=["to run it", "to unload it"],
    )
    @pytest.mark.parametrize("asker", ["a data channel", "the control channel"])
    def test_the_card_holds_no_such_program_there(
        self, a_card_with_two_channels_runs, asker, opcode
    ):
        def steps(card, one, other):
            loaded = yield from one.load(adding(1), id_=1)
            asks = {"a data channel": other, "the control channel": card}[asker]
            return (
                yield from asks.ask(
                    Request(opcode=opcode, id=1, handle=loaded.handle)
                )
            )

        response, _ = a_card_with_two_channels_runs(steps)

        assert response.status == BAD_HANDLE

    def test_a_data_channel_cannot_name_one_of_the_control_channels(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            handle = yield from card.load(adding(1))
            return (yield from one.ask(unloading(handle, id_=1)))

        response, _ = a_card_with_two_channels_runs(steps)

        assert response.status == BAD_HANDLE

    def test_it_still_runs_on_its_own(self, a_card_with_two_channels_runs):
        def steps(card, one, other):
            loaded = yield from one.load(adding(1), id_=1)
            yield from other.ask(unloading(loaded.handle, id_=1))
            yield from one.start(loaded.handle, a_float(0.5), id_=2)
            yield from ids_answered(one, 1)
            return (yield from one.output(FLOAT))

        output, _ = a_card_with_two_channels_runs(steps)

        assert output == a_float(1.5)


class TestWhenAChannelUnloadsAProgramThatExportsNothing:
    def test_what_anothers_program_exports_is_exported_still(
        self, a_card_with_two_channels_runs
    ):
        run = a_card_with_two_channels_runs
        image = exporting().image()

        def steps(card, one, other):
            yield from one.load(image, id_=1)
            exports_nothing = yield from other.load(adding(1), id_=1)
            yield from other.ask(unloading(exports_nothing.handle, id_=2))
            is_let_in = run.lets_other_cards_in()
            # The card has one window, so a second program may not export.
            second = yield from other.load(image, id_=3)
            return is_let_in, second.status

        still, _ = run(steps)

        assert still == (True, NO_ROOM)


class TestWhenAChannelWithProgramsIsDisabled:
    def test_their_memory_can_be_loaded_into_from_another(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            identity = yield from card.identify()
            most_of_it = taking(identity.memory_free * 3 // 4)
            yield from one.load(most_of_it, id_=1)
            before = yield from other.load(most_of_it, id_=1)
            yield from one.disable()
            after = yield from other.load(most_of_it, id_=2)
            return before.status, after.status

        statuses, _ = a_card_with_two_channels_runs(steps)

        assert statuses == (NO_ROOM, OK)

    def test_another_may_export_as_one_of_them_did(
        self, a_card_with_two_channels_runs
    ):
        image = exporting().image()

        def steps(card, one, other):
            yield from one.load(image, id_=1)
            before = yield from other.load(image, id_=1)
            yield from one.disable()
            after = yield from other.load(image, id_=2)
            return before.status, after.status

        statuses, _ = a_card_with_two_channels_runs(steps)

        assert statuses == (NO_ROOM, OK)

    def test_no_other_card_reaches_what_one_exported_once_it_is_let_go(
        self, a_card_with_two_channels_runs
    ):
        run = a_card_with_two_channels_runs

        def steps(card, one, other):
            yield from one.load(exporting().image(), id_=1)
            before = run.lets_other_cards_in()
            yield from one.start_to_disable()
            while (yield from one.is_releasing()):
                yield sp.wait(sp.ns(10))
            return before, run.lets_other_cards_in()

        # The card's CPU keeps in step with the host, or it would have done
        # what comes after its word by the time the host heard it.
        lets_them_in, _ = run(steps, quantum=sp.ns(10))

        assert lets_them_in == (True, False)

    def test_the_other_channels_programs_stay(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            on_control = yield from card.load(adding(100))
            yield from one.load(adding(1), id_=1)
            on_other = yield from other.load(adding(10), id_=1)
            yield from one.disable()
            yield from other.start(on_other.handle, a_float(0.5), id_=2)
            yield from ids_answered(other, 1)
            return (
                (yield from card.run(on_control, a_float(0.5), FLOAT)),
                (yield from other.output(FLOAT)),
            )

        outputs, _ = a_card_with_two_channels_runs(steps)

        assert outputs == (a_float(100.5), a_float(10.5))


class TestWhenAChannelIsDisabledInTheMiddleOfARunOfItsOwn:
    def test_the_run_ends_and_the_other_channel_is_answered(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from start_a_run_that_never_ends(one, id_=2)
            yield from other.send(identify(other, 21))
            yield from one.disable()
            return (yield from ids_answered(other, 1))

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == [21]

    def test_nothing_is_put_in_its_response_ring_for_the_run(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from start_a_run_that_never_ends(one, id_=2)
            ring = sp.read(one.responses.start, len(one.responses))
            before = yield ring
            yield from one.disable()
            return before, (yield ring)

        (before, after), _ = a_card_with_two_channels_runs(steps)

        assert after == before

    def test_it_is_let_go_of_only_once_the_run_has_stopped(
        self, a_card_with_two_channels_runs
    ):
        run = a_card_with_two_channels_runs

        def steps(card, one, other):
            were_running = []
            for moment in MOMENTS_OF_A_ROUND:
                yield from start_a_run_that_never_ends(one, id_=2)
                yield sp.wait(moment)
                assert run.is_running()
                yield from one.start_to_disable()
                while (yield from one.is_releasing()):
                    yield sp.wait(sp.ns(10))
                were_running.append(run.is_running())
                yield from one.enable()
            return were_running

        were_running, _ = run(steps, quantum=sp.ns(10))

        assert not any(were_running)

    def test_another_enabled_after_it_is_ready_only_once_it_is_let_go(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.disable()
            yield from start_a_run_that_never_ends(other, id_=2)
            yield from other.start_to_disable()
            yield from one.start_to_enable()
            while not (yield from one.is_ready()):
                yield sp.wait(sp.ns(10))
            return (yield from other.is_releasing())

        # A firmware that takes no time has stopped the run before the host
        # has enabled the other.
        is_releasing, _ = a_card_with_two_channels_runs(
            steps, quantum=sp.ns(10), takes_its_time=True
        )

        assert not is_releasing


class TestWhileARunOfOneChannelNeverEnds:
    def test_the_requests_of_another_are_answered(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from start_a_run_that_never_ends(one, id_=2)
            identified = yield from other.ask(identify(other, 1))
            loaded = yield from other.load(adding(1), id_=2)
            unloaded = yield from other.ask(unloading(loaded.handle, id_=3))
            return [each.status for each in (identified, loaded, unloaded)]

        statuses, _ = a_card_with_two_channels_runs(steps)

        assert statuses == [OK, OK, OK]

    def test_another_can_be_enabled_and_is_answered(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from other.disable()
            yield from start_a_run_that_never_ends(one, id_=2)
            yield from other.enable()
            return (yield from other.ask(identify(other, 1))).status

        status, _ = a_card_with_two_channels_runs(steps)

        assert status == OK

    def test_another_can_be_disabled_and_the_run_goes_on(
        self, a_card_with_two_channels_runs
    ):
        run = a_card_with_two_channels_runs

        def steps(card, one, other):
            yield from start_a_run_that_never_ends(one, id_=2)
            yield from other.disable()
            yield sp.wait(LONG_ENOUGH)
            return run.is_running()

        is_running, _ = run(steps)

        assert is_running

    def test_a_run_of_another_that_waits_behind_it_can_be_aborted(
        self, a_card_with_two_channels_runs
    ):
        run = a_card_with_two_channels_runs

        def steps(card, one, other):
            yield from start_a_run_that_never_ends(one, id_=2)
            adds = yield from other.load(adding(1), id_=1)
            yield from other.start(adds.handle, a_float(0.5), id_=2)
            yield sp.wait(LONG_ENOUGH)
            meanwhile = yield from other.take_responses()
            yield from other.abort(2)
            status = (yield from other.next_response()).status
            return meanwhile, status, run.is_running()

        # With another engine it would not wait.
        (meanwhile, status, is_running), _ = run(steps, engines=1)

        assert meanwhile == []
        assert status == ABORTED
        assert is_running


class TestWhenRunsOfTwoChannelsWaitForTheEngine:
    @pytest.mark.parametrize("busy", [0, 1])
    def test_they_take_turns(self, a_card_with_two_channels_runs, busy):
        def steps(card, *channels):
            many, single = channels[busy], channels[1 - busy]
            waits = yield from many.load(waiting_for_nobody(), id_=1)
            adds = yield from many.load(adding(1), id_=2)
            others = yield from single.load(adding(1), id_=1)
            yield from many.start(waits.handle, bytes(16), id_=3)
            yield from many.start(adds.handle, a_float(0.5), id_=4)
            yield from many.start(adds.handle, a_float(0.5), id_=5)
            yield from single.start(others.handle, a_float(0.5), id_=2)
            yield sp.wait(LONG_ENOUGH)
            yield from many.abort(3)
            yield from many.until_it_has(3)
            yield from single.until_it_has(1)
            return many.responses, single.responses

        (of_many, of_single), platform = a_card_with_two_channels_runs(steps)

        # Its first came after two loads and the run that never ends.
        second_of_many = slot_of(of_many, 4)
        # The one with many may go first, and not twice.
        assert (
            writes_to(platform, of_single)[-1]
            < writes_to(platform, second_of_many)[0]
        )


class TestWhenTheAnswerToARunHasNoRoomInItsRing:
    def test_a_run_of_another_channel_is_done_meanwhile(
        self, a_card_with_two_channels_runs
    ):
        # The answers to these leave the ring no room for the run's.
        sent = list(range(2, SLOTS + 1))

        def steps(card, one, other):
            adds = yield from one.load(adding(1), id_=1)
            others = yield from other.load(adding(1), id_=1)
            yield from one.send(*(identify(one, n) for n in sent))
            yield from one.until_it_has(SLOTS - 1)
            yield from one.start(adds.handle, a_float(0.5), id_=SLOTS + 1)
            yield sp.wait(LONG_ENOUGH)
            yield from other.start(others.handle, a_float(0.5), id_=2)
            status = (yield from other.next_response()).status
            return status, (yield from ids_answered(one, SLOTS))

        (status, answered), _ = a_card_with_two_channels_runs(steps)

        assert status == OK
        assert answered == [*sent, SLOTS + 1]

    def test_the_run_is_not_done_again(self, a_card_with_two_channels_runs):
        sent = list(range(2, SLOTS + 1))

        def steps(card, one, other):
            adds = yield from one.load(adding(1), id_=1)
            yield from one.send(*(identify(one, n) for n in sent))
            yield from one.until_it_has(SLOTS - 1)
            yield from one.start(adds.handle, a_float(0.5), id_=SLOTS + 1)
            yield sp.wait(LONG_ENOUGH)
            yield from ids_answered(one, SLOTS)
            return one.outputs

        outputs, platform = a_card_with_two_channels_runs(steps)

        assert len(writes_to(platform, outputs)) == 1


class TestWhenAChannelAbortsRuns:
    def test_the_others_run_goes_on_until_its_own_channel_aborts_it(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from start_a_run_that_never_ends(one, id_=2)
            yield from other.abort(9)
            yield sp.wait(LONG_ENOUGH)
            meanwhile = yield from one.take_responses()
            yield from one.abort(2)
            return meanwhile, (yield from one.next_response()).status

        (meanwhile, status), _ = a_card_with_two_channels_runs(steps)

        assert meanwhile == []
        assert status == ABORTED

    def test_one_it_has_not_started_yet_is_never_run(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            waits = yield from one.load(waiting_for_nobody(), id_=1)
            adds = yield from one.load(adding(1), id_=2)
            yield from one.start(waits.handle, bytes(16), id_=3)
            yield from one.start(adds.handle, a_float(0.5), id_=4)
            yield sp.wait(LONG_ENOUGH)
            yield from one.abort(4)
            yield from one.until_it_has(2)
            return (yield from one.take_responses())

        responses, _ = a_card_with_two_channels_runs(steps)

        assert [each.status for each in responses] == [ABORTED, ABORTED]

    def test_the_others_run_of_an_earlier_id_is_done_as_asked(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            loaded = yield from one.load(adding(1), id_=1)
            yield from other.abort(9)
            yield from one.start(loaded.handle, a_float(0.5), id_=2)
            return (yield from one.next_response())

        response, _ = a_card_with_two_channels_runs(steps)

        assert response.status == OK


class TestWhenOneChannelIsDisabledAndThenAnotherIsEnabled:
    #: As long as the host is between two looks, and as a CPU may be ahead of
    #: it: shorter than a firmware takes to let go of a channel.
    A_LOOK = sp.ns(100)

    def test_the_first_is_let_go_of_by_the_time_the_other_is_ready(
        self, a_card_with_two_channels_runs
    ):
        def steps(card, one, other):
            yield from one.disable()
            # The card may hear of both at once, and one that takes its
            # channels in order comes to the enabling first.
            yield from other.start_to_disable()
            yield from one.start_to_enable()
            had_not_heard = yield from other.is_releasing()
            while not (yield from one.is_ready()):
                yield sp.wait(self.A_LOOK)
            return had_not_heard, not (yield from other.is_releasing())

        (had_not_heard, is_let_go_of), _ = a_card_with_two_channels_runs(
            steps, quantum=self.A_LOOK, takes_its_time=True
        )
        assert had_not_heard
        assert is_let_go_of


class TestWhenTheWholeCardIsDisabledInTheMiddleOfARun:
    @pytest.mark.parametrize("runner", ["a data channel's", "its own"])
    def test_it_can_be_enabled_and_used_again(
        self, a_card_with_two_channels_runs, runner
    ):
        def steps(card, one, other):
            if runner == "its own":
                handle = yield from card.load(waiting_for_nobody())
                yield from card.execute(handle, bytes(16), 16)
                yield sp.wait(LONG_ENOUGH)
            else:
                yield from start_a_run_that_never_ends(one, id_=2)
            yield from card.close()
            yield from enable_the_card(card_registers(0))
            yield from other.enable()
            yield from other.send(identify(other, 21))
            return (yield from ids_answered(other, 1))

        answered, _ = a_card_with_two_channels_runs(steps)

        assert answered == [21]

    def test_it_is_ready_again_only_once_the_run_has_stopped(
        self, a_card_with_two_channels_runs
    ):
        run = a_card_with_two_channels_runs

        def steps(card, one, other):
            were_running = []
            for moment in MOMENTS_OF_A_ROUND:
                yield from start_a_run_that_never_ends(one, id_=2)
                yield sp.wait(moment)
                assert run.is_running()
                yield from disable_the_card(card_registers(0))
                yield from enable_the_card(card_registers(0))
                were_running.append(run.is_running())
                yield from one.enable()
            return were_running

        were_running, _ = run(steps)

        assert not any(were_running)


class TestWhenTheWholeCardIsDisabledAndEnabledAgain:
    def test_no_channels_programs_are_left(self, a_card_with_two_channels_runs):
        def steps(card, one, other):
            yield from one.load(adding(1), id_=1)
            yield from other.load(adding(10), id_=1)
            yield from card.close()
            yield from enable_the_card(card_registers(0))
            yield from one.enable()
            return (yield from identity_by_way_of(one))

        identity, _ = a_card_with_two_channels_runs(steps)

        assert identity.programs == 0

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
