"""🧵 The collectives in PyTorch's graph, compiled for four cards.

    PyTorch ══ 🎭 a scripted host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

A model split across cards calls a collective where the cards combine
their parts: `socpuppet.lowering` has each as an operation for a graph,
which it writes into each card's program with `sp.Communicator`. Here a
function that calls one is compiled for each of the blade's four cards
(`socpuppet.torch_backend.CardGroup`), and the four are run together, on
🎭 the stand-in for the cards' firmware and on Zephyr.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

import socpuppet as sp  # noqa: E402
from pytorch_on_a_blade import CARDS, IDS, IMAGE, a_blade_for_pytorch  # noqa: E402
from socpuppet.accelerator_messages import WORD  # noqa: E402
from socpuppet.lowering import all_gather  # noqa: E402
from socpuppet.torch_backend import CardGroup  # noqa: E402

pytestmark = [
    pytest.mark.usefixtures("fresh_dynamo"),
    pytest.mark.platform,
    pytest.mark.long,
]

#: What every card is given: two rows of three numbers.
GIVEN = torch.tensor([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
#: An input of another shape, and less of it.
FEWER = torch.tensor([[7.0, 8.0, 9.0]])


@pytest.fixture(params=["the stand-in", "Zephyr"])
def the_blade(request, firmware):
    """A host for PyTorch's backend on a board of four cards, with the
    fabric up: the host, its cards and the fabric manager."""
    return a_blade_for_pytorch(
        firmware(IMAGE) if request.param == "Zephyr" else None
    )


class TestAnAllGatherInAGraph:
    def test_gives_every_card_every_cards_rows_by_rank(self, the_blade):
        host, cards, _ = the_blade
        group = CardGroup(host, cards, IDS)
        group.compile([GatheringItsOwn(rank) for rank in range(CARDS)], GIVEN)

        gathered = group(GIVEN)

        every_cards = torch.cat([GIVEN + rank for rank in range(CARDS)])
        assert [each.tolist() for each in gathered] == [
            every_cards.tolist()
        ] * CARDS

    def test_has_each_card_send_each_other_its_own_tensor(self, the_blade):
        host, cards, fabric = the_blade
        group = CardGroup(host, cards, IDS)
        group.compile([GatheringItsOwn(rank) for rank in range(CARDS)], GIVEN)

        group(GIVEN)

        # To each of its three peers: a write of its six numbers, and an
        # atomic that says they are there.
        to_three_peers = sp.LinkTraffic(
            reads=0, writes=3, atomics=3, bytes=3 * (6 * 4 + WORD.size)
        )
        assert host.carry_out(fabric.traffic()) == [to_three_peers] * CARDS


class TestAGroupCalledWithOtherShapesThanItCompiled:
    def test_runs_them_as_another_entry_of_every_cards_program(self, the_blade):
        host, cards, _ = the_blade
        group = CardGroup(host, cards, IDS)
        group.compile([GatheringItsOwn(rank) for rank in range(CARDS)], GIVEN)

        fewer = group(FEWER)
        again = group(GIVEN)

        assert [each.tolist() for each in fewer] == [
            torch.cat([FEWER + rank for rank in range(CARDS)]).tolist()
        ] * CARDS
        assert [each.tolist() for each in again] == [
            torch.cat([GIVEN + rank for rank in range(CARDS)]).tolist()
        ] * CARDS
        assert [
            backend.lowered.program.entries for backend in group.backends
        ] == ([2] * CARDS)


class GatheringItsOwn(torch.nn.Module):
    """A card's part: its rank added to what it is given, all-gathered."""

    def __init__(self, rank):
        super().__init__()
        self.rank = rank

    def forward(self, x):
        return all_gather(x + self.rank, CARDS)
