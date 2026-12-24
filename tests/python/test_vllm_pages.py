"""🧵 Attention through a block table: several requests' keys and values in
one pool of blocks, as vLLM's scheduler hands the blocks out.

🎓 vLLM keeps a key-value cache in **blocks** (pages) of a few positions
each, and gives a request blocks as it grows, any that are free: so a
request's rows are wherever its blocks are, and a table of its blocks
says where. These hold the plugin's attention to that, with no cards and
then on 🎭 a card in numpy; vLLM serving several requests at once from it
is test_vllm_on_cards.py.
"""

from typing import NamedTuple

import pytest

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

import torch
from socpuppet_vllm.operations import (
    attention_from_pages,
    causal_attention,
    rows_of,
)
from socpuppet_vllm.requests import Requests
from socpuppet_vllm.scheduled import New, Scheduled, scheduled
from socpuppet_vllm.step import (
    Asked,
    FromPages,
    Shape,
    WholeContext,
    laid_out,
    shapes_of,
)
from vllm.v1.core.sched.output import (
    CachedRequestData,
    NewRequestData,
    SchedulerOutput,
)

import numpy_card
from socpuppet.torch_backend import CardBackend

#: Positions to a block, and blocks to a request, in these tests: a context
#: of 8 positions. The pool has 6 blocks, of which block 0 is nobody's.
BLOCK = 4
BLOCKS_A_REQUEST = 2
POOL = 6


class Request(NamedTuple):
    """A request: its positions' queries, keys and values, and its blocks
    in order, with 0 for one it has not been given yet."""

    query: torch.Tensor
    key: torch.Tensor
    value: torch.Tensor
    blocks: list[int]


def a_request(positions, *, blocks, heads=4):
    """A request of `positions` positions, of 4 heads that share 2 heads of
    keys and values, or of as many `heads` as those, with the blocks
    `blocks`."""
    assert len(blocks) == BLOCKS_A_REQUEST
    return Request(
        torch.randn(positions, heads, 8),
        torch.randn(positions, 2, 8),
        torch.randn(positions, 2, 8),
        blocks,
    )


def a_pool():
    """A pool's keys and values, a row for each position of each block:
    full of numbers nobody wrote, as a card's memory is of what requests
    before left there."""
    return torch.randn(POOL * BLOCK, 2, 8), torch.randn(POOL * BLOCK, 2, 8)


def from_pages_in(keys, values):
    """`attention_from_pages`, of the pool in `keys` and `values`."""

    def attend(query, key, value, positions, slot_mapping, block_table):
        return attention_from_pages(
            query,
            key,
            value,
            keys,
            values,
            positions,
            slot_mapping,
            rows_of(block_table, BLOCK),
            scale=0.5,
        )

    return attend


def in_runs(attend, requests, runs):
    """Each request's positions' mixes, by its name: `attend` asked run by
    run. A run is its slots, each a request's name and one of its
    positions, and is given the slots' queries, keys and values, their
    positions, the pool's row each writes (`slot_mapping`) and each one's
    request's blocks (`block_table`)."""
    mixed = {name: {} for name in requests}
    for run in runs:
        slots = [(requests[name], at) for name, at in run]
        out = attend(
            torch.stack([request.query[at] for request, at in slots]),
            torch.stack([request.key[at] for request, at in slots]),
            torch.stack([request.value[at] for request, at in slots]),
            torch.tensor([at for _, at in slots]),
            torch.tensor(
                [
                    request.blocks[at // BLOCK] * BLOCK + at % BLOCK
                    for request, at in slots
                ]
            ),
            torch.tensor([request.blocks for request, _ in slots]),
        )
        for slot, (name, at) in enumerate(run):
            mixed[name][at] = out[slot]
    return {
        name: torch.stack([its[at] for at in sorted(its)])
        for name, its in mixed.items()
    }


def alone(request):
    """What causal attention of the request's own positions gives each."""
    return causal_attention(
        request.query, request.key, request.value, scale=0.5
    )


class TestAttentionFromPages:
    def test_gives_each_of_two_requests_what_causal_attention_of_its_own_gives_it(
        self,
    ):
        torch.manual_seed(0)
        # Their blocks are neither in order nor side by side.
        requests = {
            "spam": a_request(6, blocks=[3, 1]),
            "eggs": a_request(5, blocks=[2, 5]),
        }
        attend = from_pages_in(*a_pool())

        mixed = in_runs(
            attend,
            requests,
            [
                [("spam", 0), ("spam", 1), ("spam", 2), ("eggs", 0)],
                [("eggs", 1), ("spam", 3), ("eggs", 2), ("eggs", 3)],
                [("spam", 4), ("eggs", 4), ("spam", 5)],
            ],
        )

        torch.testing.assert_close(mixed["spam"], alone(requests["spam"]))
        torch.testing.assert_close(mixed["eggs"], alone(requests["eggs"]))

    def test_gives_the_same_where_each_head_has_keys_and_values_of_its_own(
        self,
    ):
        torch.manual_seed(0)
        requests = {
            "spam": a_request(6, blocks=[3, 1], heads=2),
            "eggs": a_request(5, blocks=[2, 5], heads=2),
        }
        attend = from_pages_in(*a_pool())

        mixed = in_runs(
            attend,
            requests,
            [
                [("spam", 0), ("spam", 1), ("spam", 2), ("eggs", 0)],
                [("eggs", 1), ("spam", 3), ("eggs", 2), ("eggs", 3)],
                [("spam", 4), ("eggs", 4), ("spam", 5)],
            ],
        )

        torch.testing.assert_close(mixed["spam"], alone(requests["spam"]))
        torch.testing.assert_close(mixed["eggs"], alone(requests["eggs"]))

    def test_of_a_request_without_all_its_blocks_yet_reads_nothing_of_block_0(
        self,
    ):
        torch.manual_seed(0)
        # 🎓 Block 0 is vLLM's null block: no request is given it, and a
        # table has it where a request has no block yet.
        requests = {"spam": a_request(3, blocks=[4, 0])}
        attend = from_pages_in(*a_pool())

        mixed = in_runs(
            attend, requests, [[("spam", 0), ("spam", 1)], [("spam", 2)]]
        )

        torch.testing.assert_close(mixed["spam"], alone(requests["spam"]))

    def test_of_a_request_given_blocks_another_left_reads_nothing_the_other_wrote(
        self,
    ):
        torch.manual_seed(0)
        earlier = {"spam": a_request(8, blocks=[1, 2])}
        requests = {"eggs": a_request(5, blocks=[2, 1])}
        attend = from_pages_in(*a_pool())
        in_runs(attend, earlier, [[("spam", at) for at in range(8)]])

        mixed = in_runs(
            attend,
            requests,
            [
                [("eggs", 0), ("eggs", 1), ("eggs", 2)],
                [("eggs", 3)],
                [("eggs", 4)],
            ],
        )

        torch.testing.assert_close(mixed["eggs"], alone(requests["eggs"]))

    def test_given_a_slot_twice_gives_both_what_causal_attention_gives_it(self):
        torch.manual_seed(0)
        request = a_request(2, blocks=[3, 0])
        keys, values = a_pool()

        mixed = attention_from_pages(
            request.query[[0, 1, 1]],
            request.key[[0, 1, 1]],
            request.value[[0, 1, 1]],
            keys,
            values,
            torch.tensor([0, 1, 1]),
            torch.tensor([3 * BLOCK, 3 * BLOCK + 1, 3 * BLOCK + 1]),
            rows_of(torch.tensor([request.blocks] * 3), BLOCK),
            scale=0.5,
        )

        torch.testing.assert_close(mixed[[0, 1]], alone(request))
        torch.testing.assert_close(mixed[2], mixed[1])


class TestTheRowsOfABlockTable:
    def test_are_each_blocks_rows_in_the_order_of_the_tables_blocks(self):
        rows = rows_of(torch.tensor([[3, 1], [2, 0]]), 4)

        assert rows.tolist() == [
            [12, 13, 14, 15, 4, 5, 6, 7],
            [8, 9, 10, 11, 0, 1, 2, 3],
        ]


class KeepsAPool(torch.nn.Module):
    """Attention of a run's slots, its pool in two buffers, as the plugin's
    worker keeps one for each of a model's attention layers."""

    def __init__(self):
        super().__init__()
        keys, values = a_pool()
        self.register_buffer("keys", keys)
        self.register_buffer("values", values)

    def forward(self, query, key, value, positions, slot_mapping, block_table):
        return attention_from_pages(
            query,
            key,
            value,
            self.keys,
            self.values,
            positions,
            slot_mapping,
            rows_of(block_table, BLOCK),
            scale=0.5,
        )


def compiled_for_a_card(kept):
    """`kept`, compiled for a card in numpy, to be called with no gradients."""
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


#: Two requests' slots in three runs of four slots each, the last one's
#: fourth its third again. 💡 One shape, so one entry of the card's
#: program, which a second shape would load again, emptying the pool.
RUNS_OF_FOUR = [
    [("spam", 0), ("spam", 1), ("spam", 2), ("eggs", 0)],
    [("eggs", 1), ("spam", 3), ("eggs", 2), ("eggs", 3)],
    [("spam", 4), ("eggs", 4), ("spam", 5), ("spam", 5)],
]


@pytest.mark.usefixtures("fresh_dynamo")
class TestAttentionFromPagesOnACard:
    @pytest.fixture
    def requests(self):
        torch.manual_seed(0)
        return {
            "spam": a_request(6, blocks=[3, 1]),
            "eggs": a_request(5, blocks=[2, 5]),
        }

    def test_gives_each_of_two_requests_what_causal_attention_of_its_own_gives_it(
        self, requests
    ):
        on_a_card = compiled_for_a_card(KeepsAPool())

        mixed = in_runs(on_a_card, requests, RUNS_OF_FOUR)

        # 💡 The card's sums are numpy's, in another order than PyTorch's:
        # as near as 32-bit floats come, and no nearer.
        for name, request in requests.items():
            torch.testing.assert_close(
                mixed[name], alone(request), rtol=1e-4, atol=1e-5
            )

    def test_keeps_the_pool_on_the_card_and_never_writes_the_hosts(
        self, requests
    ):
        kept = KeepsAPool()
        keys, values = kept.keys.clone(), kept.values.clone()

        in_runs(compiled_for_a_card(kept), requests, RUNS_OF_FOUR)

        torch.testing.assert_close(kept.keys, keys, rtol=0, atol=0)
        torch.testing.assert_close(kept.values, values, rtol=0, atol=0)


class LaidOut(NamedTuple):
    """A run laid out, as plain lists: what it is given, by vLLM's names,
    and which of the step's requests it answers."""

    tokens: list[int]
    positions: list[int]
    slot_mapping: list[int]
    block_table: list[list[int]]
    logits_indices: list[int]
    answers: list[int]


def runs_of(asked, *, shapes):
    """The runs of a step that asks `asked`, in `shapes`. Blocks are of 4
    positions, and a request has 2 at most."""
    return [
        LaidOut(*[each.tolist() for each in laid.given], laid.answers)
        for laid in laid_out(
            asked,
            shapes=[Shape(*each) for each in shapes],
            block_size=BLOCK,
            blocks_a_request=BLOCKS_A_REQUEST,
        )
    ]


class TestTheShapesOfAStepFromPages:
    def test_are_one_a_bucket_each_answering_as_many_requests_as_run_at_a_time(
        self,
    ):
        assert shapes_of([1, 8], requests=4) == [Shape(1, 1), Shape(8, 4)]

    def test_answer_one_request_when_one_runs_at_a_time(self):
        assert shapes_of([1, 8], requests=1) == [Shape(1, 1), Shape(8, 1)]

    def test_answer_no_more_requests_than_a_bucket_has_slots(self):
        assert shapes_of([1, 2], requests=4) == [Shape(1, 1), Shape(2, 2)]


class TestAStepsTokensLaidOutInRuns:
    def test_a_prompt_shorter_than_its_shape_is_filled_with_its_last_slot_again(
        self,
    ):
        prompt = Asked([11, 12, 13], done=0, scheduled=3, blocks=[3])

        (run,) = runs_of([prompt], shapes=[(1, 1), (4, 1)])

        assert run.tokens == [11, 12, 13, 13]
        assert run.positions == [0, 1, 2, 2]
        assert run.slot_mapping == [3 * BLOCK + 0, 3 * BLOCK + 1, 14, 14]
        assert run.block_table == [[3, 0]] * 4
        assert run.logits_indices == [2]

    def test_a_prompt_of_one_token_is_a_run_of_the_shape_of_one(self):
        prompt = Asked([11], done=0, scheduled=1, blocks=[3])

        (run,) = runs_of([prompt], shapes=[(1, 1), (4, 1)])

        assert run.tokens == [11]
        assert run.positions == [0]
        assert run.slot_mapping == [3 * BLOCK]
        assert run.logits_indices == [0]
        assert run.answers == [0]

    def test_a_prompt_of_exactly_a_shape_fills_it_with_no_slot_again(self):
        prompt = Asked([11, 12, 13, 14], done=0, scheduled=4, blocks=[3])

        (run,) = runs_of([prompt], shapes=[(1, 1), (4, 1)])

        assert run.tokens == [11, 12, 13, 14]
        assert run.positions == [0, 1, 2, 3]
        assert run.slot_mapping == [12, 13, 14, 15]
        assert run.logits_indices == [3]
        assert run.answers == [0]

    def test_a_prompt_of_one_token_more_than_a_shape_has_it_in_a_run_of_one(
        self,
    ):
        prompt = Asked([11, 12, 13, 14, 15], done=0, scheduled=5, blocks=[3, 1])

        first, second = runs_of([prompt], shapes=[(1, 1), (4, 1)])

        assert first.tokens == [11, 12, 13, 14]
        assert first.answers == []
        # Its fifth token is the first of its second block.
        assert second.tokens == [15]
        assert second.positions == [4]
        assert second.slot_mapping == [1 * BLOCK]
        assert second.block_table == [[3, 1]]
        assert second.answers == [0]

    def test_a_prompt_of_the_whole_context_ends_in_its_last_blocks_last_row(
        self,
    ):
        tokens = list(range(11, 11 + BLOCK * BLOCKS_A_REQUEST))
        prompt = Asked(tokens, done=0, scheduled=len(tokens), blocks=[3, 1])

        first, second = runs_of([prompt], shapes=[(1, 1), (4, 1)])

        assert first.slot_mapping == [12, 13, 14, 15]
        assert second.tokens == tokens[4:]
        assert second.positions == [4, 5, 6, 7]
        assert second.slot_mapping == [4, 5, 6, 7]
        assert second.logits_indices == [3]
        assert second.answers == [0]

    def test_a_run_says_the_shape_it_was_filled_to(self):
        prompt = Asked([11, 12, 13], done=0, scheduled=3, blocks=[3])

        (laid,) = laid_out(
            [prompt],
            shapes=[Shape(1, 1), Shape(4, 2)],
            block_size=BLOCK,
            blocks_a_request=BLOCKS_A_REQUEST,
        )

        assert laid.shape == Shape(slots=4, answers=2)

    def test_a_token_past_a_requests_first_block_is_written_to_its_second(self):
        # Its sixth token, of which the cards have run five.
        request = Asked(list(range(6)), done=5, scheduled=1, blocks=[3, 1])

        (run,) = runs_of([request], shapes=[(1, 1)])

        assert run.positions == [5]
        assert run.slot_mapping == [1 * BLOCK + 1]
        assert run.block_table == [[3, 1]]

    def test_two_requests_tokens_share_a_run_which_answers_both_in_their_order(
        self,
    ):
        asked = [
            Asked([11, 12, 13], done=2, scheduled=1, blocks=[3]),
            Asked([21, 22], done=0, scheduled=2, blocks=[5]),
        ]

        (run,) = runs_of(asked, shapes=[(1, 1), (4, 2)])

        assert run.tokens == [13, 21, 22, 22]
        # Each slot at its own request's position, in its own request's
        # block: the first's third token, the second's first two.
        assert run.positions == [2, 0, 1, 1]
        assert run.slot_mapping == [3 * BLOCK + 2, 5 * BLOCK, 5 * BLOCK + 1, 21]
        assert run.block_table == [[3, 0], [5, 0], [5, 0], [5, 0]]
        assert run.logits_indices == [0, 2]
        assert run.answers == [0, 1]

    def test_a_request_whose_tokens_are_not_all_scheduled_is_not_answered(self):
        # 🎓 vLLM's scheduler may hand a long prompt out in chunks.
        chunk = Asked([11, 12, 13, 14, 15], done=0, scheduled=4, blocks=[3, 1])

        (run,) = runs_of([chunk], shapes=[(4, 1)])

        assert run.answers == []

    def test_more_tokens_than_the_largest_shape_holds_are_several_runs(self):
        prompt = Asked(
            [11, 12, 13, 14, 15, 16], done=0, scheduled=6, blocks=[3, 1]
        )

        first, second = runs_of([prompt], shapes=[(1, 1), (4, 1)])

        assert first.tokens == [11, 12, 13, 14]
        assert first.answers == []
        assert second.tokens == [15, 16, 16, 16]
        assert second.answers == [0]

    def test_more_requests_to_answer_than_the_largest_shape_answers_are_several_runs(
        self,
    ):
        asked = [
            Asked([10 * each], done=0, scheduled=1, blocks=[each])
            for each in (1, 2, 3)
        ]

        first, second = runs_of(asked, shapes=[(4, 2)])

        assert first.tokens == [10, 20, 20, 20]
        assert first.answers == [0, 1]
        assert second.tokens == [30, 30, 30, 30]
        assert second.answers == [2]

    def test_a_run_is_in_the_smallest_shape_that_holds_its_slots_and_its_answers(
        self,
    ):
        asked = [
            Asked([10 * each], done=0, scheduled=1, blocks=[each])
            for each in (1, 2)
        ]

        (run,) = runs_of(asked, shapes=[(1, 1), (4, 1), (4, 4)])

        assert run.tokens == [10, 20, 20, 20]
        assert run.logits_indices == [0, 1, 1, 1]

    def test_refuses_a_request_that_has_no_block_for_a_token_it_is_to_run(self):
        short = Asked(list(range(6)), done=4, scheduled=2, blocks=[3])

        with pytest.raises(ValueError, match="no block for position 4"):
            runs_of([short], shapes=[(4, 1)])


class TestAStepOfTheWholeContextsRuns:
    @pytest.fixture
    def step(self):
        """A step of a context of 4 tokens: its model is not called here."""
        return WholeContext(torch.nn.Identity(), context=4)

    def test_are_one_of_every_token_so_far_padded_to_the_context(self, step):
        # Its third token, of which the cards have run two before.
        asked = Asked([11, 12, 13], done=2, scheduled=1, blocks=[1])

        (run,) = step.runs([asked])

        tokens, last = run.given
        assert tokens.tolist() == [11, 12, 13, 0]
        assert last.tolist() == [2]
        assert run.answers == [0]
        assert run.shape == Shape(slots=4, answers=1)

    def test_refuse_a_step_of_several_requests(self, step):
        asked = [Asked([11], done=0, scheduled=1, blocks=[1])] * 2

        with pytest.raises(ValueError, match="max_num_seqs"):
            step.runs(asked)

    def test_refuse_a_step_of_some_of_a_requests_tokens(self, step):
        asked = Asked([11, 12, 13], done=0, scheduled=2, blocks=[1])

        with pytest.raises(ValueError, match="max_num_batched_tokens"):
            step.runs([asked])


#: What a worker is given that shapes the runs of a step from pages.
SHAPING = {
    "context": 32,
    "block_size": 8,
    "blocks": 17,
    "shapes": [Shape(1, 1), Shape(8, 4)],
}


class TestWhatAWorkerSaysShapesItsRuns:
    """🎓 Every rank says it to the others at warm-up, and they refuse
    to serve unless it is the same (`Rank.told_alike`): a run of one
    rank's program writes into the others'."""

    @pytest.mark.parametrize(
        "other",
        [
            {"context": 16},
            {"block_size": 4},
            {"blocks": 9},
            {"shapes": [Shape(1, 1), Shape(8, 1)]},
        ],
        ids=lambda other: f"another {next(iter(other))}",
    )
    def test_of_a_step_from_pages_differs_for_one_given_otherwise(self, other):
        told = FromPages.told(**SHAPING)

        assert FromPages.told(**{**SHAPING, **other}) != told

    def test_of_a_step_of_the_whole_context_differs_for_another_context(self):
        assert WholeContext.told(context=16) != WholeContext.told(context=32)

    def test_differs_between_the_two_steps(self):
        told = FromPages.told(**SHAPING)

        assert WholeContext.told(context=SHAPING["context"]) != told

    def test_is_in_plain_words_for_the_refusal_to_say(self):
        assert FromPages.told(**SHAPING) == {
            "the step": "from pages",
            "the context": 32,
            "the shapes": [(1, 1), (8, 4)],
            "a block's positions": 8,
            "the pool's blocks": 17,
        }


def a_new_request(name, tokens, *, blocks, computed=0, answered=()):
    """vLLM's word to its workers of a request they have not been told of:
    or of one it stopped for want of blocks and starts again, with what
    it was `answered` so far."""
    return NewRequestData(
        req_id=name,
        prompt_token_ids=tokens,
        mm_features=[],
        sampling_params=None,
        pooling_params=None,
        block_ids=(blocks,),
        num_computed_tokens=computed,
        lora_request=None,
        prefill_token_ids=[*tokens, *answered],
    )


def a_step_of(*, new=(), running=None, tokens, finished=()):
    """What vLLM's scheduler hands its workers for a step: the requests
    `new`, the blocks each of the `running` ones is given besides, by its
    name (None for none), how many `tokens` of each the step runs, and the
    ones `finished` since the step before."""
    running = running or {}
    return SchedulerOutput(
        scheduled_new_reqs=list(new),
        scheduled_cached_reqs=CachedRequestData(
            req_ids=list(running),
            new_token_ids=[],
            new_block_ids=[
                None if more is None else (more,) for more in running.values()
            ],
            num_computed_tokens=[0] * len(running),
            num_output_tokens=[0] * len(running),
        ),
        num_scheduled_tokens=tokens,
        total_num_scheduled_tokens=sum(tokens.values()),
        scheduled_spec_decode_tokens={},
        scheduled_encoder_inputs={},
        finished_req_ids=set(finished),
        free_encoder_mm_hashes=[],
    )


class TestWhatVllmsSchedulerHandsOutForAStep:
    def test_names_a_new_requests_tokens_and_its_blocks(self):
        handed = scheduled(
            a_step_of(
                new=[a_new_request("spam", [1, 2, 3], blocks=[4])],
                tokens={"spam": 3},
            )
        )

        assert handed.new == [New("spam", [1, 2, 3], [4])]
        assert handed.counts == {"spam": 3}

    def test_names_a_request_vllm_starts_again_with_its_answer_so_far_among_its_tokens(
        self,
    ):
        again = a_new_request("spam", [1, 2, 3], answered=[7, 8], blocks=[5])

        handed = scheduled(a_step_of(new=[again], tokens={"spam": 5}))

        assert handed.new == [New("spam", [1, 2, 3, 7, 8], [5])]

    def test_names_how_many_tokens_of_each_request_to_run_in_the_schedulers_order(
        self,
    ):
        handed = scheduled(
            a_step_of(
                running={"spam": None, "eggs": None},
                tokens={"eggs": 1, "spam": 1},
            )
        )

        assert list(handed.counts.items()) == [("eggs", 1), ("spam", 1)]

    def test_names_the_blocks_a_running_request_is_given_besides(self):
        handed = scheduled(
            a_step_of(
                running={"spam": [7], "eggs": None},
                tokens={"spam": 1, "eggs": 1},
            )
        )

        assert handed.more_blocks == {"spam": [7]}

    def test_names_the_requests_that_finished_since_the_step_before(self):
        handed = scheduled(a_step_of(tokens={}, finished=["spam"]))

        assert handed.finished == {"spam"}

    def test_refuses_a_new_request_with_tokens_vllm_counts_as_computed(self):
        # 🎓 With prefix caching, vLLM gives a new request the blocks an
        # earlier one filled, where their prompts start alike.
        shared = a_new_request("eggs", [1, 2, 3], blocks=[4], computed=2)

        with pytest.raises(ValueError, match="enable_prefix_caching"):
            scheduled(a_step_of(new=[shared], tokens={"eggs": 1}))

    def test_refuses_a_request_whose_blocks_are_of_two_groups_of_layers(self):
        # 🎓 vLLM lists a request's blocks once for each group of layers
        # that share a cache: a model whose layers keep caches of two
        # kinds has two groups.
        of_two = a_new_request("spam", [1, 2, 3], blocks=[4])
        of_two.block_ids = ([4], [5])

        with pytest.raises(ValueError, match="2 groups of layers"):
            scheduled(a_step_of(new=[of_two], tokens={"spam": 3}))


def handed(*, new=(), more_blocks=None, counts, finished=()):
    """A step as vLLM's scheduler hands it out, in the plugin's terms."""
    return Scheduled(list(new), more_blocks or {}, counts, set(finished))


class TestTheRequestsAWorkerServes:
    def test_asks_a_new_request_its_prompt_from_its_first_token(self):
        requests = Requests()

        asked = requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 3})
        )

        assert asked == [Asked([1, 2, 3], done=0, scheduled=3, blocks=[4])]

    def test_asks_a_request_it_answered_the_token_it_was_answered_with(self):
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 3})
        )

        sampled = requests.answered([], {0: 7})
        asked = requests.step(handed(counts={"spam": 1}))

        assert sampled == [[7]]
        assert asked == [Asked([1, 2, 3, 7], done=3, scheduled=1, blocks=[4])]

    def test_gives_no_token_to_a_request_whose_prompt_is_not_all_run(self):
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 2})
        )

        sampled = requests.answered([], {})
        asked = requests.step(handed(counts={"spam": 1}))

        assert sampled == [[]]
        assert asked == [Asked([1, 2, 3], done=2, scheduled=1, blocks=[4])]

    def test_asks_a_request_through_the_blocks_it_is_handed_besides(self):
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 3})
        )
        requests.answered([], {0: 7})

        (asked,) = requests.step(
            handed(more_blocks={"spam": [9]}, counts={"spam": 1})
        )

        assert asked.blocks == [4, 9]

    def test_answers_a_steps_requests_in_the_schedulers_order(self):
        requests = Requests()
        requests.step(
            handed(
                new=[New("spam", [1, 2], [4]), New("eggs", [5], [6])],
                counts={"eggs": 1, "spam": 2},
            )
        )

        sampled = requests.answered([], {0: 8, 1: 7})

        assert requests.names == ["eggs", "spam"]
        assert sampled == [[8], [7]]

    def test_starts_a_request_over_that_comes_again_under_its_name(self):
        # 🎓 vLLM stopped it for want of blocks, and now starts it again:
        # from its first token, in other blocks, with what it was
        # answered so far among its tokens.
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 3})
        )
        requests.answered([], {0: 7})

        asked = requests.step(
            handed(new=[New("spam", [1, 2, 3, 7], [5])], counts={"spam": 4})
        )

        assert asked == [Asked([1, 2, 3, 7], done=0, scheduled=4, blocks=[5])]

    def test_counts_the_requests_it_started_over(self):
        requests = Requests()
        requests.step(
            handed(
                new=[New("spam", [1, 2, 3], [4]), New("eggs", [5], [6])],
                counts={"spam": 3, "eggs": 1},
            )
        )
        requests.answered([], {0: 7, 1: 8})
        started_over_before = requests.started_over

        requests.step(
            handed(new=[New("spam", [1, 2, 3, 7], [5])], counts={"spam": 4})
        )

        assert started_over_before == 0
        assert requests.started_over == 1

    def test_holds_a_steps_runs_once_the_cards_have_done_them(self):
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 3})
        )
        held_before = requests.held

        requests.answered(["the prompt's run"], {0: 7})
        requests.step(handed(counts={"spam": 1}))
        requests.answered(["a token's run"], {0: 8})

        assert held_before == []
        assert requests.held == ["the prompt's run", "a token's run"]

    def test_holds_a_run_while_any_request_of_its_step_is_served(self):
        requests = Requests()
        requests.step(
            handed(
                new=[New("spam", [1, 2], [4]), New("eggs", [5], [6])],
                counts={"spam": 2, "eggs": 1},
            )
        )
        requests.answered(["both prompts' run"], {0: 7, 1: 8})

        requests.step(handed(counts={"eggs": 1}, finished=["spam"]))

        assert requests.held == ["both prompts' run"]

    def test_lets_a_run_go_once_no_request_of_its_step_is_served(self):
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2], [4])], counts={"spam": 2})
        )
        requests.answered(["spam's run"], {0: 7})
        requests.step(
            handed(
                new=[New("eggs", [5], [4])],
                counts={"eggs": 1},
                finished=["spam"],
            )
        )
        requests.answered(["eggs's run"], {0: 8})

        assert requests.held == ["eggs's run"]

    def test_a_step_the_cards_did_not_do_leaves_its_requests_where_they_were(
        self,
    ):
        requests = Requests()
        requests.step(
            handed(new=[New("spam", [1, 2, 3], [4])], counts={"spam": 3})
        )
        requests.answered(["the prompt's run"], {0: 7})

        # A step that failed: nothing is answered. vLLM asks it again.
        requests.step(handed(counts={"spam": 1}))
        asked = requests.step(handed(counts={"spam": 1}))

        assert asked == [Asked([1, 2, 3, 7], done=3, scheduled=1, blocks=[4])]
        assert requests.held == ["the prompt's run"]

    def test_knows_nothing_of_a_request_that_ended_before_it_was_handed_out(
        self,
    ):
        requests = Requests()

        asked = requests.step(handed(counts={}, finished=["spam"]))

        assert asked == []
