"""🧵 PyTorch's graph of a model, lowered to the accelerator card's steps.

`socpuppet.torch_backend.capture` hands a model to `torch.compile` with a
backend that keeps its graph, decomposed to core ATen operations, works
out ahead of time whatever does not depend on the model's inputs, and
lowers the rest to the tensor engine's steps (`socpuppet.lowering`).
These run the program on 🎭 a card in numpy (numpy_card.py), with no
simulator, and hold its answers to PyTorch's on the CPU.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

from torch.fx.experimental.proxy_tensor import make_fx  # noqa: E402

import numpy_card  # noqa: E402
from socpuppet.collectives import Communicator  # noqa: E402
from socpuppet.lowering import (  # noqa: E402
    LoweringError,
    all_gather,
    all_reduce,
    lower,
    receive,
    send,
)
from socpuppet.torch_backend import capture  # noqa: E402

pytestmark = pytest.mark.usefixtures("fresh_dynamo")


class TestALinearLayer:
    def test_answers_as_pytorch_does(self):
        layer = seeded(torch.nn.Linear(8, 4, bias=False))
        x = torch.randn(3, 8, generator=generator())

        assert on_a_card(layer, x) == close_to(layer(x))

    def test_carries_a_weight_tied_to_another_once(self):
        tied = TiedEmbedding()
        tokens = torch.tensor([[1, 63, 0]])
        table = tied.embedding.weight

        lowered = capture(tied, tokens)

        assert len(lowered.program.image()) < 2 * table.numel() * 4

    def test_with_a_tied_weight_answers_as_pytorch_does(self):
        tied = TiedEmbedding()
        tokens = torch.tensor([[1, 63, 0]])

        assert on_a_card(tied, tokens) == close_to(tied(tokens))


class TestNumbersMovedAbout:
    def test_rotating_half_of_each_row_is_pytorchs_to_the_bit(self):
        # Llama's rotary positions: a slice, a negation and a concatenation.
        def rotate_half(x):
            first, second = (
                x[..., : x.shape[-1] // 2],
                x[..., x.shape[-1] // 2 :],
            )
            return torch.cat((-second, first), dim=-1)

        x = torch.randn(2, 3, 8, generator=generator())

        assert on_a_card(Function(rotate_half), x) == as_list(rotate_half(x))

    def test_a_transpose_and_a_broadcast_are_pytorchs_to_the_bit(self):
        def spread(x):
            return x.permute(1, 0, 2).unsqueeze(1).expand(3, 2, 2, 4) * 1.0

        x = torch.randn(2, 3, 4, generator=generator())

        assert on_a_card(Function(spread), x) == as_list(spread(x))


class TestJoining:
    def test_leaves_out_an_empty_tensor_as_pytorch_does(self):
        def joined(x):
            return torch.cat([torch.tensor([]), x], dim=-2)

        x = torch.randn(1, 3, 4, generator=generator())

        assert on_a_card(Function(joined), x) == as_list(joined(x))


class TestArithmetic:
    def test_rms_norm_answers_as_pytorch_does(self):
        from transformers.models.llama.modeling_llama import LlamaRMSNorm

        norm = seeded(LlamaRMSNorm(8))
        x = torch.randn(3, 8, generator=generator())

        assert on_a_card(norm, x) == close_to(norm(x))

    def test_one_tensor_less_another_is_pytorchs_to_the_bit(self):
        def less(x, y):
            return x - y

        x = torch.randn(2, 4, generator=generator())
        y = torch.randn(2, 4, generator=generator())

        assert on_a_card(Function(less), x, y) == as_list(less(x, y))

    def test_a_tensor_less_a_weight_is_pytorchs_to_the_bit(self):
        less = Less(torch.randn(4, generator=generator()))
        x = torch.randn(2, 4, generator=generator())

        assert on_a_card(less, x) == as_list(less(x))

    def test_softmax_of_scores_mixing_values_answers_as_pytorch_does(self):
        def attend(q):
            scores = torch.softmax(q @ q.transpose(1, 2) * 0.5, dim=-1)
            return torch.nn.functional.silu(scores @ q)

        q = torch.randn(2, 3, 4, generator=generator())

        assert on_a_card(Function(attend), q) == close_to(attend(q))


class TestSplitting:
    def test_a_row_split_in_two_is_pytorchs_to_the_bit(self):
        # vLLM's layers split their fused weights' answers so: the
        # queries, keys and values; the gate and the feed-forward's input.
        def swapped(x):
            first, second = x.split([2, 6], dim=-1)
            return torch.cat([second, first * 2], dim=-1)

        x = torch.randn(3, 8, generator=generator())

        assert on_a_card(Function(swapped), x) == as_list(swapped(x))

    def test_one_row_picked_out_is_pytorchs_to_the_bit(self):
        def last(x):
            return x[-1] * 2

        x = torch.randn(3, 4, generator=generator())

        assert on_a_card(Function(last), x) == as_list(last(x))

    def test_rows_of_an_input_looked_up_are_pytorchs_to_the_bit(self):
        # As a model's last position is picked out of its hidden states.
        def picked(x):
            return torch.nn.functional.embedding(torch.tensor([4, 0]), x)

        x = torch.randn(5, 4, generator=generator())

        assert on_a_card(Function(picked), x) == as_list(picked(x))


class TestACopy:
    def test_into_a_fresh_tensor_is_the_tensor_copied(self):
        def copied(x):
            made = torch.empty(x.shape)
            made.copy_(x * 2)
            return made

        x = torch.randn(2, 4, generator=generator())

        assert on_a_card(Function(copied), x) == as_list(copied(x))


class TestTokensWorkedOut:
    def test_a_table_split_by_vocabulary_answers_as_pytorch_does(self):
        quarter = QuarterOfATable()
        tokens = torch.tensor([3, 17, 31, 32, 16, 63])

        assert on_a_card(quarter, tokens) == as_list(quarter(tokens))


class TestTokensAndFloats:
    def test_tokens_moved_about_are_still_tokens(self):
        def shifted(tokens):
            return tokens[1:] + 1

        tokens = torch.tensor([3, 17, 31, 32])

        assert on_a_card(Function(shifted), tokens) == as_list(shifted(tokens))

    def test_floats_with_tokens_are_refused(self):
        def masked(x, tokens):
            return x * tokens

        with pytest.raises(LoweringError, match="floats with integers"):
            on_a_card(Function(masked), torch.ones(3), torch.tensor([1, 0, 1]))

    def test_tokens_times_a_fraction_are_refused(self):
        def halved(tokens):
            return tokens * 0.5

        with pytest.raises(LoweringError, match="floats with integers"):
            on_a_card(Function(halved), torch.tensor([2, 4]))

    def test_bitwise_not_of_numbers_is_refused(self):
        def flipped(tokens):
            return ~tokens

        with pytest.raises(LoweringError, match="truths"):
            on_a_card(Function(flipped), torch.tensor([2, 4]))

    def test_a_choice_between_tokens_is_refused(self):
        def chosen(tokens):
            return torch.where(tokens >= 2, tokens, 0)

        with pytest.raises(LoweringError, match="between floats"):
            on_a_card(Function(chosen), torch.tensor([2, 4]))


class TestWhatDependsOnNoInput:
    def test_is_worked_out_ahead_of_time_whatever_its_operations(self):
        # The card has no cosine: a table of them, from the shape alone,
        # is worked out on this machine's CPU by PyTorch, once.
        def plus_a_table(x):
            return x + torch.cos(torch.arange(x.shape[-1], dtype=x.dtype))

        x = torch.randn(2, 4, generator=generator())

        assert on_a_card(Function(plus_a_table), x) == as_list(plus_a_table(x))


class TestACast:
    def test_of_floats_to_floats_is_the_same_numbers(self):
        def cast(x):
            return x.to(torch.float32) * 2

        x = torch.randn(3, generator=generator())

        assert on_a_card(Function(cast), x) == as_list(cast(x))

    def test_of_floats_viewed_as_floats_is_the_same_numbers(self):
        def viewed(x):
            return x.view(torch.float32) * 2

        x = torch.randn(3, generator=generator())

        assert on_a_card(Function(viewed), x) == as_list(viewed(x))

    def test_of_tokens_to_floats_is_refused(self):
        def cast(tokens):
            return tokens.to(torch.float32) * 2

        with pytest.raises(LoweringError, match="_to_copy"):
            capture(Function(cast), torch.tensor([1, 2, 3]))


class TestAnInputThatIsNoTensor:
    def test_is_known_and_never_given_to_the_card(self):
        # 🎓 vLLM hands its attention's and collectives' operations the
        # name of their layer or group as an input of the graph.
        graph = make_fx(lambda x, name: x * 2)(torch.ones(3), "tp:0")
        x = torch.randn(3, generator=generator())

        lowered = lower(graph, [x, "tp:0"], weights=[False, False])

        assert run(lowered, [x]) == as_list(x * 2)


class TestABufferTheModelWritesTo:
    def test_starts_on_the_card_as_it_was_when_the_model_was_compiled(self):
        nothing = torch.zeros(3)

        run_with = loaded_on_a_card(
            Kept(torch.tensor([1.0, 2.0, 3.0])), nothing
        )

        assert run_with(nothing) == [1, 2, 3]

    def test_is_on_the_card_as_the_run_before_left_it(self):
        ones = torch.ones(3)
        run_with = loaded_on_a_card(Kept(torch.zeros(3)), ones)

        run_with(ones)

        assert run_with(ones) == [2, 2, 2]

    def test_read_before_it_is_written_is_as_the_run_before_left_it(self):
        run_with = loaded_on_a_card(Delayed(), torch.zeros(3))

        run_with(torch.ones(3))

        assert run_with(torch.full((3,), 5.0)) == [1, 1, 1]

    def test_written_from_another_takes_what_the_other_had_before_the_run(
        self,
    ):
        nothing = torch.zeros(3)
        run_with = loaded_on_a_card(Swapped(), nothing)

        run_with(nothing)

        # Twice swapped, the two are as they began: 1s less 2s.
        assert run_with(nothing) == [-1, -1, -1]


class TestAnInputTheModelWritesTo:
    def test_is_refused_and_told_to_write_to_a_buffer(self):
        def add_one(x):
            x.add_(1.0)
            return x * 2.0

        with pytest.raises(LoweringError, match="writes to one of its inputs"):
            capture(Function(add_one), torch.ones(3))


class TestRowsPutIntoATensor:
    def test_at_an_index_the_input_gives_are_pytorchs_to_the_bit(self):
        # A key-value cache's: a row for each position, along dimension 2.
        def put(cache, at, rows):
            return cache.index_copy(2, at, rows)

        cache = torch.randn(1, 3, 4, 2, generator=generator())
        rows = torch.randn(1, 3, 1, 2, generator=generator())
        compiled_at, run_at = torch.tensor([2]), torch.tensor([0])
        lowered = capture(Function(put), cache, compiled_at, rows)

        assert run(lowered, [cache, run_at, rows]) == as_list(
            put(cache, run_at, rows)
        )

    def test_at_the_indices_of_two_dimensions_are_refused(self):
        def put(x, at, rows):
            return torch.index_put(x, (at, at), rows)

        with pytest.raises(LoweringError, match="one dimension"):
            capture(
                Function(put),
                torch.zeros(3, 3),
                torch.tensor([1]),
                torch.ones(1),
            )

    def test_added_to_what_was_there_are_refused(self):
        def add(x, at, rows):
            return torch.index_put(x, (at,), rows, accumulate=True)

        with pytest.raises(LoweringError, match="adds to what was there"):
            capture(
                Function(add),
                torch.zeros(3, 2),
                torch.tensor([1]),
                torch.ones(1, 2),
            )

    def test_where_a_mask_says_are_refused(self):
        def put(x, mask):
            return torch.index_put(x, (mask,), torch.tensor(0.0))

        with pytest.raises(LoweringError, match="a mask"):
            capture(
                Function(put),
                torch.ones(4),
                torch.tensor([True, False, True, False]),
            )


class TestTokensCompared:
    def test_a_mask_up_to_a_position_the_input_gives_is_pytorchs(self):
        def mask(at):
            return torch.where(torch.arange(4) <= at, 0.0, -1.0)

        compiled_at, run_at = torch.tensor([2]), torch.tensor([1])
        lowered = capture(Function(mask), compiled_at)

        assert run(lowered, [run_at]) == as_list(mask(run_at))

    def test_a_mask_of_a_square_matrixs_columns_chooses_among_its_columns(self):
        # As many rows as columns: a truth for each could be either's.
        def up_to(at, x):
            return torch.where(torch.arange(4) <= at, x, -1.0)

        x = torch.randn(4, 4, generator=generator())
        at = torch.tensor([1])

        assert on_a_card(Function(up_to), at, x) == as_list(up_to(at, x))

    def test_floats_compared_are_refused(self):
        def mask(a, b):
            return torch.where(a <= b, 0.0, -1.0)

        with pytest.raises(LoweringError, match="integers"):
            capture(Function(mask), torch.ones(3), torch.zeros(3))


class TestAnOperationTheCardHasNot:
    def test_is_refused_naming_it_and_saying_what_to_do(self):
        with pytest.raises(LoweringError, match=r"aten\.sin") as refused:
            capture(Function(torch.sin), torch.randn(4, generator=generator()))

        assert "socpuppet.tensor_operations" in str(refused.value)


class TestTheCollectives:
    def test_are_refused_in_a_model_for_one_card(self):
        with pytest.raises(LoweringError, match="CardGroup"):
            capture(Function(all_reduce), torch.ones(3))

    def test_take_room_for_what_passes_between_one_pair_of_cards(self):
        def stage(x):
            return send(receive([2, 4], 0) + x, 2)

        lowered = capture(
            Function(stage), torch.ones(2, 4), collectives=rank(1)
        )

        assert lowered.capacity == 2 * 4 * 4

    def test_take_room_for_each_all_reduce_with_every_card(self):
        def twice(x):
            return all_reduce(all_reduce(x) * 2)

        lowered = capture(Function(twice), torch.ones(4), collectives=rank(1))

        assert lowered.capacity == 2 * 4 * 4

    def test_take_room_with_one_peer_for_all_reduces_and_sends_both(self):
        def mixed(x):
            return send(all_reduce(x), 2)

        lowered = capture(Function(mixed), torch.ones(4), collectives=rank(1))

        assert lowered.capacity == 2 * 4 * 4

    def test_take_room_for_as_much_as_an_all_gather_gives(self):
        def gather(x):
            return all_gather(x, 3)

        lowered = capture(Function(gather), torch.ones(4), collectives=rank(1))

        assert lowered.capacity == 3 * 4 * 4

    def test_take_room_with_one_peer_for_all_gathers_and_receives_both(self):
        def stage(x):
            return all_gather(receive([4], 0) + x, 3)

        lowered = capture(Function(stage), torch.ones(4), collectives=rank(1))

        assert lowered.capacity == 4 * 4 + 3 * 4 * 4

    def test_refuse_an_all_gather_of_another_number_of_cards_than_the_groups(
        self,
    ):
        def gather(x):
            return all_gather(x, 4)

        with pytest.raises(LoweringError, match=r"4 cards.* group of 3"):
            capture(Function(gather), torch.ones(4), collectives=rank(1))


class TestAGraphLoweredAfterAnother:
    def test_is_another_entry_of_a_program_that_has_them_both(self):
        layer = seeded(torch.nn.Linear(8, 4, bias=False))
        three = torch.randn(3, 8, generator=generator())
        one = torch.randn(1, 8, generator=generator())

        first = capture(layer, three)
        second = capture(layer, one, after=first)

        card = numpy_card.Loaded(second.program.image())
        assert (first.entry, second.entry) == (0, 1)
        assert run_on(card, first, three) == close_to(layer(three))
        assert run_on(card, second, one) == close_to(layer(one))

    def test_leaves_the_first_ones_program_as_it_was(self):
        layer = seeded(torch.nn.Linear(8, 4, bias=False))
        three = torch.randn(3, 8, generator=generator())
        first = capture(layer, three)
        alone = first.program.image()

        capture(layer, torch.ones(1, 8), after=first)

        assert first.program.image() == alone

    def test_says_how_long_its_own_output_is(self):
        layer = seeded(torch.nn.Linear(8, 4, bias=False))

        first = capture(layer, torch.ones(3, 8))
        second = capture(layer, torch.ones(1, 8), after=first)

        assert (first.output_length, second.output_length) == (
            3 * 4 * 4,
            1 * 4 * 4,
        )

    def test_shares_the_weights_which_the_program_carries_once(self):
        layer = seeded(torch.nn.Linear(64, 64, bias=False))
        weights = 64 * 64 * 4

        first = capture(layer, torch.ones(3, 64))
        second = capture(layer, torch.ones(1, 64), after=first)

        assert len(first.program.image()) > weights
        assert len(second.program.image()) < 2 * weights

    def test_shares_what_the_model_keeps_from_run_to_run(self):
        kept = Kept(torch.zeros(3))
        first = capture(kept, torch.ones(3))
        second = capture(kept, torch.ones(1), after=first)
        card = numpy_card.Loaded(second.program.image())

        run_on(card, first, torch.tensor([1.0, 2.0, 3.0]))

        assert run_on(card, second, torch.tensor([10.0])) == [11.0, 12.0, 13.0]

    def test_reads_what_the_first_keeps_though_it_writes_none_of_it(self):
        model = KeptByThreeAndReadByOne()
        first = capture(model, torch.ones(3))
        second = capture(model, torch.ones(1), after=first)
        card = numpy_card.Loaded(second.program.image())

        run_on(card, first, torch.tensor([1.0, 2.0, 3.0]))

        assert run_on(card, second, torch.tensor([10.0])) == [11.0, 12.0, 13.0]

    def test_that_writes_what_the_first_took_as_a_weight_is_refused(self):
        model = KeptByThreeAndReadByOne()
        reading = capture(model, torch.ones(1))

        with pytest.raises(LoweringError, match="writes to it first"):
            capture(model, torch.ones(3), after=reading)

    def test_has_the_windows_whole_room_for_its_own_collectives(self):
        first = capture(
            Function(all_reduce), torch.ones(4), collectives=rank(1)
        )

        second = capture(Function(all_reduce), torch.ones(4), after=first)

        assert (first.capacity, second.capacity) == (4 * 4, 4 * 4)

    def test_that_passes_more_than_the_first_is_refused(self):
        first = capture(
            Function(all_reduce), torch.ones(4), collectives=rank(1)
        )

        with pytest.raises(LoweringError, match="passes the most first"):
            capture(Function(all_reduce), torch.ones(8), after=first)

    def test_that_passes_more_than_the_first_runs_in_a_group_of_one(self):
        def doubled(x):
            return all_reduce(x * 2)

        first = capture(Function(doubled), torch.ones(4), collectives=alone)

        second = capture(Function(doubled), torch.ones(8), after=first)

        card = numpy_card.Loaded(second.program.image())
        output = card.run(
            second.input_bytes([torch.arange(8.0)]), entry=second.entry
        )
        assert as_list(second.output_tensor(output)) == [
            0, 2, 4, 6, 8, 10, 12, 14,
        ]  # fmt: skip

    def test_that_is_refused_leaves_the_first_ones_program_as_it_was(self):
        first = capture(Function(torch.rsqrt), torch.ones(4))
        alone = first.program.image()

        with pytest.raises(LoweringError):
            capture(Function(torch.sin), torch.ones(4), after=first)

        assert first.program.image() == alone


class KeptByThreeAndReadByOne(torch.nn.Module):
    """A buffer that a call with three numbers puts them in, and a call
    with one adds its number to: each answers with what it made."""

    def __init__(self):
        super().__init__()
        self.register_buffer("last", torch.zeros(3))

    def forward(self, x):
        if x.shape[0] == 3:
            self.last.copy_(x)
            return x * 1.0
        return self.last + x


class Function(torch.nn.Module):
    """A function, as a module of no weights."""

    def __init__(self, function):
        super().__init__()
        self.function = function

    def forward(self, *inputs):
        return self.function(*inputs)


class Kept(torch.nn.Module):
    """A buffer that each call adds its input to, and answers with."""

    def __init__(self, starts_as):
        super().__init__()
        self.register_buffer("total", starts_as)

    def forward(self, x):
        self.total.add_(x)
        return self.total


class Delayed(torch.nn.Module):
    """Answers with the input of the call before: 0s, the first time."""

    def __init__(self):
        super().__init__()
        self.register_buffer("last", torch.zeros(3))

    def forward(self, x):
        before = self.last.clone()
        self.last.copy_(x)
        return before


class Swapped(torch.nn.Module):
    """Two buffers, 1s and 2s, that each call swaps: it answers with the
    first less the second, as it leaves them, and its input."""

    def __init__(self):
        super().__init__()
        self.register_buffer("first", torch.ones(3))
        self.register_buffer("second", torch.full((3,), 2.0))

    def forward(self, x):
        first, second = self.first.clone(), self.second.clone()
        self.first.copy_(second)
        self.second.copy_(first)
        return self.first - self.second + x


class Less(torch.nn.Module):
    """Takes a weight of its own away."""

    def __init__(self, weight):
        super().__init__()
        self.weight = torch.nn.Parameter(weight)

    def forward(self, x):
        return x - self.weight


class QuarterOfATable(torch.nn.Module):
    """🎓 A card's quarter of a table split across four by vocabulary.

    It holds rows 16 to 31 of a table of 64, and looks up the tokens that
    are its own, with 0s for the rest, which other cards hold: the way
    vLLM's vocabulary-parallel embedding works its tokens out, and a table
    of no added tokens, from 64 to 64.
    """

    def __init__(self):
        super().__init__()
        self.rows = seeded(torch.nn.Embedding(16, 8))

    def forward(self, tokens):
        mine = (tokens >= 16) & (tokens < 32)
        added = (tokens >= 64) & (tokens < 64)
        offset = 16 * mine + 0 * added
        either = mine | added
        looked_up = self.rows(either * (tokens - offset))
        return torch.where((~either).unsqueeze(-1), 0.0, looked_up)


class TiedEmbedding(torch.nn.Module):
    """Tokens looked up in a table, and scored against the same table."""

    def __init__(self):
        super().__init__()
        self.embedding = seeded(torch.nn.Embedding(64, 32))

    def forward(self, tokens):
        return self.embedding(tokens) @ self.embedding.weight.T


def on_a_card(model, *inputs):
    """What 🎭 the card in numpy answers, for `model` on `inputs`."""
    return run(capture(model, *inputs), inputs)


def run(lowered, inputs):
    """What 🎭 the card in numpy answers, running `lowered` on `inputs`."""
    output = numpy_card.run(
        lowered.program.image(), lowered.input_bytes(inputs)
    )
    return as_list(lowered.output_tensor(output))


def run_on(card, lowered, *inputs):
    """What 🎭 the card in numpy, which has `lowered`'s program loaded,
    answers for a run of `lowered`'s entry on `inputs`."""
    output = card.run(lowered.input_bytes(inputs), entry=lowered.entry)
    return as_list(lowered.output_tensor(output))


def loaded_on_a_card(model, *inputs):
    """`model`, compiled for `inputs` and loaded on 🎭 the card in numpy,
    which keeps its memory: what each run on some inputs answers."""
    lowered = capture(model, *inputs)
    card = numpy_card.Loaded(lowered.program.image())
    return lambda *given: as_list(
        lowered.output_tensor(card.run(lowered.input_bytes(given)))
    )


def rank(number):
    """The collectives of card `number` of a group of three."""

    def communicator(program, capacity):
        return Communicator(
            program, rank=number, ids=(0x0A, 0x2B, 0x3C), capacity=capacity
        )

    return communicator


def alone(program, capacity):
    """The collectives of the only card of a group."""
    return Communicator(program, rank=0, ids=(0x0A,), capacity=capacity)


def close_to(expected):
    """PyTorch's answer, give or take its last bits.

    🎓 The card's multiplies are numpy's, by OpenBLAS, and PyTorch's are
    Intel's MKL: each adds a row's products in an order of its own, and
    floats added in another order differ in their last bits.
    """
    return pytest.approx(as_list(expected), rel=1e-5, abs=1e-5)


def seeded(module):
    """`module`, its weights drawn afresh from the tests' seed."""
    with torch.no_grad():
        for weight in module.parameters():
            weight.copy_(torch.randn(weight.shape, generator=generator()))
    return module


def generator():
    """The tests' seed."""
    return torch.Generator().manual_seed(1975)


def as_list(tensor):
    """A tensor's numbers, as a flat list."""
    return tensor.detach().flatten().tolist()
