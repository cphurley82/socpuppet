"""🧵 The operator of vLLM's fabric, a look at a time, against 🎭 fakes.

The operator keeps the fabric up while vLLM serves from it: it has the
switch, each of vLLM's workers has a card, and they tell each other
through files (`socpuppet_vllm.fabric`). Here the switch is
test_fabric_manager.py's fake and the workers are the test, which writes
their words, so each piece of news comes when the test says. The same
with real workers is test_vllm_rank.py's, and with vLLM
test_vllm_on_cards.py's.
"""

import contextlib
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip(
    "socpuppet_vllm",
    reason="🧵 the plugin is not installed: `uv sync --group vllm` brings it",
)

from socpuppet_vllm.fabric import (
    FabricRecord,
    TheFabric,
    Word,
    bring_up,
    recorded,
)

from test_fabric_manager import PORT, A, B, Blade


@pytest.fixture
def kept(tmp_path):
    """A fabric of two cards, up, as its operator keeps it: the operator,
    the record, and the switch the operator reaches."""
    blade = Blade()
    host = SimpleNamespace(carry_out=blade.play)
    bring_up(host, blade.fabric, [A, B])
    with recorded(tmp_path, [A, B]) as record:
        yield SimpleNamespace(
            operator=TheFabric(host, blade.switch, blade.fabric, record),
            record=record,
            switch=blade.switch,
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

    def test_it_is_not_ready_on_the_word_of_one_card_of_two(self, kept):
        kept.operator.look()
        kept.record.say(0, Word(generation=2))

        kept.operator.look()

        assert not kept.record.standing().ready

    def test_it_is_ready_once_every_card_is_said_to_be_well(self, kept):
        kept.operator.look()
        kept.record.say(0, Word(generation=2))
        kept.record.say(1, Word(generation=2))

        said = kept.operator.look()

        assert "did mark generation 2 ready" in said
        assert generation_of(kept.record) == (2, True)

    def test_a_word_of_the_generation_before_counts_for_nothing(self, kept):
        kept.record.say(0, Word(generation=1))
        kept.record.say(1, Word(generation=1))
        kept.operator.look()

        kept.operator.look()

        assert not kept.record.standing().ready


class TestWhenAWorkerSaysSomethingWentWrong:
    def test_the_next_generation_is_opened_with_no_link_changed(self, kept):
        kept.record.say(1, Word(generation=1, fault="its card was reset"))

        said = kept.operator.look()

        assert "heard card 1's worker say: its card was reset" in said
        assert generation_of(kept.record) == (2, False)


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


class TestWhileTheFabricIsTended:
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


class TestARecordLeftByAnOperatorBefore:
    def test_a_workers_old_word_is_gone_from_the_new_one(self, tmp_path):
        FabricRecord(tmp_path).say(0, Word(generation=1, fault="an old one"))

        with recorded(tmp_path, [A, B]) as record:
            assert record.word_of(0) is None


class TestTheRecordOfAGrid:
    def test_says_how_many_cards_are_in_a_row(self, tmp_path):
        with recorded(tmp_path, [A, B, A + 1, B + 1], columns=2) as record:
            assert record.standing().columns == 2


class TestTheRecordOfABlade:
    def test_says_its_cards_are_in_no_rows(self, kept):
        assert kept.record.standing().columns is None


def generation_of(record):
    """The generation the operator says the fabric is in, and if ready."""
    standing = record.standing()
    return standing.generation, standing.ready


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
