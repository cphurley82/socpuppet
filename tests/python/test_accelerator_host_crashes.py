"""🧵 The runtime, on a card whose engines crash.

One user's engine crashes, and the card resets it alone
(docs/models/card-crashes.md). Here the host is scripted, and 🎭 the stand-in
for the card's firmware contains the crash. What the card owes its host is the
crashes' contract (test_accelerator_crashes_contract.py), and this is what the
runtime makes of it: what it raises, and how a user goes on.
"""

from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import STAND_IN, STAND_IN_FROM_HOST, programs_of
from card_programs import FLOAT, adding
from crashing_cards import (
    CRASHES_AT,
    FAILS_ONCE,
    OPERATIONS_THAT_FAIL_TOO,
    PATIENCE,
    a_float,
    crashing,
    crashing_the_first_time,
)
from socpuppet.boards.accelerator import accelerator, bring_up_the_card
from socpuppet.regs import accelerator_response

pytestmark = pytest.mark.platform

NONSENSE = sp.EngineFailure.NONSENSE


class Rig(NamedTuple):
    """What the steps of a test have to work with: a card that is up."""

    card: sp.Card
    #: Its two users.
    spam: sp.CardChannel
    eggs: sp.CardChannel
    #: 🧵 The card as it is placed on its board.
    placed: object


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST])
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card of so many `engines`, of which
    some crash, and returns what they return. `operations` are more that they
    can do. The card reports its `errors`, unless told not to."""
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(steps, *, engines=2, errors=True, operations=None):
        returned = []

        def host():
            card = yield from bring_up_the_card(images=images)
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            rig = Rig(card, spam, eggs, board.card)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host,
            firmware=programs.script,
            boot=programs.boot,
            channels=2,
            engines=engines,
            errors=errors,
            operations={**OPERATIONS_THAT_FAIL_TOO, **(operations or {})},
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(returned), timeout=PATIENCE)
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


class TestWhenTheEngineOfARunCrashes:
    def test_its_user_is_told_at_which_step(self, on_a_card):
        def steps(rig):
            handle = yield from rig.spam.load(crashing())
            return (yield from crash_of(rig.spam, handle))

        crash = on_a_card(steps)

        assert crash.status == accelerator_response.STATUS_CRASHED
        assert (crash.step, crash.was_refused) == (CRASHES_AT, False)
        assert f"step {CRASHES_AT}" in str(crash)
        assert "restart()" in str(crash)

    def test_there_is_no_step_if_the_engine_could_not_say(self, on_a_card):
        def steps(rig):
            handle = yield from rig.spam.load(crashing(NONSENSE))
            return (yield from crash_of(rig.spam, handle))

        crash = on_a_card(steps)

        assert (crash.step, crash.was_refused) == (None, False)
        assert "could not say" in str(crash)

    def test_its_next_run_is_refused_which_is_no_crash_at_a_step(
        self, on_a_card
    ):
        def steps(rig):
            running = yield from a_crashed_activation(rig.spam)
            return (yield from crash_of(rig.spam, running))

        crash = on_a_card(steps)

        assert (crash.step, crash.was_refused) == (None, True)
        assert "refused" in str(crash)
        assert "restart()" in str(crash)


class TestWhenACrashedProgramExportsMemory:
    def test_an_activate_says_to_load_it_again(self, on_a_card):
        def steps(rig):
            handle = yield from rig.spam.load(crashing(exports=True))
            yield from crash_of(rig.spam, handle)
            return (
                yield from failure_of(
                    rig.spam.activate(handle), sp.WorkloadCrashed
                )
            )

        refusal = on_a_card(steps)

        assert refusal.was_refused
        assert "load it again" in str(refusal)


class TestWhenAUserRestartsWhatCrashed:
    def test_the_same_handle_is_good_again(self, on_a_card):
        def steps(rig):
            running = yield from a_crashed_activation(
                rig.spam, crashing(operation=FAILS_ONCE)
            )
            again = yield from rig.spam.restart(running)
            answers = []
            for handle in (running, again):
                answers.append(
                    (yield from rig.spam.run(handle, a_float(2), FLOAT))
                )
            return running, again, answers

        running, again, answers = on_a_card(
            steps, operations={FAILS_ONCE: crashing_the_first_time()}
        )

        assert again == running
        assert again.engines == running.engines
        assert answers == [a_float(2)] * 2

    def test_it_says_which_engine_it_has_now(self, on_a_card):
        def steps(rig):
            handle = yield from rig.spam.load(crashing())
            running = yield from rig.spam.activate(handle)
            rig.placed.engines[running.engines[0]].broken = True
            yield from crash_of(rig.spam, running)
            again = yield from rig.spam.restart(running)
            return running.engines, again.engines

        before, after = on_a_card(steps)

        assert sorted([before, after]) == [(0,), (1,)]

    def test_there_may_be_no_engine_for_it(self, on_a_card):
        def steps(rig):
            yield from rig.eggs.activate((yield from rig.eggs.load(adding(1))))
            handle = yield from rig.spam.load(crashing())
            running = yield from rig.spam.activate(handle)
            rig.placed.engines[running.engines[0]].broken = True
            yield from crash_of(rig.spam, running)
            return (
                yield from failure_of(rig.spam.restart(running), sp.NoEngine)
            )

        refusal = on_a_card(steps)

        assert refusal.status == accelerator_response.STATUS_NO_ENGINE

    def test_one_that_has_not_crashed_is_refused(self, on_a_card):
        def steps(rig):
            handle = yield from rig.spam.load(adding(1))
            running = yield from rig.spam.activate(handle)
            refusal = yield from failure_of(
                rig.spam.restart(running), sp.AcceleratorError
            )
            return refusal, (yield from rig.spam.run(running, a_float(1), 4))

        refusal, answer = on_a_card(steps)

        assert refusal.status == accelerator_response.STATUS_BAD_HANDLE
        assert "once it has crashed" in str(refusal)
        assert answer == a_float(2)

    def test_a_program_is_not_activated_by_it(self, on_a_card):
        def steps(rig):
            handle = yield from rig.spam.load(adding(1))
            refusal = yield from failure_of(
                rig.spam.restart(handle), ValueError
            )
            return refusal, (yield from rig.spam.identify()).idle_engines

        refusal, idle = on_a_card(steps)

        assert "activate()" in str(refusal)
        assert idle == 2

    def test_one_that_exports_memory_has_to_be_loaded_again(self, on_a_card):
        def steps(rig):
            image = crashing(operation=FAILS_ONCE, exports=True)
            handle = yield from rig.spam.load(image)
            running = yield from rig.spam.activate(handle)
            yield from crash_of(rig.spam, running)
            refusal = yield from failure_of(
                rig.spam.restart(running), sp.WorkloadCrashed
            )
            yield from rig.spam.deactivate(running)
            yield from rig.spam.unload(handle)
            fresh = yield from rig.spam.activate(
                (yield from rig.spam.load(image))
            )
            return refusal, (yield from rig.spam.run(fresh, a_float(1), 4))

        refusal, answer = on_a_card(
            steps, operations={FAILS_ONCE: crashing_the_first_time()}
        )

        assert refusal.was_refused
        assert "load it again" in str(refusal)
        assert answer == a_float(1)

    def test_one_from_before_a_reset_is_stale(self, on_a_card):
        def steps(rig):
            handle = yield from rig.card.load(crashing())
            running = yield from rig.card.activate(handle)
            yield from crash_of(rig.card, running)
            yield from rig.card.reset()
            yield from failure_of(rig.card.restart(running), sp.StaleHandle)
            return True

        assert on_a_card(steps)


def crash_of(user, handle):
    """What a run of `handle`, whose engine crashes, raises."""
    return (
        yield from failure_of(
            user.run(handle, a_float(1), FLOAT), sp.WorkloadCrashed
        )
    )


def a_crashed_activation(user, image=None):
    """An activation of `user`'s that has crashed."""
    handle = yield from user.load(image or crashing())
    running = yield from user.activate(handle)
    yield from crash_of(user, running)
    return running


def failure_of(steps, error):
    """The `error` that `steps` raise."""
    with pytest.raises(error) as failure:
        yield from steps
    return failure.value
