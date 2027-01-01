"""What a crash's contract asks of a card with DSP engines, and of no other.

Such a card is held to the contract beside 🎭 the stand-in's
(test_accelerator_crashes_contract.py). Here is what takes an engine whose
steps take simulated time, and whose own firmware can be spoiled
(docs/models/dsp-engine.md).
"""

import itertools
import struct
from typing import NamedTuple

import pytest

import card_kinds
import socpuppet as sp
from card_programs import FLOAT, adding
from crashing_cards import (
    A_HANG,
    CRASHED,
    LONG_ENOUGH,
    OK,
    SOON_AFTER,
    SPAMS_SHARE,
    SpamThatCrashes,
    a_card_of,
    a_float,
    activated,
    adds_one,
    crashing,
    engine_of,
    nothing,
)
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import Event
from socpuppet.regs import accelerator_event, accelerator_response
from tensor_engine_fixtures import skip_unless_it_is_here
from tensor_engines import DSP_ENGINE, FOR_GOOD

pytestmark = pytest.mark.platform

ABORTED = accelerator_response.STATUS_ABORTED
TRAPPED = accelerator_event.ENGINE_CRASH_TRAPPED
RETIRED = accelerator_event.ENGINE_CRASH_RETIRED
#: Attention over so many positions, of one number each, takes an engine well
#: over the 100 ms of a hang.
POSITIONS = 1536


@pytest.fixture
def on_a_card(firmware):
    """Runs `steps(rig)` as the host of a card with DSP engines
    (`a_card_of`)."""
    skip_unless_it_is_here(DSP_ENGINE)
    return a_card_of(card_kinds.STAND_IN, firmware, DSP_ENGINE)


def attending_for_long(number):
    """The image of a program that answers a float with `number` more, after
    a step of attention over `POSITIONS`, whose every answer is `number`."""
    program = sp.Program()
    x = program.input(FLOAT)
    alike = program.scratch(FLOAT * POSITIONS)
    values = program.constant(struct.pack("<f", number) * POSITIONS)
    answers = program.scratch(FLOAT * POSITIONS)
    program.step(
        tensor_operations.ATTENTION,
        [alike, alike, values],
        answers,
        parameters=(POSITIONS, 1, 1),
    )
    y = program.scratch(FLOAT)
    first = program.part(answers, 0, FLOAT)
    program.step(tensor_operations.ADD, [x, first], y, parameters=(1, 1))
    program.output(y)
    return program.image()


class ALongRun(NamedTuple):
    """How a run of `attending_for_long(3)` on 0.5 went."""

    status: int
    output: bytes
    #: How long it was under way.
    took: int


def a_long_run(rig, attends, meanwhile, *, id_=3):
    """Have eggs do one, of its activation `attends`, and `meanwhile()` over and
    over until it ends."""
    began = yield sp.now()
    yield from rig.eggs.start(attends.handle, a_float(0.5), id_=id_)
    while not (responses := (yield from rig.eggs.take_responses())):
        yield from meanwhile()
        yield sp.wait(sp.us(10))
    took = (yield sp.now()) - began
    [response] = responses
    output = yield from rig.eggs.output(FLOAT)
    return ALongRun(response.status, output, took)


class SpamsRuns:
    """Runs of a program of spam's that is done at once, one each 10 ms."""

    def __init__(self, rig):
        self._rig = rig
        self._ids = itertools.count(3)
        #: How long each was under way.
        self.took = []

    def start(self):
        """Have the program activated."""
        self._adds = yield from activated(self._rig.spam, adding(1))

    def go_on(self):
        """Do one, and wait a while."""
        began = yield sp.now()
        handle, id_ = self._adds.handle, next(self._ids)
        assert (yield from adds_one(self._rig.spam, handle, id_=id_))
        self.took.append((yield sp.now()) - began)
        yield sp.wait(sp.ms(10))


class TestAStepThatTakesLongerThanAHang:
    def test_is_no_crash_and_keeps_nobody_else_waiting(self, on_a_card):
        def steps(rig):
            attends = yield from activated(rig.eggs, attending_for_long(3))
            spam = SpamsRuns(rig)
            yield from spam.start()
            long = yield from a_long_run(rig, attends, spam.go_on)
            return long, spam.took, (yield from rig.events.take_records())

        long, spams_took, errors = on_a_card(steps)

        assert (long.status, long.output) == (OK, a_float(3.5))
        # ⚠️ Or it has shown nothing.
        assert long.took > A_HANG + SOON_AFTER
        assert max(spams_took) < LONG_ENOUGH
        assert errors == []

    def test_is_no_crash_when_its_host_stops_it(self, on_a_card):
        def steps(rig):
            attends = yield from activated(rig.eggs, attending_for_long(3))
            yield from rig.eggs.start(attends.handle, a_float(0.5), id_=3)
            # Until it is well into its step.
            yield sp.wait(10 * LONG_ENOUGH)
            asked = yield sp.now()
            yield from rig.eggs.abort(3)
            response = yield from rig.eggs.next_response()
            return response.status, (yield sp.now()) - asked

        status, took = on_a_card(steps)

        assert status == ABORTED
        # As often as its engine beats.
        assert took < sp.ms(10)

    def test_ends_right_and_on_time_beside_one_that_crashes(self, on_a_card):
        def steps(rig):
            attends = yield from activated(rig.eggs, attending_for_long(3))
            alone = yield from a_long_run(rig, attends, nothing)
            spam = SpamThatCrashes(rig)
            yield from spam.start()
            beside = yield from a_long_run(rig, attends, spam.go_on, id_=4)
            return alone, beside, spam

        alone, beside, spam = on_a_card(steps)

        for each in (alone, beside):
            assert (each.status, each.output) == (OK, a_float(3.5))
        assert beside.took <= alone.took + SPAMS_SHARE
        # ⚠️ Or they were not in its way. A crash takes under a millisecond.
        assert spam.crashes > 100
        assert spam.dumps == spam.crashes

    def test_goes_on_while_another_engine_hangs(self, on_a_card):
        def steps(rig):
            attends = yield from activated(rig.eggs, attending_for_long(3))
            hangs = crashing(sp.EngineFailure.HUNG)
            spams = yield from activated(rig.spam, hangs)
            yield from rig.spam.start(spams.handle, a_float(1), id_=3)
            long = yield from a_long_run(rig, attends, nothing)
            return long, (yield from rig.spam.take_responses())

        long, [crash] = on_a_card(steps)

        assert (long.status, long.output) == (OK, a_float(3.5))
        assert crash.status == CRASHED


class TestAnEngineThatHasSpoiledItsOwnFirmware:
    def test_is_mended_by_no_reset_and_used_no_more(self, on_a_card):
        # A reset starts the core again from what is in its memory.
        def steps(rig):
            spoils = yield from activated(
                rig.spam, crashing(operation=FOR_GOOD)
            )
            yield from rig.spam.start(spoils.handle, a_float(1), id_=3)
            crash = yield from rig.spam.next_response()
            crashed_at = yield sp.now()
            records = yield from rig.events.next_records(2)
            took = (yield sp.now()) - crashed_at
            identity = yield from rig.spam.identify(id_=4)
            return crash, engine_of(spoils), records, took, identity

        crash, engine, [first, last], took, identity = on_a_card(steps)

        assert crash.status == CRASHED
        assert first.crash == TRAPPED
        assert last == Event(
            sequence=2,
            source=accelerator_event.SOURCE_ENGINE,
            severity=accelerator_event.SEVERITY_CONTAINED,
            where=accelerator_event.WHERE_UNKNOWN,
            engine=engine,
            crash=RETIRED,
        )
        assert -LONG_ENOUGH <= took - 3 * A_HANG <= SOON_AFTER
        assert identity.retired_engines == 1
