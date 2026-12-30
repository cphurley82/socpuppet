"""🧵 Several users of one card, each with a channel of its own.

A program on the card's host asks the runtime for a channel
(`Card.open_channel`), and loads and runs its programs there beside
whoever else uses the card (docs/models/accelerator-card.md, "Several users
of one card"). Here the host is scripted, and the card is of each kind there
is (card_kinds.py): 🎭 the stand-in for its firmware answers, or the Zephyr
application does (users_play.py). The same tests run in the QEMU guest, over
the card's Linux driver (test_qemu_guest_shares_a_card.py). What the card owes a channel's user is the channels'
contract (test_accelerator_channels_contract.py).
"""

import struct

import pytest

import socpuppet as sp
import users_play
from card_programs import (
    FLOAT,
    adding,
    exporting,
    taking,
    waiting_for_nobody,
)
from fake_card import AReadyFabric
from socpuppet import tensor_operations
from socpuppet.accelerator_host import LOOK_AGAIN, reset_through_its_register
from socpuppet.regs import accelerator_response, accelerator_rings

pytestmark = pytest.mark.platform

#: Enough of the host's memory to boot a card and for a user or two, and not
#: for the rings and buffers of `MANY_USERS`.
ROOM = 12 * 1024
MANY_USERS = 16

play = users_play.play


class TestWhenTwoUsersOfACardRunDifferentProgramsAtOnce:
    def test_each_gets_the_output_of_its_own(self, play):
        def steps(card):
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            adds_one = yield from spam.load(adding(1))
            adds_ten = yield from eggs.load(adding(10))
            # Both are under way before either is waited for, and each is
            # its channel's second request, so that their IDs are the same.
            spams = yield from spam.execute(adds_one, a_float(0.5), FLOAT)
            eggss = yield from eggs.execute(adds_ten, a_float(0.5), FLOAT)
            return (
                (yield from eggs.wait(eggss)),
                (yield from spam.wait(spams)),
            )

        assert play(steps) == (a_float(10.5), a_float(1.5))

    def test_the_card_itself_can_be_a_third(self, play):
        def steps(card):
            spam = yield from card.open_channel()
            adds_one = yield from spam.load(adding(1))
            adds_ten = yield from card.load(adding(10))
            spams = yield from spam.execute(adds_one, a_float(0.5), FLOAT)
            cards = yield from card.execute(adds_ten, a_float(0.5), FLOAT)
            return (
                (yield from card.wait(cards)),
                (yield from spam.wait(spams)),
            )

        assert play(steps) == (a_float(10.5), a_float(1.5))


class TestWhenAUserWaitsForItsRun:
    def test_its_channels_interrupt_wakes_it(self, play):
        def steps(card, clock):
            channel = yield from card.open_channel()
            handle = yield from channel.load(waiting_for_nobody())
            job = yield from channel.execute(handle, bytes(16), 16)
            yield sp.wait(users_play.LONG_ENOUGH)
            yield from channel.abort(job)
            aborted_at = clock()
            yield from failure_of(channel.wait(job), sp.AcceleratorError)
            return clock() - aborted_at

        # And not the runtime's looking again after a while.
        assert play(steps, with_a_clock=True) < LOOK_AGAIN


class TestWhenAUserIsHandedWhatIsAnothers:
    # 🎓 The card would refuse such a handle, but a run's ID, which each
    # channel counts for itself, may well be one of the user's own.
    @pytest.mark.parametrize("user", ["another channel's", "the card's"])
    def test_a_handle_or_a_run_is_refused_before_the_card_is_asked(
        self, play, user
    ):
        def steps(card):
            owner = yield from card.open_channel()
            other = yield from card.open_channel()
            asks = {"another channel's": other, "the card's": card}[user]
            handle = yield from owner.load(adding(1))
            job = yield from owner.execute(handle, a_float(0.5), FLOAT)
            loading = yield from owner.start_load(adding(1))
            for use in (
                asks.execute(handle, a_float(0.5), FLOAT),
                asks.unload(handle),
                asks.finished(job),
                asks.wait(job),
                asks.abort(job),
                asks.finish_load(loading),
            ):
                error = yield from failure_of(use, ValueError)
                assert "another user" in str(error)
            # Nor has any of it been done to the owner's.
            yield from owner.finish_load(loading)
            return (yield from owner.wait(job))

        assert play(steps) == a_float(1.5)

    def test_a_handle_of_the_cards_own_is_refused_on_a_channel(self, play):
        def steps(card):
            handle = yield from card.load(adding(1))
            channel = yield from card.open_channel()
            return (yield from failure_of(channel.unload(handle), ValueError))

        assert "another user" in str(play(steps))


class TestWhenAUserLoadsAProgramThatReachesOtherCards:
    def test_it_is_loaded_once_the_cards_fabric_is_ready(self, play):
        program = sp.Program()
        x = program.input(16)
        program.step(tensor_operations.RELU, [program.peer(7, 0, 16)], x)
        program.output(x)

        def steps(card):
            channel = yield from card.open_channel()
            yield from failure_of(
                channel.load(program.image()), sp.FabricNotReady
            )
            card.fabric = AReadyFabric()
            return (yield from channel.load(program.image()))

        assert play(steps) != 0


class TestWhenTheCardHasNoRoomForAUsersProgram:
    def test_with_the_cards_one_export_window_anothers_it_says_so(self, play):
        def steps(card):
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            yield from spam.load(exporting().image())
            return (
                yield from failure_of(
                    eggs.load(exporting().image()), sp.AcceleratorError
                )
            )

        refusal = play(steps)

        assert refusal.status == accelerator_response.STATUS_NO_ROOM
        assert "one export window" in str(refusal)

    def test_a_program_that_exports_nothing_is_not_told_of_the_window(
        self, play
    ):
        def steps(card):
            channel = yield from card.open_channel()
            card_memory = (yield from channel.identify()).memory_size
            return (
                yield from failure_of(
                    channel.load(taking(card_memory)), sp.AcceleratorError
                )
            )

        refusal = play(steps)

        assert refusal.status == accelerator_response.STATUS_NO_ROOM
        assert "memory" in str(refusal)
        assert "window" not in str(refusal)


class TestWhenAUserAbortsItsRun:
    def test_it_ends_aborted_and_the_others_is_done(self, play):
        def steps(card):
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            waits = yield from spam.load(waiting_for_nobody())
            adds = yield from eggs.load(adding(10))
            spams = yield from spam.execute(waits, bytes(16), 16)
            eggss = yield from eggs.execute(adds, a_float(0.5), FLOAT)
            yield from spam.abort(spams)
            failure = yield from failure_of(
                spam.wait(spams), sp.AcceleratorError
            )
            return failure.status, (yield from eggs.wait(eggss))

        assert play(steps) == (
            accelerator_response.STATUS_ABORTED,
            a_float(10.5),
        )


class TestWhenAUserClosesItsChannel:
    def test_its_programs_are_gone_and_their_memory_is_free(self, play):
        def steps(card):
            before = yield from card.identify()
            channel = yield from card.open_channel()
            yield from channel.load(taking(1024))
            yield from channel.close()
            return before, (yield from card.identify())

        before, after = play(steps)

        assert after == before

    def test_in_the_middle_of_its_own_run_the_others_finishes(self, play):
        def steps(card):
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            waits = yield from spam.load(waiting_for_nobody())
            adds = yield from eggs.load(adding(10))
            yield from spam.execute(waits, bytes(16), 16)
            yield sp.wait(users_play.LONG_ENOUGH)
            job = yield from eggs.execute(adds, a_float(0.5), FLOAT)
            yield from spam.close()
            return (yield from eggs.wait(job))

        assert play(steps) == a_float(10.5)

    def test_while_the_other_has_runs_under_way_they_finish(self, play):
        inputs = [0.5, 1.5, 2.5]

        def steps(card):
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            adds = yield from eggs.load(adding(10))
            jobs = []
            for each in inputs:
                jobs.append(
                    (yield from eggs.execute(adds, a_float(each), FLOAT))
                )
            yield from spam.close()
            outputs = []
            for job in jobs:
                outputs.append((yield from eggs.wait(job)))
            return outputs

        assert play(steps) == [a_float(10 + each) for each in inputs]

    def test_the_hosts_memory_it_had_is_the_drivers_again(self, play):
        def steps(card):
            for _ in range(MANY_USERS):
                channel = yield from card.open_channel()
                handle = yield from channel.load(adding(1))
                # A run that is not waited for keeps its buffers.
                yield from channel.execute(handle, a_float(0.5), FLOAT)
                yield from channel.close()
            return "the end"

        assert play(steps, memory_size=ROOM) == "the end"

    def test_the_next_to_open_one_has_the_lowest_that_is_free(self, play):
        def steps(card):
            yield from card.open_channel()
            yield from card.open_channel()
            third = yield from card.open_channel()
            all_three = yield from enabled_channels(3)
            yield from third.close()
            second = yield from enabled_channels(3)
            yield from card.open_channel()
            return all_three, second, (yield from enabled_channels(3))

        assert play(steps, channels=3) == ([1, 2, 3], [1, 2], [1, 2, 3])

    def test_closing_it_again_does_nothing_to_whoever_has_it_next(self, play):
        def steps(card):
            spam = yield from card.open_channel()
            yield from spam.close()
            eggs = yield from card.open_channel()
            yield from spam.close()
            handle = yield from eggs.load(adding(10))
            return (yield from eggs.run(handle, a_float(0.5), FLOAT))

        assert play(steps) == a_float(10.5)


class TestWhenACardIsAskedToDoStepsWithAChannel:
    def test_it_gives_what_they_return_and_closes_the_channel(self, play):
        def adding_one(channel):
            handle = yield from channel.load(adding(1))
            return (yield from channel.run(handle, a_float(0.5), FLOAT))

        def steps(card):
            output = yield from card.with_channel(adding_one)
            return output, (yield from enabled_channels(2))

        assert play(steps) == (a_float(1.5), [])

    def test_steps_that_fail_leave_no_channel_open_either(self, play):
        def failing(channel):
            yield from channel.load(b"spam")

        def steps(card):
            failure = yield from failure_of(
                card.with_channel(failing), sp.AcceleratorError
            )
            return failure.status, (yield from enabled_channels(2))

        assert play(steps) == (accelerator_response.STATUS_BAD_PROGRAM, [])


class TestWhenAUserUsesAChannelItHasClosed:
    def test_it_is_told_that_it_closed_it(self, play):
        def steps(card):
            channel = yield from card.open_channel()
            handle = yield from channel.load(adding(1))
            job = yield from channel.execute(handle, a_float(0.5), FLOAT)
            yield from channel.close()
            errors = []
            for use in (
                channel.load(adding(1)),
                channel.execute(handle, a_float(0.5), FLOAT),
                channel.wait(job),
                channel.abort(job),
            ):
                errors.append((yield from failure_of(use, ValueError)))
            return errors

        for error in play(steps):
            assert "closed" in str(error)


class TestWhileARunOfOneUserNeverEnds:
    def test_another_comes_loads_a_program_and_goes(self, play):
        def steps(card):
            eggs = yield from card.open_channel()
            waits = yield from eggs.load(waiting_for_nobody())
            job = yield from eggs.execute(waits, bytes(16), 16)
            yield sp.wait(users_play.LONG_ENOUGH)
            spam = yield from card.open_channel()
            yield from spam.load(adding(1))
            yield from spam.close()
            return (yield from eggs.finished(job))

        has_ended = play(steps)

        assert not has_ended

    def test_the_run_of_another_is_done_once_it_is_stopped(self, play):
        def steps(card):
            eggs = yield from card.open_channel()
            waits = yield from eggs.load(waiting_for_nobody())
            job = yield from eggs.execute(waits, bytes(16), 16)
            yield sp.wait(users_play.LONG_ENOUGH)
            spam = yield from card.open_channel()
            adds_ten = yield from spam.load(adding(10))
            spams = yield from spam.execute(adds_ten, a_float(0.5), FLOAT)
            yield from eggs.abort(job)
            return (yield from spam.wait(spams))

        assert play(steps) == a_float(10.5)


#: What ends a card's every channel, whoever does it: steps, given the card.
ENDS = {
    "its runtime resets it": lambda card: card.reset(),
    "somebody else resets it": lambda card: reset_through_its_register(
        users_play.REGISTERS
    ),
    "its runtime closes it": lambda card: card.close(),
}


class TestWhenACardGoesFromUnderTwoUsers:
    @pytest.mark.parametrize("end", ENDS)
    def test_each_run_that_was_under_way_is_lost_and_its_wait_says_so(
        self, play, end
    ):
        def steps(card):
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            waits = yield from spam.load(waiting_for_nobody())
            adds = yield from eggs.load(adding(10))
            jobs = {
                spam: (yield from spam.execute(waits, bytes(16), 16)),
                eggs: (yield from eggs.execute(adds, a_float(0.5), FLOAT)),
            }
            yield sp.wait(users_play.LONG_ENOUGH)
            yield from ENDS[end](card)
            errors = []
            for channel, job in jobs.items():
                assert (yield from channel.finished(job))
                errors.append(
                    (yield from failure_of(channel.wait(job), sp.ChannelLost))
                )
            return errors

        done = "closed" if end == "its runtime closes it" else "reset"
        for error in play(steps):
            assert f"The card was {done}" in str(error)

    @pytest.mark.parametrize("end", [*ENDS, "its user closes its channel"])
    def test_an_output_not_fetched_before_it_is_lost_with_its_buffer(
        self, play, end
    ):
        def steps(card):
            channel = yield from card.open_channel()
            handle = yield from channel.load(adding(1))
            job = yield from channel.execute(handle, a_float(0.5), FLOAT)
            while not (yield from channel.finished(job)):
                yield from channel.interrupted()
            if end in ENDS:
                yield from ENDS[end](card)
                yield from failure_of(channel.wait(job), sp.ChannelLost)
            else:
                yield from channel.close()
                yield from failure_of(channel.wait(job), ValueError)
            return "the end"

        assert play(steps) == "the end"

    @pytest.mark.parametrize("end", ENDS)
    def test_nothing_more_can_be_asked_on_a_channel(self, play, end):
        def steps(card):
            channel = yield from card.open_channel()
            handle = yield from channel.load(adding(1))
            yield from ENDS[end](card)
            for use in (
                channel.load(adding(1)),
                channel.unload(handle),
                channel.execute(handle, a_float(0.5), FLOAT),
                channel.identify(),
            ):
                yield from failure_of(use, sp.ChannelLost)
            return "the end"

        assert play(steps) == "the end"

    def test_a_load_that_was_under_way_is_lost_too(self, play):
        def steps(card):
            channel = yield from card.open_channel()
            loading = yield from channel.start_load(adding(1))
            yield from reset_through_its_register(users_play.REGISTERS)
            return (
                yield from failure_of(
                    channel.finish_load(loading), sp.ChannelLost
                )
            )

        assert play(steps)

    @pytest.mark.parametrize(
        "end", ["its runtime resets it", "somebody else resets it"]
    )
    def test_the_card_has_every_channel_to_give_again(self, play, end):
        def steps(card):
            yield from card.open_channel()
            yield from card.open_channel()
            yield from ENDS[end](card)
            spam = yield from card.open_channel()
            yield from card.open_channel()
            handle = yield from spam.load(adding(1))
            return (yield from spam.run(handle, a_float(0.5), FLOAT))

        assert play(steps) == a_float(1.5)

    def test_what_a_user_from_before_does_reaches_no_user_after(self, play):
        def steps(card):
            before = yield from card.open_channel()
            handle = yield from before.load(waiting_for_nobody())
            old = yield from before.execute(handle, bytes(16), 16)
            yield from card.reset()
            after = yield from card.open_channel()
            handle = yield from after.load(waiting_for_nobody())
            new = yield from after.execute(handle, bytes(16), 16)
            yield from failure_of(before.abort(old), sp.ChannelLost)
            yield from failure_of(before.wait(old), sp.ChannelLost)
            yield from before.close()
            yield sp.wait(users_play.LONG_ENOUGH)
            is_finished = yield from after.finished(new)
            yield from after.abort(new)
            failure = yield from failure_of(
                after.wait(new), sp.AcceleratorError
            )
            return is_finished, failure.status

        assert play(steps) == (False, accelerator_response.STATUS_ABORTED)

    def test_their_memory_on_the_host_is_the_drivers_again(self, play):
        def steps(card):
            for _ in range(MANY_USERS):
                channel = yield from card.open_channel()
                handle = yield from channel.load(adding(1))
                yield from channel.execute(handle, a_float(0.5), FLOAT)
                yield from card.reset()
            return "the end"

        assert play(steps, memory_size=ROOM) == "the end"

    def test_a_card_that_is_closed_has_let_go_of_them_before_it_returns(
        self, play
    ):
        def steps(card):
            channel = yield from card.open_channel()
            handle = yield from channel.load(waiting_for_nobody())
            yield from channel.execute(handle, bytes(16), 16)
            yield sp.wait(users_play.LONG_ENOUGH)
            yield from card.close()
            return (
                yield sp.read32(
                    users_play.REGISTERS
                    + accelerator_rings.CHANNEL
                    + accelerator_rings.CHANNEL_STATUS
                )
            )

        status = play(steps)

        assert not status & accelerator_rings.CHANNEL_STATUS_RELEASING


class TestWhenACardHasNoChannelToGive:
    def test_with_every_one_in_use_it_says_to_close_one(self, play):
        def steps(card):
            yield from card.open_channel()
            yield from card.open_channel()
            return (yield from failure_of(card.open_channel(), sp.NoChannel))

        assert "Close one" in str(play(steps))

    def test_made_with_none_it_says_how_to_make_one_with_some(self, play):
        def steps(card):
            return (yield from failure_of(card.open_channel(), sp.NoChannel))

        assert "made with no data channels" in str(play(steps, channels=0))

    def test_closed_it_says_to_bring_it_up_again(self, play):
        def steps(card):
            yield from card.close()
            return (yield from failure_of(card.open_channel(), sp.NoChannel))

        assert "Bring it up" in str(play(steps))


def a_float(number):
    """`number` as the card takes it: a 32-bit float."""
    return struct.pack("<f", number)


def failure_of(steps, kind):
    """Steps that carry out `steps` and return the error of `kind` they
    raise, or fail if they raise none."""
    try:
        yield from steps
    except kind as error:
        return error
    raise AssertionError(f"It was done, and should have raised {kind}.")


def enabled_channels(count):
    """Which of the card's `count` data channels its host has enabled."""
    enabled = []
    for number in range(1, count + 1):
        control = yield sp.read32(
            users_play.REGISTERS
            + number * accelerator_rings.CHANNEL_STRIDE
            + accelerator_rings.CHANNEL_CONTROL
        )
        if control & accelerator_rings.CHANNEL_CONTROL_ENABLE:
            enabled.append(number)
    return enabled
