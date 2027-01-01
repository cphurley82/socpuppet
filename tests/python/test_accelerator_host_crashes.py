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
    LONG_ENOUGH,
    OPERATIONS_THAT_FAIL_TOO,
    PATIENCE,
    a_float,
    crashing,
    crashing_the_first_time,
)
from old_card import firmware_that_speaks
from socpuppet import tensor_operations
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.scripted_host import RAM_SIZE
from socpuppet.collectives import (
    activate_together,
    deactivate_together,
    finish_together,
    load_together,
    run_together,
)
from socpuppet.regs import (
    accelerator_dump,
    accelerator_identity,
    accelerator_response,
    accelerator_rings,
)

pytestmark = pytest.mark.platform

NONSENSE = sp.EngineFailure.NONSENSE
SEVENTH = accelerator_identity.INTERFACE_VERSION_SEVENTH
EIGHTH = accelerator_identity.INTERFACE_VERSION_EIGHTH
#: Enough of the host's memory for what the users here do, and not for a crash
#: dump.
LITTLE_MEMORY = accelerator_dump.LENGTH_MOST // 2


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
    can do. The card reports its `errors`, unless told not to. Its CPU plays
    `played_by`, if given, and the runtime has `memory_size` of the host's."""
    programs = programs_of(request.param, firmware, from_rom=True)
    images = programs.images()

    def run(
        steps,
        *,
        engines=2,
        errors=True,
        operations=None,
        played_by=None,
        memory_size=RAM_SIZE,
    ):
        returned = []

        def host():
            card = yield from bring_up_the_card(
                images=images, memory_size=memory_size
            )
            spam = yield from card.open_channel()
            eggs = yield from card.open_channel()
            rig = Rig(card, spam, eggs, board.card)
            returned.append((yield from steps(rig)))

        board = accelerator(
            host=host,
            firmware=played_by or programs.script,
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


class TestWhatTheCardSavedOfACrash:
    def test_is_there_by_the_time_its_user_is_told(self, on_a_card):
        def steps(rig):
            running = yield from a_crashed_activation(rig.spam)
            return running, rig.card.crash_dumps

        running, [data] = on_a_card(steps)
        dump = sp.CrashDump.from_bytes(data)

        assert (dump.activation, dump.step) == (running, CRASHES_AT)

    def test_is_there_though_the_answer_comes_just_as_it_is_looked_for(
        self, on_a_card
    ):
        def steps(rig):
            handle = yield from rig.spam.load(crashing())
            running = yield from rig.spam.activate(handle)
            job = yield from rig.spam.execute(running, a_float(1), FLOAT)
            has_finished = yield from put_aside_before_the_answer_is_looked_for(
                rig.spam.finished(job)
            )
            return has_finished, len(rig.card.crash_dumps)

        assert on_a_card(steps) == (True, 1)

    def test_is_the_dump_that_the_errors_record_tells_of(self, on_a_card):
        def steps(rig):
            yield from a_crashed_activation(rig.spam)
            return (yield from rig.card.errors()), rig.card.crash_dumps

        errors, [data] = on_a_card(steps)
        [record] = errors.records

        assert record.event.dump == len(data)
        assert record.event.sequence == sp.CrashDump.from_bytes(data).error

    def test_is_there_of_the_next_crash_too(self, on_a_card):
        def steps(rig):
            running = yield from a_crashed_activation(rig.spam)
            yield from crash_again(rig.spam, running)
            return rig.card.crash_dumps

        assert the_errors_of(on_a_card(steps)) == [1, 2]

    def test_is_kept_of_the_last_four(self, on_a_card):
        def steps(rig):
            running = yield from a_crashed_activation(rig.spam)
            for _ in range(5):
                yield from crash_again(rig.spam, running)
            return rig.card.crash_dumps

        assert the_errors_of(on_a_card(steps)) == [3, 4, 5, 6]

    @pytest.mark.parametrize("by_whom", ["the runtime", "somebody else"])
    def test_is_kept_over_a_reset_and_the_next_crash_is_added(
        self, on_a_card, by_whom
    ):
        def steps(rig):
            yield from a_crashed_activation(rig.card)
            yield from reset_by(by_whom, rig.card)
            yield from a_crashed_activation(rig.card, crashing(NONSENSE))
            return rig.card.crash_dumps

        dumps = [sp.CrashDump.from_bytes(each) for each in on_a_card(steps)]

        assert [dump.reason for dump in dumps] == [
            accelerator_dump.REASON_TRAPPED,
            accelerator_dump.REASON_NONSENSE,
        ]


class TestACardThatIsGivenNoRoomForADump:
    # A card that its host boots starts once more than it is reset.
    @pytest.mark.parametrize("on_a_card", [STAND_IN], indirect=True)
    def test_is_one_whose_firmware_is_from_before_there_were_any(
        self, on_a_card
    ):
        def steps(rig):
            yield from a_crashed_activation(rig.card)
            before = rig.card.crash_dumps
            yield from rig.card.reset()
            yield from a_crashed_activation(rig.card)
            return before, rig.card.crash_dumps

        # Newer firmware comes with the reset.
        before, after = on_a_card(
            steps,
            engines=1,
            played_by=firmware_that_speaks(SEVENTH, EIGHTH).script,
        )

        assert (len(before), len(after)) == (0, 1)

    @pytest.mark.parametrize("on_a_card", [STAND_IN], indirect=True)
    def test_is_one_that_will_not_say_its_version_though_it_did_before(
        self, on_a_card
    ):
        firmware = firmware_that_speaks(EIGHTH, SEVENTH)

        def steps(rig):
            yield from a_crashed_activation(rig.card)
            before = rig.card.crash_dumps
            firmware.refusals = 1
            yield from rig.card.reset()
            yield from a_crashed_activation(rig.card)
            return before, rig.card.crash_dumps

        before, after = on_a_card(steps, engines=1, played_by=firmware.script)

        assert len(before) == 1
        assert after == before

    def test_is_one_that_reports_no_errors(self, on_a_card):
        def steps(rig):
            yield from a_crashed_activation(rig.spam)
            return rig.card.crash_dumps

        assert on_a_card(steps, errors=False) == ()

    def test_is_one_whose_host_has_too_little_memory(self, on_a_card):
        def steps(rig):
            yield from a_crashed_activation(rig.spam)
            return (yield from rig.card.errors()), rig.card.crash_dumps

        errors, dumps = on_a_card(steps, memory_size=LITTLE_MEMORY)

        assert [record.event.dump for record in errors.records] == [0]
        assert dumps == ()


class TestWhenOneCardOfASplitModelCrashes:
    def test_the_group_is_right_again_once_all_its_programs_are_loaded_again(
        self,
    ):
        """💡 One card's engine hangs before the cards add their parts up, and
        by the time that is noticed the others have sent each other theirs. Each
        has counted a part that it never took. Were only the crashed card's
        program loaded again, one would take that for the part of a card that is
        late."""

        def steps(cards, ids):
            images = [
                adding_up_together(rank, ids, crashes=rank == 0)
                for rank in range(len(ids))
            ]
            handles = yield from load_together(cards, images)
            running = yield from activate_together(cards, handles)
            with pytest.raises(sp.CollectiveError) as failure:
                yield from run_together(
                    cards, running, floats(1, 10, 100), [FLOAT] * 3
                )
            yield from deactivate_together(cards, running)
            for card, handle in zip(cards, handles, strict=True):
                yield from card.unload(handle)
            handles = yield from load_together(cards, images)
            running = yield from activate_together(cards, handles)
            sums = yield from run_with_the_last_one_late(
                cards, running, floats(2, 20, 200)
            )
            return str(failure.value), sums

        told, sums = on_linked_cards(steps)

        assert "card 0's run ended CRASHED at step 0" in told
        assert sums == floats(222, 222, 222)


def floats(*numbers):
    """Each of `numbers` as the card takes it."""
    return [a_float(number) for number in numbers]


def run_with_the_last_one_late(cards, handles, inputs):
    """Run a group's programs, the last a while after the others. Returns
    their outputs."""
    *early, late = zip(cards, handles, inputs, strict=True)
    jobs = []
    for card, handle, input_ in early:
        jobs.append((yield from card.execute(handle, input_, FLOAT)))
    yield sp.wait(LONG_ENOUGH)
    card, handle, input_ = late
    jobs.append((yield from card.execute(handle, input_, FLOAT)))
    return (yield from finish_together(cards, jobs))


def adding_up_together(rank, ids, *, crashes):
    """The image of rank `rank`'s program of a split model: each card answers
    with the sum of what they were all given. One that `crashes` does so at its
    first step, the first time."""
    program = sp.Program()
    part = program.input(FLOAT)
    if crashes:
        program.step(FAILS_ONCE, [part], part)
    communicator = sp.Communicator(program, rank=rank, ids=ids, capacity=64)
    program.output(communicator.all_reduce(part))
    return program.image()


def on_linked_cards(steps):
    """Runs `steps(cards, ids)` as the host of three cards, linked and with
    their IDs, each with 🎭 the stand-in for its firmware. Returns what they
    return."""
    ids = (0x0A, 0x2B, 0x3C)
    returned = []

    def host():
        cards = yield from bring_up_the_cards()
        switch = yield from bring_up_the_switch()
        yield from sp.FabricManager(switch, cards).bring_up(ids)
        returned.append((yield from steps(cards, ids)))

    board = accelerator(
        host=host,
        firmware=[scripted_firmware().script for _ in ids],
        cards=len(ids),
        scale_up=True,
        operations={
            **tensor_operations.OPERATIONS,
            FAILS_ONCE: crashing_the_first_time(sp.EngineFailure.HUNG),
        },
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=PATIENCE)
    assert returned, "The host's script did not get to its end."
    return returned[0]


def put_aside_before_the_answer_is_looked_for(steps):
    """Do `steps`, but for a while nothing, just before they look whether the
    card has written an answer. By then it has. Returns what they return."""
    operation = next(steps)
    while not looks_for_an_answer(operation):
        operation = steps.send((yield operation))
    yield sp.wait(LONG_ENOUGH)
    while True:
        try:
            operation = steps.send((yield operation))
        except StopIteration as end:
            return end.value


def looks_for_an_answer(operation):
    """Whether `operation` reads how many answers a channel of the card has."""
    return operation.kind == "read32" and (
        operation.operands[0] % accelerator_rings.CHANNEL_STRIDE
        == accelerator_rings.CHANNEL_RESPONSE_TAIL
    )


def crash_again(user, activation):
    """Restart `user`'s `activation`, and have it crash at its next run."""
    yield from user.restart(activation)
    yield from crash_of(user, activation)


def the_errors_of(dumps):
    """The numbers of the errors that crash `dumps` are of."""
    return [sp.CrashDump.from_bytes(data).error for data in dumps]


def reset_by(whom, card):
    """Have `card`, the host's first, reset by its runtime, or behind its
    back."""
    if whom == "the runtime":
        yield from card.reset()
    else:
        yield from reset_through_its_register(card_registers(0))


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
