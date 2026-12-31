"""🧵 Two models of PyTorch's on the same cards, an engine for each.

    PyTorch ══ 🎭 a scripted host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch
     a model split across the four: CardGroup, on a channel of each card
     another, whole on card 2:      CardBackend, on another channel of it

Each has its programs activated (`activates=True`), which sets an engine of
each card it is on aside for it (docs/models/card-engines.md). So the whole
model answers while a run of the split one's waits on the same card, on
🎭 the stand-in for the cards' firmware and on Zephyr. What the backend does
with an activation is tests/python/test_torch_backend.py's.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

from torch._dynamo.exc import BackendCompilerFailed  # noqa: E402

import socpuppet as sp  # noqa: E402
from pytorch_on_a_blade import CARDS, IDS, IMAGE, a_blade_for_pytorch  # noqa: E402
from socpuppet.collectives import finish_together, start_together  # noqa: E402
from socpuppet.lowering import all_reduce  # noqa: E402
from socpuppet.torch_backend import CardBackend, CardGroup  # noqa: E402

pytestmark = [
    pytest.mark.usefixtures("fresh_dynamo"),
    pytest.mark.platform,
    pytest.mark.long,
]

#: The card both models are on.
SHARED = 2
#: The whole model's numbers: a matrix, and what it is given.
WEIGHTS = torch.arange(64.0).reshape(8, 8) / 64
GIVEN = torch.ones(2, 8)


@pytest.fixture(params=["the stand-in", "Zephyr"])
def the_blade(request, firmware):
    """Makes a host and the cards of a board of four, with the fabric up.

    Each card has two data channels, and so many engines.
    """

    def make(*, engines):
        host, cards, _ = a_blade_for_pytorch(
            firmware(IMAGE) if request.param == "Zephyr" else None,
            channels=2,
            engines=engines,
        )
        return host, cards

    return make


class TestAWholeModelOnACardOfASplitOnes:
    def test_answers_while_a_run_of_the_split_one_waits_there(self, the_blade):
        host, cards = the_blade(engines=2)
        users, group = split_across(host, cards)
        group(GIVEN)
        whole = whole_on(host, cards[SHARED])

        # 💡 The others' runs wait for the first card's part, however long.
        waiting = host.carry_out(started(group, users, range(1, CARDS)))
        answer = whole(2 * GIVEN)
        still_waits = not host.carry_out(
            users[SHARED].finished(waiting[SHARED])
        )
        first = host.carry_out(started(group, users, [0]))
        outputs = host.carry_out(
            finish_together(users, [*first.values(), *waiting.values()])
        )

        assert still_waits
        assert torch.allclose(answer, 2 * GIVEN @ WEIGHTS)
        for output in outputs:
            assert torch.allclose(numbers_of(output), GIVEN @ WEIGHTS)

    def test_is_refused_if_the_split_one_has_the_only_engine(self, the_blade):
        host, cards = the_blade(engines=1)
        split_across(host, cards)
        whole = whole_on(host, cards[SHARED])

        with pytest.raises(BackendCompilerFailed) as failed:
            whole(GIVEN)

        assert isinstance(failed.value.inner_exception, sp.NoEngine)


class TestASplitModelThatWasUnloaded:
    def test_has_its_engines_again_and_answers_when_it_is_called(
        self, the_blade
    ):
        host, cards = the_blade(engines=1)
        _, group = split_across(host, cards)
        group.unload()
        meanwhile = idle_engines(host, cards)

        answers = group(GIVEN)

        assert meanwhile == [1] * CARDS
        assert idle_engines(host, cards) == [0] * CARDS
        for answer in answers:
            assert torch.allclose(answer, GIVEN @ WEIGHTS)


def idle_engines(host, cards):
    """How many of each card's engines are idle."""
    return [host.carry_out(card.identify()).idle_engines for card in cards]


class Times(torch.nn.Module):
    """What it is given, times the matrix: the whole of it."""

    def __init__(self):
        super().__init__()
        self.weights = torch.nn.Parameter(WEIGHTS)

    def forward(self, x):
        return x @ self.weights


class TimesItsShare(torch.nn.Module):
    """A card's part of the same: what it is given, times the matrix's rows
    that are this card's, added up over the cards."""

    def __init__(self, rank):
        super().__init__()
        share = len(WEIGHTS) // CARDS
        self.mine = slice(rank * share, (rank + 1) * share)
        self.weights = torch.nn.Parameter(WEIGHTS[self.mine])

    def forward(self, x):
        return all_reduce(x[:, self.mine] @ self.weights)


def split_across(host, cards):
    """The model split across the four cards, compiled by a user with a
    channel of each: the channels, and the group."""
    users = [host.carry_out(card.open_channel()) for card in cards]
    group = CardGroup(host, users, IDS, activates=True)
    group.compile([TimesItsShare(rank) for rank in range(CARDS)], GIVEN)
    return users, group


def whole_on(host, card):
    """The model whole, for one card, by a user with a channel of it: it is
    compiled when it is first called."""
    channel = host.carry_out(card.open_channel())
    compiled = torch.compile(
        Times(),
        backend=CardBackend(host, channel, activates=True),
        dynamic=False,
        fullgraph=True,
    )

    def called(x):
        with torch.no_grad():
            return compiled(x)

    return called


def started(group, users, ranks):
    """Steps that start the group's last run again on the cards `ranks`, and
    return the job of each, by rank."""
    backends = [group.backends[rank] for rank in ranks]
    jobs = yield from start_together(
        [users[rank] for rank in ranks],
        [backend.loaded()[0] for backend in backends],
        [backend.held for backend in backends],
        [backend.held_entry.output_length for backend in backends],
    )
    return dict(zip(ranks, jobs, strict=True))


def numbers_of(output):
    """The numbers a run answered with, in the shape of what it was given."""
    numbers = torch.frombuffer(bytearray(output), dtype=torch.float)
    return numbers.reshape(GIVEN.shape)
