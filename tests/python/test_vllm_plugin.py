"""🧵 socpuppet's plugin for vLLM, its parts one by one, with no cards.

vLLM serving from the cards through it is test_vllm_on_cards.py; these
are the parts it rests on: when vLLM is given the cards' platform, how
vLLM's own operations in a model's graph are put in terms the cards run,
and what a worker is told when the cards are not where it looks.
"""

import pytest

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

import socpuppet_vllm
import torch
import vllm.distributed.parallel_state  # noqa: F401 (registers its collectives)
from socpuppet_vllm import cards, vfio_user
from socpuppet_vllm.operations import (
    causal_attention,
    in_socpuppets_terms,
    rms_norm,
)
from socpuppet_vllm.platform import CardPlatform
from vllm import SamplingParams
from vllm.platforms.interface import Platform
from vllm.utils.import_utils import resolve_obj_by_qualname

from socpuppet.lowering import all_reduce


class TestTheEntryPoint:
    def test_gives_vllm_no_platform_until_told_where_the_cards_are(
        self, monkeypatch
    ):
        monkeypatch.delenv(cards.WHERE, raising=False)

        assert socpuppet_vllm.register() is None

    def test_gives_vllm_the_cards_platform_once_told(self, monkeypatch):
        monkeypatch.setenv(cards.WHERE, "vfio-user:/nowhere")

        named = socpuppet_vllm.register()

        assert issubclass(resolve_obj_by_qualname(named), Platform)


class TestThePlatform:
    def test_refuses_a_request_that_is_not_greedy(self):
        with pytest.raises(ValueError, match="temperature=0"):
            CardPlatform.validate_request(None, SamplingParams(temperature=0.8))

    def test_takes_a_greedy_request(self):
        CardPlatform.validate_request(None, SamplingParams(temperature=0))


class TestFindingTheCards:
    def test_refuses_a_way_of_reaching_them_there_is_not_naming_those_there_are(
        self, monkeypatch
    ):
        monkeypatch.setenv(cards.WHERE, "pigeon:/loft")

        with (
            pytest.raises(ValueError, match="vfio-user:<directory>") as refused,
            cards.open_card(0),
        ):
            pass

        assert "accel:<directory>" in str(refused.value)

    def test_over_vfio_user_asks_for_the_fabric_to_be_up_first(self, tmp_path):
        with (
            pytest.raises(FileNotFoundError, match="the_fabric_up"),
            vfio_user.open_card(tmp_path, 0, shared=1 << 20),
        ):
            pass

    def test_through_the_driver_asks_for_the_fabric_to_be_up_first(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv(cards.WHERE, f"accel:{tmp_path}")

        with (
            pytest.raises(FileNotFoundError, match="the_fabric_up"),
            cards.open_card(0),
        ):
            pass


class Calls(torch.nn.Module):
    """A model that calls one of vLLM's operations, as vLLM's layers do."""

    def __init__(self, operation):
        super().__init__()
        self.operation = operation

    def forward(self, x):
        return self.operation(x)


def rewritten(operation, *, rank=0):
    graph = torch.fx.symbolic_trace(Calls(operation))
    return in_socpuppets_terms(graph, rank=rank, layers={})


class TestVllmsOperationsInTheCardsTerms:
    def test_an_all_reduce_is_socpuppets(self):
        graph = rewritten(
            lambda x: torch.ops.vllm.all_reduce(x, group_name="tp:0")
        )

        (called,) = [n for n in graph.graph.nodes if n.op == "call_function"]
        assert called.target is all_reduce

    def test_an_all_gather_puts_this_ranks_part_in_its_place(self):
        graph = rewritten(
            lambda x: torch.ops.vllm.all_gather(x, -1, 4, group_name="tp:0"),
            rank=1,
        )

        gathered = graph(torch.tensor([[1.0, 2.0]]))

        # 🎭 Off the cards an all-reduce is of a group of one: the other
        # ranks' parts are the zeros they start as.
        assert gathered.tolist() == [[0, 0, 1, 2, 0, 0, 0, 0]]

    def test_refuses_an_all_gather_along_another_dimension_than_the_last(
        self,
    ):
        with pytest.raises(ValueError, match="the last alone"):
            rewritten(
                lambda x: torch.ops.vllm.all_gather(x, 0, 4, group_name="tp:0")
            )

    def test_refuses_one_of_vllms_it_has_no_terms_for(self):
        with pytest.raises(ValueError, match="vllm::reduce_scatter"):
            rewritten(
                lambda x: torch.ops.vllm.reduce_scatter(
                    x, 0, 4, group_name="tp:0"
                )
            )


class TestTheTerms:
    def test_causal_attention_is_pytorchs_with_heads_shared(self):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)

        mixed = causal_attention(query, key, value, scale=0.5)

        expected = torch.nn.functional.scaled_dot_product_attention(
            query.transpose(0, 1),
            key.transpose(0, 1),
            value.transpose(0, 1),
            is_causal=True,
            scale=0.5,
            enable_gqa=True,
        ).transpose(0, 1)
        torch.testing.assert_close(mixed, expected)

    def test_rms_norm_is_pytorchs(self):
        torch.manual_seed(0)
        x, weight = torch.randn(3, 8), torch.randn(8)

        torch.testing.assert_close(
            rms_norm(x, weight, 1e-5),
            torch.nn.functional.rms_norm(x, (8,), weight, 1e-5),
        )
