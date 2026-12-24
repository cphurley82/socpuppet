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

from types import SimpleNamespace

import socpuppet_vllm
import torch

# 💡 Importing each registers vLLM's operations: its collectives, and its
# attention.
import vllm.distributed.parallel_state
import vllm.model_executor.layers.attention.attention  # noqa: F401
from socpuppet_vllm import cards, vfio_user
from socpuppet_vllm.attention import CardAttentionBackend
from socpuppet_vllm.operations import (
    attention_cache,
    attention_from_a_cache,
    causal_attention,
    in_socpuppets_terms,
    rms_norm,
)
from socpuppet_vllm.platform import CardPlatform
from socpuppet_vllm.step import buckets_told
from vllm import SamplingParams
from vllm.config import CacheConfig, VllmConfig
from vllm.platforms.interface import Platform
from vllm.utils.import_utils import resolve_obj_by_qualname
from vllm.utils.torch_utils import LayerName
from vllm.v1.attention.backends.registry import AttentionBackendEnum

import numpy_card
from socpuppet.lowering import all_reduce
from socpuppet.regs import accelerator_program
from socpuppet.torch_backend import CardBackend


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


def configured(*, asked=None, context=32):
    """vLLM's configuration once the cards' platform has seen to it, for
    a model asked for `context` positions; `asked` changes vLLM's own
    first, as whoever starts vLLM may."""
    config = VllmConfig()
    config.model_config = SimpleNamespace(
        max_model_len=context, enforce_eager=False
    )
    if asked is not None:
        asked(config)
    CardPlatform.check_and_update_config(config)
    return config


class TestVllmsConfigurationForTheCards:
    def test_has_a_block_for_each_position_of_a_request_and_vllms_null_block(
        self,
    ):
        # A context of 32 is 4 blocks of 8 positions.
        assert configured().cache_config.num_gpu_blocks_override == 4 + 1

    def test_has_a_whole_block_for_the_positions_past_the_last_whole_one(self):
        blocks = configured(context=12).cache_config.num_gpu_blocks_override

        assert blocks == 2 + 1

    def test_has_as_many_blocks_as_vllm_is_asked_for(self):
        def for_a_small_pool(config):
            config.cache_config.num_gpu_blocks_override = 7

        cache = configured(asked=for_a_small_pool).cache_config

        assert cache.num_gpu_blocks_override == 7

    def test_refuses_blocks_of_another_size_than_a_cards_pool_is_in(self):
        def for_blocks_of_16(config):
            config.cache_config = CacheConfig(block_size=16)

        with pytest.raises(ValueError, match="--block-size"):
            configured(asked=for_blocks_of_16)

    def test_takes_being_asked_for_blocks_of_the_size_a_cards_pool_is_in(self):
        def for_blocks_of_8(config):
            config.cache_config = CacheConfig(block_size=cards.BLOCK_SIZE)

        assert configured(asked=for_blocks_of_8).cache_config.block_size == 8

    def test_starts_no_request_from_blocks_another_filled(self):
        assert VllmConfig().cache_config.enable_prefix_caching

        assert not configured().cache_config.enable_prefix_caching


class TestTheCardsAttentionBackend:
    def test_is_the_one_the_platform_gives_vllms_layers(self):
        named = CardPlatform.get_attn_backend_cls(None, None)

        assert resolve_obj_by_qualname(named) is CardAttentionBackend

    def test_is_registered_with_vllm_as_its_custom_backend(self):
        # 🎓 vLLM's layer looks its backend up by name among the ones it
        # knows, and keeps one name, CUSTOM, for a backend from outside.
        named = AttentionBackendEnum[CardAttentionBackend.get_name()]

        assert named.get_class() is CardAttentionBackend

    def test_asks_for_blocks_of_8_positions_where_vllms_own_are_64(self):
        assert CardAttentionBackend.get_preferred_block_size(64) == 8

    def test_has_no_metadata_of_its_own_for_vllms_model_runner_to_build(self):
        # 🎓 vLLM's own model runner builds a backend's metadata for each
        # step. The cards' worker is not that runner: it gives a run its
        # slots itself.
        with pytest.raises(NotImplementedError, match="laid_out"):
            CardAttentionBackend.get_builder_cls()

    def test_has_no_attention_to_call_and_says_where_it_is(self):
        attention = CardAttentionBackend.get_impl_cls()(
            num_heads=4, head_size=8, scale=0.5, num_kv_heads=2
        )

        with pytest.raises(NotImplementedError, match="attention_from_pages"):
            attention.forward(None, None, None, None, None, None, None)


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


class TestTheBucketsAWorkerIsTold:
    def test_are_the_numbers_told_and_1_in_order(self):
        assert buckets_told("32,8", context=32) == [1, 8, 32]

    def test_are_1_and_8_when_nothing_is_told(self):
        assert buckets_told(None, context=32) == [1, 8]

    def test_are_1_alone_when_nothing_is_told_and_the_context_is_under_8(self):
        assert buckets_told(None, context=4) == [1]

    def test_refuses_one_of_more_positions_than_the_context_has(self):
        with pytest.raises(ValueError, match=r"SOCPUPPET_PREFILL.*64.*32"):
            buckets_told("8,64", context=32)

    def test_refuses_what_is_no_number_of_positions(self):
        with pytest.raises(ValueError, match=r"SOCPUPPET_PREFILL.*'eight'"):
            buckets_told("eight", context=32)

    def test_refuses_a_bucket_of_no_positions(self):
        with pytest.raises(ValueError, match=r"SOCPUPPET_PREFILL.*from 1"):
            buckets_told("0,8", context=32)

    def test_refuses_more_than_a_cards_program_has_entries_for(self):
        most = accelerator_program.ENTRIES_MOST
        one_too_many = ",".join(map(str, range(1, most + 2)))

        with pytest.raises(
            ValueError, match=rf"{cards.PREFILL}.*{most} entries"
        ):
            buckets_told(one_too_many, context=2 * most)


class Calls(torch.nn.Module):
    """A model that calls one of vLLM's operations, as vLLM's layers do."""

    def __init__(self, operation):
        super().__init__()
        self.operation = operation

    def forward(self, x):
        return self.operation(x)


def rewritten(operation):
    graph = torch.fx.symbolic_trace(Calls(operation))
    return in_socpuppets_terms(graph, layers={})


class TestVllmsOperationsInTheCardsTerms:
    def test_an_all_reduce_is_socpuppets(self):
        graph = rewritten(
            lambda x: torch.ops.vllm.all_reduce(x, group_name="tp:0")
        )

        (called,) = [n for n in graph.graph.nodes if n.op == "call_function"]
        assert called.target is all_reduce

    def test_an_all_gather_puts_the_ranks_shares_side_by_side_in_each_row(
        self,
    ):
        graph = rewritten(
            lambda x: torch.ops.vllm.all_gather(x, -1, 3, group_name="tp:0")
        )

        gathered = graph(torch.tensor([[1.0, 2.0], [3.0, 4.0]]))

        # 🎭 Off the cards there is no other card: this rank's share
        # stands in each one's place.
        assert gathered.tolist() == [[1, 2, 1, 2, 1, 2], [3, 4, 3, 4, 3, 4]]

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


class Attends(torch.nn.Module):
    """A model with one attention layer, "spam", which calls vLLM's
    attention as vLLM's layer does: it writes into `output`."""

    def forward(self, query, key, value, output):
        torch.ops.vllm.unified_attention_with_output(
            query, key, value, output, LayerName("spam")
        )
        return output


class AttendsFromACache(Attends):
    """The same, which says first where "spam" keeps its keys and values:
    in its two buffers, a row a position."""

    def __init__(self, context):
        super().__init__()
        self.register_buffer("keys", torch.zeros(context, 2, 8))
        self.register_buffer("values", torch.zeros(context, 2, 8))

    def forward(self, query, key, value, output, position):
        attention_cache(self.keys, self.values, position, "spam")
        return super().forward(query, key, value, output)


def attention_rewritten(model):
    spam = SimpleNamespace(impl=SimpleNamespace(scale=0.5))
    return in_socpuppets_terms(
        torch.fx.symbolic_trace(model), layers={"spam": spam}
    )


class TestVllmsAttentionInTheCardsTerms:
    def test_is_causal_attention_of_the_positions_it_is_given(self):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)
        attends = attention_rewritten(Attends())

        mixed = attends(query, key, value, torch.empty(5, 4, 8))

        torch.testing.assert_close(
            mixed, causal_attention(query, key, value, scale=0.5)
        )

    def test_told_where_the_layer_keeps_its_keys_and_values_attends_from_them(
        self,
    ):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)
        attends = attention_rewritten(AttendsFromACache(context=7))

        mixed = a_position_at_a_time(
            lambda query, key, value, position: attends(
                query, key, value, torch.empty(1, 4, 8), position
            ),
            query,
            key,
            value,
        )

        torch.testing.assert_close(
            mixed, causal_attention(query, key, value, scale=0.5)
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


def a_position_at_a_time(attend, query, key, value):
    """Each position's mix, `attend` asked for one at a time in order from
    0, with the position's query, key and value and its number: a row for
    each."""
    return torch.cat(
        [
            attend(
                query[at : at + 1],
                key[at : at + 1],
                value[at : at + 1],
                torch.tensor([at]),
            )
            for at in range(len(query))
        ]
    )


def some_positions_at_a_time(attend, query, key, value, *, counts):
    """Each position's mix, `attend` asked for `counts[0]` positions at
    once, from 0, then for the next `counts[1]`, and so on, with their
    queries, keys and values and their numbers: a row for each."""
    mixed, first = [], 0
    for count in counts:
        these = slice(first, first + count)
        mixed.append(
            attend(
                query[these],
                key[these],
                value[these],
                torch.arange(first, first + count),
            )
        )
        first += count
    return torch.cat(mixed)


def from_a_cache_in(keys, values):
    """`attention_from_a_cache`, of the cache in `keys` and `values`."""

    def attend(query, key, value, position):
        return attention_from_a_cache(
            query, key, value, keys, values, position, scale=0.5
        )

    return attend


class TestAttentionFromACache:
    def test_gives_each_position_what_causal_attention_of_them_all_gives_it(
        self,
    ):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)
        # A cache for a context of 7 positions, of which the request has 5.
        attend = from_a_cache_in(torch.zeros(7, 2, 8), torch.zeros(7, 2, 8))

        mixed = a_position_at_a_time(attend, query, key, value)

        torch.testing.assert_close(
            mixed, causal_attention(query, key, value, scale=0.5)
        )

    def test_asked_for_several_positions_at_once_gives_each_what_causal_attention_gives_it(
        self,
    ):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)
        attend = from_a_cache_in(torch.zeros(7, 2, 8), torch.zeros(7, 2, 8))

        mixed = some_positions_at_a_time(
            attend, query, key, value, counts=[3, 2]
        )

        torch.testing.assert_close(
            mixed, causal_attention(query, key, value, scale=0.5)
        )

    def test_asked_again_from_position_0_reads_nothing_an_earlier_request_left(
        self,
    ):
        torch.manual_seed(0)
        earlier = [
            torch.randn(5, 4, 8),
            torch.randn(5, 2, 8),
            torch.randn(5, 2, 8),
        ]
        query = torch.randn(2, 4, 8)
        key, value = torch.randn(2, 2, 8), torch.randn(2, 2, 8)
        attend = from_a_cache_in(torch.zeros(7, 2, 8), torch.zeros(7, 2, 8))
        a_position_at_a_time(attend, *earlier)

        mixed = a_position_at_a_time(attend, query, key, value)

        torch.testing.assert_close(
            mixed, causal_attention(query, key, value, scale=0.5)
        )


class KeepsACache(torch.nn.Module):
    """Attention of a call's positions, its cache in two buffers, as the
    plugin's worker keeps one for each of a model's attention layers."""

    def __init__(self, *, context, kv_heads, head_size):
        super().__init__()
        self.register_buffer("keys", torch.zeros(context, kv_heads, head_size))
        self.register_buffer(
            "values", torch.zeros(context, kv_heads, head_size)
        )

    def forward(self, query, key, value, position):
        return attention_from_a_cache(
            query, key, value, self.keys, self.values, position, scale=0.5
        )


def compiled_for_a_card(kept):
    """`kept`, compiled for 🎭 a card in numpy, to be called with no
    gradients."""
    compiled = torch.compile(
        kept,
        backend=CardBackend(numpy_card.Host(), numpy_card.Card()),
        dynamic=False,
        fullgraph=True,
    )

    def on_a_card(*given):
        with torch.no_grad():
            return compiled(*given)

    return on_a_card


@pytest.mark.usefixtures("fresh_dynamo")
class TestAttentionFromACacheOnACard:
    def test_gives_each_position_what_causal_attention_of_them_all_gives_it(
        self,
    ):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)
        on_a_card = compiled_for_a_card(
            KeepsACache(context=7, kv_heads=2, head_size=8)
        )

        mixed = a_position_at_a_time(on_a_card, query, key, value)

        # 💡 The card's sums are numpy's, in another order than PyTorch's:
        # as near as 32-bit floats come, and no nearer.
        torch.testing.assert_close(
            mixed,
            causal_attention(query, key, value, scale=0.5),
            rtol=1e-4,
            atol=1e-5,
        )

    def test_asked_for_several_positions_at_once_gives_each_what_causal_attention_gives_it(
        self,
    ):
        torch.manual_seed(0)
        query = torch.randn(5, 4, 8)
        key, value = torch.randn(5, 2, 8), torch.randn(5, 2, 8)
        on_a_card = compiled_for_a_card(
            KeepsACache(context=7, kv_heads=2, head_size=8)
        )
        # ⚠️ Each count of positions is another entry of the card's
        # program, and the program is loaded again with each, which
        # empties the cache: so both are compiled before the request, with
        # other numbers than the request's.
        some_positions_at_a_time(
            on_a_card,
            torch.randn(5, 4, 8),
            torch.randn(5, 2, 8),
            torch.randn(5, 2, 8),
            counts=[3, 2],
        )

        mixed = some_positions_at_a_time(
            on_a_card, query, key, value, counts=[3, 2]
        )

        torch.testing.assert_close(
            mixed,
            causal_attention(query, key, value, scale=0.5),
            rtol=1e-4,
            atol=1e-5,
        )

    def test_given_its_last_position_twice_gives_both_what_causal_attention_gives_it(
        self,
    ):
        torch.manual_seed(0)
        query = torch.randn(3, 4, 8)
        key, value = torch.randn(3, 2, 8), torch.randn(3, 2, 8)
        on_a_card = compiled_for_a_card(
            KeepsACache(context=7, kv_heads=2, head_size=8)
        )
        twice = torch.tensor([0, 1, 2, 2])

        mixed = on_a_card(query[twice], key[twice], value[twice], twice)

        torch.testing.assert_close(
            mixed,
            causal_attention(query, key, value, scale=0.5)[twice],
            rtol=1e-4,
            atol=1e-5,
        )

    def test_keeps_the_cache_on_the_card_and_never_writes_the_hosts(self):
        torch.manual_seed(0)
        kept = KeepsACache(context=7, kv_heads=2, head_size=8)
        on_a_card = compiled_for_a_card(kept)

        a_position_at_a_time(
            on_a_card,
            torch.randn(5, 4, 8),
            torch.randn(5, 2, 8),
            torch.randn(5, 2, 8),
        )

        assert not kept.keys.any()
        assert not kept.values.any()
