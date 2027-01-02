"""🧵 The runtime reads its card's errors, and sees to a card that has died.

A card that reports its errors counts each, writes a record of it for its
host, and says so if it cannot go on (docs/models/card-errors.md). Here the
host is scripted, 🧵 Python has the card's memory go wrong, and the card's
firmware answers, 🎭 the stand-in for it and the real one, each on a card that
boots itself and on one that its host boots. A firmware that is slow, or old,
or that dies on cue is 🎭 the stand-in with a change to its script, so the tests
of those are the stand-in's alone. What the card owes its host is the errors'
contract (test_accelerator_errors_contract.py).
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import (
    STAND_IN,
    STAND_IN_FROM_HOST,
    ZEPHYR,
    ZEPHYR_FROM_HOST,
    programs_of,
)
from card_programs import FLOAT, adding, waiting_for_nobody
from scripts import going_on, play, with_a_say
from socpuppet import tensor_operations
from socpuppet.accelerator_errors import RING_SIZE, ROOM_SIZE, ErrorReader
from socpuppet.accelerator_host import (
    LOOK_AGAIN,
    PcieCardDriver,
    reset_through_its_register,
)
from socpuppet.accelerator_messages import Event
from socpuppet.boards.accelerator import (
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    accelerator,
    bring_up_the_card,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.scripted_host import RAM_SIZE
from socpuppet.fabric_manager import CardDidNotBoot, boot_those_that_wait
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    accelerator_rings,
    accelerator_telemetry,
    tensor_engine,
)

MEMORY = accelerator_event.SOURCE_MEMORY
SENSOR = accelerator_event.SOURCE_SENSOR
ENGINE = accelerator_event.SOURCE_ENGINE
FIRMWARE = accelerator_event.SOURCE_FIRMWARE
CORRECTED = accelerator_event.SEVERITY_CORRECTED
CONTAINED = accelerator_event.SEVERITY_CONTAINED
FATAL = accelerator_event.SEVERITY_FATAL
#: In the firmware's own memory, and in memory that no program here has.
THE_FIRMWARES = 0x10
NOBODYS = 0x80_0000
#: What a card died of that `Rig.kill` has killed.
ITS_DEATH = sp.CardDeath(accelerator_rings.FATAL_MEMORY, THE_FIRMWARES)
#: Longer than the card takes to start a run, or to look for errors.
LONG_ENOUGH = sp.ms(1)
#: How long a test's steps have, unless they are to wait for longer. 💡 A card
#: whose real firmware comes from its host takes 76 ms to start, and a test may
#: reset it four times.
PATIENCE = sp.ms(600)
#: Time for the card to write one record.
ONE_RECORDS_TIME = sp.us(200)
#: Far less than the runtime waits for a card that says nothing, and more than
#: it takes to do something about one that has.
SOON = sp.ms(1)
#: How many deaths running the runtime puts up with, and more.
IT_TRIES = 3
MORE_THAN_IT_TRIES = 5
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1
#: How many records the event ring the runtime makes has room for: one slot is
#: always empty.
RING_HOLDS = RING_SIZE // accelerator_event.SIZE - 1
#: Enough of the host's memory for a few requests, and not for as many as
#: `MANY` would leave behind.
LITTLE_MEMORY = 12 * 1024
#: Longer than a card takes to die and to be brought back: some 50 ms, if its
#: host boots it.
A_LIFE = sp.ms(100)
MANY = 100


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    card: sp.Card
    platform: sp.Platform
    #: 🧵 The card as it is placed on its board.
    placed: object
    #: What the steps put here says that they are about to wait.
    waiting: list

    def inject(self, address, *, corrected=False):
        """Have the card's memory go wrong at `address`, now."""
        self.placed.memory_errors.inject(address, corrected=corrected)

    def kill(self):
        """Have the card's memory go wrong where its firmware keeps its own
        notes, and give the card time to say so."""
        self.inject(THE_FIRMWARES)
        yield sp.wait(LONG_ENOUGH)

    def where_the_last_run_was(self):
        """An address in the memory of the program that the card ran last:
        that of its steps, which are in its image."""
        steps = self.platform.peek32(
            ENGINE_BASE + tensor_engine.LIST_ADDRESS,
            via=self.placed.cpu.socket,
        )
        return steps - MEMORY_BASE


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST, ZEPHYR, ZEPHYR_FROM_HOST])
def programs(request, firmware):
    """What a card that reports its errors runs, and where from."""
    # Some of the steps reset the card.
    return programs_of(request.param, firmware, from_rom=True)


#: For a test whose card's CPU plays a script of its own, which takes a card
#: without a real CPU.
with_a_script = pytest.mark.parametrize(
    "programs", [STAND_IN, STAND_IN_FROM_HOST], indirect=True
)


@pytest.fixture
def on_a_card(programs):
    """Runs `steps(rig)`, the host's, to their end, on a card that is up.
    Returns what they return.

    `meanwhile(rig)` is done once the steps have said that they are about to
    wait, and have had time to. The steps have `patience`, simulated time, to
    get to their end. The card's CPU plays `firmware`, or what the kind of
    card has.
    """

    def run(
        steps,
        *,
        meanwhile=None,
        firmware=None,
        errors=True,
        memory_size=RAM_SIZE,
        patience=PATIENCE,
    ):
        returned, rigs, waiting = [], [], []
        images = programs.images()

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=memory_size
            )
            rigs.append(Rig(card, board.platform, board.card, waiting))
            returned.append((yield from steps(rigs[0])))

        board = accelerator(
            host=host,
            firmware=firmware or programs.script,
            boot=programs.boot,
            channels=2,
            errors=errors,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        if meanwhile is not None:
            board.platform.run_until(lambda: bool(waiting), timeout=sp.ms(100))
            board.platform.run(LONG_ENOUGH)
            assert not returned, "The host's script did not wait."
            meanwhile(rigs[0])
        board.platform.run_until(lambda: bool(returned), timeout=patience)
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def failure_of(steps, error):
    """Do `steps`, which are to raise `error`. Returns what was raised."""
    with pytest.raises(error) as failure:
        yield from steps
    return failure.value


def have_an_error_seen(rig):
    """Have the card's memory correct an error, and the runtime see it.
    Returns the card's errors by then."""
    rig.inject(NOBODYS, corrected=True)
    yield sp.wait(LONG_ENOUGH)
    return (yield from rig.card.errors())


def itself(card):
    """Steps that give the card itself, for its own user."""
    yield from ()
    return card


def one_more_than(user, number):
    """Have `user`, a card's or a channel's, load a program and run it."""
    handle = yield from user.load(adding(1))
    return (yield from user.run(handle, a_float(number), FLOAT))


def start_a_run_that_never_ends(user):
    """Load a program that waits for nobody, and start it. Its run is under
    way when these steps end."""
    handle = yield from user.load(waiting_for_nobody())
    job = yield from user.execute(handle, bytes(16), 16)
    yield sp.wait(LONG_ENOUGH)
    return job


def dying_as_it_starts(*, times=None):
    """🎭 A script for a card's CPU: the stand-in's, that gives up, for reason
    7, whenever its host has enabled it: `times` over, or always.

    `starts` has an entry for each time the card has started."""
    starts = []

    def script():
        starts.append(True)
        yield from scripted_firmware().script()

    def give_up(operation, answer):
        if operation == saying_it_is_ready and (
            times is None or len(starts) <= times
        ):
            yield sp.write32(
                FRONTEND_BASE + accelerator_frontend.ERROR_WHERE, 7
            )
            yield sp.write32(
                FRONTEND_BASE + accelerator_frontend.REPORT,
                FIRMWARE << accelerator_frontend.REPORT_SOURCE_SHIFT
                | FATAL << accelerator_frontend.REPORT_SEVERITY_SHIFT,
            )
            yield sp.write32(
                FRONTEND_BASE + accelerator_frontend.EVENTS_LOST, 1
            )
        return answer

    saying_it_is_ready = sp.write32(
        FRONTEND_BASE + accelerator_frontend.CONTROL,
        accelerator_frontend.CONTROL_READY,
    )
    dying = with_a_say(script, give_up)
    dying.starts = starts
    return dying


def from_before_errors():
    """🎭 A script for a card's CPU: the stand-in's, that knows nothing of
    errors, though its card does."""

    def say(operation, answer):
        yield from ()
        if operation == sp.read32(FRONTEND_BASE + accelerator_frontend.CONTROL):
            return answer & ~accelerator_frontend.CONTROL_ERRORS
        return answer

    return with_a_say(scripted_firmware().script, say)


def slow_to_hear_of_its_ring():
    """🎭 A script for a card's CPU: the stand-in's, that takes 200 µs to say
    that it has heard of the event ring."""

    def say(operation, answer):
        if operation == sp.write32(
            FRONTEND_BASE + accelerator_frontend.EVENT_STATUS,
            accelerator_frontend.EVENT_STATUS_ENABLED,
        ):
            yield sp.wait(sp.us(200))
        return answer

    return with_a_say(scripted_firmware().script, say)


def that_starts_again(once):
    """🎭 A script for a card's CPU: the stand-in's, that starts again by itself
    `once` there is something in that list, which it takes out."""

    def script():
        while True:
            steps, answer = scripted_firmware().script(), None
            while not once:
                answer = yield steps.send(answer)
            once.clear()

    return script


def slow_to_write_its_records():
    """🎭 A script for a card's CPU: the stand-in's, that takes 20 µs from
    counting an error to writing the record of it."""

    def say(operation, answer):
        if operation.kind == "write32" and operation.operands[0] == (
            FRONTEND_BASE + accelerator_frontend.REPORT
        ):
            yield sp.wait(sp.us(20))
        return answer

    return with_a_say(scripted_firmware().script, say)


def that_stops(once):
    """🎭 A script for a card's CPU: the stand-in's, that does nothing more
    `once` there is something in that list, and says nothing of it."""

    def say(operation, answer):
        while once:
            yield sp.wait(sp.s(1))
        yield from ()
        return answer

    return with_a_say(scripted_firmware().script, say)


@pytest.mark.platform
class TestWhenAHostAsksForItsCardsErrors:
    def test_there_are_none_while_all_goes_well(self, on_a_card):
        def steps(rig):
            yield from one_more_than(rig.card, 1)
            return (yield from rig.card.errors())

        errors = on_a_card(steps)

        assert errors == sp.CardErrors(
            counts=sp.ErrorCounts(),
            totals=sp.ErrorCounts(),
            events_lost=0,
            records=(),
        )

    def test_each_is_counted_by_its_source_and_severity_and_has_its_record(
        self, on_a_card
    ):
        program = sp.Program()
        x = program.input(FLOAT)
        program.step(NO_SUCH_OPERATION, [x], x)
        program.output(x)

        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            rig.inject(NOBODYS + 4, corrected=False)
            channel = yield from rig.card.open_channel()
            handle = yield from channel.load(program.image())
            job = yield from channel.execute(handle, a_float(1), FLOAT)
            yield from failure_of(channel.wait(job), sp.AcceleratorError)
            return (yield from rig.card.errors()), job.id

        errors, request = on_a_card(steps)

        assert errors.counts.memory == (1, 1, 0)
        assert errors.counts.engine == (0, 1, 0)
        assert errors.counts.total == 3
        assert errors.totals == errors.counts
        assert [record.event for record in errors.records] == [
            Event(1, MEMORY, CORRECTED, where=NOBODYS),
            Event(2, MEMORY, CONTAINED, where=NOBODYS + 4),
            Event(
                3,
                ENGINE,
                CONTAINED,
                where=0,
                channel=1,
                request=request,
                engine=0,
            ),
        ]

    def test_every_record_is_read_however_often_the_ring_goes_round(
        self, on_a_card
    ):
        count = 2 * RING_HOLDS

        def steps(rig):
            for _ in range(count):
                rig.inject(NOBODYS, corrected=True)
                yield sp.wait(ONE_RECORDS_TIME)
                errors = yield from rig.card.errors()
            return errors

        errors = on_a_card(steps)

        assert [
            (record.event.sequence, record.missed) for record in errors.records
        ] == [(number, 0) for number in range(1, count + 1)]

    def test_those_with_no_record_are_a_number_and_a_gap(self, on_a_card):
        too_many = 9

        def steps(rig):
            for _ in range(RING_HOLDS + too_many):
                rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.card.errors()
            rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            return (yield from rig.card.errors())

        errors = on_a_card(steps)

        assert errors.events_lost == too_many
        assert errors.counts.memory.corrected == RING_HOLDS + too_many + 1
        *before, after = errors.records
        assert [record.missed for record in before] == [0] * RING_HOLDS
        assert after.missed == too_many

    @with_a_script
    def test_one_whose_record_was_on_its_way_at_the_last_look_is_there_later(
        self, on_a_card
    ):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            while not (
                yield sp.read32(
                    card_registers(0) + accelerator_rings.ERROR_SEQUENCE
                )
            ):
                yield sp.wait(sp.us(1))
            before = yield from rig.card.errors()
            yield sp.wait(LONG_ENOUGH)
            return before, (yield from rig.card.errors())

        before, after = on_a_card(steps, firmware=slow_to_write_its_records())

        assert (before.counts.total, before.records) == (1, ())
        assert len(after.records) == 1

    @with_a_script
    def test_the_card_writes_records_from_when_it_is_up(self, on_a_card):
        def steps(rig):
            status = yield sp.read32(
                card_registers(0) + accelerator_rings.EVENT_STATUS
            )
            return status & accelerator_rings.EVENT_STATUS_READY

        assert on_a_card(steps, firmware=slow_to_hear_of_its_ring())

    def test_the_last_records_are_read_as_the_card_is_closed(self, on_a_card):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.card.close()
            return (yield from rig.card.errors())

        [record] = on_a_card(steps).records

        assert record.event == Event(1, MEMORY, CORRECTED, where=NOBODYS)


@pytest.mark.platform
class TestWhenACardIsReset:
    def test_its_counts_start_again_and_the_drivers_totals_go_on(
        self, on_a_card
    ):
        def steps(rig):
            for _ in range(2):
                rig.inject(NOBODYS, corrected=True)
                yield sp.wait(LONG_ENOUGH)
                yield from rig.card.reset()
            rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            return (yield from rig.card.errors())

        errors = on_a_card(steps)

        assert errors.counts.memory.corrected == 1
        assert errors.totals.memory.corrected == 3
        assert [
            (record.event.sequence, record.missed) for record in errors.records
        ] == [(1, 0)] * 3

    def test_by_somebody_else_what_had_been_seen_stays_in_the_totals(
        self, on_a_card
    ):
        def steps(rig):
            yield from have_an_error_seen(rig)
            yield from reset_through_its_register(card_registers(0))
            yield from rig.card.recover()
            return (yield from have_an_error_seen(rig))

        errors = on_a_card(steps)

        assert errors.counts.memory.corrected == 1
        assert errors.totals.memory.corrected == 2

    def test_by_somebody_else_what_it_saw_as_it_looked_for_a_reset_stays_too(
        self, on_a_card
    ):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            # The runtime looks at the card, and nobody asks for its errors.
            yield from rig.card.was_reset()
            yield from reset_through_its_register(card_registers(0))
            yield from rig.card.recover()
            return (yield from rig.card.errors())

        errors = on_a_card(steps)

        assert errors.counts.memory.corrected == 0
        assert errors.totals.memory.corrected == 1

    # Only a card that boots itself is up again, and can report an error,
    # before the runtime has seen to it.
    @pytest.mark.parametrize("programs", [STAND_IN], indirect=True)
    def test_by_somebody_else_that_is_so_though_it_had_as_many_errors_since(
        self, on_a_card
    ):
        def steps(rig):
            yield from have_an_error_seen(rig)
            yield from reset_through_its_register(card_registers(0))
            rig.inject(NOBODYS, corrected=True)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.card.recover()
            return (yield from rig.card.errors())

        errors = on_a_card(steps)

        assert errors.counts.memory.corrected == 1
        assert errors.totals.memory.corrected == 2


@pytest.mark.platform
class TestWhenTheHostBootsACardWhoseCpuStartedAgainByItself:
    @pytest.mark.parametrize("programs", [STAND_IN_FROM_HOST], indirect=True)
    def test_the_totals_have_what_the_boots_reset_wiped(self, on_a_card):
        restarts = []

        def steps(rig):
            yield from have_an_error_seen(rig)
            restarts.append(True)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.card.recover()
            return (yield from rig.card.errors())

        errors = on_a_card(steps, firmware=that_starts_again(restarts))

        assert errors.counts.total == 0
        assert errors.totals.memory.corrected == 1

    @pytest.mark.parametrize("programs", [STAND_IN_FROM_HOST], indirect=True)
    def test_so_do_those_of_a_runtime_that_meets_the_card_only_then(
        self, on_a_card, programs
    ):
        restarts = []

        def steps(rig):
            yield from have_an_error_seen(rig)
            yield from rig.card.close()
            restarts.append(True)
            yield sp.wait(LONG_ENOUGH)
            card = yield from bring_up_the_card(images=programs.images())
            return (yield from card.errors())

        errors = on_a_card(steps, firmware=that_starts_again(restarts))

        assert errors.counts.total == 0
        assert errors.totals.memory.corrected == 1


@pytest.mark.platform
class TestWhenAProgramsMemoryGoesBad:
    def test_its_user_is_told_to_load_it_again_and_that_mends_it(
        self, on_a_card
    ):
        def steps(rig):
            channel = yield from rig.card.open_channel()
            handle = yield from channel.load(adding(1))
            yield from channel.run(handle, a_float(1), FLOAT)
            rig.inject(rig.where_the_last_run_was())
            error = yield from failure_of(
                channel.run(handle, a_float(1), FLOAT), sp.CardMemoryError
            )
            yield from channel.unload(handle)
            return error, (yield from one_more_than(channel, 1))

        error, answer = on_a_card(steps)

        assert "Load the program again" in str(error)
        assert answer == a_float(2)


@pytest.mark.platform
class TestWhenACardDies:
    def test_a_run_under_way_ends_with_what_the_card_died_of(self, on_a_card):
        def steps(rig):
            job = yield from start_a_run_that_never_ends(rig.card)
            yield from rig.kill()
            return (yield from failure_of(rig.card.wait(job), sp.CardWasReset))

        error = on_a_card(steps)

        assert error.death == ITS_DEATH
        assert "died (MEMORY, at 0x10)" in str(error)

    def test_its_interrupt_wakes_whoever_waits_for_a_run(self, on_a_card):
        def steps(rig):
            job = yield from start_a_run_that_never_ends(rig.card)
            rig.waiting.append("for the run")
            yield from failure_of(rig.card.wait(job), sp.CardWasReset)
            return rig.platform.time

        died_at = []

        def kill(rig):
            died_at.append(rig.platform.time)
            rig.inject(THE_FIRMWARES)

        # And not the runtime's looking again after a while.
        assert SOON < LOOK_AGAIN
        assert on_a_card(steps, meanwhile=kill) - died_at[0] < SOON

    def test_a_request_that_waits_for_its_answer_ends_so_too(self, on_a_card):
        def steps(rig):
            channel = yield from rig.card.open_channel()
            yield from start_a_run_that_never_ends(channel)
            rig.waiting.append("for the card to finish that run")
            return (yield from failure_of(channel.identify(), sp.CardWasReset))

        error = on_a_card(
            steps, meanwhile=lambda rig: rig.inject(THE_FIRMWARES)
        )

        assert error.death == ITS_DEATH

    @pytest.mark.parametrize("user", [itself, sp.Card.open_channel])
    def test_a_request_that_waits_for_room_in_the_ring_does_too(
        self, on_a_card, user
    ):
        def steps(rig):
            sender = yield from user(rig.card)
            job = yield from start_a_run_that_never_ends(sender)
            rig.waiting.append("for room, before long")

            def more_than_the_ring_holds():
                for _ in range(20):
                    yield from sender.abort(job._replace(id=0))
                    yield from sender.start_load(adding(1))

            return (
                yield from failure_of(
                    more_than_the_ring_holds(), sp.CardWasReset
                )
            )

        error = on_a_card(
            steps, meanwhile=lambda rig: rig.inject(THE_FIRMWARES)
        )

        assert error.death == ITS_DEATH

    def test_each_of_its_users_is_told_and_can_have_another_channel(
        self, on_a_card
    ):
        def steps(rig):
            spam = yield from rig.card.open_channel()
            eggs = yield from rig.card.open_channel()
            job = yield from start_a_run_that_never_ends(spam)
            yield from rig.kill()
            errors = (
                (yield from failure_of(spam.wait(job), sp.ChannelLost)),
                (yield from failure_of(eggs.identify(), sp.ChannelLost)),
            )
            again = yield from rig.card.open_channel()
            # Those that were lost still say of what.
            later = yield from failure_of(eggs.identify(), sp.ChannelLost)
            return (*errors, later), (yield from one_more_than(again, 1))

        errors, answer = on_a_card(steps)

        for error in errors:
            assert error.death == ITS_DEATH
            assert "died (MEMORY, at 0x10)" in str(error)
        assert answer == a_float(2)

    def test_the_runtime_brings_it_back_and_its_programs_are_gone(
        self, on_a_card
    ):
        def steps(rig):
            handle = yield from rig.card.load(adding(1))
            yield from rig.kill()
            yield from failure_of(
                rig.card.run(handle, a_float(1), FLOAT), sp.StaleHandle
            )
            return (yield from one_more_than(rig.card, 1))

        assert on_a_card(steps) == a_float(2)

    def test_what_it_died_of_is_in_its_records_and_the_totals(self, on_a_card):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            yield from rig.kill()
            before = yield from rig.card.errors()
            yield from rig.card.recover()
            return before, (yield from rig.card.errors())

        before, after = on_a_card(steps)

        # Asking resets nothing: a dead card can be looked at.
        assert before.counts.memory == (1, 0, 1)
        assert after.counts.total == 0
        assert after.totals.memory == (1, 0, 1)
        assert [record.event for record in after.records] == [
            Event(1, MEMORY, CORRECTED, where=NOBODYS),
            Event(2, MEMORY, FATAL, where=THE_FIRMWARES),
        ]

    @with_a_script
    def test_the_record_is_read_though_it_comes_after_the_news(self, on_a_card):
        def steps(rig):
            rig.inject(THE_FIRMWARES)
            # Seen as soon as can be.
            while (
                yield sp.read32(card_registers(0) + accelerator_rings.FATAL)
            ) == accelerator_rings.FATAL_NONE:
                yield sp.wait(sp.us(1))
            yield from rig.card.recover()
            return (yield from rig.card.errors())

        [record] = on_a_card(
            steps, firmware=slow_to_write_its_records()
        ).records

        assert record.event.severity == FATAL

    def test_a_load_sent_before_is_lost_though_the_card_is_up_again(
        self, on_a_card
    ):
        def steps(rig):
            channel = yield from rig.card.open_channel()
            yield from start_a_run_that_never_ends(channel)
            loading = yield from rig.card.start_load(adding(1))
            yield from rig.kill()
            yield from rig.card.recover()
            yield from rig.card.reset()
            return (
                yield from failure_of(
                    rig.card.finish_load(loading), sp.CardWasReset
                )
            )

        assert on_a_card(steps).death == ITS_DEATH

    @pytest.mark.parametrize("closes", ["the card", "a channel"])
    def test_closing_it_does_not_wait_for_it_to_let_go(self, on_a_card, closes):
        def steps(rig):
            channel = yield from rig.card.open_channel()
            yield from rig.kill()
            started = rig.platform.time
            yield from (rig.card if closes == "the card" else channel).close()
            return rig.platform.time - started

        assert on_a_card(steps) < SOON

    def test_a_run_lost_to_a_reset_after_that_is_not_lost_to_it(
        self, on_a_card
    ):
        def steps(rig):
            yield from rig.kill()
            yield from rig.card.recover()
            job = yield from start_a_run_that_never_ends(rig.card)
            yield from reset_through_its_register(card_registers(0))
            return (yield from failure_of(rig.card.wait(job), sp.CardWasReset))

        error = on_a_card(steps)

        assert error.death is None
        assert "was reset" in str(error)

    def test_a_run_is_lost_to_that_though_its_user_resets_the_card_first(
        self, on_a_card
    ):
        def steps(rig):
            job = yield from start_a_run_that_never_ends(rig.card)
            yield from rig.kill()
            yield from rig.card.reset()
            return (yield from failure_of(rig.card.wait(job), sp.CardWasReset))

        assert on_a_card(steps).death == ITS_DEATH

    # Not on a card that starts from its flash: a ROM that copies the firmware
    # out of it so often takes half a minute.
    @pytest.mark.parametrize(
        "programs",
        [STAND_IN, STAND_IN_FROM_HOST, ZEPHYR_FROM_HOST],
        indirect=True,
    )
    def test_what_it_never_answered_leaves_the_hosts_memory_free(
        self, on_a_card
    ):
        def steps(rig):
            for _ in range(MANY):
                handle = yield from rig.card.load(adding(1))
                job = yield from rig.card.execute(handle, bytes(FLOAT), FLOAT)
                yield from rig.kill()
                yield from failure_of(rig.card.wait(job), sp.CardWasReset)
            return (yield from one_more_than(rig.card, 1))

        answer = on_a_card(
            steps, memory_size=LITTLE_MEMORY, patience=MANY * A_LIFE
        )

        assert answer == a_float(2)


@pytest.mark.platform
class TestWhenACardDiesAgainAtOnce:
    @with_a_script
    def test_the_runtime_stops_after_a_few_tries_and_says_so(self, on_a_card):
        firmware = dying_as_it_starts()

        with pytest.raises(sp.CardKeepsDying) as failure:
            on_a_card(lambda rig: None, firmware=firmware)

        assert failure.value.death == (accelerator_rings.FATAL_FIRMWARE, 7)
        assert "3 times" in str(failure.value)
        # Once for each, or twice: the last reset starts it too, and nobody
        # enables it then.
        assert len(firmware.starts) <= 4

    @with_a_script
    def test_one_that_comes_up_in_the_end_is_up(self, on_a_card):
        def steps(rig):
            return (yield from one_more_than(rig.card, 1))

        answer = on_a_card(steps, firmware=dying_as_it_starts(times=2))

        assert answer == a_float(2)

    def test_it_is_left_be_until_it_is_asked_to_reset(self, on_a_card):
        def steps(rig):
            for _ in range(IT_TRIES - 1):
                yield from rig.kill()
                yield from rig.card.recover()
            yield from rig.kill()
            refusal = yield from failure_of(
                rig.card.recover(), sp.CardKeepsDying
            )
            again = yield from failure_of(
                rig.card.identify(), sp.CardKeepsDying
            )
            yield from rig.card.reset()
            return refusal, again, (yield from one_more_than(rig.card, 1))

        refusal, again, answer = on_a_card(steps)

        assert refusal.death == again.death == ITS_DEATH
        assert answer == a_float(2)

    def test_it_is_not_at_once_if_it_answered_in_between(self, on_a_card):
        def steps(rig):
            for _ in range(MORE_THAN_IT_TRIES):
                yield from rig.kill()
                answer = yield from one_more_than(rig.card, 1)
            return answer

        answer = on_a_card(steps, patience=MORE_THAN_IT_TRIES * A_LIFE)

        assert answer == a_float(2)


@pytest.mark.platform
class TestWhenACardThatItsFabricsManagerBootsKeepsDying:
    @pytest.mark.parametrize("programs", [STAND_IN_FROM_HOST], indirect=True)
    def test_it_is_one_that_did_not_boot_like_any_other(self, on_a_card):
        def steps(rig):
            for _ in range(IT_TRIES):
                yield from rig.kill()
                [event] = yield from boot_those_that_wait({5: rig.card})
            return event

        event = on_a_card(steps)

        assert isinstance(event, CardDidNotBoot)
        assert event.error.death.source == accelerator_rings.FATAL_MEMORY


@pytest.mark.platform
class TestWhenACardsFirmwareIsFromBeforeThereWereErrors:
    @with_a_script
    def test_the_card_is_as_good_without(self, on_a_card):
        def steps(rig):
            rig.inject(NOBODYS, corrected=True)
            answer = yield from one_more_than(rig.card, 1)
            errors = yield from rig.card.errors()
            yield from rig.card.close()
            return answer, errors.records

        assert on_a_card(steps, firmware=from_before_errors()) == (
            a_float(2),
            (),
        )


class TestWhenACardNeverLetsGoOfItsEventRing:
    @pytest.mark.platform
    @with_a_script
    def test_closing_it_says_that_its_memory_is_not_free(self, on_a_card):
        """The runtime waits for a second."""
        stops = []

        def steps(rig):
            stops.append(True)
            return (yield from failure_of(rig.card.close(), TimeoutError))

        error = on_a_card(steps, firmware=that_stops(stops), patience=sp.s(2))

        assert "event ring" in str(error)


class TestWhenACardDoesNotReportItsErrors:
    @pytest.mark.platform
    def test_the_host_that_asks_is_told_how_to_have_one_that_does(
        self, on_a_card
    ):
        def steps(rig):
            return (yield from failure_of(rig.card.errors(), sp.NoErrorReports))

        assert "errors=True" in str(on_a_card(steps, errors=False))

    def test_none_of_the_registers_about_them_is_touched(self):
        registers = 0x4000_0000
        driver = PcieCardDriver(
            registers=registers,
            memory=0x8000_0000,
            memory_size=0x1_0000,
            interrupt=sp.MsiHost(receiver=0x0200_0000).wait,
        )
        reached = set()

        def bus(operation):
            """A card enabled and ready, which has no other news."""
            register = operation.operands[0] - registers
            reached.add(register)
            return {
                accelerator_rings.CONTROL: accelerator_rings.CONTROL_ENABLE,
                accelerator_rings.STATUS: accelerator_rings.STATUS_READY,
            }.get(register, 0)

        def steps():
            yield from driver.enable()
            yield from driver.enabled()
            yield from driver.poll()
            yield from driver.reset()
            yield from driver.close()

        play(steps(), bus)

        errors_end = accelerator_rings.ERRORS + (
            accelerator_rings.ERRORS_COUNT * accelerator_rings.ERRORS_STRIDE
        )
        assert not reached & set(
            range(accelerator_rings.EVENT_CONTROL, errors_end)
        )


class CardOfRegisters:
    """🎭 A card as an `ErrorReader` sees it, with no simulator: `registers`,
    by their offset, and the `records` in its event ring.

    `then` has what its registers say once `EVENT_HEAD` has been written.
    `heads` has what was written there. The driver `has_room` for a crash dump
    behind the ring, or not."""

    RING = 0x9000_0000

    def __init__(self, registers, *, records=(), then=None, has_room=False):
        self.registers = registers
        self.reader = ErrorReader(
            registers=0, ring=self.RING, has_room=has_room
        )
        self.heads = []
        self._records = records
        self._then = then or {}

    def play(self, steps):
        """Plays `steps`. Returns what they return."""
        return play(steps, self.answer)

    def play_until(self, is_the_one, steps):
        """Plays `steps` up to the operation that `is_the_one`, which is
        returned, and not done."""
        operation = next(steps)
        while not is_the_one(operation):
            operation = steps.send(self.answer(operation))
        return operation

    def answer(self, operation):
        kind, at = operation.kind, operation.operands[0]
        if kind == "read" and at == self.RING + RING_SIZE:
            return bytes(operation.operands[1])
        if kind == "read":
            slot = (at - self.RING) // accelerator_event.SIZE
            return self._records[slot].to_bytes()
        if kind == "read32":
            return self.registers.get(at, 0)
        if kind == "write32":
            self._write(at, operation.operands[1])
        return None

    def _write(self, at, value):
        dead = self.registers.get(accelerator_rings.FATAL)
        if at == accelerator_rings.EVENT_CONTROL and dead:
            return
        self.registers[at] = value
        if at == accelerator_rings.EVENT_HEAD:
            self.heads.append(value)
            self.registers |= self._then


def corrected_ones(count):
    """The records of a card's first `count` errors, which it corrected."""
    return [
        Event(number + 1, MEMORY, CORRECTED, where=NOBODYS)
        for number in range(count)
    ]


class TestWhenADriverReadsACardsRecords:
    def test_what_came_just_as_it_acknowledged_the_others_is_found_too(self):
        """💡 It has no interrupt of its own."""
        records = corrected_ones(2)
        card = CardOfRegisters(
            {
                accelerator_rings.ERROR_SEQUENCE: 2,
                accelerator_rings.EVENT_TAIL: 1,
            },
            records=records,
            then={accelerator_rings.EVENT_TAIL: 2},
        )

        card.play(card.reader.enable())
        errors = card.play(card.reader.errors())

        assert [record.event for record in errors.records] == records

    def test_a_card_that_died_without_one_is_acknowledged_all_the_same(self):
        card = CardOfRegisters({})
        card.play(card.reader.enable())
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 1,
            accelerator_rings.EVENTS_LOST: 1,
            accelerator_rings.FATAL: accelerator_rings.FATAL_FIRMWARE,
        }

        death = card.play(card.reader.look())

        assert death == sp.CardDeath(accelerator_rings.FATAL_FIRMWARE, where=0)
        assert card.heads == [0]

    def test_as_many_after_a_reset_as_before_it_are_read_too(self):
        [record] = corrected_ones(1)
        one_error = {
            accelerator_rings.ERROR_SEQUENCE: 1,
            accelerator_rings.EVENT_TAIL: 1,
        }
        card = CardOfRegisters(dict(one_error), records=[record])

        card.play(card.reader.enable())
        card.play(card.reader.look())
        card.play(card.reader.keep_what_a_reset_wipes())
        card.registers = {}
        card.play(card.reader.enable())
        card.registers |= one_error
        errors = card.play(card.reader.errors())

        assert [each.event for each in errors.records] == [record, record]

    def test_a_card_that_died_before_its_ring_was_enabled_counts_once(self):
        corrected = (
            accelerator_rings.ERRORS + accelerator_rings.ERRORS_CORRECTED
        )
        card = CardOfRegisters(
            {
                accelerator_rings.ERROR_SEQUENCE: 1,
                accelerator_rings.EVENTS_LOST: 1,
                corrected: 1,
            }
        )
        card.play(card.reader.look())
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 2,
            accelerator_rings.EVENTS_LOST: 2,
            accelerator_rings.FATAL: accelerator_rings.FATAL_MEMORY,
        }

        card.play(card.reader.enable())
        errors = card.play(card.reader.errors())

        assert errors.totals.memory.corrected == 1

    def test_one_that_is_put_aside_while_another_reads_more_reads_no_more(self):
        """💡 It knows of one record, and by the time it goes on two are
        read."""
        card = CardOfRegisters({}, records=corrected_ones(2))
        card.play(card.reader.enable())
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 1,
            accelerator_rings.EVENT_TAIL: 1,
        }
        put_aside = card.reader.look()
        operation = card.play_until(is_a_look_whether_the_ring_is_on, put_aside)
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 2,
            accelerator_rings.EVENT_TAIL: 2,
        }

        card.play(card.reader.look())
        card.play(going_on(put_aside, operation))
        errors = card.play(card.reader.errors())

        assert [record.event.sequence for record in errors.records] == [1, 2]


class TestWhenTwoReadTheRecordOfASensorAtOnce:
    def test_there_is_one_record_of_it(self):
        """💡 One is put aside as it reads the limit that the sensor is past."""
        page = 0x1000
        limit = (
            page
            + accelerator_telemetry.SENSOR
            + accelerator_telemetry.SENSOR_WARNING
        )
        record = Event(1, SENSOR, CORRECTED, where=0, reading=70_000)
        card = CardOfRegisters(
            {accelerator_rings.TELEMETRY: page, limit: 70_000},
            records=[record],
        )
        card.play(card.reader.enable())
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 1,
            accelerator_rings.EVENT_TAIL: 1,
        }
        put_aside = card.reader.look()
        operation = card.play_until(
            lambda each: each == sp.read32(limit), put_aside
        )

        card.play(card.reader.look())
        card.play(going_on(put_aside, operation))
        errors = card.play(card.reader.errors())

        assert errors.records == (sp.ErrorRecord(record, limit=70_000),)


class TestWhenARecordNamesASensorThatNoCardHas:
    @pytest.mark.parametrize("number", [8, accelerator_event.WHERE_UNKNOWN])
    def test_nothing_is_read_where_its_limits_would_be(self, number):
        """💡 That is somebody else's registers."""
        page = 0x1000
        record = Event(1, SENSOR, CORRECTED, where=number, reading=90_000)
        card = CardOfRegisters(
            {accelerator_rings.TELEMETRY: page}, records=[record]
        )
        card.play(card.reader.enable())
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 1,
            accelerator_rings.EVENT_TAIL: 1,
        }
        reached = []

        def bus(operation):
            reached.append(operation.operands[0])
            return card.answer(operation)

        errors = play(card.reader.errors(), bus)

        assert errors.records == (sp.ErrorRecord(record),)
        in_its_bar = range(page + accelerator_telemetry.SIZE)
        its_ring = range(card.RING, card.RING + RING_SIZE)
        assert all(at in in_its_bar or at in its_ring for at in reached)


class TestWhenARecordSaysHowLongItsCrashDumpIs:
    TOO_LONG = ROOM_SIZE + 1

    def test_no_more_than_the_room_for_it_is_read(self):
        card = self.a_card_with_a_record(has_room=True)

        card.play(card.reader.give_room())
        card.play(card.reader.look())

        assert [len(dump) for dump in card.reader.crash_dumps] == [ROOM_SIZE]

    @pytest.mark.parametrize(
        "has_room",
        [
            pytest.param(True, id="it is the host's still"),
            pytest.param(False, id="there is none"),
        ],
    )
    def test_nothing_is_read_if_the_card_was_given_no_room(self, has_room):
        card = self.a_card_with_a_record(has_room=has_room)

        card.play(card.reader.look())

        assert not card.reader.crash_dumps

    def test_two_that_look_at_once_have_it_once(self):
        """💡 The steps of two users, say, of which one is put aside in the
        middle of a look."""
        card = self.a_card_with_a_record(has_room=True)
        card.play(card.reader.give_room())
        put_aside = card.reader.look()
        operation = card.play_until(is_a_read_of_the_room, put_aside)

        card.play(card.reader.look())
        there_already = len(card.reader.crash_dumps)
        card.play(going_on(put_aside, operation))
        errors = card.play(card.reader.errors())

        assert there_already == len(card.reader.crash_dumps) == 1
        assert len(errors.records) == 1

    def test_a_ring_that_a_reset_switched_off_is_not_switched_on(self):
        """💡 The steps that give the room are put aside once they have seen
        that the ring is on, and other steps reset the card meanwhile. On
        again, the ring would be wherever the card last had it."""
        card = self.a_card_with_a_record(has_room=True)
        giving = card.reader.give_room()
        operation = card.play_until(is_a_look_whether_the_ring_is_on, giving)
        it_was_on = card.answer(operation)

        card.play(card.reader.keep_what_a_reset_wipes())
        card.registers.clear()
        card.play(going_on(giving, operation, answer=it_was_on))

        control = card.registers.get(accelerator_rings.EVENT_CONTROL, 0)
        assert not control & accelerator_rings.EVENT_CONTROL_ENABLE

    def a_card_with_a_record(self, *, has_room):
        """A card whose ring is enabled, with the record of a crash in it."""
        card = CardOfRegisters(
            {}, records=[a_crash(dump=self.TOO_LONG)], has_room=has_room
        )
        card.play(card.reader.enable())
        card.registers |= {
            accelerator_rings.ERROR_SEQUENCE: 1,
            accelerator_rings.EVENT_TAIL: 1,
        }
        return card


def is_a_read_of_the_room(operation):
    """Whether `operation` reads the room behind a `CardOfRegisters`' ring."""
    return operation.kind == "read" and operation.operands[0] == (
        CardOfRegisters.RING + RING_SIZE
    )


def is_a_look_whether_the_ring_is_on(operation):
    """Whether `operation` reads if a `CardOfRegisters`' ring is enabled."""
    return operation.kind == "read32" and operation.operands[0] == (
        accelerator_rings.EVENT_CONTROL
    )


def a_crash(**says):
    """The record of an engine's crash at step 2, or what it `says`."""
    return Event(
        **{
            "sequence": 7,
            "source": ENGINE,
            "severity": CONTAINED,
            "where": 2,
            "channel": 1,
            "request": 9,
            "engine": 0,
            "crash": accelerator_event.ENGINE_CRASH_HUNG,
            **says,
        }
    )


class TestWhatARecordSays:
    @pytest.mark.parametrize(
        ("record", "line"),
        [
            (
                sp.ErrorRecord(Event(1, MEMORY, CORRECTED, where=0x1234)),
                "error 1: MEMORY CORRECTED, at 0x1234",
            ),
            (
                sp.ErrorRecord(
                    Event(
                        9,
                        ENGINE,
                        CONTAINED,
                        where=2,
                        channel=1,
                        request=7,
                        engine=3,
                    ),
                    missed=4,
                ),
                "error 9: ENGINE CONTAINED, step 2, hit channel 1, failed "
                "request 7 on engine 3 (4 before it have no record)",
            ),
            (
                sp.ErrorRecord(Event(1, ENGINE, CONTAINED, where=2, engine=3)),
                "error 1: ENGINE CONTAINED, step 2 on engine 3",
            ),
            (
                sp.ErrorRecord(
                    Event(
                        2,
                        MEMORY,
                        FATAL,
                        where=accelerator_event.WHERE_UNKNOWN,
                    )
                ),
                "error 2: MEMORY FATAL, nobody knows where",
            ),
            (
                sp.ErrorRecord(
                    Event(
                        2,
                        SENSOR,
                        CONTAINED,
                        where=1,
                        channel=1,
                        request=7,
                        engine=0,
                        reading=100_000,
                    ),
                    limit=100_000,
                ),
                "error 2: SENSOR CONTAINED, engines at 100.0 C, its critical "
                "limit is 100.0 C, hit channel 1, failed request 7 on engine "
                "0",
            ),
            (
                sp.ErrorRecord(
                    Event(3, SENSOR, CORRECTED, where=3, reading=75_000)
                ),
                "error 3: SENSOR CORRECTED, card at 75.0 W",
            ),
            (
                sp.ErrorRecord(Event(4, SENSOR, CORRECTED, where=2)),
                "error 4: SENSOR CORRECTED, the memory's sensor does not answer",
            ),
            (
                # Its label is `card`, and the card itself is well.
                sp.ErrorRecord(Event(4, SENSOR, CORRECTED, where=3)),
                "error 4: SENSOR CORRECTED, the power meter does not answer",
            ),
            (
                sp.ErrorRecord(Event(4, SENSOR, CORRECTED, where=6)),
                "error 4: SENSOR CORRECTED, sensor 6 does not answer",
            ),
            (
                sp.ErrorRecord(
                    Event(5, SENSOR, CORRECTED, where=6, reading=-1_500)
                ),
                "error 5: SENSOR CORRECTED, sensor 6 at -1.5",
            ),
            (
                sp.ErrorRecord(
                    Event(
                        6,
                        SENSOR,
                        CORRECTED,
                        where=accelerator_event.WHERE_UNKNOWN,
                        reading=90_000,
                    )
                ),
                "error 6: SENSOR CORRECTED, nobody knows where",
            ),
            (
                sp.ErrorRecord(a_crash(dump=14528)),
                "error 7: ENGINE CONTAINED, engine 0 hung at step 2, hit "
                "channel 1, failed request 9; its dump has 14528 bytes",
            ),
            (
                sp.ErrorRecord(a_crash(dump=ROOM_SIZE + 1)),
                "error 7: ENGINE CONTAINED, engine 0 hung at step 2, hit "
                f"channel 1, failed request 9; its dump has {ROOM_SIZE + 1} "
                f"bytes, it says, and there is room for {ROOM_SIZE}",
            ),
            (
                sp.ErrorRecord(
                    a_crash(
                        where=accelerator_event.WHERE_UNKNOWN,
                        crash=accelerator_event.ENGINE_CRASH_NONSENSE,
                    )
                ),
                "error 7: ENGINE CONTAINED, engine 0 made no sense at a step "
                "it could not say, hit channel 1, failed request 9",
            ),
            (
                sp.ErrorRecord(
                    a_crash(
                        where=accelerator_event.WHERE_UNKNOWN,
                        crash=accelerator_event.ENGINE_CRASH_RETIRED,
                        channel=None,
                        request=0,
                    )
                ),
                "error 7: ENGINE CONTAINED, engine 0 did not come back from "
                "its reset, and is used no more",
            ),
        ],
    )
    def test_printed_it_is_a_line_for_a_log(self, record, line):
        assert str(record) == line


class TestWhatADeathSays:
    def test_of_a_card_whose_watchdog_bit_that_it_did(self):
        death = sp.CardDeath(accelerator_rings.FATAL_FIRMWARE, where=0)

        assert "watchdog" in str(death)

    def test_of_a_card_whose_firmware_gave_up_its_reason(self):
        death = sp.CardDeath(accelerator_rings.FATAL_FIRMWARE, where=7)

        assert str(death) == "FIRMWARE, its reason 7"
