"""🧵 A user of a card has an engine set aside for its program.

The runtime's `activate` asks the card for an idle tensor engine and gives an
activation, a handle that a run names in its program's place
(docs/models/card-engines.md). Then a run does not wait for another
workload's, nor for another activation's of the same user. What the card owes
a host that activates is the engines' contract
(test_accelerator_engines_contract.py), and this is what the runtime makes of
it. A user is a `Card` or a `CardChannel`, and most of it is true of both.

Every test runs with each kind of card (card_kinds.py): with 🎭 the stand-in
for a card's firmware and with the real thing, the Zephyr application
(activations_play.py). The same tests run in the QEMU guest, over the card's
Linux driver (test_qemu_guest_shares_a_card.py).
"""

import struct

import pytest

import activations_play
import socpuppet as sp
from card_programs import (
    FLOAT,
    adding,
    waiting_for_a_word,
    waiting_for_nobody,
)
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.regs import accelerator_response

pytestmark = pytest.mark.platform

NO_ENGINE = accelerator_response.STATUS_NO_ENGINE
BAD_HANDLE = accelerator_response.STATUS_BAD_HANDLE
#: The two kinds of user: the card itself, and one with a data channel.
USERS = ("the card's", "a channel's")
the_user = pytest.mark.parametrize("whose", USERS)


on_a_card = activations_play.on_a_card


class TestWhenAUserActivatesAProgram:
    @the_user
    def test_a_run_names_the_activation_in_the_programs_place(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            running = yield from loaded_and_activated(user, adding(1))
            return (yield from user.run(running, a_float(0.5), FLOAT))

        assert on_a_card(steps) == a_float(1.5)

    def test_the_activation_says_which_engine_it_has(self, on_a_card):
        def steps(rig):
            spams = yield from loaded_and_activated(rig.card, adding(1))
            eggss = yield from loaded_and_activated(rig.card, adding(10))
            return spams.engines, eggss.engines

        spams, eggss = on_a_card(steps)

        # Which is whose is the firmware's to choose.
        assert sorted([spams, eggss]) == [(0,), (1,)]

    @the_user
    def test_that_engine_is_not_idle_until_it_is_deactivated(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            running = yield from loaded_and_activated(user, adding(1))
            activated = yield from user.identify()
            yield from user.deactivate(running)
            return activated, (yield from user.identify())

        activated, deactivated = on_a_card(steps)

        assert (activated.engines, activated.idle_engines) == (2, 1)
        assert (deactivated.engines, deactivated.idle_engines) == (2, 2)

    def test_deactivated_the_program_is_there_to_run_by_its_own_handle(
        self, on_a_card
    ):
        def steps(rig):
            handle = yield from rig.card.load(adding(1))
            yield from rig.card.deactivate(
                (yield from rig.card.activate(handle))
            )
            return (yield from rig.card.run(handle, a_float(0.5), FLOAT))

        assert on_a_card(steps) == a_float(1.5)


class TestWhenNoEngineIsIdle:
    def test_an_activate_is_refused_until_one_is(self, on_a_card):
        def steps(rig):
            spam = yield from rig.card.open_channel()
            spams = yield from loaded_and_activated(spam, adding(1))
            handle = yield from rig.card.load(adding(10))
            refusal = yield from failure_of(
                rig.card.activate(handle), sp.NoEngine
            )
            yield from spam.deactivate(spams)
            return refusal, (yield from rig.card.activate(handle)).engines

        refusal, engines = on_a_card(steps, engines=1)

        assert refusal.status == NO_ENGINE
        assert "no idle engine" in str(refusal)
        assert engines == (0,)

    def test_a_run_that_names_a_program_is_told_that_activations_have_them(
        self, on_a_card
    ):
        def steps(rig):
            spam = yield from rig.card.open_channel()
            yield from loaded_and_activated(spam, adding(1))
            handle = yield from rig.card.load(adding(10))
            return (
                yield from failure_of(
                    rig.card.run(handle, a_float(0.5), FLOAT), sp.NoEngine
                )
            )

        refusal = on_a_card(steps, engines=1)

        assert refusal.status == NO_ENGINE
        assert "did not run the program" in str(refusal)


class TestWhenAUserNamesAProgramThatIsActivated:
    def test_it_is_told_to_name_the_activation_or_deactivate_it(
        self, on_a_card
    ):
        def steps(rig):
            handle = yield from rig.card.load(adding(1))
            yield from rig.card.activate(handle)
            return (
                yield from failures_of(
                    rig.card.run(handle, a_float(0.5), FLOAT),
                    rig.card.unload(handle),
                    rig.card.activate(handle),
                )
            )

        refusals = on_a_card(steps)

        assert [error.status for error in refusals] == [
            accelerator_response.STATUS_ACTIVATED
        ] * 3
        assert all("deactivate() that" in str(error) for error in refusals)


class TestWhenAUserNamesWhatTheCardDoesNotHave:
    def test_it_is_told_which_kind_of_handle_to_use(self, on_a_card):
        def steps(rig):
            card = rig.card
            handle = yield from card.load(adding(1))
            gone = yield from card.activate(handle)
            yield from card.deactivate(gone)
            running = yield from loaded_and_activated(card, adding(10))
            return (
                yield from failures_of(
                    card.deactivate(gone),
                    card.deactivate(handle),
                    card.activate(running),
                    card.unload(running),
                    card.run(gone, a_float(0.5), FLOAT),
                )
            )

        refusals = on_a_card(steps)

        assert [error.status for error in refusals] == [BAD_HANDLE] * 5
        assert [
            str(error).rpartition(" Use what ")[2] for error in refusals
        ] == [
            "activate() gave.",
            "activate() gave.",
            "load() gave.",
            "load() gave.",
            "load() or activate() gave.",
        ]


class TestWhenAUserHasRunsOnTwoActivations:
    @the_user
    def test_the_later_run_is_answered_while_the_first_goes_on(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            first, later, engine = yield from two_runs(rig, user)
            laters = yield from user.wait(later)
            is_first_done = yield from user.finished(first)
            yield from rig.engines.let_go_on(engine)
            return laters, is_first_done, (yield from user.wait(first))

        assert on_a_card(steps) == (a_float(10.5), False, a_float(1.5))

    @the_user
    def test_a_wait_for_the_first_does_not_lose_the_laters_answer(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            first, later, engine = yield from two_runs(rig, user)
            # The later's answer is in the ring before the first's.
            yield from rig.engines.let_go_on(engine)
            firsts = yield from user.wait(first)
            return firsts, (yield from user.wait(later))

        assert on_a_card(steps) == (a_float(1.5), a_float(10.5))

    @the_user
    def test_what_else_it_asks_meanwhile_does_not_lose_an_answer(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            first, later, engine = yield from two_runs(rig, user)
            yield from user.identify()
            yield from user.unload((yield from user.load(adding(100))))
            laters = yield from user.wait(later)
            yield from rig.engines.let_go_on(engine)
            return laters, (yield from user.wait(first))

        assert on_a_card(steps) == (a_float(10.5), a_float(1.5))

    def test_an_abort_of_the_later_stops_the_first_too_and_both_stay(
        self, on_a_card
    ):
        def steps(rig):
            card = rig.card
            spams = yield from loaded_and_activated(card, waiting_for_nobody())
            eggss = yield from loaded_and_activated(card, waiting_for_a_word(1))
            first = yield from card.execute(spams, bytes(16), 16)
            later = yield from card.execute(eggss, a_float(0.5), FLOAT)
            yield sp.wait(activations_play.LONG_ENOUGH)
            yield from card.abort(later)
            stopped = yield from failures_of(card.wait(later), card.wait(first))
            again = yield from card.execute(eggss, a_float(0.5), FLOAT)
            yield sp.wait(activations_play.LONG_ENOUGH)
            yield from rig.engines.let_go_on(*eggss.engines)
            return stopped, (yield from card.wait(again))

        stopped, answer = on_a_card(steps)

        assert [error.status for error in stopped] == [
            accelerator_response.STATUS_ABORTED
        ] * 2
        assert answer == a_float(1.5)


class TestWhenAUserHasTwoRunsOnOneActivation:
    @the_user
    def test_the_second_waits_its_turn_and_each_wait_has_its_own(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            running = yield from loaded_and_activated(
                user, waiting_for_a_word(1)
            )
            first = yield from user.execute(running, a_float(0.5), FLOAT)
            second = yield from user.execute(running, a_float(20.5), FLOAT)
            for _ in range(2):
                yield sp.wait(activations_play.LONG_ENOUGH)
                assert not (yield from user.finished(second))
                yield from rig.engines.let_go_on(*running.engines)
            seconds = yield from user.wait(second)
            return seconds, (yield from user.wait(first))

        assert on_a_card(steps) == (a_float(21.5), a_float(1.5))


class TestWhenAUserDeactivatesWithARunUnderWay:
    @the_user
    def test_the_run_is_done_and_its_output_is_there_to_wait_for(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            running = yield from loaded_and_activated(user, adding(1))
            job = yield from user.execute(running, a_float(0.5), FLOAT)
            yield from user.deactivate(running)
            return (yield from user.wait(job))

        assert on_a_card(steps) == a_float(1.5)

    def test_one_that_waits_for_ever_is_aborted_first(self, on_a_card):
        def steps(rig):
            running = yield from loaded_and_activated(
                rig.card, waiting_for_nobody()
            )
            job = yield from rig.card.execute(running, bytes(16), 16)
            yield from rig.card.abort(job)
            yield from rig.card.deactivate(running)
            return (yield from failure_of(rig.card.wait(job))).status

        assert on_a_card(steps) == accelerator_response.STATUS_ABORTED


class TestWhenAUserIsHandedWhatIsAnothers:
    def test_it_is_refused_before_the_card_is_asked(self, on_a_card):
        def steps(rig):
            spam = yield from rig.card.open_channel()
            eggs = yield from rig.card.open_channel()
            spams = yield from loaded_and_activated(spam, adding(1))
            handle = yield from spam.load(adding(1))
            errors = yield from failures_of(
                eggs.activate(handle),
                eggs.run(spams, a_float(0.5), FLOAT),
                eggs.deactivate(spams),
                rig.card.deactivate(spams),
                kind=ValueError,
            )
            return errors, (yield from spam.run(spams, a_float(0.5), FLOAT))

        errors, answer = on_a_card(steps)

        assert all("another user" in str(error) for error in errors)
        assert answer == a_float(1.5)


class TestWhenAUserLeavesWithActivationsAndRunsUnderWay:
    def test_its_engines_are_idle_and_another_users_run_goes_on(
        self, on_a_card
    ):
        def steps(rig):
            eggss = yield from loaded_and_activated(
                rig.card, waiting_for_a_word(10)
            )
            job = yield from rig.card.execute(eggss, a_float(0.5), FLOAT)
            spam = yield from rig.card.open_channel()
            jobs = []
            for program in (waiting_for_nobody(), adding(1)):
                activation = yield from loaded_and_activated(spam, program)
                length = 16 if not jobs else FLOAT
                jobs.append(
                    (yield from spam.execute(activation, bytes(length), length))
                )
            yield from spam.close()
            for lost in jobs:
                error = yield from failure_of(spam.wait(lost), ValueError)
                assert "closed" in str(error)
            idle = (yield from rig.card.identify()).idle_engines
            yield from rig.engines.let_go_on(*eggss.engines)
            return idle, (yield from rig.card.wait(job))

        assert on_a_card(steps, engines=3) == (2, a_float(10.5))


class TestWhenTheCardIsResetUnderAnActivation:
    # As long as a card's host runs, it asks for things at any moment.
    RESETS = ("the runtime", "somebody else")

    @pytest.mark.parametrize("by", RESETS)
    def test_it_is_stale_whatever_the_number_names_now(self, on_a_card, by):
        def steps(rig):
            card = rig.card
            # It counts its handles from 1 again, whoever had it before.
            yield from card.reset()
            before = yield from loaded_and_activated(card, adding(1))
            yield from reset(card, by=by)
            after = yield from loaded_and_activated(card, adding(10))
            assert int(after) == int(before)
            errors = yield from failures_of(
                card.run(before, a_float(0.5), FLOAT),
                card.deactivate(before),
                kind=sp.StaleHandle,
            )
            return errors, (yield from card.run(after, a_float(0.5), FLOAT))

        errors, answer = on_a_card(steps)

        assert all("activate it" in str(error) for error in errors)
        assert answer == a_float(10.5)

    @pytest.mark.parametrize("on_its_way", [True, False])
    @pytest.mark.parametrize("by", RESETS)
    def test_at_any_moment_of_a_run_or_an_activate_no_other_is_named(
        self, on_a_card, by, on_its_way
    ):
        def steps(rig):
            card = rig.card
            lost = 0
            moments = moments_of_a_reset(rig)
            for moment in moments:
                for use in (run_with_a_half, activated_and_run):
                    # It counts its handles from 1 again.
                    yield from card.reset()
                    handle = yield from card.load(adding(1))
                    try:
                        answer = yield from with_in_the_middle(
                            use(card, handle),
                            reset_and_loaded(card, adding(10), by=by),
                            after=moment,
                            on_its_way=on_its_way,
                        )
                    except (sp.StaleHandle, sp.CardWasReset):
                        lost += 1
                    else:
                        assert answer == a_float(1.5)
                    # Whatever it was sent, it gets to. It did nothing for it.
                    yield sp.wait(activations_play.LONG_ENOUGH)
                    assert (yield from card.identify()).idle_engines == 2
                    after = yield from card.load(adding(20))
                    assert (yield from run_with_a_half(card, after)) == a_float(
                        20.5
                    )
            return lost, len(moments)

        lost, resets = on_a_card(steps)

        # Not twice for each: a run that is over by then has its answer.
        assert lost >= resets

    @pytest.mark.parametrize("use", ["a load", "an unload", "a question"])
    @pytest.mark.parametrize("by", RESETS)
    def test_at_any_moment_of_what_else_it_is_asked_nobody_waits_for_ever(
        self, on_a_card, by, use
    ):
        steps_of = {
            "a load": lambda card, handle: card.load(adding(1)),
            "an unload": lambda card, handle: card.unload(handle),
            "a question": lambda card, handle: card.identify(),
        }

        def steps(rig):
            card = rig.card
            lost = 0
            for moment in moments_of_a_reset(rig):
                for on_its_way in (True, False):
                    handle = yield from card.load(adding(1))
                    try:
                        yield from with_in_the_middle(
                            steps_of[use](card, handle),
                            reset(card, by=by),
                            after=moment,
                            on_its_way=on_its_way,
                        )
                    except (sp.StaleHandle, sp.CardWasReset):
                        lost += 1
                    else:
                        # Nor does it run out of room for what was loaded.
                        yield from card.reset()
                    after = yield from card.load(adding(10))
                    assert (yield from run_with_a_half(card, after)) == a_float(
                        10.5
                    )
                    yield from card.unload(after)
            return lost

        assert on_a_card(steps) > 0

    @pytest.mark.parametrize("by", RESETS)
    def test_a_question_behind_a_run_that_never_ends_does_not_wait_on(
        self, on_a_card, by
    ):
        def steps(rig):
            card = rig.card
            waits = yield from card.load(waiting_for_nobody())
            yield from card.execute(waits, bytes(16), 16)
            return (
                yield from failure_of(
                    # Long after it was sent.
                    with_in_the_middle(
                        card.identify(), reset(card, by=by), after=50
                    ),
                    sp.CardWasReset,
                )
            )

        assert "reset before it answered" in str(on_a_card(steps))

    @pytest.mark.parametrize("by", RESETS)
    def test_a_program_the_card_had_loaded_just_before_is_stale_too(
        self, on_a_card, by
    ):
        def steps(rig):
            card = rig.card
            # It counts its handles from 1 again.
            yield from card.reset()
            loading = yield from card.start_load(adding(1))
            yield sp.wait(activations_play.LONG_ENOUGH)
            handle = yield from with_in_the_middle(
                card.finish_load(loading),
                reset_and_loaded(card, adding(10), by=by),
                # The answer has been read, and the card is to be told.
                after=2,
            )
            return (
                yield from failure_of(
                    run_with_a_half(card, handle), sp.StaleHandle
                )
            )

        assert on_a_card(steps)

    @pytest.mark.parametrize("on_its_way", [True, False])
    @pytest.mark.parametrize("by", RESETS)
    def test_at_any_moment_a_channels_user_hears_that_it_is_lost(
        self, on_a_card, by, on_its_way
    ):
        def steps(rig):
            lost = 0
            moments = moments_of_a_reset(rig)
            for moment in moments:
                for use in (run_with_a_half, activated_and_run):
                    channel = yield from rig.card.open_channel()
                    handle = yield from channel.load(adding(1))
                    try:
                        answer = yield from with_in_the_middle(
                            use(channel, handle),
                            reset_and_loaded(rig.card, adding(10), by=by),
                            after=moment,
                            on_its_way=on_its_way,
                        )
                    except sp.ChannelLost:
                        lost += 1
                    else:
                        assert answer == a_float(1.5)
                    yield from channel.close()
            return lost, len(moments)

        lost, resets = on_a_card(steps)

        assert lost >= resets

    @pytest.mark.parametrize("use", ["a run", "an abort"])
    @pytest.mark.parametrize("by", RESETS)
    def test_at_any_moment_whoever_has_the_channel_next_is_let_be(
        self, on_a_card, by, use
    ):
        steps_of = {"a run": activated_and_run, "an abort": run_and_aborted}

        def another_comes(card, came):
            yield from reset(card, by=by)
            eggs = yield from card.open_channel()
            came.append((eggs, (yield from eggs.load(adding(10)))))

        def steps(rig):
            card = rig.card
            for moment in moments_of_a_reset(rig):
                spam = yield from card.open_channel()
                handle = yield from spam.load(adding(1))
                came = []
                try:
                    yield from with_in_the_middle(
                        steps_of[use](spam, handle),
                        another_comes(card, came),
                        after=moment,
                        on_its_way=False,
                    )
                except sp.ChannelLost:
                    assert came
                # Whatever was sent, the card gets to.
                yield sp.wait(activations_play.LONG_ENOUGH)
                for eggs, tens in came:
                    assert (yield from run_with_a_half(eggs, tens)) == a_float(
                        10.5
                    )
                yield from card.reset()
            return True

        assert on_a_card(steps)

    @pytest.mark.parametrize("by", RESETS)
    def test_on_a_channel_the_channel_went_too_and_says_so(self, on_a_card, by):
        def steps(rig):
            channel = yield from rig.card.open_channel()
            running = yield from loaded_and_activated(channel, adding(1))
            handle = yield from channel.load(adding(1))
            yield from reset(rig.card, by=by)
            return (
                yield from failures_of(
                    channel.run(running, a_float(0.5), FLOAT),
                    channel.deactivate(running),
                    channel.activate(handle),
                    kind=sp.ChannelLost,
                )
            )

        assert len(on_a_card(steps)) == 3

    @the_user
    def test_a_deactivate_behind_a_run_that_never_ends_does_not_wait_on(
        self, on_a_card, whose
    ):
        def steps(rig):
            user = yield from rig.user(whose)
            running = yield from loaded_and_activated(
                user, waiting_for_nobody()
            )
            job = yield from user.execute(running, bytes(16), 16)
            yield from failure_of(
                with_in_the_middle(
                    user.deactivate(running),
                    reset_through_its_register(activations_play.REGISTERS),
                    # Long after it was sent.
                    after=50,
                ),
                sp.CardWasReset,
            )
            yield from failure_of(user.wait(job), sp.CardWasReset)
            return True

        assert on_a_card(steps)


#: How many operations the host does of the one before it goes on with the
#: other: 99 are all there are.
TURNS = (1, 3, 99)
#: How a card comes back, and what its host may ask of it meanwhile: steps.
BROUGHT_BACK = {
    "it is reset": lambda card: card.reset(),
    "it is recovered": lambda card: reset_and_recovered(card),
}
USES = {
    "a run": lambda card, handle: run_with_a_half(card, handle),
    "a load": lambda card, handle: card.load(adding(10)),
}


class TestWhenAHostGoesOnWhileItResetsItsCard:
    # 🧵 One script does both, in turns.
    @pytest.mark.parametrize("turn", TURNS)
    @pytest.mark.parametrize("use", USES)
    @pytest.mark.parametrize("how", BROUGHT_BACK)
    def test_what_it_asks_meanwhile_is_done_or_lost_and_the_card_goes_on(
        self, on_a_card, how, use, turn
    ):
        def steps(rig):
            card = rig.card
            lost = 0
            for moment in moments_of_a_start(rig):
                # So that the rings are somewhere else than at their start.
                handle = yield from card.load(adding(1))
                outcomes = yield from in_turns(
                    BROUGHT_BACK[how](card),
                    USES[use](card, handle),
                    after=moment,
                    turn=turn,
                )
                lost += isinstance(
                    outcomes[1], (sp.StaleHandle, sp.CardWasReset)
                )
                if isinstance(outcomes[0], Exception):
                    # The other brought it back first.
                    assert isinstance(outcomes[0], sp.CardWasReset)
                yield sp.wait(activations_play.LONG_ENOUGH)
                after = yield from card.load(adding(20))
                assert (yield from run_with_a_half(card, after)) == a_float(
                    20.5
                )
            return lost

        assert on_a_card(steps) > 0

    def test_a_request_sent_to_its_end_in_the_middle_of_the_start_is_lost(
        self, on_a_card
    ):
        def steps(rig):
            card = rig.card
            # Of a run's operations the third looks for room in the ring, the
            # fourth writes the request, and the fifth rings. Each stops before
            # one, and goes on, some to after the last.
            for sent, rest in ((3, 5), (4, 4), (5, 3), (5, 1)):
                for started in moments_of_a_start(rig):
                    handle = yield from card.load(adding(1))
                    outcomes = yield from in_turns(
                        run_with_a_half(card, handle),
                        card.reset(),
                        after=sent,
                        turn=1,
                        first=started,
                        rest=rest,
                    )
                    assert outcomes[1] is None
                    assert isinstance(
                        outcomes[0], (sp.StaleHandle, sp.CardWasReset)
                    )
                    yield sp.wait(activations_play.LONG_ENOUGH)
                    after = yield from card.load(adding(20))
                    assert (yield from run_with_a_half(card, after)) == a_float(
                        20.5
                    )
            return True

        assert on_a_card(steps)

    @pytest.mark.parametrize("turn", TURNS)
    def test_two_resets_at_once_are_one(self, on_a_card, turn):
        def steps(rig):
            card = rig.card
            for moment in moments_of_a_start(rig):
                before = card.life
                outcomes = yield from in_turns(
                    card.reset(), card.reset(), after=moment, turn=turn
                )
                refused = sum(
                    isinstance(each, sp.CardWasReset) for each in outcomes
                )
                assert card.life - before == 2 - refused
                after = yield from card.load(adding(20))
                assert (yield from run_with_a_half(card, after)) == a_float(
                    20.5
                )
            return True

        assert on_a_card(steps)


def moments_of_a_start(rig):
    """How many of the operations that start the card of `rig` again come
    before the first of what the host does beside it, for each time it does."""
    return range(40) if not rig.slow_to_boot else (0, 3, 9)


def reset_and_recovered(card):
    """Have the `card` reset behind its back, and its runtime recover it."""
    yield from reset_through_its_register(activations_play.REGISTERS)
    yield from card.recover()


def in_turns(one, other, *, after, turn, first=0, rest=0):
    """Carry out the steps `one`, and the steps `other` beside them once so
    many of the first's operations have been: one operation of the first and
    then `turn` of the other's, again and again. Before that, `first` of the
    other's and then `rest` of the first's. Returns what each returned or
    raised."""
    outcomes = [None, None]
    under_way = {0: (one, None)}
    done = 0
    is_alone = True
    while under_way or is_alone:
        turns = [0, *[1] * turn]
        if is_alone and (done == after or not under_way):
            under_way[1] = (other, None)
            is_alone = False
            turns = [*[1] * first, *[0] * rest, *[1] * turn]
        for which in turns:
            if which not in under_way:
                continue
            steps, answer = under_way[which]
            try:
                operation = steps.send(answer)
            except StopIteration as end:
                outcomes[which] = end.value
                del under_way[which]
            except (sp.StaleHandle, sp.CardWasReset) as error:
                outcomes[which] = error
                del under_way[which]
            else:
                under_way[which] = (steps, (yield operation))
        done += 1
    return outcomes


def moments_of_a_reset(rig):
    """How many of the host's operations come before a reset, of those that
    `activated_and_run` is made of, for each reset that the card of `rig` is
    given. The operations are the same on every kind of card."""
    if not rig.slow_to_boot:
        return range(40)
    # Its boots, one for each reset, make this card many times slower than the
    # rest together. What the runtime does at each operation, the others have
    # shown, so this one is reset only where its firmware is met at something
    # else.
    return (
        2,  # Nothing has been sent: it sleeps.
        18,  # The ACTIVATE's doorbell has just rung.
        32,  # The EXECUTE's has.
        35,  # The run's answer has just come, and it is still busy after it.
        36,  # The same, but the reset comes at another of its accesses.
    )


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def loaded_and_activated(user, image):
    """Load `image` as `user`, and activate it. Returns the activation."""
    return (yield from user.activate((yield from user.load(image))))


def run_with_a_half(user, handle):
    """Run the program `handle` with 0.5. Returns the output."""
    return (yield from user.run(handle, a_float(0.5), FLOAT))


def activated_and_run(user, handle):
    """Activate the program `handle`, run it with 0.5, and deactivate it.
    Returns the output."""
    running = yield from user.activate(handle)
    answer = yield from user.run(running, a_float(0.5), FLOAT)
    yield from user.deactivate(running)
    return answer


def two_runs(rig, user):
    """Start two runs of `user`'s with 0.5, each on an activation of its own:
    one that adds 1 once it is let go on, and then one that adds 10. Returns
    their jobs when the later is over and answered, and the number of the
    engine that the first is on."""
    waits = yield from loaded_and_activated(user, waiting_for_a_word(1))
    adds = yield from loaded_and_activated(user, adding(10))
    first = yield from user.execute(waits, a_float(0.5), FLOAT)
    later = yield from user.execute(adds, a_float(0.5), FLOAT)
    yield sp.wait(activations_play.LONG_ENOUGH)
    assert rig.engines.running() == {*waits.engines}
    return first, later, *waits.engines


def run_and_aborted(user, handle):
    """Start a run of the program `handle`, and have it stopped."""
    job = yield from user.execute(handle, a_float(0.5), FLOAT)
    yield from user.abort(job)


def reset(card, *, by):
    """Have the `card` reset by its runtime or behind its back."""
    if by == "the runtime":
        yield from card.reset()
    else:
        yield from reset_through_its_register(activations_play.REGISTERS)


def reset_and_loaded(card, image, *, by):
    """Have the `card` reset, and then load `image` twice: its handles are the
    first two numbers, which others may have had before the reset."""
    yield from reset(card, by=by)
    for _ in range(2):
        yield from card.load(image)


def with_in_the_middle(steps, others, *, after, on_its_way=True):
    """Carry out `steps`, and the `others` once so many of the operations of
    `steps` have been: the next is on its way by then, or, if it is not
    `on_its_way`, not decided. Returns what `steps` return."""
    answer = None
    done = 0
    while True:
        if done == after and not on_its_way:
            yield from others
        try:
            operation = steps.send(answer)
        except StopIteration as end:
            return end.value
        if done == after and on_its_way:
            yield from others
        answer = yield operation
        done += 1


def failures_of(*uses, kind=sp.AcceleratorError):
    """Steps that carry out each of `uses` and return the errors of `kind`
    they raise, or fail if one raises none."""
    errors = []
    for steps in uses:
        errors.append((yield from failure_of(steps, kind)))
    return errors


def failure_of(steps, kind=sp.AcceleratorError):
    """Steps that carry out `steps` and return the error of `kind` they
    raise, or fail if they raise none."""
    try:
        yield from steps
    except kind as error:
        return error
    raise AssertionError(f"It was done, and should have raised {kind}.")
