"""🧵 A model of PyTorch's goes on after a card's engine crashes, or overheats.

    PyTorch ══ 🎭 a scripted host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch
     a model split across the four: CardGroup, on a channel of each card
     or whole on one card:          CardBackend, on a channel of it

The card contains a crash, and saves itself from the heat
(docs/models/card-crashes.md, card-telemetry.md): the call that it happens to
fails, and says why. What is held here is the call after that. It has to be
answered with the very bytes that it would have been, and the other cards were
in the middle of adding up with the one that failed, so their programs have
each counted a part that never came.

💡 The accident is an addition, and the split model adds nothing but the cards'
parts: so it comes in the middle of the collective.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

import socpuppet as sp  # noqa: E402
from a_card_in_trouble import COOL, TOO_HOT, how_warm_it_is  # noqa: E402
from card_programs import adding  # noqa: E402
from pytorch_on_a_blade import CARDS, IDS, IMAGE, a_blade_for_pytorch  # noqa: E402
from socpuppet.lowering import all_reduce  # noqa: E402
from socpuppet.tensor_operations import ADD, OPERATIONS  # noqa: E402
from socpuppet.torch_backend import CardBackend, CardGroup  # noqa: E402

pytestmark = [
    pytest.mark.usefixtures("fresh_dynamo"),
    pytest.mark.platform,
    pytest.mark.long,
]

#: The card that is too hot, or whose engine breaks for good.
UNLUCKY = 1
#: The model's numbers: a matrix, and two things that it is given.
WEIGHTS = torch.arange(64.0).reshape(8, 8) / 64
GIVEN = torch.ones(2, 8)
NEXT = torch.arange(16.0).reshape(2, 8)


class Accident:
    """🎭 An addition whose engine traps, the next time once it `is_due`."""

    def __init__(self):
        self.is_due = False

    def __call__(self, operands, parameters):
        if self.is_due:
            self.is_due = False
            return sp.EngineFailure.TRAPPED
        return OPERATIONS[ADD](operands, parameters)


@pytest.fixture
def accident():
    return Accident()


@pytest.fixture(params=["the stand-in", "Zephyr"])
def the_blade(request, firmware, accident):
    """Makes a host and the cards of a board of four, with the fabric up,
    each card with so many engines, which can have the `accident`. It reports
    its errors, unless told not to, and has sensors with `telemetry`."""

    def make(*, engines=1, errors=True, telemetry=False):
        host, cards, _ = a_blade_for_pytorch(
            firmware(IMAGE) if request.param == "Zephyr" else None,
            channels=1,
            engines=engines,
            errors=errors,
            telemetry=telemetry,
            operations={**OPERATIONS, ADD: accident},
        )
        return host, cards

    return make


@pytest.fixture
def a_warm_blade(the_blade):
    """The same, whose cards have sensors."""
    return the_blade(telemetry=True)


class TestASplitModelWhoseCallHasAnEngineCrash:
    def test_says_which_cards_run_it_was_and_why(self, the_blade, accident):
        group = split_across(*the_blade())
        accident.is_due = True

        with pytest.raises(sp.CollectiveError) as failed:
            group(GIVEN)

        (crashed,) = [
            rank
            for rank, outcome in enumerate(failed.value.outcomes)
            if isinstance(outcome, sp.WorkloadCrashed)
        ]
        assert f"card {crashed}'s run ended CRASHED at step" in str(
            failed.value
        )

    def test_answers_the_next_as_if_there_had_been_none(
        self, the_blade, accident
    ):
        group = split_across(*the_blade())
        before = group(NEXT)
        accident.is_due = True
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)

        after = group(NEXT)

        assert_the_same(after, before)

    def test_does_not_start_afresh_by_itself_if_its_parts_are_sealed(
        self, the_blade, accident
    ):
        group = split_across(*the_blade())
        for backend in group.backends:
            backend.seal()
        accident.is_due = True
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)

        with pytest.raises(RuntimeError, match=r"Call load_again\(\)"):
            group(NEXT)

    def test_that_is_sealed_answers_once_each_part_is_loaded_again(
        self, the_blade, accident
    ):
        group = split_across(*the_blade())
        before = group(NEXT)
        for backend in group.backends:
            backend.seal()
        accident.is_due = True
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)

        for backend in group.backends:
            backend.load_again()

        assert_the_same(group(NEXT), before)

    def test_has_no_card_reset_for_it(self, the_blade, accident):
        host, cards = the_blade()
        group = split_across(host, cards)
        kept = [host.carry_out(card.load(adding(1))) for card in cards]
        accident.is_due = True
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)

        group(NEXT)

        # A card that was reset has forgotten every program.
        for card, handle in zip(cards, kept, strict=True):
            host.carry_out(card.check(handle))


class TestASplitModelWhoseEngineIsPastMending:
    def test_goes_on_with_another_engine_of_the_card(self, the_blade):
        host, cards = the_blade(engines=2)
        group = split_across(host, cards)
        before = group(NEXT)
        its_first = group.backends[UNLUCKY].handle.engines
        break_an_engine(host, group)
        with pytest.raises(sp.CollectiveError, match=f"card {UNLUCKY}'s run"):
            group(GIVEN)

        after = group(NEXT)

        assert_the_same(after, before)
        assert group.backends[UNLUCKY].handle.engines != its_first

    def test_says_which_card_has_none_left(self, the_blade):
        host, cards = the_blade(engines=1, errors=False)
        group = split_across(host, cards)
        break_an_engine(host, group)
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)

        with pytest.raises(sp.NoEngine, match=f"Card {UNLUCKY} of the group"):
            group(NEXT)

    def test_says_which_card_died_of_having_none_left(self, the_blade):
        # A card that reports its errors can say that it is of no use any more.
        host, cards = the_blade(engines=1)
        group = split_across(host, cards)
        break_an_engine(host, group)
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)

        with pytest.raises(
            sp.ChannelLost, match=rf"The card died(.|\n)*card {UNLUCKY} of the"
        ):
            group(NEXT)


class TestASplitModelOneOfWhoseCardsIsTooHot:
    def test_says_which_card_it_is(self, a_warm_blade):
        host, cards = a_warm_blade
        group = split_across(host, cards)
        have_a_card_at(TOO_HOT, host, cards)

        with pytest.raises(
            sp.CollectiveError,
            match=f"card {UNLUCKY}'s run was refused, its card being too hot",
        ):
            group(GIVEN)

    def test_answers_once_it_has_cooled_as_if_it_had_not_been(
        self, a_warm_blade
    ):
        host, cards = a_warm_blade
        group = split_across(host, cards)
        before = group(NEXT)
        have_a_card_at(TOO_HOT, host, cards)
        with pytest.raises(sp.CollectiveError):
            group(GIVEN)
        have_a_card_at(COOL, host, cards)

        after = group(NEXT)

        assert_the_same(after, before)


@pytest.mark.parametrize(
    "activates",
    [False, True],
    ids=["on any engine", "with an engine of its own"],
)
class TestAWholeModelWhoseCallHasItsEngineCrash:
    def test_answers_the_next_as_if_there_had_been_none(
        self, the_blade, accident, activates
    ):
        host, cards = the_blade()
        _, compiled = whole_on(host, cards[UNLUCKY], activates=activates)
        before = compiled(NEXT)
        accident.is_due = True
        with pytest.raises(sp.WorkloadCrashed):
            compiled(GIVEN)

        after = compiled(NEXT)

        assert torch.equal(after, before)

    def test_does_not_start_afresh_by_itself_if_it_is_sealed(
        self, the_blade, accident, activates
    ):
        host, cards = the_blade()
        backend, compiled = whole_on(host, cards[UNLUCKY], activates=activates)
        compiled(NEXT)
        backend.seal()
        accident.is_due = True
        with pytest.raises(sp.WorkloadCrashed):
            compiled(GIVEN)

        with pytest.raises(RuntimeError, match=r"Call load_again\(\)"):
            compiled(NEXT)


class TimesItsShare(torch.nn.Module):
    """A card's part of what it is given times the matrix: by the rows that
    are this card's, added up over the cards."""

    def __init__(self, rank):
        super().__init__()
        share = len(WEIGHTS) // CARDS
        self.mine = slice(rank * share, (rank + 1) * share)
        self.weights = torch.nn.Parameter(WEIGHTS[self.mine])

    def forward(self, x):
        return all_reduce(x[:, self.mine] @ self.weights)


class TimesAndMore(torch.nn.Module):
    """What it is given, times the matrix, and the same again."""

    def __init__(self):
        super().__init__()
        self.weights = torch.nn.Parameter(WEIGHTS)

    def forward(self, x):
        y = x @ self.weights
        return y + y


def split_across(host, cards):
    """The model split across the four cards, compiled, by a user that has an
    engine of each."""
    users = [host.carry_out(card.open_channel()) for card in cards]
    group = CardGroup(host, users, IDS, activates=True)
    group.compile([TimesItsShare(rank) for rank in range(CARDS)], GIVEN)
    return group


def whole_on(host, card, *, activates):
    """The model whole, for one card: its backend, and what runs it."""
    backend = CardBackend(
        host, host.carry_out(card.open_channel()), activates=activates
    )
    compiled = torch.compile(
        TimesAndMore(), backend=backend, dynamic=False, fullgraph=True
    )

    def called(x):
        with torch.no_grad():
            return compiled(x)

    return backend, called


def break_an_engine(host, group):
    """Break the unlucky card's engine that the group has, for good."""
    (engine,) = group.backends[UNLUCKY].handle.engines
    host.placed[UNLUCKY].engines[engine].broken = True


def have_a_card_at(celsius, host, cards):
    """Have the unlucky card's engines so hot, and wait until it knows."""
    host.placed[UNLUCKY].sensors.engines.celsius = celsius
    assert host.carry_out(how_warm_it_is(cards[UNLUCKY])) == celsius


def assert_the_same(answers, others):
    """Every card's answer is, to the last bit."""
    assert len(answers) == len(others)
    for answer, other in zip(answers, others, strict=True):
        assert torch.equal(answer, other)
