"""🧵 A user of a card has an engine set aside for its program.

The runtime's `activate` asks the card for an idle tensor engine and gives an
activation, a handle that a run names in its program's place
(docs/models/card-engines.md). Then a run does not wait for another
workload's, nor for another activation's of the same user. What the card owes
a host that activates is the engines' contract
(test_accelerator_engines_contract.py), and this is what the runtime makes of
it. A user is a `Card` or a `CardChannel`, and most of it is true of both.

Every test runs with each kind of card (card_kinds.py): with 🎭 the stand-in
for a card's firmware and with the real thing, the Zephyr application.
"""

import struct
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_kinds import CARD_KINDS, ZEPHYR, programs_of
from card_programs import (
    FLOAT,
    adding,
    waiting_for_a_word,
    waiting_for_nobody,
)
from engines_at_work import EnginesAtWork
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    card_registers,
)
from socpuppet.regs import accelerator_response

pytestmark = pytest.mark.platform

NO_ENGINE = accelerator_response.STATUS_NO_ENGINE
BAD_HANDLE = accelerator_response.STATUS_BAD_HANDLE
#: Longer than any firmware takes to do a request it is sent, to start a run,
#: or to end one.
LONG_ENOUGH = sp.ms(1)
#: The two kinds of user: the card itself, and one with a data channel.
USERS = ("the card's", "a channel's")
the_user = pytest.mark.parametrize("whose", USERS)


class Rig(NamedTuple):
    """What the steps of a test have to work with."""

    card: sp.Card
    engines: EnginesAtWork
    #: Which of `CARD_KINDS` the card is.
    kind: str

    def user(self, whose):
        """A user of the card, one of `USERS`."""
        if whose == "the card's":
            return self.card
        return (yield from self.card.open_channel())


@pytest.fixture(params=CARD_KINDS)
def on_a_card(request, firmware):
    """Runs `steps(rig)` as the host of a card that has two data channels and
    so many `engines`. Returns what they return."""
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(steps, *, engines=2):
        returned = []

        def host():
            card = yield from bring_up_the_card(images=images)
            engines_at_work = EnginesAtWork(board.card, board.platform)
            rig = Rig(card, engines_at_work, request.param)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host,
            firmware=programs.script,
            boot=programs.boot,
            channels=2,
            engines=engines,
        )
        board.platform.build()
        programs.load(board.platform, board.card)
        board.platform.run_until(lambda: bool(returned), timeout=sp.s(5))
        assert returned, "The host's script did not get to its end."
        return returned[0]

    return run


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
            yield sp.wait(LONG_ENOUGH)
            yield from card.abort(later)
            stopped = yield from failures_of(card.wait(later), card.wait(first))
            again = yield from card.execute(eggss, a_float(0.5), FLOAT)
            yield sp.wait(LONG_ENOUGH)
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
                yield sp.wait(LONG_ENOUGH)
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

    def test_at_any_moment_of_a_run_or_an_activate_no_other_is_named(
        self, on_a_card
    ):
        def steps(rig):
            card = rig.card
            lost = 0
            moments = moments_of_a_reset(rig.kind)
            for moment in moments:
                handle = yield from card.load(adding(1))
                for use in (
                    activated_and_run(card, handle),
                    card.run(handle, a_float(0.5), FLOAT),
                ):
                    try:
                        answer = yield from with_in_the_middle(
                            use,
                            reset_through_its_register(card_registers(0)),
                            after=moment,
                        )
                    except (sp.StaleHandle, sp.CardWasReset):
                        lost += 1
                        handle = yield from card.load(adding(1))
                    else:
                        assert answer == a_float(1.5)
            return lost, len(moments)

        lost, resets = on_a_card(steps)

        # Not twice for each: a run that is over by then has its answer.
        assert lost >= resets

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
                    reset_through_its_register(card_registers(0)),
                    # Long after it was sent.
                    after=50,
                ),
                sp.CardWasReset,
            )
            yield from failure_of(user.wait(job), sp.CardWasReset)
            return True

        assert on_a_card(steps)


def moments_of_a_reset(kind):
    """How many of the host's operations come before a reset, of those that
    `activated_and_run` is made of, for each reset that a card of `kind` is
    given. The operations are the same on every kind of card."""
    if kind != ZEPHYR:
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
    yield sp.wait(LONG_ENOUGH)
    assert rig.engines.running() == {*waits.engines}
    return first, later, *waits.engines


def reset(card, *, by):
    """Have the `card` reset by its runtime or behind its back."""
    if by == "the runtime":
        yield from card.reset()
    else:
        yield from reset_through_its_register(card_registers(0))


def with_in_the_middle(steps, others, *, after):
    """Carry out `steps`, and the `others` once so many of the operations of
    `steps` have been. Returns what `steps` return."""
    answer = None
    done = 0
    while True:
        try:
            operation = steps.send(answer)
        except StopIteration as end:
            return end.value
        if done == after:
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
