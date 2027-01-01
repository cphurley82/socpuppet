"""What a card does when one of its engines crashes, and whom it tells.

One user's workload is stopped and its engine mended, and nobody else notices
(docs/models/card-crashes.md). What the card saves of a crash is another
suite's (test_accelerator_crash_dumps_contract.py), and the host in front of
both is in crashing_cards.py.

Every test runs with each kind of card whose firmware contains a crash
(card_kinds.py).
"""

import itertools
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import KINDS_THAT_CONTAIN_A_CRASH
from card_programs import FLOAT, adding, exporting, of_steps, waiting_for_a_word
from crashing_cards import (
    A_HANG,
    A_LOT_OF_STEPS,
    CRASHED,
    CRASHES_AT,
    FAILS_ONCE,
    LONG_ENOUGH,
    NO_SUCH_OPERATION,
    OK,
    SOON_AFTER,
    a_card_of,
    a_float,
    activated,
    adds_one,
    crashed,
    crashing,
    crashing_the_first_time,
    engine_of,
    load_a_big_one,
    until_it_crashes,
)
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import Event, Request
from socpuppet.regs import (
    accelerator_event,
    accelerator_request,
    accelerator_response,
)

pytestmark = pytest.mark.platform

MEMORY_ERROR = accelerator_response.STATUS_MEMORY_ERROR
BAD_HANDLE = accelerator_response.STATUS_BAD_HANDLE
NO_ENGINE = accelerator_response.STATUS_NO_ENGINE
NOT_STARTED = accelerator_response.DETAIL_NOT_STARTED
UNKNOWN_STEP = accelerator_response.DETAIL_UNKNOWN_STEP
ENGINE = accelerator_event.SOURCE_ENGINE
CONTAINED = accelerator_event.SEVERITY_CONTAINED
FATAL = accelerator_event.SEVERITY_FATAL
HUNG = accelerator_event.ENGINE_CRASH_HUNG
DEAF = accelerator_event.ENGINE_CRASH_DEAF
TRAPPED = accelerator_event.ENGINE_CRASH_TRAPPED
NONSENSE = accelerator_event.ENGINE_CRASH_NONSENSE
RETIRED = accelerator_event.ENGINE_CRASH_RETIRED
#: How much later than usual an answer may come of a workload beside one that
#: crashes: the firmware and the DMA engine are shared, so it may have to wait
#: for a piece of a dump, and for what else is done of a crash in one go.
SPAMS_SHARE = sp.us(100)
#: How each failure is told, and the step that the card says it was at.
REASONS = [
    pytest.param(sp.EngineFailure.HUNG, HUNG, CRASHES_AT, id="hung"),
    pytest.param(sp.EngineFailure.DEAF, DEAF, CRASHES_AT, id="deaf"),
    pytest.param(sp.EngineFailure.TRAPPED, TRAPPED, CRASHES_AT, id="trapped"),
    pytest.param(
        sp.EngineFailure.NONSENSE, NONSENSE, UNKNOWN_STEP, id="nonsense"
    ),
]


@pytest.fixture(params=KINDS_THAT_CONTAIN_A_CRASH)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card (`a_card_of`)."""
    return a_card_of(request.param, firmware)


class TestARunOnWhichItsEngineCrashes:
    @pytest.mark.parametrize(("failure", "reason", "step"), REASONS)
    def test_ends_saying_so_and_at_which_step(
        self, on_a_card, failure, reason, step
    ):
        def steps(rig):
            activation = yield from activated(rig.spam, crashing(failure))
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            return (yield from until_it_crashes(rig.spam, 3, failure))

        response = on_a_card(steps)

        assert (response.status, response.detail) == (CRASHED, step)

    @pytest.mark.parametrize(("failure", "reason", "step"), REASONS)
    def test_is_one_contained_error_whose_record_says_how_and_whose(
        self, on_a_card, failure, reason, step
    ):
        def steps(rig):
            activation = yield from crashed(rig.spam, failure)
            count = yield from rig.events.count(ENGINE, CONTAINED)
            records = yield from rig.events.take_records()
            return engine_of(activation), count, records

        engine, count, [record] = on_a_card(steps)

        assert count == 1
        assert record == Event(
            sequence=1,
            source=ENGINE,
            severity=CONTAINED,
            where=step,
            channel=1,
            request=3,
            engine=engine,
            crash=reason,
        )

    def test_has_no_output(self, on_a_card):
        def steps(rig):
            activation = yield from activated(rig.spam, crashing())
            yield sp.write(rig.spam.outputs.start, b"spam")
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield from rig.spam.next_response()
            return (yield from rig.spam.output(FLOAT))

        assert on_a_card(steps) == b"spam"

    def test_leaves_the_others_as_they_were(self, on_a_card):
        def steps(rig):
            waits = yield from activated(rig.eggs, waiting_for_a_word(1))
            yield from rig.eggs.start(waits.handle, a_float(0.5), id_=3)
            yield from crashed(rig.spam, sp.EngineFailure.HUNG)
            yield from rig.engines.let_go_on(engine_of(waits))
            response = yield from rig.eggs.next_response()
            output = yield from rig.eggs.output(FLOAT)
            return response, output

        response, output = on_a_card(steps)

        assert (response.id, response.status) == (3, OK)
        assert output == a_float(1.5)

    def test_ends_as_crashed_though_its_host_had_told_it_to_stop(
        self, on_a_card
    ):
        def steps(rig):
            hangs = crashing(sp.EngineFailure.HUNG)
            activation = yield from activated(rig.spam, hangs)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.spam.abort(3)
            return (yield from rig.spam.next_response())

        response = on_a_card(steps)

        assert (response.id, response.status) == (3, CRASHED)

    def test_ends_as_crashed_on_a_card_that_reports_no_errors_too(
        self, on_a_card
    ):
        def steps(rig):
            activation = yield from activated(rig.spam, crashing())
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            response = yield from rig.spam.next_response()
            again = yield from rig.spam.activate(activation.handle, id_=4)
            return response.status, again.status

        assert on_a_card(steps, errors=False) == (CRASHED, OK)


class TestAnEngineThatHangs:
    def test_has_crashed_after_100_ms_and_not_before(self, on_a_card):
        def steps(rig):
            hangs = crashing(sp.EngineFailure.HUNG)
            activation = yield from activated(rig.spam, hangs)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(A_HANG - LONG_ENOUGH)
            before = yield from rig.spam.take_responses()
            yield sp.wait(LONG_ENOUGH + SOON_AFTER)
            return before, (yield from rig.spam.take_responses())

        before, [after] = on_a_card(steps)

        assert before == []
        assert after.status == CRASHED

    def test_keeps_nobody_else_waiting_meanwhile(self, on_a_card):
        def steps(rig):
            adds = yield from activated(rig.eggs, adding(1))
            hangs = crashing(sp.EngineFailure.HUNG)
            activation = yield from activated(rig.spam, hangs)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            done = 0
            while not (crash := (yield from rig.spam.take_responses())):
                started = yield sp.now()
                assert (
                    yield from adds_one(rig.eggs, adds.handle, id_=3 + done)
                )
                assert (yield sp.now()) - started < LONG_ENOUGH
                done += 1
                yield sp.wait(sp.ms(10))
            return done, crash

        done, [response] = on_a_card(steps)

        # One each 10 ms of the hang, but for the time that each takes.
        assert done >= 9
        assert response.status == CRASHED


class TestARunThatIsNoCrash:
    def test_may_wait_for_far_longer_than_a_hang_is(self, on_a_card):
        def steps(rig):
            waits = yield from activated(rig.eggs, waiting_for_a_word(1))
            yield from rig.eggs.start(waits.handle, a_float(0.5), id_=3)
            yield sp.wait(sp.s(2))
            yield from rig.engines.let_go_on(engine_of(waits))
            return (yield from rig.eggs.next_response())

        assert on_a_card(steps).status == OK

    def test_may_be_under_way_while_the_firmware_is_held_up(self, on_a_card):
        def steps(rig):
            waits = yield from activated(rig.eggs, waiting_for_a_word(1))
            yield from rig.eggs.start(waits.handle, a_float(0.5), id_=3)
            yield sp.wait(10 * LONG_ENOUGH)
            started = yield sp.now()
            # The firmware goes through every step of a program it loads.
            image = of_steps(A_LOT_OF_STEPS)
            yield from load_a_big_one(rig.spam, image, id_=1)
            held_up_for = (yield sp.now()) - started
            yield sp.wait(SOON_AFTER)
            yield from rig.engines.let_go_on(engine_of(waits))
            return held_up_for, (yield from rig.eggs.next_response())

        held_up_for, response = on_a_card(steps, each_takes=sp.us(10))

        # ⚠️ Or it has shown nothing.
        assert held_up_for > A_HANG
        assert response.status == OK

    def test_ends_with_an_engine_fault_if_its_engine_refuses_a_step(
        self, on_a_card
    ):
        def steps(rig):
            refused = yield from activated(
                rig.spam, crashing(operation=NO_SUCH_OPERATION)
            )
            answers = []
            for id_ in (3, 4):
                yield from rig.spam.start(refused.handle, a_float(1), id_=id_)
                answers.append((yield from rig.spam.next_response()))
            return answers, (yield from rig.events.take_records())

        answers, records = on_a_card(steps)

        fault = accelerator_response.STATUS_ENGINE_FAULT
        assert [each.status for each in answers] == [fault] * 2
        assert [each.crash for each in records] == [
            accelerator_event.ENGINE_CRASH_NONE
        ] * 2


class TestARunSentToAnActivationThatHasCrashed:
    def test_is_refused_and_says_that_it_was_not_started(self, on_a_card):
        def steps(rig):
            activation = yield from crashed(rig.spam)
            yield from rig.spam.start(activation.handle, a_float(1), id_=4)
            refused = yield from rig.spam.next_response()
            return refused, (yield from rig.events.count(ENGINE, CONTAINED))

        refused, errors = on_a_card(steps)

        assert (refused.id, refused.status) == (4, CRASHED)
        assert refused.detail == NOT_STARTED
        # The crash before it was the one error.
        assert errors == 1

    @pytest.mark.parametrize("exports", [False, True])
    @pytest.mark.parametrize(("failure", "reason", "step"), REASONS)
    def test_is_refused_after_the_run_that_crashed_though_sent_before_that(
        self, on_a_card, failure, reason, step, exports
    ):
        def steps(rig):
            yield from rig.events.give_room()
            image = crashing(failure, exports=exports)
            activation = yield from activated(rig.spam, image)
            for id_ in (3, 4, 5):
                yield from rig.spam.start(
                    activation.handle, a_float(1), id_=id_
                )
            if failure is sp.EngineFailure.DEAF:
                yield sp.wait(LONG_ENOUGH)
                yield from rig.spam.abort(3)
            yield from rig.spam.until_it_has(3)
            return (yield from rig.spam.take_responses())

        responses = on_a_card(steps)

        assert [(each.id, each.status, each.detail) for each in responses] == [
            (3, CRASHED, step),
            (4, CRASHED, NOT_STARTED),
            (5, CRASHED, NOT_STARTED),
        ]


class TestAnActivateThatNamesAnActivation:
    def test_restarts_one_that_has_crashed_as_it_was(self, on_a_card):
        def steps(rig):
            image = crashing(operation=FAILS_ONCE)
            activation = yield from activated(rig.spam, image)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            crash = yield from rig.spam.next_response()
            assert crash.status == CRASHED
            again = yield from rig.spam.activate(activation.handle, id_=4)
            yield from rig.spam.start(activation.handle, a_float(7), id_=5)
            response = yield from rig.spam.next_response()
            output = yield from rig.spam.output(FLOAT)
            return activation, again, response, output

        activation, again, response, output = on_a_card(
            steps, operations={FAILS_ONCE: crashing_the_first_time()}
        )

        assert again.status == OK
        assert (again.handle, again.engines) == (
            activation.handle,
            activation.engines,
        )
        assert (response.id, response.status) == (5, OK)
        assert output == a_float(7)

    def test_leaves_what_the_program_keeps_as_it_was(self, on_a_card):
        def steps(rig):
            image = adding_up_and_then(FAILS_ONCE)
            activation = yield from activated(rig.spam, image)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            crash = yield from rig.spam.next_response()
            assert crash.status == CRASHED
            yield from rig.spam.activate(activation.handle, id_=4)
            yield from rig.spam.start(activation.handle, a_float(2), id_=5)
            yield from rig.spam.next_response()
            return (yield from rig.spam.output(FLOAT))

        output = on_a_card(
            steps, operations={FAILS_ONCE: crashing_the_first_time()}
        )

        assert output == a_float(3)

    def test_is_refused_if_that_has_not_crashed(self, on_a_card):
        def steps(rig):
            activation = yield from activated(rig.spam, adding(1))
            again = yield from rig.spam.activate(activation.handle, id_=3)
            works = yield from adds_one(rig.spam, activation.handle, id_=4)
            return again.status, works

        assert on_a_card(steps) == (BAD_HANDLE, True)

    def test_is_refused_if_it_has_been_restarted_already(self, on_a_card):
        def steps(rig):
            activation = yield from crashed(rig.spam)
            statuses = []
            for id_ in (4, 5):
                again = yield from rig.spam.activate(activation.handle, id_=id_)
                statuses.append(again.status)
            return statuses

        assert on_a_card(steps) == [OK, BAD_HANDLE]

    def test_is_refused_if_it_is_another_users(self, on_a_card):
        def steps(rig):
            activation = yield from crashed(rig.spam)
            theirs = yield from rig.eggs.activate(activation.handle, id_=1)
            own = yield from rig.spam.activate(activation.handle, id_=4)
            return theirs.status, own.status

        assert on_a_card(steps) == (BAD_HANDLE, OK)


def adding_up_and_then(operation):
    """The image of a program that adds its input to what it keeps, does
    `operation` and answers with the sum."""
    program = sp.Program()
    x = program.input(FLOAT)
    total = program.constant(bytes(FLOAT))
    program.step(tensor_operations.ADD, [total, x], total, parameters=(1, 1))
    program.step(operation, [x], x)
    program.output(total)
    return program.image()


class TestTheEngineOfAnActivationThatHasCrashed:
    def test_goes_to_nobody_else(self, on_a_card):
        def steps(rig):
            yield from crashed(rig.spam)
            yield sp.wait(LONG_ENOUGH)
            adds = yield from rig.eggs.load(adding(1), id_=1)
            return (yield from rig.eggs.activate(adds.handle, id_=2)).status

        assert on_a_card(steps, engines=1) == NO_ENGINE

    def test_is_as_good_as_ever_once_it_is_given_back(self, on_a_card):
        def steps(rig):
            activation = yield from crashed(rig.spam)
            gone = yield from rig.spam.deactivate(activation.handle, id_=4)
            assert gone.status == OK
            adds = yield from activated(rig.eggs, adding(1))
            return (yield from adds_one(rig.eggs, adds.handle, id_=3))

        assert on_a_card(steps, engines=1)

    def test_is_as_good_as_ever_once_its_channel_is_closed(self, on_a_card):
        def steps(rig):
            hangs = crashing(sp.EngineFailure.HUNG)
            activation = yield from activated(rig.spam, hangs)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(LONG_ENOUGH)
            yield from rig.spam.disable()
            before = yield from rig.spam.contents()
            yield sp.wait(LONG_ENOUGH)
            unanswered = (yield from rig.spam.contents()) == before
            adds = yield from activated(rig.eggs, adding(1))
            works = yield from adds_one(rig.eggs, adds.handle, id_=3)
            return unanswered, works

        assert on_a_card(steps, engines=1) == (True, True)


class TestARunOfAProgramThatIsNotActivated:
    def test_that_crashes_gives_its_engine_back(self, on_a_card):
        def steps(rig):
            image = crashing(operation=FAILS_ONCE)
            program = yield from rig.spam.load(image, id_=1)
            answers = []
            for id_ in (2, 3):
                yield from rig.spam.start(program.handle, a_float(1), id_=id_)
                answers.append((yield from rig.spam.next_response()).status)
            identity = yield from rig.spam.identify(id_=4)
            return answers, identity.idle_engines

        answers, idle = on_a_card(
            steps,
            engines=1,
            operations={FAILS_ONCE: (crashing_the_first_time())},
        )

        assert answers == [CRASHED, OK]
        assert idle == 1

    def test_gives_it_back_only_once_it_has_answered(self, on_a_card):
        def steps(rig):
            program = yield from rig.spam.load(adding(1), id_=1)
            for engine in rig.placed.engines:
                engine.broken = True
            yield from rig.spam.start(program.handle, a_float(1), id_=2)
            crash = yield from rig.spam.next_response()
            before = yield from rig.spam.identify(id_=3)
            for engine in rig.placed.engines:
                engine.broken = False
            yield sp.wait(A_HANG + SOON_AFTER)
            after = yield from rig.spam.identify(id_=4)
            return crash.status, before.idle_engines, after.idle_engines

        assert on_a_card(steps, engines=2) == (CRASHED, 1, 2)


def crashed_for_good(rig, *, id_=1):
    """Have a workload of spam's that has crashed on an engine that no reset
    mends: its requests are `id_` and the two after that. Returns the answer
    to its ACTIVATE."""
    activation = yield from activated(rig.spam, adding(1), id_=id_)
    rig.placed.engines[engine_of(activation)].broken = True
    yield from rig.spam.start(activation.handle, a_float(1), id_=id_ + 2)
    response = yield from rig.spam.next_response()
    assert response.status == CRASHED
    return activation


class TestAnEngineThatNoResetMends:
    def test_is_reset_three_times_and_then_used_no_more(self, on_a_card):
        def steps(rig):
            activation = yield from crashed_for_good(rig)
            crashed_at = yield sp.now()
            _, retirement = yield from rig.events.next_records(2)
            took = (yield sp.now()) - crashed_at
            identity = yield from rig.eggs.identify(id_=1)
            engine = engine_of(activation)
            is_held = rig.engines.is_held_in_reset(engine)
            return engine, retirement, took, identity, is_held

        engine, retirement, took, identity, is_held = on_a_card(
            steps, engines=3
        )

        assert retirement == Event(
            sequence=2,
            source=ENGINE,
            severity=CONTAINED,
            where=accelerator_event.WHERE_UNKNOWN,
            engine=engine,
            crash=RETIRED,
        )
        # Each time it is given as long as it may take to answer.
        assert -LONG_ENOUGH <= took - 3 * A_HANG <= SOON_AFTER
        assert is_held
        assert identity.retired_engines == 1
        assert (identity.engines, identity.idle_engines) == (3, 2)

    def test_is_used_again_if_one_of_three_resets_does(self, on_a_card):
        def steps(rig):
            activation = yield from crashed_for_good(rig)
            # Between the second reset and the third.
            yield sp.wait(A_HANG + A_HANG // 2)
            rig.placed.engines[engine_of(activation)].broken = False
            again = yield from rig.spam.activate(activation.handle, id_=4)
            works = yield from adds_one(rig.spam, again.handle, id_=5)
            identity = yield from rig.spam.identify(id_=6)
            return again.status, works, identity.retired_engines

        assert on_a_card(steps, engines=1) == (OK, True, 0)

    def test_is_not_given_back_before_it_has_answered(self, on_a_card):
        def steps(rig):
            activation = yield from crashed_for_good(rig)
            asked = yield sp.now()
            rig.placed.engines[engine_of(activation)].broken = False
            yield from rig.spam.deactivate(activation.handle, id_=4)
            return (yield sp.now()) - asked

        # It answers after its second reset.
        assert on_a_card(steps) >= A_HANG - LONG_ENOUGH

    def test_is_replaced_by_an_idle_one_at_the_restart(self, on_a_card):
        def steps(rig):
            activation = yield from crashed_for_good(rig)
            again = yield from rig.spam.activate(activation.handle, id_=4)
            works = yield from adds_one(rig.spam, activation.handle, id_=5)
            return activation, again, works

        activation, again, works = on_a_card(steps)

        assert (again.status, again.handle) == (OK, activation.handle)
        assert activation.engines | again.engines == 0b11
        assert works

    def test_leaves_its_activation_crashed_while_no_other_is_idle(
        self, on_a_card
    ):
        def steps(rig):
            theirs = yield from activated(rig.eggs, adding(1))
            activation = yield from crashed_for_good(rig)
            refused = yield from rig.spam.activate(activation.handle, id_=4)
            yield from rig.eggs.deactivate(theirs.handle, id_=3)
            again = yield from rig.spam.activate(activation.handle, id_=5)
            works = yield from adds_one(rig.spam, activation.handle, id_=6)
            return refused.status, again.status, works

        assert on_a_card(steps) == (NO_ENGINE, OK, True)

    def test_is_not_waited_for_by_a_run_that_would_borrow_one(self, on_a_card):
        def steps(rig):
            yield from activated(rig.eggs, adding(1))
            activation = yield from crashed_for_good(rig)
            yield from rig.events.next_records(2)
            yield from rig.spam.deactivate(activation.handle, id_=4)
            adds = yield from rig.spam.load(adding(1), id_=5)
            yield from rig.spam.start(adds.handle, a_float(1), id_=6)
            return (yield from rig.spam.next_response()).status

        assert on_a_card(steps) == NO_ENGINE

    def test_kills_the_card_if_it_was_the_last(self, on_a_card):
        def steps(rig):
            yield from crashed_for_good(rig)
            yield from rig.events.wait_until_it_dies()
            _, last = yield from rig.events.next_records(2)
            return last

        last = on_a_card(steps, engines=1)

        assert (last.source, last.severity) == (ENGINE, FATAL)
        assert (last.engine, last.crash) == (0, RETIRED)

    def test_is_tried_again_once_the_card_is_reset(self, on_a_card):
        def steps(rig):
            yield from crashed_for_good(rig)
            yield from rig.events.next_records(2)
            rig.placed.engines[0].broken = False
            yield from rig.card.reset()
            yield from rig.open_again()
            identity = yield from rig.spam.identify(id_=1)
            activation = yield from activated(rig.spam, adding(1), id_=2)
            works = yield from adds_one(rig.spam, activation.handle, id_=4)
            return identity.retired_engines, works

        assert on_a_card(steps, engines=1) == (0, True)

    def test_leaves_a_card_that_reports_no_errors_refusing_runs(
        self, on_a_card
    ):
        def steps(rig):
            activation = yield from crashed_for_good(rig)
            again = yield from rig.spam.activate(activation.handle, id_=4)
            adds = yield from rig.eggs.load(adding(1), id_=1)
            yield from rig.eggs.start(adds.handle, a_float(1), id_=2)
            response = yield from rig.eggs.next_response()
            identity = yield from rig.eggs.identify(id_=3)
            return again.status, response.status, identity.retired_engines

        assert on_a_card(steps, engines=1, errors=False) == (
            NO_ENGINE,
            NO_ENGINE,
            1,
        )


class TestAProgramThatExportsMemoryAndHasCrashed:
    def test_has_its_window_shut(self, on_a_card):
        def steps(rig):
            image = crashing(exports=True)
            activation = yield from activated(rig.spam, image)
            before = rig.window_is_open()
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield from rig.events.next_records()
            return before, rig.window_is_open()

        assert on_a_card(steps) == (True, False)

    def test_is_neither_restarted_nor_run_until_it_is_loaded_again(
        self, on_a_card
    ):
        def steps(rig):
            spam = rig.spam
            image = crashing(operation=FAILS_ONCE, exports=True)
            program = yield from spam.load(image, id_=1)
            first = yield from spam.activate(program.handle, id_=2)
            yield from spam.start(first.handle, a_float(1), id_=3)
            assert (yield from spam.next_response()).status == CRASHED
            refused = [(yield from spam.activate(first.handle, id_=4))]
            yield from spam.deactivate(first.handle, id_=5)
            refused.append((yield from spam.activate(program.handle, id_=6)))
            yield from spam.start(program.handle, a_float(1), id_=7)
            refused.append((yield from spam.next_response()))
            yield from spam.unload(program.handle, id_=8)
            again = yield from activated(spam, image, id_=9)
            yield from spam.start(again.handle, a_float(1), id_=11)
            works = yield from spam.next_response()
            return refused, works, rig.window_is_open()

        refused, works, is_open = on_a_card(
            steps, operations={FAILS_ONCE: crashing_the_first_time()}
        )

        assert [(each.status, each.detail) for each in refused] == [
            (CRASHED, NOT_STARTED)
        ] * 3
        assert works.status == OK
        assert is_open


class TestAProgramThatHasCrashed:
    def test_leaves_what_another_exports_open(self, on_a_card):
        def steps(rig):
            yield from rig.eggs.load(exporting().image(), id_=1)
            yield from crashed(rig.spam)
            return rig.window_is_open()

        assert on_a_card(steps)

    @pytest.mark.parametrize("exports", [False, True])
    def test_is_not_restarted_if_its_memory_has_gone_bad(
        self, on_a_card, exports
    ):
        def steps(rig):
            hangs = crashing(sp.EngineFailure.HUNG, exports=exports)
            activation = yield from activated(rig.spam, hangs)
            yield from rig.spam.start(activation.handle, a_float(1), id_=3)
            yield sp.wait(LONG_ENOUGH)
            rig.engines.spoil_what_runs_on(engine_of(activation))
            crash = yield from rig.spam.next_response()
            again = yield from rig.spam.activate(activation.handle, id_=4)
            return crash.status, again.status

        assert on_a_card(steps) == (CRASHED, MEMORY_ERROR)


class TestAWorkloadBesideOneThatCrashesAtEveryRun:
    @pytest.mark.parametrize("waits", [False, True])
    def test_has_its_answers_right_and_no_later_than_by_a_bound(
        self, on_a_card, waits
    ):
        def steps(rig):
            eggs = EggsAtWork(rig)
            yield from eggs.start()
            alone = []
            for _ in range(20):
                alone.append(
                    (yield from eggs.run(waits=waits, meanwhile=nothing))
                )
            spam = SpamThatCrashes(rig, eggs)
            yield from spam.start()
            beside = []
            while spam.crashes < 100:
                beside.append(
                    (yield from eggs.run(waits=waits, meanwhile=spam.go_on))
                )
            return alone, beside, spam

        alone, beside, spam = on_a_card(steps, engines=3)

        assert all(each.is_right for each in (*alone, *beside))
        longest = max(each.took for each in beside)
        assert longest <= max(each.took for each in alone) + SPAMS_SHARE
        assert spam.dumps == spam.crashes
        if waits:
            # ⚠️ Or the two have not been under way together.
            assert spam.beside_a_run > 0


class AnAnswer(NamedTuple):
    """How a run of eggs's went."""

    is_right: bool
    #: How long the answer took, from when nothing but the card was in its way.
    took: int


class EggsAtWork:
    """Runs of eggs's, one after the other: of a program that is done at once,
    or of one that waits for a word, which comes a while after."""

    def __init__(self, rig):
        self._rig = rig
        self._ids = itertools.count(5)
        self.is_waiting = False

    def start(self):
        """Have both programs activated."""
        self._adds = yield from activated(self._rig.eggs, adding(1))
        self._waits = yield from activated(
            self._rig.eggs, waiting_for_a_word(1), id_=3
        )

    def run(self, *, waits, meanwhile):
        """Do a run, and `meanwhile()` over and over until it is answered."""
        rig, id_ = self._rig, next(self._ids)
        program = self._waits if waits else self._adds
        yield from rig.eggs.start(program.handle, a_float(id_), id_=id_)
        if waits:
            self.is_waiting = True
            # For longer than a crash takes, from a run to its restart.
            for _ in range(500):
                yield from meanwhile()
                yield sp.wait(sp.us(1))
            self.is_waiting = False
            yield from rig.engines.let_go_on(engine_of(self._waits))
        began = yield sp.now()
        while not (responses := (yield from rig.eggs.take_responses())):
            yield from meanwhile()
            yield sp.wait(sp.us(1))
        took = (yield sp.now()) - began
        [response] = responses
        output = yield from rig.eggs.output(FLOAT)
        is_right = (response.id, response.status, output) == (
            id_,
            OK,
            a_float(id_ + 1),
        )
        return AnAnswer(is_right, took)


class SpamThatCrashes:
    """A workload of spam's that crashes at every run, and is restarted and
    run again each time."""

    def __init__(self, rig, eggs):
        self._rig = rig
        self._eggs = eggs
        self._ids = itertools.count(3)
        self.crashes = 0
        #: How many of them had a dump, and how many came while a run of eggs's
        #: was waiting.
        self.dumps = 0
        self.beside_a_run = 0

    def start(self):
        """Have the first run sent."""
        self._activation = yield from activated(self._rig.spam, crashing())
        yield from self._run()

    def go_on(self):
        """If the run has crashed, take its dump, restart it and run it."""
        for response in (yield from self._rig.spam.take_responses()):
            if response.status == OK:
                continue
            assert response.status == CRASHED
            self.crashes += 1
            self.beside_a_run += self._eggs.is_waiting
            [record] = yield from self._rig.events.take_records()
            self.dumps += record.dump != 0
            again = Request(
                opcode=accelerator_request.OPCODE_ACTIVATE,
                id=next(self._ids),
                handle=self._activation.handle,
            )
            yield from self._rig.spam.send(again)
            yield from self._run()

    def _run(self):
        yield from self._rig.events.give_room()
        yield from self._rig.spam.start(
            self._activation.handle, a_float(1), id_=next(self._ids)
        )


def nothing():
    """What there is to do meanwhile for a host with one user."""
    yield from ()
