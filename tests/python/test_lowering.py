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

import numpy_card  # noqa: E402
from socpuppet.collectives import Communicator  # noqa: E402
from socpuppet.lowering import (  # noqa: E402
    LoweringError,
    all_reduce,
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

    def test_softmax_of_scores_mixing_values_answers_as_pytorch_does(self):
        def attend(q):
            scores = torch.softmax(q @ q.transpose(1, 2) * 0.5, dim=-1)
            return torch.nn.functional.silu(scores @ q)

        q = torch.randn(2, 3, 4, generator=generator())

        assert on_a_card(Function(attend), q) == close_to(attend(q))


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

    def test_of_tokens_to_floats_is_refused(self):
        def cast(tokens):
            return tokens.to(torch.float32) * 2

        with pytest.raises(LoweringError, match="_to_copy"):
            capture(Function(cast), torch.tensor([1, 2, 3]))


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


class Function(torch.nn.Module):
    """A function, as a module of no weights."""

    def __init__(self, function):
        super().__init__()
        self.function = function

    def forward(self, x):
        return self.function(x)


class TiedEmbedding(torch.nn.Module):
    """Tokens looked up in a table, and scored against the same table."""

    def __init__(self):
        super().__init__()
        self.embedding = seeded(torch.nn.Embedding(64, 32))

    def forward(self, tokens):
        return self.embedding(tokens) @ self.embedding.weight.T


def on_a_card(model, *inputs):
    """What 🎭 the card in numpy answers, for `model` on `inputs`."""
    lowered = capture(model, *inputs)
    output = numpy_card.run(
        lowered.program.image(), lowered.input_bytes(inputs)
    )
    return as_list(lowered.output_tensor(output))


def rank(number):
    """The collectives of card `number` of a group of three."""

    def communicator(program, capacity):
        return Communicator(
            program, rank=number, ids=(0x0A, 0x2B, 0x3C), capacity=capacity
        )

    return communicator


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
