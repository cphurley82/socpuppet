"""🧵 The operator of vLLM's fabric, a look at a time, against 🎭 fakes.

The operator keeps the fabric up while vLLM serves from it: it has the
switch, each of vLLM's workers has a card, and they tell each other
through files (`socpuppet_vllm.fabric`). Here the switch is
test_fabric_manager.py's fake and the workers are the test, which writes
their words, so each piece of news comes when the test says. The same
with real workers is test_vllm_rank.py's, and with vLLM
test_vllm_on_cards.py's.

A grid has no switch, and its operator has each card's forwarder in the
switch's place: here `fake_grid`'s, two rows of three cards. A link that
goes down by itself it keeps down, with everything going round, and a
card that was reset it gives its table again and no ID, which is the
card's worker's to give. vLLM through the same is
test_vllm_in_the_guest.py's.
"""

import contextlib
import errno
import fcntl
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip(
    "socpuppet_vllm",
    reason="🧵 the plugin is not installed: `uv sync --group vllm` brings it",
)

from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import (
    FabricRecord,
    Tended,
    TheFabric,
    TheGridUp,
    Word,
    bring_up,
    recorded,
)
from socpuppet_vllm.rank import Rank, StepFailed

import socpuppet as sp
from counting_reads import CountingReads
from fake_grid import Grid
from fake_host import FakeHost
from processes import environment
from socpuppet.grid_fabric_manager import hold_link_down
from test_fabric_manager import PORT, A, B, Blade

#: The card of the grid that is reset, in the middle of row 1.
RESET = 4


@pytest.fixture
def kept(tmp_path):
    """A fabric of two cards, up, as its operator keeps it: the operator,
    the record, and the switch the operator reaches. The cards are the
    workers', and answer nobody else."""
    with a_blade_kept(tmp_path, cards_are_kept=False) as kept:
        for card in kept.blade.cards:
            card.is_anothers = True
        yield kept


@pytest.fixture
def kept_with_its_cards(tmp_path):
    """The same, the operator having a data channel of each card."""
    with a_blade_kept(tmp_path, cards_are_kept=True) as kept:
        yield kept


@contextlib.contextmanager
def a_blade_kept(directory, *, cards_are_kept):
    blade = BladeOnTheWall()
    host = SimpleNamespace(carry_out=blade.play, interrupt=blade.interrupt)
    counted = CountingReads(blade.switch)
    fabric = sp.FabricManager(counted, blade.cards)
    bring_up(host, fabric, [A, B])
    if not cards_are_kept:
        fabric.let_the_cards_go()
    with recorded(directory, [A, B], cards_are_kept=cards_are_kept) as record:
        yield SimpleNamespace(
            operator=TheFabric(host, blade.switch, fabric, record),
            record=record,
            switch=blade.switch,
            counted=counted,
            blade=blade,
        )


@pytest.fixture
def kept_grid(tmp_path):
    """A grid of two rows of three cards, up, as its operator keeps it: the
    operator, the record, and the grid."""
    with a_grid_kept(tmp_path, cards_are_kept=False) as kept:
        yield kept


@pytest.fixture
def kept_grid_with_its_cards(tmp_path):
    """The same, the operator having a data channel of each card."""
    with a_grid_kept(tmp_path, cards_are_kept=True) as kept:
        yield kept


@contextlib.contextmanager
def a_grid_kept(directory, *, cards_are_kept):
    grid = GridOnTheWall(2, 3)
    host = SimpleNamespace(carry_out=grid.play, interrupt=grid.interrupt)
    grid.play(grid.fabric.bring_up(grid.ids))
    if not cards_are_kept:
        grid.fabric.let_the_cards_go()
    with recorded(
        directory, grid.ids, columns=3, cards_are_kept=cards_are_kept
    ) as record:
        yield SimpleNamespace(
            operator=TheGridUp(host, grid.fabric, record),
            record=record,
            grid=grid,
        )


class TestWhenNothingHasGoneWrong:
    def test_a_look_does_nothing(self, kept):
        assert kept.operator.look() == []
        assert generation_of(kept.record) == (1, True)


class TestWhenALinkGoesDown:
    @pytest.fixture(autouse=True)
    def link_down(self, kept):
        kept.operator.take_a_link_down(PORT)

    def test_the_next_generation_is_opened_and_the_link_mended(self, kept):
        said = kept.operator.look()

        assert f"did reset port {PORT}, and its link trained again" in said
        assert f"did route ID {B:#x} to port {PORT}" in said
        assert generation_of(kept.record) == (2, False)

    def test_it_is_not_ready_on_the_word_of_one_worker_of_two(self, kept):
        kept.record.say(0, Word(generation=1))
        kept.record.say(1, Word(generation=1))
        kept.operator.look()
        kept.record.say(0, Word(generation=2))

        kept.operator.look()

        assert not kept.record.standing().ready

    def test_it_is_ready_once_every_worker_says_its_card_is_well(self, kept):
        kept.operator.look()
        kept.record.say(0, Word(generation=2))
        kept.record.say(1, Word(generation=2))

        said = kept.operator.look()

        assert "did mark generation 2 ready" in said
        assert generation_of(kept.record) == (2, True)

    def test_it_is_ready_though_a_card_has_no_worker(self, kept):
        kept.record.say(0, Word(generation=1))
        kept.operator.look()
        kept.record.say(0, Word(generation=2))

        kept.operator.look()

        assert generation_of(kept.record) == (2, True)

    def test_it_is_ready_though_a_worker_whose_step_is_over_says_nothing(
        self, kept
    ):
        kept.record.say(0, Word(generation=1))
        kept.record.say(1, Word(generation=1))
        kept.record.rest(1)
        kept.operator.look()
        kept.record.say(0, Word(generation=2))

        kept.operator.look()

        assert generation_of(kept.record) == (2, True)

    def test_it_is_ready_though_a_worker_was_killed(self, kept, tmp_path):
        kept.record.say(0, Word(generation=1))
        with a_worker_in_a_process(tmp_path, card=1) as worker:
            worker.kill()
        kept.operator.look()
        kept.record.say(0, Word(generation=2))

        kept.operator.look()

        assert generation_of(kept.record) == (2, True)


class TestWhenTheStepOfAWorkerIsOver:
    def test_nothing_of_its_own_is_left_in_the_directory(self, kept, tmp_path):
        before = sorted(tmp_path.iterdir())
        kept.record.say(0, Word(generation=1))
        said = sorted(tmp_path.iterdir())

        kept.record.rest(0)

        assert said != before
        assert sorted(tmp_path.iterdir()) == before


class TestWhenEveryWorkersWordComesBeforeALinksInterrupt:
    def test_the_generation_is_not_called_ready(self, kept):
        kept.operator.take_a_link_down(PORT)
        kept.operator.look()
        kept.record.say(0, Word(generation=2))
        kept.record.say(1, Word(generation=2))
        kept.switch.link_goes_down(PORT)

        kept.operator.look(interrupted=False)

        assert generation_of(kept.record) == (3, False)


class TestWhenAWorkerSaysSomethingWentWrong:
    def test_the_next_generation_is_opened_with_no_link_changed(self, kept):
        kept.record.say(1, Word(generation=1, fault="its card was reset"))

        said = kept.operator.look()

        assert "heard card 1's worker say: its card was reset" in said
        assert generation_of(kept.record) == (2, False)

    def test_it_is_heard_once_though_the_worker_has_not_joined_yet(self, kept):
        kept.record.say(1, Word(generation=1, fault="its card was reset"))
        kept.operator.look()

        said = kept.operator.look()

        assert said == []
        assert generation_of(kept.record) == (2, False)


class TestWhenACardHasTwoWorkers:
    """Two vLLMs share it, a worker of each."""

    @pytest.fixture
    def workers(self, kept, tmp_path):
        """What each writes its words with, both in generation 1."""
        workers = [FabricRecord(tmp_path), FabricRecord(tmp_path)]
        for worker in workers:
            worker.say(1, Word(generation=1))
        return workers

    def test_what_one_says_went_wrong_is_heard_though_the_other_is_well(
        self, kept, workers
    ):
        of_spam, of_eggs = workers
        of_spam.say(1, Word(generation=1, fault="its run failed"))
        of_eggs.say(1, Word(generation=1))

        said = kept.operator.look()

        assert "heard card 1's worker say: its run failed" in said

    def test_a_generation_is_not_ready_on_the_word_of_one(self, kept, workers):
        kept.operator.take_a_link_down(PORT)
        kept.operator.look()
        of_spam, _ = workers
        of_spam.say(1, Word(generation=2))

        kept.operator.look()

        assert generation_of(kept.record) == (2, False)


class TestWhenACardIsResetWhoseOperatorHasIt:
    def test_the_operator_gives_it_its_id_and_routes_to_it(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        kept.blade.cards[PORT].reset()
        kept.switch.link_goes_down_and_up(PORT)

        said = kept.operator.look()

        assert f"did give card {PORT} its ID {B:#04x}" in said
        assert f"did route ID {B:#x} to port {PORT}" in said
        assert kept.blade.cards[PORT].accelerator_id == B

    def test_the_generation_is_ready_once_every_card_is_said_to_be_well(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        kept.blade.cards[PORT].reset()
        kept.switch.link_goes_down_and_up(PORT)
        kept.operator.look()
        kept.record.say(0, Word(generation=2))
        kept.record.say(1, Word(generation=2))

        kept.operator.look()

        assert generation_of(kept.record) == (2, True)


class TestWhenACardDoesNotAnswerItsOperatorInTheMiddleOfAMend:
    @pytest.fixture(autouse=True)
    def silent(self, kept_with_its_cards):
        """Card 0 does not answer in time, and card 1 has been reset."""
        blade = kept_with_its_cards.blade
        blade.cards[0].is_busy = True
        blade.cards[PORT].reset()
        blade.switch.link_goes_down_and_up(PORT)

    def test_it_says_so_once_however_often_it_tries(self, kept_with_its_cards):
        operator = kept_with_its_cards.operator

        said = [*operator.look(), *operator.look()]

        about_it = [line for line in said if "A run is in the way" in line]
        assert len(about_it) == 1

    def test_the_generation_is_not_ready_though_every_card_is_said_to_be_well(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        kept.operator.look()
        kept.record.say(0, Word(generation=2))
        kept.record.say(1, Word(generation=2))

        kept.operator.look()

        assert generation_of(kept.record) == (2, False)

    def test_once_it_answers_the_fabric_is_mended_in_the_same_generation(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        kept.operator.look()
        kept.blade.cards[0].is_busy = False

        said = kept.operator.look()

        assert f"did give card {PORT} its ID {B:#04x}" in said
        assert generation_of(kept.record) == (2, False)


class TestWhenACardIsResetAsItsOperatorAsksItWhoItIs:
    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(
                sp.CardWasReset("The card was reset."), id="the runtime saw it"
            ),
            pytest.param(
                OSError(errno.EIO, "The card was reset."),
                id="Linux's driver did",
            ),
        ],
    )
    def test_the_operator_will_ask_it_again(self, kept_with_its_cards, error):
        kept = kept_with_its_cards
        kept.blade.cards[0].identify = raising(error)
        kept.switch.link_goes_down_and_up(PORT)

        said = kept.operator.look()

        assert any("will ask again" in line for line in said)


class TestWhenAnErrorThatAskingAgainDoesNotMendEndsAMend:
    def test_the_operator_ends_with_it(self, kept_with_its_cards):
        kept = kept_with_its_cards
        kept.blade.cards[0].is_anothers = True
        kept.switch.link_goes_down_and_up(PORT)

        with pytest.raises(OSError, match="Another program"):
            kept.operator.look()


class TestWhenARankWhoseCardWasResetJoinsTheFabric:
    def test_it_gives_the_card_its_id_as_the_operator_has_let_it_go(self, kept):
        card = kept.blade.cards[PORT]
        card.is_anothers = False
        card.reset()

        the_rank_of(kept, PORT).join()

        assert card.accelerator_id == B

    def test_it_leaves_the_id_to_an_operator_that_has_the_card_too(
        self, kept_with_its_cards
    ):
        card = kept_with_its_cards.blade.cards[PORT]
        card.reset()

        the_rank_of(kept_with_its_cards, PORT).join()

        assert card.accelerator_id is None


class TestWhileARankJoinsTheFabric:
    def test_the_operator_hears_of_it_and_no_more_once_it_has(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        heard = []

        the_rank_of(kept, PORT, everyone=hearing(kept.record, heard)).join()

        assert heard[0] == [PORT]
        assert workers_heard_of(kept.record) == []

    def test_the_operator_hears_of_it_and_no_more_once_it_has_failed(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        heard = []
        kept.blade.cards[PORT].recover = raising(
            OSError("The card does not answer.")
        )
        rank = the_rank_of(
            kept, PORT, patience=0, everyone=hearing(kept.record, heard)
        )

        with pytest.raises(StepFailed):
            rank.join()

        assert heard[0] == [PORT]
        assert workers_heard_of(kept.record) == []


def hearing(record, heard):
    """What a rank in a group of its own asks every rank with. Each time,
    `heard` is given the cards whose workers the operator hears of."""

    def everyone(mine):
        heard.append(workers_heard_of(record))
        return [mine]

    return everyone


def workers_heard_of(record):
    """The cards whose workers have a step to do, as the operator hears."""
    return [card for card, _ in record.words()]


class TestWhenARankCouldNotMakeItsCardWellAndTheOperatorDidNotHear:
    def test_it_joins_the_fabric_once_the_operator_is_back(
        self, kept_with_its_cards
    ):
        kept = kept_with_its_cards
        card = kept.blade.cards[PORT]
        rank = the_rank_of(kept, PORT, patience=SOON)
        rank.join()
        kept.operator.take_a_link_down(PORT)
        kept.operator.look()
        card.recover = raising(OSError("The card does not answer."))
        with pytest.raises(StepFailed):
            rank.join()
        # 💡 Its link is up, and stays so.
        card.recover = lambda: iter(())

        with kept.operator.tended():
            rank.join()

        assert generation_of(kept.record) == (3, True)


class TestWhenALinkStaysDown:
    def test_it_is_said_once_however_often_it_is_looked_at(self, kept):
        kept.switch.link_goes_down(PORT)

        said = [*kept.operator.look(), *kept.operator.look()]

        assert (
            said.count(f"saw card {PORT}'s link stay down, on port {PORT}") == 1
        )

    def test_the_generation_is_not_ready_though_every_card_is_said_to_be_well(
        self, kept
    ):
        kept.switch.link_goes_down(PORT)
        kept.operator.look()
        kept.record.say(0, Word(generation=2))
        kept.record.say(1, Word(generation=2))

        kept.operator.look()

        assert not kept.record.standing().ready

    def test_its_coming_up_is_mended_in_a_generation_of_its_own(self, kept):
        kept.switch.link_goes_down(PORT)
        kept.operator.look()
        kept.switch.link_comes_up(PORT)

        said = kept.operator.look()

        assert f"did route ID {B:#x} to port {PORT}" in said
        assert kept.record.standing().generation == 3


class TestWhenNothingHasGoneWrongOnAGrid:
    def test_a_look_does_nothing(self, kept_grid):
        assert kept_grid.operator.look() == []
        assert generation_of(kept_grid.record) == (1, True)


class TestWhenALinkOfAGridGoesDown:
    @pytest.fixture(autouse=True)
    def link_down(self, kept_grid):
        """Card 0's forwarder holds its link to card 1 down, and the
        operator is not told."""
        grid = kept_grid.grid
        grid.play(hold_link_down(grid.forwarders[0], grid.port(0, 1)))

    def test_the_next_generation_is_opened_and_everything_goes_round_it(
        self, kept_grid
    ):
        kept_grid.operator.look()

        assert generation_of(kept_grid.record) == (2, False)
        assert kept_grid.grid.way(0, 1) == [2, 1]

    def test_the_link_is_kept_down_at_its_other_end_too(self, kept_grid):
        grid = kept_grid.grid

        kept_grid.operator.look()

        assert grid.port(1, 0) in grid.forwarders[1].held

    def test_the_generation_is_ready_by_the_detour_once_every_card_is_well(
        self, kept_grid
    ):
        kept_grid.operator.look()
        every_worker_says_its_card_is_well(kept_grid, generation=2)

        kept_grid.operator.look()

        assert generation_of(kept_grid.record) == (2, True)
        assert kept_grid.grid.way(0, 1) == [2, 1]


class TestWhenACardOfAGridIsReset:
    def test_the_generation_is_not_ready_while_it_is_away_whoever_is_well(
        self, kept_grid
    ):
        kept_grid.grid.reset(RESET)
        kept_grid.operator.look()
        every_worker_says_its_card_is_well(kept_grid, generation=2)

        kept_grid.operator.look()

        assert generation_of(kept_grid.record) == (2, False)

    def test_once_it_is_back_it_has_its_table_and_its_id_is_its_workers(
        self, kept_grid
    ):
        grid = kept_grid.grid
        plain = grid.ways()
        grid.reset(RESET)
        kept_grid.operator.look()
        grid.start(RESET)

        kept_grid.operator.look()

        assert grid.cards[RESET].accelerator_id is None
        assert grid.ways() == plain

    def test_once_it_is_back_and_every_card_is_well_the_generation_is_ready(
        self, kept_grid
    ):
        kept_grid.grid.reset(RESET)
        kept_grid.operator.look()
        kept_grid.grid.start(RESET)
        kept_grid.operator.look()
        now = kept_grid.record.standing().generation
        every_worker_says_its_card_is_well(kept_grid, generation=now)

        kept_grid.operator.look()

        assert generation_of(kept_grid.record) == (now, True)


class TestWhenACardOfAGridIsResetWhoseOperatorHasIt:
    def test_the_operator_gives_it_its_id_and_its_table(
        self, kept_grid_with_its_cards
    ):
        kept, grid = kept_grid_with_its_cards, kept_grid_with_its_cards.grid
        plain = grid.ways()
        grid.reset(RESET)
        kept.operator.look()
        grid.start(RESET)

        kept.operator.look()

        assert grid.cards[RESET].accelerator_id == grid.ids[RESET]
        assert grid.ways() == plain

    def test_one_that_does_not_answer_is_brought_back_at_the_next_look(
        self, kept_grid_with_its_cards
    ):
        kept, grid = kept_grid_with_its_cards, kept_grid_with_its_cards.grid
        plain = grid.ways()

        does_not_take_its_id_the_first_time(grid, RESET)
        grid.reset(RESET)
        grid.start(RESET)
        said = kept.operator.look()

        kept.operator.look()

        assert any("A run is in the way." in line for line in said)
        assert grid.cards[RESET].accelerator_id == grid.ids[RESET]
        assert grid.ways() == plain
        assert grid.play(grid.fabric.ready())


class TestWhileTheFabricIsTended:
    def test_no_register_is_read_while_no_link_changes(self, kept):
        with kept.operator.tended():
            kept.blade.wait_for_waits(1)
            before = kept.counted.reads

            kept.blade.wait_for_waits(3)

            assert kept.counted.reads == before

    def test_a_workers_word_is_heard_though_no_link_changes(self, kept):
        lines = Lines(until="did open generation 2")
        with kept.operator.tended(lines.hear):
            kept.blade.wait_for_waits(1)

            kept.record.say(1, Word(generation=1, fault="its card was reset"))

            lines.wait()

    def test_a_link_down_is_mended_with_nobody_asking(self, kept):
        lines = Lines(until=f"did route ID {B:#x} to port {PORT}")
        with kept.operator.tended(lines.hear) as said:
            kept.operator.take_a_link_down(PORT)
            lines.wait()

        assert f"did reset port {PORT}, and its link trained again" in said

    def test_each_line_is_said_as_it_is_and_kept_too(self, kept):
        lines = Lines(until=f"did route ID {B:#x} to port {PORT}")
        with kept.operator.tended(lines.hear) as said:
            kept.operator.take_a_link_down(PORT)
            lines.wait()

        assert said == lines.heard

    def test_what_stops_the_operator_is_raised_at_the_end(self, kept):
        kept.record.clear()

        with (
            pytest.raises(FileNotFoundError, match="the fabric is not up"),
            kept.operator.tended(),
        ):
            pass

    def test_what_stops_the_operator_is_said_when_it_does(self, kept):
        lines = Lines(until="stopped tending the fabric")
        with (
            contextlib.suppress(FileNotFoundError),
            kept.operator.tended(lines.hear),
        ):
            kept.record.clear()

            lines.wait()


class TestWhileAGridIsTended:
    def test_a_link_between_two_cards_that_were_reset_is_still_heard_of(
        self, kept_grid
    ):
        # 💡 A reset clears a forwarder's enables, and this link has a
        # forwarder that was reset at each end.
        grid, neighbour = kept_grid.grid, RESET + 1

        def both_are_reset():
            for card in (RESET, neighbour):
                grid.reset(card)
                grid.start(card)

        def their_link_goes_down():
            port = grid.port(RESET, neighbour)
            grid.play(hold_link_down(grid.forwarders[RESET], port))

        with kept_grid.operator.tended():
            grid.once_waited_for(both_are_reset)
            mended = when_it_has_mended(kept_grid)
            every_worker_says_its_card_is_well(kept_grid, generation=mended)
            wait_until(lambda: generation_of(kept_grid.record)[1])

            grid.once_waited_for(their_link_goes_down)

            wait_until(lambda: kept_grid.record.standing().generation > mended)


class Sending:
    """🎭 A fabric whose cards send one write more across it each time its
    operator looks, or with `nothing` never one: `sent` is how many."""

    def __init__(self, *, nothing=False):
        self.sent = 0
        self._a_look_sends = 0 if nothing else 1

    def traffic(self):
        self.sent += self._a_look_sends
        return [SimpleNamespace(writes=self.sent)]


def waiting_on(fabric):
    """An operator of `fabric`, to wait for its traffic."""
    at_once = SimpleNamespace(carry_out=lambda steps: steps)
    return Tended(at_once, fabric, record=None)


#: Seconds a rank is given to join a fabric that is not mended, and is waited
#: out; or one that is, in a few looks of the operator's.
SOON = 2.0
#: Seconds a wait is given that a fabric whose cards send never comes near.
AMPLE = 30
SENT_AT_THE_FIRST_LOOK = 1


class TestWaitingForTraffic:
    def test_ends_once_a_card_has_sent_something_more(self):
        fabric = Sending()

        waiting_on(fabric).wait_for_traffic(timeout=AMPLE)

        assert fabric.sent == SENT_AT_THE_FIRST_LOOK + 1

    def test_told_how_many_writes_ends_once_so_many_more_were_sent(self):
        fabric = Sending()

        waiting_on(fabric).wait_for_traffic(timeout=AMPLE, writes=5)

        assert fabric.sent == SENT_AT_THE_FIRST_LOOK + 5

    def test_gives_up_in_time_where_the_cards_send_nothing(self):
        fabric = Sending(nothing=True)

        with pytest.raises(TimeoutError, match="5 more writes"):
            waiting_on(fabric).wait_for_traffic(timeout=0, writes=5)


class TestAWorkerThatStartsAStepAsTheOperatorLooks:
    def test_its_new_word_is_not_taken_away_with_its_last(
        self, tmp_path, monkeypatch
    ):
        worker, record = FabricRecord(tmp_path), FabricRecord(tmp_path)
        worker.say(0, Word(generation=1))
        look_for_the_lock = fcntl.flock

        def a_step_ends_and_another_starts(file, how):
            """💡 The operator holds the lock's file open: this is the moment
            between its reading the directory and its look at the lock."""
            monkeypatch.setattr(fcntl, "flock", look_for_the_lock)
            worker.rest(0)
            worker.say(0, Word(generation=2))
            look_for_the_lock(file, how)

        monkeypatch.setattr(fcntl, "flock", a_step_ends_and_another_starts)
        record.words()

        assert record.words() == [(0, Word(generation=2))]


class TestARecordLeftByAnOperatorBefore:
    def test_a_workers_old_word_is_gone_from_the_new_one(self, tmp_path):
        # 💡 Kept, as its process is still there: the word goes all the same.
        worker = FabricRecord(tmp_path)
        worker.say(0, Word(generation=1, fault="an old one"))

        with recorded(tmp_path, [A, B]) as record:
            assert record.words() == []


class TestTheRecordOfAGrid:
    def test_says_how_many_cards_are_in_a_row(self, tmp_path):
        with recorded(tmp_path, [A, B, A + 1, B + 1], columns=2) as record:
            assert record.standing().columns == 2


class TestTheRecordOfABlade:
    def test_says_its_cards_are_in_no_rows(self, kept):
        assert kept.record.standing().columns is None


@contextlib.contextmanager
def a_worker_in_a_process(directory, *, card):
    """A process of a worker of `card`'s, which has said its card is well in
    generation 1, and lives until the end."""
    with subprocess.Popen(
        [
            *(sys.executable, "-c"),
            "import sys\n"
            "from socpuppet_vllm.fabric import FabricRecord, Word\n"
            "record = FabricRecord(sys.argv[1])\n"
            "record.say(int(sys.argv[2]), Word(generation=1))\n"
            "print('said', flush=True)\n"
            "sys.stdin.read()\n",
            *(str(directory), str(card)),
        ],
        env=environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as worker:
        try:
            assert worker.stdout.readline() == "said\n"
            yield worker
        finally:
            worker.kill()


def every_worker_says_its_card_is_well(kept, *, generation):
    """Each card's worker says its card is well, in `generation`."""
    for rank in range(len(kept.record.standing().ids)):
        kept.record.say(rank, Word(generation=generation))


def generation_of(record):
    """The generation the operator says the fabric is in, and if ready."""
    standing = record.standing()
    return standing.generation, standing.ready


def when_it_has_mended(kept):
    """Wait until the operator has opened a generation, and mended all it
    can: which it is."""
    wait_until(lambda: kept.record.standing().generation > 1)
    kept.grid.wait_for_waits(2)
    return kept.record.standing().generation


def wait_until(true):
    """Wait until `true()`, and no longer than a slow machine takes."""
    deadline = time.monotonic() + AMPLE
    while not true():
        assert time.monotonic() < deadline, "It never came true."
        time.sleep(0.001)


class OnTheWall(FakeHost):
    """🎭 A fake host that the operator waits at in a thread of its own, and
    in the wall's time. `waits` counts how often it has."""

    def __init__(self, *shape):
        self.waits = 0
        self._told = threading.Event()
        self._news = queue.SimpleQueue()
        super().__init__(*shape)

    @property
    def messages(self):
        return int(self._told.is_set())

    @messages.setter
    def messages(self, count):
        if count:
            self._told.set()

    def interrupt(self, *, timeout):
        yield from ()
        self.waits += 1
        with contextlib.suppress(queue.Empty):
            self._news.get_nowait()()
        if came := self._told.wait(timeout / sp.s(1)):
            self._told.clear()
        return int(came)

    def once_waited_for(self, news):
        """Have `news()` happen all at once to the operator: in its own
        thread, as it goes to wait."""
        self._news.put(news)

    def wait_for_waits(self, count):
        """Wait until the operator has gone to wait `count` times more."""
        enough = self.waits + count
        wait_until(lambda: self.waits >= enough)


def raising(error):
    """A card's driver's call that ends with `error`."""

    def call():
        yield from ()
        raise error

    return call


def does_not_take_its_id_the_first_time(grid, card):
    """Have `card` not answer in time the next time it is given its ID."""

    def is_busy(given):
        assert given == card
        grid.when_given = lambda card: None
        grid.cards[card].accelerator_id = None
        raise TimeoutError("A run is in the way.")

    grid.when_given = is_busy


def the_rank_of(kept, number, *, patience=AMPLE, everyone=lambda mine: [mine]):
    """The part of vLLM's worker that has card `number`, in a group of its
    own: it waits for no other."""
    return Rank(
        OpenCard(
            SimpleNamespace(carry_out=kept.blade.play),
            kept.blade.cards[number],
            kept.record.standing().ids,
            kept.record,
        ),
        backend=None,
        rank=number,
        everyone=everyone,
        patience=patience,
    )


class BladeOnTheWall(OnTheWall, Blade):
    """🎭 Two cards and their switch, for an operator that waits."""


class GridOnTheWall(OnTheWall, Grid):
    """🎭 A grid of cards, for an operator that waits."""


class Lines:
    """What the operator says, as it says it, and a wait for the line
    that starts with `until`."""

    def __init__(self, *, until):
        self.heard = []
        self._until = until
        self._said = threading.Event()

    def hear(self, line):
        self.heard.append(line)
        if line.startswith(self._until):
            self._said.set()

    def wait(self):
        """Wait for the line, and no longer than a slow machine takes."""
        assert self._said.wait(30), f"Only heard {self.heard}."
