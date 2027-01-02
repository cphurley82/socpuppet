"""🧵 A group's ranks run a step together through faults, with no vLLM.

vLLM's workers are a rank each, in a process each, and
`socpuppet_vllm.rank` is what each does so that the group comes through a
fault of a card or a link. Here two ranks are two threads, each with a
card of its own as a worker has (a vfio-user client of the simulation's
process), and their program all-reduces its input, so a step's answer is
the sum. The operator tends the fabric as it does for vLLM, or is away. A
fault comes between two steps, or as rank 1's run starts, when rank 0's is
already waiting for it. They need a build with libvfio-user and the
plugin; vLLM through the same faults is test_vllm_on_cards.py's.

A step may be of several runs, of which the cards hold the earlier ones:
what a key-value cache makes of a request, whose runs are of its new
tokens alone. The ranks then run the rest, and once any rank's program is loaded again, which loses
what its card held, every rank runs them all again from the first. And
each run names the entry of the program it is of: the second entry of the
program here all-reduces twice its input.

On a grid the two ranks' cards are joined by a link of their own, with no
switch: its operator brings the fabric up with the grid's fabric manager,
lets the cards go, and comes back for what crossed the link. A rank there
goes by the record and by its own card's mark that the fabric is ready.
Asked to tend the grid meanwhile, that operator refuses: the forwarders
are in the cards, which the ranks have.
"""

import contextlib
import struct
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from socpuppet import _core, tensor_operations

pytest.importorskip(
    "socpuppet_vllm",
    reason="🧵 the plugin is not installed: `uv sync --group vllm` brings it",
)

from socpuppet_vllm.fabric import FabricRecord, Word, recorded
from socpuppet_vllm.rank import ATTEMPTS, Rank, Run, StepFailed
from socpuppet_vllm.vfio_user import open_card, the_fabric_up, the_grid_up

from a_card_in_trouble import COOL, TOO_HOT
from bad_images import with_a_damaged_firmware
from card_programs import take_an_engine_of
from socpuppet.accelerator_crash_dump import CrashDump
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import scripted_images
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.collectives import Communicator
from socpuppet.errors import FabricNotReady, NoEngine, StaleHandle
from test_vllm_operator import wait_until

pytestmark = pytest.mark.skipif(
    not _core.has_vfio_user,
    reason="🐧 this build has no libvfio-user: uv run python "
    "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
)

IDS = (0x0A, 0x2B)
RANKS = range(len(IDS))
#: The rank the faults come to: its card, on the switch's port of its
#: number.
UNLUCKY = 1
#: Its peer, whose card a neighbour shares.
LUCKY = 0
#: Memory for a card's DMA: a little, as the programs are small.
SHARED = 1024 * 1024
#: The entries of the ranks' program, and the bytes a run of either is
#: given and answers with: four numbers.
ONCE, TWICE = 0, 1
LENGTH = 16
#: Seconds a step is given: far longer than mending takes, so that a step
#: that is never mended fails; and where it never will be, little, since
#: the test waits it out, and room for the next step's mending still.
PATIENCE = 60.0
SOON = 5.0

#: How often a neighbour fails: more than a step is tried for its own failures.
MORE_THAN_ITS_TRIES = ATTEMPTS + 1


@pytest.fixture
def blade():
    """The simulation's process, and the fabric of its two cards, up."""
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(directory, cards=len(IDS), scale_up=True) as served,
        the_fabric_up(served.sockets, IDS) as fabric,
    ):
        yield SimpleNamespace(directory=directory, fabric=fabric, served=served)


@pytest.fixture
def flashless_blade():
    """The same, its cards with no flash: whoever has one boots it, with the
    last of `images`."""
    images = [scripted_images()]

    def newest():
        return images[-1]

    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory, cards=len(IDS), scale_up=True, boots_from_host=True
        ) as served,
        the_fabric_up(served.sockets, IDS, images=newest) as fabric,
    ):
        yield SimpleNamespace(
            directory=directory,
            fabric=fabric,
            served=served,
            images=images,
            newest=newest,
        )


@pytest.fixture
def busy_blade():
    """As `blade`, each card with a channel for a user beside the rank's
    worker, and one engine between them."""
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory, cards=len(IDS), scale_up=True, channels=1
        ) as served,
        the_fabric_up(served.sockets, IDS) as fabric,
    ):
        yield SimpleNamespace(directory=directory, fabric=fabric, served=served)


@pytest.fixture
def watched_blade():
    """As `blade`, each card with two engines and with sensors."""
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=len(IDS),
            scale_up=True,
            engines=2,
            errors=True,
            telemetry=True,
        ) as served,
        the_fabric_up(served.sockets, IDS) as fabric,
    ):
        yield SimpleNamespace(directory=directory, fabric=fabric, served=served)


def reset_the_card(blade):
    blade.served.tell(f"reset {UNLUCKY}")


def take_the_link_down(blade):
    blade.fabric.take_a_link_down(UNLUCKY)


FAULTS = pytest.mark.parametrize("fault", [reset_the_card, take_the_link_down])


class TestWhenAFaultComesBetweenTwoStepsAndTheOperatorTendsTheFabric:
    @FAULTS
    def test_the_second_step_is_done_too(self, blade, fault):
        with blade.fabric.tended() as said, a_group(blade) as group:
            first = group.adds_up(1, 2)
            fault(blade)
            if fault is reset_the_card:
                group.wait_for_the_reset()
            second = group.adds_up(3, 4)

        assert (first, second) == ([3, 3], [7, 7])
        assert_something_was_mended(said)


class TestWhenTheRanksCardsBootFromThem:
    def test_a_card_reset_in_the_middle_of_a_step_is_booted_and_it_is_done(
        self, flashless_blade
    ):
        blade = flashless_blade
        with (
            blade.fabric.tended() as said,
            a_group(blade, images=blade.newest) as group,
        ):
            group.as_the_unlucky_run_starts(lambda: reset_the_card(blade))

            assert group.adds_up(1, 2) == [3, 3]

        assert_something_was_mended(said)

    def test_a_card_that_refuses_to_boot_fails_the_step_until_its_image_is_mended(
        self, flashless_blade
    ):
        blade = flashless_blade
        with (
            blade.fabric.tended() as said,
            a_group(blade, patience=SOON, images=blade.newest) as group,
        ):
            blade.images.append(with_a_damaged_firmware())
            group.as_the_unlucky_run_starts(lambda: reset_the_card(blade))
            with pytest.raises(StepFailed):
                group.adds_up(1, 2)

            blade.images.append(scripted_images())
            assert group.adds_up(3, 4) == [7, 7]

        assert any(
            f"card {UNLUCKY}'s worker say: " in line and "bad CRC" in line
            for line in said
        ), said


class TestWhenAFaultComesInTheMiddleOfAStepAndTheOperatorTendsTheFabric:
    @FAULTS
    def test_the_step_is_done_all_the_same(self, blade, fault):
        with blade.fabric.tended() as said, a_group(blade) as group:
            group.as_the_unlucky_run_starts(lambda: fault(blade))

            assert group.adds_up(1, 2) == [3, 3]

        assert_something_was_mended(said)


class TestWhenAFaultComesInTheMiddleOfAStepAndTheOperatorIsAway:
    @FAULTS
    def test_the_step_fails_on_every_rank_and_none_waits_for_ever(
        self, blade, fault
    ):
        with a_group(blade, patience=SOON) as group:
            group.as_the_unlucky_run_starts(lambda: fault(blade))

            with pytest.raises(StepFailed, match=f"card {UNLUCKY}: "):
                group.adds_up(1, 2)

            assert group.ended == ["StepFailed", "StepFailed"]

    @FAULTS
    def test_once_the_operator_is_back_the_next_step_is_done(
        self, blade, fault
    ):
        with a_group(blade, patience=SOON) as group:
            group.as_the_unlucky_run_starts(lambda: fault(blade))
            with pytest.raises(StepFailed):
                group.adds_up(1, 2)

            with blade.fabric.tended():
                assert group.adds_up(3, 4) == [7, 7]


#: A step's runs, the numbers each rank gives each: their sums are 3, 7
#: and 11.
THREE_RUNS = [(1, 2), (3, 4), (5, 6)]


class TestAStepOfThreeRunsOfWhichTheCardsHoldTheFirstTwo:
    def test_runs_the_third_alone_and_answers_with_its_sum(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:2])

            answered = group.adds_up_the_last_of(THREE_RUNS, held=2)

            assert answered == [11, 11]
            assert group.ran == [[1, 3, 5], [2, 4, 6]]

    def test_counts_no_run_as_done_again(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:2])

            group.adds_up_the_last_of(THREE_RUNS, held=2)

            assert group.ran_again() == [0, 0]

    @FAULTS
    def test_with_a_fault_in_the_middle_runs_all_three_again_on_every_rank(
        self, blade, fault
    ):
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:2])
            group.as_the_unlucky_run_starts(lambda: fault(blade))

            answered = group.adds_up_the_last_of(THREE_RUNS, held=2)

            assert answered == [11, 11]
            assert_every_rank_ran_all_three_again(group)

    def test_after_a_reset_of_one_card_runs_all_three_again_on_every_rank(
        self, blade
    ):
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:2])
            reset_the_card(blade)
            group.wait_for_the_reset()

            answered = group.adds_up_the_last_of(THREE_RUNS, held=2)

            assert answered == [11, 11]
            assert_every_rank_ran_all_three_again(group)


class TestAStepOfThreeRunsOfWhichTheCardsHoldTheFirst:
    def test_answers_with_the_sums_of_the_other_two_in_order(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:1])

            answered = group.adds_up_each_of(THREE_RUNS, held=1)

            assert answered == [[7, 11], [7, 11]]

    def test_with_a_fault_in_the_middle_answers_with_the_same_two(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:1])
            group.as_the_unlucky_run_starts(lambda: take_the_link_down(blade))

            answered = group.adds_up_each_of(THREE_RUNS, held=1)

            assert answered == [[7, 11], [7, 11]]


class TestAStepWhoseRunsAreOfDifferentEntriesOfTheProgram:
    def test_runs_each_from_its_own_entry(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            once = group.adds_up(1, 2)

            twice = group.adds_up(1, 2, entry=TWICE)

        assert (once, twice) == ([3, 3], [6, 6])

    @FAULTS
    def test_with_a_fault_in_the_middle_runs_each_again_from_its_own(
        self, blade, fault
    ):
        entries = [TWICE, ONCE, TWICE]
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:2], entries=entries[:2])
            group.as_the_unlucky_run_starts(lambda: fault(blade))

            answered = group.adds_up_the_last_of(
                THREE_RUNS, held=2, entries=entries
            )

        assert answered == [22, 22]
        assert [each[-3:] for each in group.entries_run] == [entries, entries]


class TestWhenACardsEngineCrashesInTheMiddleOfAStep:
    """🎓 The card contains it: it is not reset, and no other of its programs
    is lost. An engine that is past mending is used no more."""

    def test_the_step_is_done_all_the_same_on_another_engine(
        self, watched_blade
    ):
        blade = watched_blade
        with blade.fabric.tended(), a_group(blade) as group:
            group.as_the_unlucky_run_starts(
                lambda: group.break_the_unlucky_cards_engine(blade)
            )

            assert group.adds_up(1, 2) == [3, 3]
            assert group.engines_that_crashed() == [[], [0]]

    def test_the_engine_is_used_no_more(self, watched_blade):
        blade = watched_blade
        with blade.fabric.tended(), a_group(blade) as group:
            group.as_the_unlucky_run_starts(
                lambda: group.break_the_unlucky_cards_engine(blade)
            )

            group.adds_up(1, 2)

            # 💡 The card says that a run crashed once it has reset the engine,
            # and gives it up only if two more resets do not mend it either. The
            # step went on without it meanwhile.
            wait_until(lambda: group.retired_engines() == [0, 1])

    def test_every_rank_runs_all_the_cards_held_again(self, watched_blade):
        blade = watched_blade
        with blade.fabric.tended(), a_group(blade) as group:
            group.adds_up_the_last_of(THREE_RUNS[:2])
            group.as_the_unlucky_run_starts(
                lambda: group.break_the_unlucky_cards_engine(blade)
            )

            answered = group.adds_up_the_last_of(THREE_RUNS, held=2)

            assert answered == [11, 11]
            assert group.engines_that_crashed() == [[], [0]]
            assert_every_rank_ran_all_three_again(group)

    def test_no_card_is_reset_for_it(self, watched_blade):
        blade = watched_blade
        with blade.fabric.tended(), a_group(blade) as group:
            neighbours = group.each_card_loads(a_program_of_a_neighbours())
            group.as_the_unlucky_run_starts(
                lambda: group.break_the_unlucky_cards_engine(blade)
            )

            group.adds_up(1, 2)

            assert group.engines_that_crashed() == [[], [0]]
            # A card that was reset has forgotten every program.
            group.each_card_still_has(neighbours)


class TestWhenACardIsTooHot:
    def test_the_step_fails_on_every_rank_and_says_which_card_and_why(
        self, watched_blade
    ):
        blade = watched_blade
        with blade.fabric.tended(), a_group(blade) as group:
            group.have_the_unlucky_card_at(TOO_HOT, blade)

            with pytest.raises(
                StepFailed,
                match=f"card {UNLUCKY}: .*too hot",
            ):
                group.adds_up(1, 2)

            assert group.ended == ["StepFailed"] * len(IDS)

    def test_a_step_after_it_has_cooled_is_done(self, watched_blade):
        blade = watched_blade
        with blade.fabric.tended(), a_group(blade) as group:
            group.have_the_unlucky_card_at(TOO_HOT, blade)
            with pytest.raises(StepFailed):
                group.adds_up(1, 2)

            group.have_the_unlucky_card_at(COOL, blade)

            assert group.adds_up(3, 4) == [7, 7]


class TestWhenTheProgramItselfFails:
    def test_the_step_fails_though_the_fabric_is_whole(self, blade):
        nobody = 0x3FF
        with (
            blade.fabric.tended(),
            a_group(blade, ids=(nobody, IDS[1])) as group,
            pytest.raises(StepFailed, match="NO_ROUTE"),
        ):
            group.adds_up(1, 2)


class TestWhenARankIsRefusedAnEngineAsItLoadsItsProgramAgain:
    def test_the_step_fails_on_every_rank_and_a_later_one_is_done(
        self, busy_blade
    ):
        with (
            busy_blade.fabric.tended(),
            a_group(busy_blade, activates=True) as group,
        ):
            group.adds_up(1, 2)
            reset_the_card(busy_blade)
            group.wait_for_the_reset()
            group.as_the_unlucky_program_is_loaded(
                group.another_user_takes_the_unlucky_engine
            )
            with pytest.raises(StepFailed, match="NO_ENGINE"):
                group.adds_up(3, 4)
            assert group.ended == ["StepFailed"] * len(IDS)

            group.another_user_goes()

            assert group.adds_up(5, 6) == [11, 11]


class TestWhileANeighbourOnTheFabricFailsForAReasonOfItsOwn:
    """🎓 Another vLLM with a card in common, refused an engine of it, say:
    each of its failures opens a generation, which stops these ranks' runs."""

    def test_the_step_is_done_however_often_that_is_within_its_patience(
        self, blade
    ):
        with blade.fabric.tended(), a_group(blade) as group:
            failures = group.as_the_unlucky_runs_start(
                lambda: a_neighbour_stops_the_lucky_run(blade),
                times=MORE_THAN_ITS_TRIES,
            )

            assert group.adds_up(1, 2) == [3, 3]

        assert len(failures) == MORE_THAN_ITS_TRIES

    def test_the_step_is_done_though_that_is_as_it_loads_its_program_again(
        self, blade
    ):
        with blade.fabric.tended(), a_group(blade) as group:
            group.as_the_unlucky_runs_start(
                lambda: a_neighbour_stops_the_lucky_run(blade), times=1
            )
            failures = group.as_the_unlucky_programs_are_loaded(
                lambda: a_neighbour_fails(blade), times=MORE_THAN_ITS_TRIES
            )

            assert group.adds_up(1, 2) == [3, 3]

        assert len(failures) == MORE_THAN_ITS_TRIES

    def test_the_step_fails_on_every_rank_once_its_patience_is_up(self, blade):
        with (
            blade.fabric.tended(),
            a_group(blade, patience=SOON) as group,
        ):
            group.as_the_unlucky_runs_start(
                lambda: a_neighbour_stops_the_lucky_run(blade), times=None
            )
            began = time.monotonic()
            with pytest.raises(StepFailed, match="ABORTED"):
                group.adds_up(1, 2)

            took = time.monotonic() - began

        assert group.ended == ["StepFailed"] * len(IDS)
        assert took >= SOON


class TestWhenARankFailsForItsOwnReasonAtEachTry:
    def test_the_step_is_tried_no_more_than_its_attempts(self, blade):
        """Its peer's run is only stopped each time, which changes nothing."""
        with blade.fabric.tended(), a_group(blade) as group:
            tries = group.as_the_unlucky_runs_start(time_out, times=None)

            with pytest.raises(StepFailed):
                group.adds_up(1, 2)

        assert len(tries) == ATTEMPTS

    def test_a_load_refused_though_the_fabric_has_not_changed_is_a_try(
        self, blade
    ):
        with blade.fabric.tended(), a_group(blade) as group:
            group.as_the_unlucky_run_starts(time_out)
            loads = group.as_the_unlucky_programs_are_loaded(
                is_told_the_fabric_is_not_ready, times=None
            )

            with pytest.raises(StepFailed):
                group.adds_up(1, 2)

        assert len(loads) == ATTEMPTS - 1


class TestWhenAnErrorThatIsNoFaultEndsOneRanksRun:
    def test_the_step_ends_on_every_rank_and_is_not_tried_again(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            group.as_the_unlucky_run_starts(lambda: [][0])

            with pytest.raises(RuntimeError, match=f"card {UNLUCKY}: list"):
                group.adds_up(1, 2)

            assert group.ended == ["RuntimeError", "IndexError"]


class TestWhatEveryRankDoesOfItsOwnBeforeARun:
    def test_gives_each_rank_what_its_own_returned(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            did = group.each_does([lambda: "spam", lambda: "eggs"])

            assert did == ["spam", "eggs"]

    def test_raises_on_every_rank_when_one_ranks_raised_and_none_waits(
        self, blade
    ):
        def refuses():
            raise RuntimeError("the backend is sealed")

        with blade.fabric.tended(), a_group(blade) as group:
            did = group.each_does([lambda: "spam", refuses])

            assert [type(each) for each in did] == [RuntimeError] * 2
            assert f"rank {UNLUCKY}: the backend is sealed" in str(did[0])
            assert str(did[UNLUCKY]) == "the backend is sealed"


class TestWhatTheRanksWereToldThatShapesARun:
    def test_is_taken_when_every_rank_was_told_the_same(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            alike = group.each_is_told([{"shapes": [(1, 1), (8, 1)]}] * 2)

            assert alike == [None, None]

    def test_is_refused_on_every_rank_when_one_was_told_otherwise(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            alike = group.each_is_told(
                [{"shapes": [(1, 1), (8, 1)]}, {"shapes": [(1, 1)]}]
            )

            assert [type(each) for each in alike] == [RuntimeError] * 2
            assert "rank 0: {'shapes': [(1, 1), (8, 1)]}" in str(alike[0])
            assert "rank 1: {'shapes': [(1, 1)]}" in str(alike[0])


class TestWhenALinkGoesDownWhileNoStepIsUnderWay:
    """🎓 As under a vLLM that nobody has asked anything, beside one that
    somebody has."""

    def test_it_is_mended_at_once_and_the_next_step_is_done(self, blade):
        with blade.fabric.tended() as said, a_group(blade) as group:
            group.adds_up(1, 2)
            take_the_link_down(blade)
            wait_until(lambda: "did mark generation 2 ready" in said)

            assert group.adds_up(3, 4) == [7, 7]


class TestWhenARunFailedWithNoLinkChangedAndTheOperatorIsAway:
    def test_once_the_operator_is_back_the_next_step_is_done(self, blade):
        with a_group(blade, patience=SOON) as group:
            group.as_the_unlucky_run_starts(time_out)
            with pytest.raises(StepFailed):
                group.adds_up(1, 2)

            with blade.fabric.tended():
                assert group.adds_up(3, 4) == [7, 7]


class TestWhenAFaultSaysNothingOfItself:
    def test_the_step_is_tried_again_all_the_same(self, blade):
        with blade.fabric.tended(), a_group(blade) as group:
            group.as_the_unlucky_run_starts(time_out)

            assert group.adds_up(1, 2) == [3, 3]


def a_neighbour_fails(blade):
    """Another vLLM's worker of the lucky rank's card says its step failed,
    and its step is over. Returns once the next generation is opened."""
    record = FabricRecord(blade.directory)
    before = record.standing().generation
    record.say(LUCKY, Word(before, fault="NO_ENGINE"))
    wait_until(lambda: record.standing().generation > before)
    record.rest(LUCKY)


def a_neighbour_stops_the_lucky_run(blade):
    """The same, once the lucky rank has stopped its run for it too."""
    a_neighbour_fails(blade)
    record = FabricRecord(blade.directory)
    wait_until(
        lambda: any(
            card == LUCKY and word.fault is not None
            for card, word in record.words()
        )
    )


def is_told_the_fabric_is_not_ready():
    """By its own card, say, whatever the operator's record has."""
    raise FabricNotReady


def a_program_of_a_neighbours():
    """A program that does next to nothing: it answers with what it is given."""
    program = Program()
    output = program.scratch(LENGTH)
    program.step(tensor_operations.COPY, [program.input(LENGTH)], output)
    program.output(output)
    return program


def time_out():
    """A run fails, and only its rank knows."""
    raise TimeoutError


@pytest.fixture
def served_grid():
    """The simulation's process: a grid of one row of two cards."""
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(directory, rows=1, columns=len(IDS)) as served,
    ):
        yield SimpleNamespace(directory=directory, served=served)


class TestOnAGridWhoseFabricItsOperatorBroughtUp:
    def test_a_step_is_done_across_the_cards_own_link(self, served_grid):
        with the_grid_up(
            served_grid.served.sockets, IDS, columns=len(IDS)
        ) as fabric:
            with a_group(served_grid, columns=len(IDS)) as group:
                added = group.adds_up(1, 2)
            sent = fabric.traffic()

        assert added == [3, 3]
        assert {(each.card, each.neighbour) for each in sent} == {
            (0, 1),
            (1, 0),
        }
        assert all(each.writes > 0 for each in sent), sent


class TestOnAGridWhoseOperatorIsAskedToTendItOverVfioUser:
    def test_it_refuses_and_says_who_has_the_forwarders(self, served_grid):
        with (
            the_grid_up(
                served_grid.served.sockets, IDS, columns=len(IDS)
            ) as fabric,
            pytest.raises(
                RuntimeError,
                match=r"forwarder is in the card.*the worker that has the card",
            ),
        ):
            fabric.tended()


class TestOnAGridThatOnlyTheRecordSaysIsUp:
    def test_a_rank_is_refused_a_program_that_crosses_the_link(
        self, served_grid
    ):
        with (
            recorded(served_grid.directory, IDS, columns=len(IDS)),
            open_card(served_grid.directory, 0, shared=SHARED) as opened,
            pytest.raises(FabricNotReady),
        ):
            # A `Backend` loads its program as it is made.
            Backend(opened.host, opened.card, rank=0, ids=IDS, columns=len(IDS))


def assert_every_rank_ran_all_three_again(group):
    """Each rank's last runs were `THREE_RUNS`, in order, and each counted
    the two its card held as run again: once for each time they were, and
    a fault's mending may itself end a try, so twice or more."""
    assert [ran[-3:] for ran in group.ran] == [[1, 3, 5], [2, 4, 6]]
    (each_rank,) = set(group.ran_again())
    assert each_rank >= 2


def assert_something_was_mended(said):
    """The operator opened a generation, and marked one ready after it."""
    assert any(line.startswith("did open generation") for line in said), said
    assert any(line.endswith("ready") for line in said), said


class Group:
    """Two ranks of one program, which adds up a number from each."""

    def __init__(self, ranks, opened, backends, threads):
        self._ranks = ranks
        self._opened = opened
        self._backends = backends
        self._threads = threads
        #: Another user of the unlucky rank's card, once there is one.
        self._another = None
        #: How each rank's last step ended, by rank.
        self.ended = []
        #: The number each card was given at each run it started, and the
        #: entry the run was of, by rank.
        self.ran, self.entries_run = map(
            list,
            zip(
                *[_recording_what_it_runs(each.card) for each in opened],
                strict=True,
            ),
        )

    def adds_up(self, *numbers, entry=ONCE):
        """The sum of `numbers`, one from each rank, as each rank has it:
        or twice the sum, from the program's entry `TWICE`.

        Raises what a rank's step raised, once every rank's has ended.
        """
        return self.adds_up_the_last_of([numbers], entries=[entry])

    def adds_up_the_last_of(self, runs, *, held=0, entries=None):
        """A step of `runs`, as `adds_up_each_of` does it: the last one's
        sum, as each rank has it."""
        return [
            sums[-1]
            for sums in self.adds_up_each_of(runs, held=held, entries=entries)
        ]

    def adds_up_each_of(self, runs, *, held=0, entries=None):
        """A step of `runs`, each the numbers its ranks give it, of which
        the cards hold the first `held`: the sum of each of the others, in
        order, as each rank has them. Each run is of the entry `entries`
        says, `ONCE` if None.

        Raises what a rank's step raised, once every rank's has ended.
        """
        entries = entries or [ONCE] * len(runs)
        steps = [
            self._threads.submit(
                rank.run,
                [
                    Run(entry, _four_of(numbers[at]), LENGTH)
                    for entry, numbers in zip(entries, runs, strict=True)
                ],
                held,
            )
            for at, rank in enumerate(self._ranks)
        ]
        failures = [step.exception() for step in steps]
        self.ended = [type(failure).__name__ for failure in failures]
        return [
            [struct.unpack("<4f", output)[0] for output in step.result()]
            for step in steps
        ]

    def each_does(self, parts):
        """What `Rank.each` gave each rank for its own of `parts`, by rank:
        what it returned, or the error it raised."""
        return self._of_each(lambda rank, part: rank.each(part), parts)

    def each_is_told(self, told):
        """What `Rank.told_alike` gave each rank for its own of `told`, by rank:
        None, or the error it raised."""
        return self._of_each(lambda rank, its: rank.told_alike(its), told)

    def _of_each(self, call, given):
        """`call(rank, its)` for each rank and its own of `given`, at once:
        what each returned, or the error it raised, by rank."""
        calls = [
            self._threads.submit(call, rank, its)
            for rank, its in zip(self._ranks, given, strict=True)
        ]
        return [each.exception() or each.result() for each in calls]

    def ran_again(self):
        """How many runs each rank has done again, by rank."""
        return [rank.ran_again for rank in self._ranks]

    def have_the_unlucky_card_at(self, celsius, blade):
        """Have the unlucky rank's card so hot, and wait until it knows."""
        blade.served.tell(f"celsius {UNLUCKY} {celsius}")
        opened = self._opened[UNLUCKY]
        wait_until(
            lambda: (
                opened.host.carry_out(opened.card.telemetry()).engines.celsius
                == celsius
            )
        )

    def break_the_unlucky_cards_engine(self, blade):
        """Break the engine that the unlucky rank's next run is on, for good.
        The program has none of its own, and a card whose engines are all idle
        gives a run its first.

        💡 The process says nothing of a line it has heard, and it hears them
        in order: once it is as hot as the next one says, it has heard this.
        """
        blade.served.tell(f"break {UNLUCKY} 0")
        self.have_the_unlucky_card_at(COOL + 1, blade)

    def engines_that_crashed(self):
        """The engine of each crash that each rank's card has dumped, by rank."""
        return [
            [
                CrashDump.from_bytes(dump).engine
                for dump in each.card.crash_dumps
            ]
            for each in self._opened
        ]

    def retired_engines(self):
        """How many engines each rank's card uses no more, by rank."""
        return [
            each.host.carry_out(each.card.identify()).retired_engines
            for each in self._opened
        ]

    def each_card_loads(self, program):
        """Each card's handle for a program that is not the ranks', by rank."""
        return [
            each.host.carry_out(each.card.load(program.image()))
            for each in self._opened
        ]

    def each_card_still_has(self, handles):
        """Raises StaleHandle if a card has forgotten its one of `handles`."""
        for each, handle in zip(self._opened, handles, strict=True):
            each.host.carry_out(each.card.check(handle))

    def wait_for_the_reset(self):
        """Wait until the unlucky rank's card has been reset."""
        rank = self._opened[UNLUCKY]
        handle, _ = self._backends[UNLUCKY].loaded()
        deadline = time.monotonic() + PATIENCE
        while time.monotonic() < deadline:
            try:
                rank.host.carry_out(rank.card.check(handle))
            except StaleHandle:
                return
        pytest.fail(f"The card was not reset within {PATIENCE} s.")

    def as_the_unlucky_run_starts(self, happens):
        """Have `happens` called as the unlucky rank's next run starts, once.

        Its peer's run may have started by then, and waits for this one.
        """
        self._before_each("execute", happens, times=1)

    def as_the_unlucky_runs_start(self, happens, *, times):
        """Have `happens` called as each of the unlucky rank's next runs
        starts, `times` times, or for ever if None.

        Returns a list that grows by one each time.
        """
        return self._before_each("execute", happens, times)

    def as_the_unlucky_programs_are_loaded(self, happens, *, times):
        """The same, as the unlucky rank next loads its program."""
        return self._before_each("load", happens, times)

    def _before_each(self, what, happens, times):
        card = self._opened[UNLUCKY].card
        do = getattr(card, what)
        happened = []

        def do_after(*args, **which):
            if times is None or len(happened) < times:
                happened.append(True)
                happens()
            return do(*args, **which)

        setattr(card, what, do_after)
        return happened

    def as_the_unlucky_program_is_loaded(self, happens):
        """Have `happens` called as the unlucky rank next loads, once."""
        self._before_each("load", happens, times=1)

    def another_user_takes_the_unlucky_engine(self):
        """Another user of the unlucky rank's card activates a program."""
        rank = self._opened[UNLUCKY]
        self._another = rank.host.carry_out(rank.card.open_channel())
        rank.host.carry_out(take_an_engine_of(self._another))

    def another_user_goes(self):
        self._opened[UNLUCKY].host.carry_out(self._another.close())


def _four_of(number):
    """A run's input: `number`, four times."""
    return struct.pack("<4f", *[number] * 4)


def _recording_what_it_runs(card):
    """Have `card` keep the number each run it starts is given, and the
    entry each is of: the two lists."""
    ran, entries = [], []
    execute = card.execute

    def execute_and_keep(handle, given, output_length, *, entry):
        ran.append(struct.unpack("<4f", given)[0])
        entries.append(entry)
        return execute(handle, given, output_length, entry=entry)

    card.execute = execute_and_keep
    return ran, entries


class Backend:
    """🎭 A rank's program, in place of one PyTorch compiled.

    Of two entries: `ONCE` all-reduces its input, four numbers, and
    `TWICE` all-reduces twice its input.
    """

    def __init__(self, host, card, *, rank, ids, columns, activates=False):
        self._host, self._card = host, card
        self._activates = activates
        self._program = Program()
        communicator = Communicator(
            self._program, rank=rank, ids=ids, columns=columns, capacity=LENGTH
        )
        self._program.output(
            communicator.all_reduce(self._program.input(LENGTH))
        )
        self._program.entry()
        part = self._program.input(LENGTH)
        doubled = self._program.scratch(LENGTH)
        self._program.step(
            tensor_operations.ADD, [part, part], doubled, parameters=(1, 4)
        )
        self._program.output(communicator.all_reduce(doubled))
        self._loaded = self._activation = None
        self.load_again()

    def loaded(self):
        return self._activation or self._loaded, None

    def load_again(self):
        self._unload()
        self._loaded = self._host.carry_out(
            self._card.load(self._program.image())
        )
        if self._activates:
            try:
                self._activation = self._host.carry_out(
                    self._card.activate(self._loaded)
                )
            except NoEngine:
                self._unload()
                raise

    def _unload(self):
        with contextlib.suppress(StaleHandle):
            if self._activation is not None:
                self._host.carry_out(self._card.deactivate(self._activation))
            if self._loaded is not None:
                self._host.carry_out(self._card.unload(self._loaded))
        self._loaded = self._activation = None


@contextlib.contextmanager
def a_group(
    blade,
    *,
    ids=IDS,
    patience=PATIENCE,
    columns=None,
    images=None,
    activates=False,
):
    """The two ranks, their cards opened and their programs loaded.

    The programs name the cards by `ids`, and with `columns` add up as a
    grid's do, so many to a row. Each rank boots its card with `images`, if
    it has no flash, and `activates` its program if told. What every rank says
    is pooled as vLLM's group does it, each waiting for the other.
    """
    said = [None] * len(IDS)
    met = threading.Barrier(len(IDS), timeout=PATIENCE)

    def everyone_for(rank):
        def everyone(mine):
            said[rank] = mine
            met.wait()
            pooled = list(said)
            met.wait()
            return pooled

        return everyone

    with contextlib.ExitStack() as opened, ThreadPoolExecutor() as threads:
        cards = [
            opened.enter_context(
                open_card(blade.directory, rank, shared=SHARED, images=images)
            )
            for rank in RANKS
        ]
        backends = [
            Backend(
                card.host,
                card.card,
                rank=rank,
                ids=ids,
                columns=columns,
                activates=activates,
            )
            for rank, card in zip(RANKS, cards, strict=True)
        ]
        ranks = [
            Rank(
                card,
                backend,
                rank=rank,
                everyone=everyone_for(rank),
                patience=patience,
            )
            for rank, card, backend in zip(RANKS, cards, backends, strict=True)
        ]
        yield Group(ranks, cards, backends, threads)
