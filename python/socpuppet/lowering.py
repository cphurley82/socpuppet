"""🧵 A PyTorch graph, lowered to the accelerator card's steps.

🎓 Lowering is a compiler's word for rewriting a program in a language
nearer the machine. Here the program is PyTorch's graph of a model, in
core ATen operations (the small set PyTorch keeps its others in terms
of), and the machine is the card's tensor engine, whose steps
`socpuppet.accelerator_program.Program` writes:

    graph (core ATen)             the card's program
    embedding(weight, tokens) ─▶  GATHER    (the weight, carried)
    mm(x, permute(weight))    ─▶  LINEAR    (the weight as nn.Linear has it)
    _softmax(scores, -1)      ─▶  SOFTMAX
    permute, slice, expand    ─▶  REARRANGE (a fresh layout)
    split, select             ─▶  REARRANGE, a slice for each part
    ge, lt, &, |, ~ of tokens ─▶  INTEGER   (32-bit integers, and truths)
    where(truths, a, b)       ─▶  SELECT
    index_put(cache, position) ─▶ SCATTER   (a row of the key-value cache)
    copy_(buffer, value)      ─▶  COPY      (into a tensor the program keeps)
    view, unsqueeze, clone    ─▶  nothing: the same bytes, another shape
    arange, cos, a mask ...   ─▶  nothing: worked out ahead of time

💡 Most of a language model's graph does not depend on its tokens: the
positions, the causal mask and the rotary tables come from shapes alone.
Shapes are fixed when a model is compiled for a card, so whatever depends
on nothing but the weights and constants is worked out ahead of time, on
this machine's CPU, by PyTorch itself, and the card is handed the answer
as a constant. It is called folding.

🎓 A buffer of the model's that the graph writes to is not a weight: it is
what the model keeps from one call to the next, a key-value cache's keys
and values, say (transformers' `StaticCache`). On the card it is a tensor
of the program's, which starts as the buffer was when the model was
compiled and is the card's from then on: each run reads what the run
before left there, and the buffer on this machine is not kept up.

🎓 A model is compiled for fixed shapes, and a language model is run in
more than one: a prompt's tokens together, and then a token at a time. So
a graph may be lowered after another (`lower(..., after=)`), into a
program that has both, each an **entry** of it (`sp.Program.entry`) which
a run names. The entries share what the card carries once: the weights,
by where they are in this machine's memory, and what the model keeps from
call to call, so that one entry's run reads the cache another's wrote.

What is left must have a rule here, or is refused with `LoweringError`
naming the operation. Four operations of socpuppet's own stand for the
collectives in a graph (`all_reduce`, `all_gather`, `send` and `receive`),
which the lowering writes with `sp.Communicator`: what a model split
across cards calls, as vLLM's tensor-parallel layers call theirs.

⚠️ PyTorch is not one of socpuppet's own dependencies: `uv sync --group
pytorch`, or `pip install torch`.
"""

from __future__ import annotations

import math
import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import torch
from torch.fx import GraphModule, Node

from socpuppet import tensor_operations
from socpuppet.accelerator_program import Program, Tensor
from socpuppet.collectives import Communicator

aten = torch.ops.aten

#: Every number on the card is 4 bytes: a 32-bit float, or a 32-bit index.
_BYTES = 4
#: What the communicator's window is cut into: pieces of this many bytes.
_ALIGNMENT = 16


class LoweringError(Exception):
    """A graph the card cannot run, and why."""


# ---- The collectives, as operations in a graph.

_library = torch.library.Library("socpuppet", "DEF")
_library.define("all_reduce(Tensor x) -> Tensor")
_library.define("all_gather(Tensor x, int size) -> Tensor")
_library.define("send(Tensor x, int peer) -> Tensor")
_library.define("receive(int[] shape, int peer) -> Tensor")


@torch.library.impl(_library, "all_reduce", "CompositeExplicitAutograd")
def _all_reduce(x: torch.Tensor) -> torch.Tensor:
    # 🎭 On the CPU, a group of one: the sum of x over itself.
    return x.clone()


@torch.library.impl(_library, "all_gather", "CompositeExplicitAutograd")
def _all_gather(x: torch.Tensor, size: int) -> torch.Tensor:
    # 🎭 On the CPU there is no other card: x stands in each one's place.
    return torch.cat([x] * size)


@torch.library.impl(_library, "send", "CompositeExplicitAutograd")
def _send(x: torch.Tensor, peer: int) -> torch.Tensor:
    # 🎭 On the CPU there is no one to send to: it goes nowhere.
    return x.clone()


@torch.library.impl(_library, "receive", "CompositeExplicitAutograd")
def _receive(shape: Sequence[int], peer: int) -> torch.Tensor:
    # 🎭 On the CPU there is no one to receive from: zeros come.
    return torch.zeros(shape)


@torch.library.register_fake("socpuppet::all_reduce")
def _all_reduce_shape(x: torch.Tensor) -> torch.Tensor:
    return torch.empty_like(x)


@torch.library.register_fake("socpuppet::all_gather")
def _all_gather_shape(x: torch.Tensor, size: int) -> torch.Tensor:
    return x.new_empty([size * x.shape[0], *x.shape[1:]])


@torch.library.register_fake("socpuppet::send")
def _send_shape(x: torch.Tensor, peer: int) -> torch.Tensor:
    return torch.empty_like(x)


@torch.library.register_fake("socpuppet::receive")
def _receive_shape(shape: Sequence[int], peer: int) -> torch.Tensor:
    return torch.empty(shape)


#: 🧵 The sum of a tensor over every card of the group, each card's part
#: added in: what a model split layer by layer calls after each block.
all_reduce = torch.ops.socpuppet.all_reduce
#: 🧵 Every card's tensor, one after another along the first dimension in
#: the order of their ranks, for a group of `size` cards: what
#: `torch.distributed.all_gather_into_tensor` gives. A model split across
#: cards calls it where each has a share of a result, the logits of its
#: share of the vocabulary, say.
all_gather = torch.ops.socpuppet.all_gather
#: Hands a tensor to the card of rank `peer`, and is the tensor: what a
#: pipeline's stage calls to hand on its activations.
send = torch.ops.socpuppet.send
#: A tensor of `shape`, from the card of rank `peer`: what a pipeline's
#: stage calls for the activations of the stage before it.
receive = torch.ops.socpuppet.receive


# ---- What the lowering makes.


@dataclass
class Lowered:
    """🧵 A graph, lowered: the card's program, and how to talk to it."""

    program: Program
    #: Which of the graph's inputs the program is given each run, by their
    #: places among them, in order: the rest are the model's weights, which
    #: the program carries.
    given: list[int]
    #: The shape of the program's output.
    output_shape: tuple[int, ...]
    #: The room its collectives take in its card's window for any one peer,
    #: in bytes, what `sp.Communicator` calls its capacity: every card of
    #: a group must agree on it.
    capacity: int = 0
    #: Whether the output is 32-bit integers, not floats.
    output_integer: bool = False
    #: Which of the program's entries the graph is: what a run names
    #: (`Card.run(..., entry=)`). The first, but for a graph lowered after
    #: another.
    entry: int = 0
    #: What the program's entries share, for a graph lowered after this.
    _shared: _Shared | None = field(default=None, repr=False)

    @property
    def output_length(self) -> int:
        """How many bytes the entry's output is: what a run asks for."""
        return math.prod(self.output_shape) * _BYTES

    def input_bytes(self, inputs: Sequence[torch.Tensor]) -> bytes:
        """The program's input, made of the model's `inputs`, in order.

        ⚠️ Integers go to the card as 32-bit ones: tokens, say. And a
        program's input is never empty, as a copy of nothing is no copy: a
        graph that takes none of its inputs (a pipeline's later stage, whose
        tokens give only a shape) is given a 0.
        """
        given = b"".join(
            _on_the_card(each).numpy().tobytes() for each in inputs
        )
        return given or bytes(_BYTES)

    def output_tensor(self, output: bytes) -> torch.Tensor:
        """The program's output, as the tensor the graph answers with."""
        dtype = torch.int32 if self.output_integer else torch.float32
        return torch.frombuffer(bytearray(output), dtype=dtype).reshape(
            self.output_shape
        )


#: What makes the communicator of a program split across cards, from how
#: many bytes each peer may send it in one run; None for a program of one
#: card.
type Collectives = Callable[[Program, int], Communicator] | None


def lower(
    graph_module: GraphModule,
    inputs: Sequence[Any],
    *,
    weights: Sequence[bool],
    collectives: Collectives = None,
    after: Lowered | None = None,
) -> Lowered:
    """Lower `graph_module`'s graph, in core ATen, to a card's program.

    `inputs` are what the graph is called with, and `weights` says which
    of them are the model's weights, whose values are taken as they are
    (but a buffer the graph writes to, which the program keeps: see the
    top of this file); the rest make the program's input. An input that
    is no tensor (a layer's name, say) is taken as it is, as the weights
    are.
    `collectives` makes the program's communicator, if the graph calls the
    collectives. Raises LoweringError for a graph the card cannot run.

    With `after`, a graph lowered already, the program is a copy of that
    one's with this graph as one more entry (`Lowered.entry`), and
    `after`'s program is left as it was. The entries share the weights and
    what the model keeps, and the first graph's communicator, so
    `collectives` is not asked. ⚠️ The window was cut for the first graph,
    so lower first the one whose collectives pass the most; and a buffer
    one graph writes to is lowered first by a graph that writes to it.
    """
    shared = _Shared(Program()) if after is None else _after(after)
    return _Lowering(
        graph_module, inputs, weights, collectives, shared
    ).lowered()


# ---- How.


@dataclass
class _Value:
    """What a node of the graph is on the card: a tensor of its program.

    Its numbers are laid out row by row, one after another, whatever the
    strides of the tensor it stands for: views and rearrangements are
    worked out on that. They are 32-bit floats, or with `integer` 32-bit
    integers: tokens, say.
    """

    tensor: Tensor
    shape: tuple[int, ...]
    integer: bool = False
    #: Whether its integers are truths, each 0 or 1: a mask, say.
    truths: bool = False

    @property
    def count(self) -> int:
        return math.prod(self.shape)


@dataclass
class _Known:
    """A node worked out ahead of time: its value, on this machine's CPU."""

    value: torch.Tensor


type _Anything = _Value | _Known | torch.Tensor | float | int

#: Where a tensor's numbers are in this machine's memory, and how they are
#: read from there: what says two tensors are one.
type _Place = tuple[int, tuple[int, ...], tuple[int, ...], torch.dtype]


@dataclass
class _Shared:
    """What the entries of one program share, from lowering to lowering."""

    program: Program
    #: Each constant the program carries: a weight's by its place, a
    #: tensor's made for one step by its bytes.
    constants: dict[tuple[Any, ...], Tensor] = field(default_factory=dict)
    #: What the program keeps from run to run, by the place of the buffer
    #: each stands for.
    kept: dict[_Place, _Value] = field(default_factory=dict)
    #: The places of the weights some graph took as they were.
    taken: set[_Place] = field(default_factory=set)
    #: The tensors known here by their places, held so that nothing else
    #: comes to be where one was.
    held: list[torch.Tensor] = field(default_factory=list)
    #: The program's communicator, and the room the first graph's
    #: collectives take in its window for any one peer.
    communicator: Communicator | None = None
    capacity: int | None = None


def _after(earlier: Lowered) -> _Shared:
    """What a graph lowered after `earlier` shares with it.

    In a program of its own to write to, with another entry begun:
    `earlier`'s is left as it is.
    """
    shared = earlier._shared
    assert shared is not None
    program = shared.program.copy()
    program.entry()
    return _Shared(
        program,
        dict(shared.constants),
        dict(shared.kept),
        set(shared.taken),
        list(shared.held),
        (
            None
            if shared.communicator is None
            else shared.communicator.in_a_copy(program)
        ),
        shared.capacity,
    )


class _Lowering:
    def __init__(
        self,
        graph_module: GraphModule,
        inputs: Sequence[Any],
        weights: Sequence[bool],
        collectives: Collectives,
        shared: _Shared,
    ) -> None:
        self.graph_module = graph_module
        self.graph_inputs = list(inputs)
        self.weights = list(weights)
        self.shared = shared
        self.program = shared.program
        self.values: dict[Node, _Anything] = {}
        self.constants = shared.constants
        #: Whether the node being lowered answers with integers, and with
        #: truths among them, as the graph's types say.
        self.integer = False
        self.truths = False
        nodes = list(graph_module.graph.nodes)
        #: The buffers the graph writes to, each a tensor the program keeps
        #: from run to run: AOT Autograd ends the graph with a `copy_` into
        #: each input it changed.
        self.kept = {
            node.args[0] for node in nodes if node.target is aten.copy_.default
        }
        #: Those writes, each a kept tensor and what goes into it, which
        #: the program ends with.
        self.writes: list[tuple[_Value, _Anything]] = []
        marked = [n for n in nodes if _is_a_collective(n)]
        self.capacity = _capacity_for(marked)
        if shared.capacity is None:
            # The program's first graph: the window is cut for it.
            shared.capacity = self.capacity
            if collectives is not None:
                shared.communicator = collectives(self.program, self.capacity)
        elif (
            shared.communicator is not None
            and shared.communicator.size > 1
            and self.capacity > shared.capacity
        ):
            # A group of one has no window, and passes nothing.
            raise LoweringError(
                f"The graph's collectives pass {self.capacity} bytes with "
                "one peer in a run, and the program's window was cut for "
                f"{shared.capacity}, by the first graph lowered into it. "
                "Lower the graph that passes the most first."
            )
        self.communicator = shared.communicator
        if marked and self.communicator is None:
            raise LoweringError(
                "The graph calls the collectives, and the program is for "
                "one card. Compile it for a group of cards: "
                "socpuppet.torch_backend.CardGroup."
            )

    def lowered(self) -> Lowered:
        placeholders = [
            n for n in self.graph_module.graph.nodes if n.op == "placeholder"
        ]
        if len(placeholders) != len(self.graph_inputs):
            raise LoweringError(
                f"The graph has {len(placeholders)} inputs and was given "
                f"{len(self.graph_inputs)}: a graph from torch.compile's "
                "backend is given what it was compiled with."
            )
        given = [
            index
            for index, weight in enumerate(self.weights)
            if not weight and isinstance(self.graph_inputs[index], torch.Tensor)
        ]
        length = sum(_bytes_of(self.graph_inputs[index]) for index in given)
        whole = self.program.input(max(length, _BYTES))
        at = 0
        output: Node | None = None
        for node in self.graph_module.graph.nodes:
            if node.op == "placeholder":
                index = placeholders.index(node)
                value = self.graph_inputs[index]
                if not isinstance(value, torch.Tensor):
                    # A name, say, which an operation is told: as it is.
                    self.values[node] = value
                elif node in self.kept:
                    if not self.weights[index]:
                        raise LoweringError(
                            "The graph writes to one of its inputs, which a "
                            "card is given afresh each run: have the model "
                            "write to a buffer of its own, or to a copy of "
                            "the input."
                        )
                    self.values[node] = self.kept_for(value)
                elif self.weights[index]:
                    self.values[node] = self.weight(value)
                else:
                    part = self.program.part(whole, at, _bytes_of(value))
                    at += _bytes_of(value)
                    self.values[node] = _Value(
                        part,
                        tuple(value.shape),
                        integer=not value.is_floating_point(),
                        truths=value.dtype == torch.bool,
                    )
            elif node.op == "get_attr":
                self.values[node] = _Known(
                    getattr(self.graph_module, str(node.target))
                )
            elif node.op == "call_function":
                self.values[node] = self.call(node)
            elif node.op == "output":
                output = node
        assert output is not None
        answers = torch.utils._pytree.tree_leaves(output.args[0])
        if len(answers) != 1:
            raise LoweringError(
                f"The graph answers with {len(answers)} tensors, and a "
                "program has one output: have the model answer with one, "
                "its logits, say (no hidden states, and a cache kept in "
                "its buffers: socpuppet.llama.WithACache)."
            )
        (answer,) = answers
        result = self.values[answer]
        if not isinstance(result, _Value):
            raise LoweringError(
                "The graph's answer depends on none of its inputs, so there "
                "is nothing for a card to do: work it out on the CPU."
            )
        # 💡 The writes to what the program keeps come last, as in the
        # graph, and whatever still reads a kept tensor's bytes by then,
        # the answer or another write, is moved apart first: so each sees
        # what the run before left.
        answer_apart = self.apart(result)
        assert isinstance(answer_apart, _Value)
        writes = [(into, self.apart(source)) for into, source in self.writes]
        for into, source in writes:
            self.program.step(
                tensor_operations.COPY, [self.tensor_of(source)], into.tensor
            )
        self.program.output(answer_apart.tensor)
        return Lowered(
            self.program,
            given,
            result.shape,
            self.capacity,
            result.integer,
            entry=self.program.entries - 1,
            _shared=self.shared,
        )

    # ---- The model's weights and buffers.

    def kept_for(self, buffer: torch.Tensor) -> _Value:
        """The tensor the program keeps for `buffer`, which the graph writes.

        It starts as the buffer is now, in a tensor of the program's own,
        and an entry lowered later that writes or reads the buffer has the
        same one. 💡 Not `self.constant`, which carries equal bytes once:
        two caches of zeros are two tensors.
        """
        place = _place_of(buffer)
        if place not in self.shared.kept:
            if place in self.shared.taken:
                raise LoweringError(
                    "The graph writes to a buffer that a graph lowered "
                    "before it into this program took as a weight, as it "
                    "was then, for it wrote nothing there. Lower a graph "
                    "that writes to it first."
                )
            self.shared.kept[place] = _Value(
                self.program.constant(_on_the_card(buffer).numpy().tobytes()),
                tuple(buffer.shape),
                integer=not buffer.is_floating_point(),
            )
            self.shared.held.append(buffer)
        return self.shared.kept[place]

    def weight(self, value: torch.Tensor) -> _Anything:
        """What a weight of the model's is to the graph: known, as it is.

        But a buffer an earlier entry of the program writes to, which is
        the card's by now: that is the tensor the program keeps for it.
        """
        place = _place_of(value)
        if place in self.shared.kept:
            return self.shared.kept[place]
        self.shared.taken.add(place)
        self.shared.held.append(value)
        return _Known(value)

    # ---- Each node.

    def call(self, node: Node) -> _Anything:
        args = torch.utils._pytree.tree_map(self.value_of, node.args)
        kwargs = torch.utils._pytree.tree_map(self.value_of, node.kwargs)
        if not _is_a_collective(node) and not any(
            isinstance(each, _Value)
            for each in torch.utils._pytree.tree_leaves((args, kwargs))
        ):
            return self.fold(node, args, kwargs)
        rule = _RULES.get(node.target)
        if rule is None:
            raise LoweringError(_refusal(node))
        made = node.meta.get("val")
        shape = tuple(made.shape) if isinstance(made, torch.Tensor) else ()
        # 💡 PyTorch has worked out each answer's type already, by its rules
        # of promotion: what the rule writes is integers if the answer is.
        answer = made if isinstance(made, torch.Tensor) else None
        self.integer = answer is not None and not answer.is_floating_point()
        self.truths = answer is not None and answer.dtype == torch.bool
        result = rule(self, shape, *args, **kwargs)
        if isinstance(result, _Value):
            result.integer = self.integer
            result.truths = self.truths
        return result

    def value_of(self, each: Any) -> Any:
        return self.values[each] if isinstance(each, Node) else each

    def fold(self, node: Node, args: Any, kwargs: Any) -> _Known:
        """Work `node` out now, on the CPU, from what is known."""
        known = torch.utils._pytree.tree_map(
            lambda each: each.value if isinstance(each, _Known) else each,
            (args, kwargs),
        )
        with torch.no_grad():
            value = node.target(*known[0], **known[1])
        return _Known(value)

    # ---- The program's tensors.

    def constant(self, known: _Known | torch.Tensor) -> Tensor:
        """The program's constant for `known`, carried once however asked."""
        if isinstance(known, _Known):
            # A weight, or a tensor worked out from one, which the lowering
            # keeps: the same bytes, wherever they are asked for.
            value = known.value
            key: tuple[Any, ...] = _place_of(value)
            if key not in self.constants:
                self.shared.held.append(value)
        else:
            # A tensor made for one step (a layout, a number), which goes
            # once the step is written: the same numbers, carried once.
            value = known
            key = (_on_the_card(value).numpy().tobytes(), value.dtype)
        if key not in self.constants:
            self.constants[key] = self.program.constant(
                _on_the_card(value).numpy().tobytes()
            )
        return self.constants[key]

    def tensor_of(self, each: _Anything) -> Tensor:
        if isinstance(each, _Value):
            return each.tensor
        if isinstance(each, _Known | torch.Tensor):
            return self.constant(each)
        return self.constant(torch.tensor([float(each)]))

    def apart(self, each: _Anything) -> _Anything:
        """`each`, in a tensor of its own if its bytes are a kept tensor's."""
        if not isinstance(each, _Value) or not any(
            each.tensor is into.tensor for into, _ in self.writes
        ):
            return each
        copy = self.step(tensor_operations.COPY, [each], each.shape)
        copy.integer = each.integer
        return copy

    def scratch(self, shape: tuple[int, ...]) -> _Value:
        return _Value(self.program.scratch(math.prod(shape) * _BYTES), shape)

    def step(
        self,
        operation: int,
        operands: Sequence[_Anything],
        shape: tuple[int, ...],
        parameters: Sequence[int] = (),
    ) -> _Value:
        result = self.scratch(shape)
        self.program.step(
            operation,
            [self.tensor_of(each) for each in operands],
            result.tensor,
            parameters=parameters,
        )
        return result

    def rearrange(
        self,
        source: _Anything,
        shape: tuple[int, ...],
        start: int,
        strides: Sequence[int],
    ) -> _Value:
        layout = [start]
        for size, stride in zip(shape, strides, strict=True):
            layout += [size, stride]
        return self.step(
            tensor_operations.REARRANGE,
            [source, torch.tensor(layout, dtype=torch.int32)],
            shape,
            [len(shape)],
        )


# ---- The rules, one for each operation the card can do.


def _same_bytes(
    lowering: _Lowering, shape: tuple[int, ...], x: _Value, *rest: Any, **_: Any
) -> _Value:
    """A view, or a copy the card need not make: the same bytes."""
    return _Value(x.tensor, shape, x.integer)


def _to_copy(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Value,
    *,
    dtype: torch.dtype | None = None,
    **_: Any,
) -> _Value:
    """A cast, which on the card is no step at all, or refused."""
    if dtype is not None and dtype.is_floating_point == x.integer:
        raise LoweringError(
            "The card has no step for aten._to_copy from integers to "
            f"floats or back ({dtype}): its numbers are 32-bit floats and "
            "32-bit integers, each kept as they are. Cast it before it "
            "reaches the card, or make it the input's own type."
        )
    return _same_bytes(lowering, shape, x)


def _view_as(
    lowering: _Lowering, shape: tuple[int, ...], x: _Value, dtype: torch.dtype
) -> _Value:
    """A tensor's bytes seen as another type: as they are, if it is theirs."""
    if dtype.is_floating_point == x.integer or dtype.itemsize != _BYTES:
        raise LoweringError(
            f"The graph views a tensor's bytes as {dtype}, which they are "
            "not on the card: its numbers are 32-bit floats and 32-bit "
            "integers, each as they are."
        )
    return _same_bytes(lowering, shape, x)


def _copy(
    lowering: _Lowering,
    shape: tuple[int, ...],
    into: _Anything,
    x: _Anything,
    *rest: Any,
) -> _Value:
    """A copy into a tensor: on the card, the copy is what was copied."""
    return _broadcast(lowering, x, shape)


def _copy_into(
    lowering: _Lowering, shape: tuple[int, ...], into: _Anything, x: _Anything
) -> _Value:
    """A write to a tensor the program keeps: a COPY, as the run ends.

    Until then the copy is what was copied, as any copy is on the card.
    """
    # AOT Autograd writes a copy_ for an input the graph changed, and for
    # nothing else: so `into` is one of the lowering's `kept`.
    assert isinstance(into, _Value)
    copied = _broadcast(lowering, x, shape)
    lowering.writes.append((into, copied))
    return copied


def _index_put(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Anything,
    indices: Sequence[_Anything | None],
    values: _Anything,
    accumulate: bool = False,
) -> _Value:
    """A tensor with others put in at one dimension's indices: a SCATTER.

    The dimension is brought to the front, so that each of its indices is
    a row; the rows are put in; and the dimensions go back as they were.
    🎓 How a key-value cache takes a position's keys and values.
    """
    named = [d for d, index in enumerate(indices) if index is not None]
    if len(named) != 1 or accumulate:
        raise LoweringError(
            "The card has a step for aten.index_put at the indices of one "
            f"dimension, in place of what was there, and this one names "
            f"{len(named)} dimensions"
            f"{', and adds to what was there' if accumulate else ''}."
        )
    (dim,) = named
    at = indices[dim]
    assert at is not None
    if _is_truths(at):
        raise LoweringError(
            "The card has a step for aten.index_put at a dimension's "
            "indices, and this one is given a mask of truths: write it "
            "with torch.where."
        )
    # The dimension first, so that each of its indices is a row.
    order = [dim, *(d for d in range(len(shape)) if d != dim)]
    front = tuple(shape[d] for d in order)
    count = _count_of(at)
    matrix = _permute(lowering, front, x, order)
    rows = _permute(
        lowering,
        (count, *front[1:]),
        _broadcast(lowering, values, (*shape[:dim], count, *shape[dim + 1 :])),
        order,
    )
    scattered = lowering.step(
        tensor_operations.SCATTER,
        [matrix, rows, at],
        front,
        [front[0], math.prod(front[1:])],
    )
    return _permute(
        lowering, shape, scattered, [order.index(d) for d in range(len(shape))]
    )


def _at_most(
    lowering: _Lowering, shape: tuple[int, ...], a: _Anything, b: _Anything
) -> _Value:
    """Whether a is at most b, both integers: whether b is at least a."""
    if not (_is_integer(a) and _is_integer(b)):
        raise LoweringError(
            "The graph compares floats with aten.le.Tensor, and the card "
            "compares integers: positions and tokens."
        )
    return _integers(lowering, shape, b, a, tensor_operations.INTEGER_AT_LEAST)


def _embedding(
    lowering: _Lowering,
    shape: tuple[int, ...],
    weight: _Anything,
    indices: _Value,
    *rest: Any,
) -> _Value:
    rows, columns = _shape_of(weight)
    return lowering.step(
        tensor_operations.GATHER, [weight, indices], shape, [rows, columns]
    )


def _mm(
    lowering: _Lowering, shape: tuple[int, ...], a: _Anything, b: _Anything
) -> _Value:
    (m, n) = shape
    k = _shape_of(a)[-1]
    if isinstance(b, _Known) and b.value.stride() == (1, k):
        # A weight as nn.Linear keeps it, seen through its transpose: the
        # weight's own bytes, by LINEAR, and carried once if it is tied.
        return lowering.step(
            tensor_operations.LINEAR, [a, _Known(b.value.t())], shape, [m, k, n]
        )
    return lowering.step(tensor_operations.MATMUL, [a, b], shape, [m, k, n])


def _bmm(
    lowering: _Lowering, shape: tuple[int, ...], a: _Anything, b: _Anything
) -> _Value:
    batch, m, n = shape
    k = _shape_of(a)[-1]
    return lowering.step(
        tensor_operations.BATCH_MATMUL, [a, b], shape, [batch, m, k, n]
    )


def _elementwise(operation: int, commutes: bool) -> Callable[..., _Value]:
    def rule(
        lowering: _Lowering,
        shape: tuple[int, ...],
        a: _Anything,
        b: _Anything,
        **kwargs: Any,
    ) -> _Value:
        if kwargs.get("alpha", 1) != 1:
            raise LoweringError(
                "The graph adds with an alpha other than 1, which the card "
                "has no step for: multiply first."
            )
        if _of_integers(lowering, a, b):
            return _integers(lowering, shape, a, b, _INTEGER_KINDS[operation])
        if (
            commutes
            and _fits(b, shape) == "whole"
            and _fits(a, shape) != "whole"
        ):
            a, b = b, a
        if _fits(a, shape) != "whole":
            a = _broadcast(lowering, a, shape)
        if _fits(b, shape) is None:
            b = _broadcast(lowering, b, shape)
        columns = shape[-1] if shape else 1
        if _fits(b, shape) == "row":
            columns = _count_of(b)
        count = math.prod(shape)
        return lowering.step(
            operation, [a, b], shape, [count // columns, columns]
        )

    return rule


#: The engine's integer step for each of its float steps.
_INTEGER_KINDS = {
    tensor_operations.ADD: tensor_operations.INTEGER_ADD,
    tensor_operations.MULTIPLY: tensor_operations.INTEGER_MULTIPLY,
}


def _sub(
    lowering: _Lowering,
    shape: tuple[int, ...],
    a: _Anything,
    b: _Anything,
    **kwargs: Any,
) -> _Value:
    """One tensor less another.

    Integers by a step of their own, floats by adding the other's negative.
    """
    if _of_integers(lowering, a, b):
        if kwargs.get("alpha", 1) != 1:
            raise LoweringError(
                "The graph takes away with an alpha other than 1, which the "
                "card has no step for: multiply first."
            )
        return _integers(
            lowering, shape, a, b, tensor_operations.INTEGER_SUBTRACT
        )
    negative = (
        _unary(tensor_operations.UNARY_NEGATE)(lowering, _shape_of(b), b)
        if isinstance(b, _Value)
        else -_known_tensor(b)
    )
    return _elementwise(tensor_operations.ADD, commutes=True)(
        lowering, shape, a, negative, **kwargs
    )


def _of_integers(lowering: _Lowering, a: _Anything, b: _Anything) -> bool:
    """Whether an elementwise step is of integers: refused if of both."""
    of_integers = _is_integer(a) or _is_integer(b)
    if lowering.integer != of_integers or (
        of_integers and not all(_is_whole_number(each) for each in (a, b))
    ):
        raise LoweringError(
            "The graph works out floats with integers in one step, which "
            "the card has no step for: its numbers are 32-bit floats and "
            "32-bit integers, each kept as they are. Cast it before it "
            "reaches the card."
        )
    return lowering.integer


def _is_whole_number(each: _Anything) -> bool:
    """Whether `each` is integers, or a whole number from the graph."""
    return _is_integer(each) or isinstance(each, int)


def _integer(kind: int) -> Callable[..., _Value]:
    def rule(
        lowering: _Lowering, shape: tuple[int, ...], a: _Anything, b: _Anything
    ) -> _Value:
        return _integers(lowering, shape, a, b, kind)

    return rule


def _not(lowering: _Lowering, shape: tuple[int, ...], x: _Value) -> _Value:
    """A truth's opposite: whether it is below 1."""
    if not lowering.truths:
        raise LoweringError(
            "The graph takes bitwise_not of numbers other than truths, "
            "which the card has no step for: of truths, it is their "
            "opposite."
        )
    return _integers(lowering, shape, x, 1, tensor_operations.INTEGER_BELOW)


def _integers(
    lowering: _Lowering,
    shape: tuple[int, ...],
    a: _Anything,
    b: _Anything,
    kind: int,
) -> _Value:
    """An INTEGER step of `kind` on `a` and `b`, each the shape or one number.

    A tensor that is neither is broadcast to the shape first; a number
    from the graph is a 32-bit integer constant.
    """
    operands: list[_Anything] = []
    for each in (a, b):
        if not isinstance(each, _Value | _Known | torch.Tensor):
            # 💡 A tensor made for the step, not a _Known: its numbers, not
            # where they happen to be, say which constant it is.
            each = torch.tensor([int(each)], dtype=torch.int32)
        if _count_of(each) not in (math.prod(shape), 1):
            each = _broadcast(lowering, each, shape)
        operands.append(each)
    if _count_of(operands[0]) != math.prod(shape):
        operands[0] = _broadcast(lowering, operands[0], shape)
    return lowering.step(
        tensor_operations.INTEGER,
        operands,
        shape,
        [math.prod(shape), kind],
    )


def _where(
    lowering: _Lowering,
    shape: tuple[int, ...],
    condition: _Anything,
    a: _Anything,
    b: _Anything,
) -> _Value:
    """PyTorch's where: by SELECT, with a truth for each number or row."""
    if lowering.integer:
        raise LoweringError(
            "The graph chooses between integers, and the card's choice is "
            "between floats alone: choose before the integers reach it."
        )
    columns = shape[-1] if shape else 1
    rows = math.prod(shape) // columns
    # ⚠️ By its shape, and not by how many it has: a truth for each column
    # is as many as one for each row where there are as many of each, as
    # of a cache's positions and the heads that attend to them.
    mine = _shape_of(condition)
    of_each_row = (1,) * (len(shape) - len(mine)) + mine == (*shape[:-1], 1)
    if _count_of(condition) != rows * columns and not of_each_row:
        condition = _broadcast(lowering, condition, shape)
    choices = [
        each
        if _count_of(each) in (rows * columns, 1)
        else _broadcast(lowering, each, shape)
        for each in (a, b)
    ]
    return lowering.step(
        tensor_operations.SELECT,
        [condition, *choices],
        shape,
        [rows, columns],
    )


def _split(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Anything,
    sizes: Sequence[int],
    dim: int = 0,
) -> list[_Value]:
    """A tensor in parts along `dim`, each by a slice of its own."""
    source = _shape_of(x)
    dim %= len(source)
    parts = []
    start = 0
    for size in sizes:
        part = (*source[:dim], size, *source[dim + 1 :])
        parts.append(_slice(lowering, part, x, dim, start, start + size))
        start += size
    return parts


def _select(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Anything,
    dim: int,
    index: int,
) -> _Value:
    """One place along `dim`, picked out: a slice of one, without its dim."""
    source = _shape_of(x)
    dim %= len(source)
    index %= source[dim]
    kept = (*source[:dim], 1, *source[dim + 1 :])
    return _Value(
        _slice(lowering, kept, x, dim, index, index + 1).tensor, shape
    )


def _item(
    lowering: _Lowering,
    shape: tuple[int, ...],
    items: Sequence[_Value],
    index: int,
) -> _Value:
    """One of a step's several answers: a split's part, say."""
    return items[index]


def _pow(
    lowering: _Lowering, shape: tuple[int, ...], x: _Value, exponent: Any
) -> _Value:
    if exponent != 2:
        raise LoweringError(
            f"The graph raises a tensor to the power {exponent}, and the card "
            "squares and nothing else: give socpuppet.lowering a rule for "
            "it, with an operation of socpuppet.tensor_operations."
        )
    return lowering.step(
        tensor_operations.MULTIPLY,
        [x, x],
        shape,
        [math.prod(shape) // shape[-1], shape[-1]],
    )


def _unary(function: int) -> Callable[..., _Value]:
    def rule(lowering: _Lowering, shape: tuple[int, ...], x: _Value) -> _Value:
        return lowering.step(tensor_operations.UNARY, [x], shape, [function])

    return rule


def _mean(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Value,
    dims: Sequence[int],
    keepdim: bool = False,
    **_: Any,
) -> _Value:
    if [d % len(x.shape) for d in dims] != [len(x.shape) - 1]:
        raise LoweringError(
            f"The graph takes a mean along dimensions {list(dims)} of a "
            f"tensor of {len(x.shape)}, and the card takes one along the "
            "last alone: move the dimension last first."
        )
    columns = x.shape[-1]
    return lowering.step(
        tensor_operations.MEAN, [x], shape, [x.count // columns, columns]
    )


def _softmax(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Value,
    dim: int,
    half_to_float: bool,
) -> _Value:
    if dim % len(shape) != len(shape) - 1:
        raise LoweringError(
            f"The graph takes a softmax along dimension {dim} of a tensor of "
            f"{len(shape)}, and the card takes one along the last alone."
        )
    columns = shape[-1]
    return lowering.step(
        tensor_operations.SOFTMAX,
        [x],
        shape,
        [math.prod(shape) // columns, columns],
    )


def _permute(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Anything,
    dims: Sequence[int],
) -> _Value:
    strides = _strides(_shape_of(x))
    return lowering.rearrange(x, shape, 0, [strides[d] for d in dims])


def _slice(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Anything,
    dim: int = 0,
    start: int | None = None,
    end: int | None = None,
    step: int = 1,
) -> _Value:
    source = _shape_of(x)
    dim %= len(source)
    first = range(source[dim])[slice(start, end, step)].start
    strides = _strides(source)
    return lowering.rearrange(
        x,
        shape,
        first * strides[dim],
        [
            stride * step if d == dim else stride
            for d, stride in enumerate(strides)
        ],
    )


def _expand(
    lowering: _Lowering,
    shape: tuple[int, ...],
    x: _Anything,
    sizes: Sequence[int],
    **_: Any,
) -> _Value:
    return _broadcast(lowering, x, shape)


def _cat(
    lowering: _Lowering,
    shape: tuple[int, ...],
    tensors: Sequence[_Anything],
    dim: int = 0,
) -> _Value:
    dim %= len(shape)
    rows = math.prod(shape[:dim])
    inner = math.prod(shape[dim + 1 :])
    # PyTorch leaves out an empty tensor of one dimension, whatever the
    # others' shapes: a cache with nothing in it yet, say.
    tensors = [each for each in tensors if _shape_of(each) != (0,)]
    joined = tensors[0]
    joined_size = _shape_of(joined)[dim]
    for each in tensors[1:]:
        size = _shape_of(each)[dim]
        joined_shape = (*shape[:dim], joined_size + size, *shape[dim + 1 :])
        joined = lowering.step(
            tensor_operations.CONCATENATE,
            [joined, each],
            joined_shape,
            [rows, joined_size * inner, size * inner],
        )
        joined_size += size
    assert isinstance(joined, _Value)
    return joined


def _all_reduce_rule(
    lowering: _Lowering, shape: tuple[int, ...], x: _Anything
) -> _Value:
    assert lowering.communicator is not None
    total = lowering.communicator.all_reduce(lowering.tensor_of(x))
    return _Value(total, shape)


def _all_gather_rule(
    lowering: _Lowering, shape: tuple[int, ...], x: _Anything, size: int
) -> _Value:
    assert lowering.communicator is not None
    if size != lowering.communicator.size:
        raise LoweringError(
            f"The graph gathers a tensor from {size} cards, and the "
            f"program is for a group of {lowering.communicator.size}. "
            "all_gather(x, size) is told how many cards the group has."
        )
    return _Value(
        lowering.communicator.all_gather(lowering.tensor_of(x)), shape
    )


def _send_rule(
    lowering: _Lowering, shape: tuple[int, ...], x: _Anything, peer: int
) -> _Value:
    assert lowering.communicator is not None
    tensor = lowering.tensor_of(x)
    lowering.communicator.send(tensor, peer=peer)
    return _Value(tensor, shape)


def _receive_rule(
    lowering: _Lowering,
    shape: tuple[int, ...],
    sizes: Sequence[int],
    peer: int,
) -> _Value:
    assert lowering.communicator is not None
    # 💡 Read where it came, in the window: no step writes over a tensor
    # but a run's last, into what the program keeps, and the next run's
    # sends come once this run is done.
    return _Value(
        lowering.communicator.receive(math.prod(shape) * _BYTES, peer=peer),
        shape,
    )


_RULES: dict[Any, Callable[..., _Value | list[_Value]]] = {
    aten.view.default: _same_bytes,
    aten._unsafe_view.default: _same_bytes,
    aten.reshape.default: _same_bytes,
    aten.unsqueeze.default: _same_bytes,
    aten.squeeze.dim: _same_bytes,
    aten.squeeze.dims: _same_bytes,
    aten.alias.default: _same_bytes,
    aten.clone.default: _same_bytes,
    aten._to_copy.default: _to_copy,
    aten.embedding.default: _embedding,
    aten.mm.default: _mm,
    aten.bmm.default: _bmm,
    aten.add.Tensor: _elementwise(tensor_operations.ADD, commutes=True),
    aten.mul.Tensor: _elementwise(tensor_operations.MULTIPLY, commutes=True),
    aten.pow.Tensor_Scalar: _pow,
    aten.neg.default: _unary(tensor_operations.UNARY_NEGATE),
    aten.rsqrt.default: _unary(tensor_operations.UNARY_RSQRT),
    aten.sigmoid.default: _unary(tensor_operations.UNARY_SIGMOID),
    aten.mean.dim: _mean,
    aten._softmax.default: _softmax,
    aten.permute.default: _permute,
    aten.slice.Tensor: _slice,
    aten.expand.default: _expand,
    aten.cat.default: _cat,
    aten.sub.Tensor: _sub,
    aten.ge.Scalar: _integer(tensor_operations.INTEGER_AT_LEAST),
    aten.lt.Scalar: _integer(tensor_operations.INTEGER_BELOW),
    aten.bitwise_and.Tensor: _integer(tensor_operations.INTEGER_AND),
    aten.bitwise_or.Tensor: _integer(tensor_operations.INTEGER_OR),
    aten.bitwise_not.default: _not,
    aten.where.self: _where,
    aten.split_with_sizes.default: _split,
    aten.select.int: _select,
    operator.getitem: _item,
    aten.copy.default: _copy,
    aten.copy_.default: _copy_into,
    aten.index_put.default: _index_put,
    aten.le.Tensor: _at_most,
    aten.view.dtype: _view_as,
    torch.ops.socpuppet.all_reduce.default: _all_reduce_rule,
    torch.ops.socpuppet.all_gather.default: _all_gather_rule,
    torch.ops.socpuppet.send.default: _send_rule,
    torch.ops.socpuppet.receive.default: _receive_rule,
}

#: Operations that transformers' `sdpa` attention brings into a graph, to
#: guard a row with nothing to attend to, which a causal mask never has.
_SDPA_GUARDS = {
    aten.eq.Scalar,
    aten.any.dim,
    aten.logical_not.default,
    aten.where.self,
    aten.full_like.default,
}


def _refusal(node: Node) -> str:
    name = str(node.target)
    said = (
        f"The card has no step for {name}, which this graph needs for "
        f"something that depends on its inputs. Give socpuppet.lowering a "
        "rule for it, with an operation of socpuppet.tensor_operations, or "
        "change the model so that it does without."
    )
    if node.target in _SDPA_GUARDS:
        said += (
            " 💡 transformers' sdpa attention brings it: ask for its eager "
            "attention instead, attn_implementation='eager'."
        )
    return said


# ---- Shapes.


def _place_of(value: torch.Tensor) -> _Place:
    return (
        value.data_ptr(),
        tuple(value.shape),
        tuple(value.stride()),
        value.dtype,
    )


def _shape_of(each: _Anything) -> tuple[int, ...]:
    if isinstance(each, _Value):
        return each.shape
    if isinstance(each, _Known):
        return tuple(each.value.shape)
    if isinstance(each, torch.Tensor):
        return tuple(each.shape)
    return ()


def _count_of(each: _Anything) -> int:
    return math.prod(_shape_of(each))


def _is_truths(each: _Anything) -> bool:
    """Whether `each` is a tensor of truths: a mask."""
    if isinstance(each, _Value):
        return each.truths
    if isinstance(each, _Known):
        return each.value.dtype == torch.bool
    return isinstance(each, torch.Tensor) and each.dtype == torch.bool


def _is_integer(each: _Anything) -> bool:
    """Whether `each` is a tensor of integers or truths on the card."""
    if isinstance(each, _Value):
        return each.integer
    if isinstance(each, _Known):
        return not each.value.is_floating_point()
    if isinstance(each, torch.Tensor):
        return not each.is_floating_point()
    return False


def _known_tensor(each: _Anything) -> torch.Tensor:
    if isinstance(each, _Known):
        return each.value
    return torch.tensor(each)


def _fits(each: _Anything, shape: tuple[int, ...]) -> str | None:
    """How `each` takes part in an elementwise step of result `shape`.

    "whole" if it is that shape; "row" if it is a row repeated for every
    row of the result (its shape a tail of the result's, after 1s); None
    if it must be broadcast first.
    """
    mine = _shape_of(each)
    if math.prod(mine) == math.prod(shape):
        return "whole"
    if math.prod(mine) == 1:
        return "row"
    tail = list(mine)
    while tail and tail[0] == 1:
        tail.pop(0)
    if tail and tuple(tail) == shape[len(shape) - len(tail) :]:
        return "row"
    return None


def _broadcast(
    lowering: _Lowering, each: _Anything, shape: tuple[int, ...]
) -> _Value:
    """`each` repeated to `shape`, as PyTorch broadcasts."""
    if isinstance(each, _Value) and each.shape == shape:
        return each
    mine = (1,) * (len(shape) - len(_shape_of(each))) + _shape_of(each)
    strides = _strides(mine)
    return lowering.rearrange(
        each,
        shape,
        0,
        [
            0 if size == 1 and want != 1 else stride
            for size, want, stride in zip(mine, shape, strides, strict=True)
        ],
    )


def _strides(shape: Sequence[int]) -> list[int]:
    """How many numbers apart each dimension's neighbours are, row by row."""
    strides: list[int] = []
    step = 1
    for size in reversed(shape):
        strides.insert(0, step)
        step *= size
    return strides


def _bytes_of(value: torch.Tensor) -> int:
    return value.numel() * _BYTES


def _on_the_card(value: torch.Tensor) -> torch.Tensor:
    """`value` as the card keeps it: 32-bit floats, or 32-bit integers."""
    if value.dtype.is_floating_point:
        return value.detach().to(torch.float32).contiguous()
    return value.detach().to(torch.int32).contiguous()


def _is_a_collective(node: Node) -> bool:
    return node.op == "call_function" and node.target in (
        torch.ops.socpuppet.all_reduce.default,
        torch.ops.socpuppet.all_gather.default,
        torch.ops.socpuppet.send.default,
        torch.ops.socpuppet.receive.default,
    )


def _capacity_for(nodes: Sequence[Node]) -> int:
    """The room a run's collectives take in the window, for any one peer.

    As `sp.Communicator` lays its window out: a send to a peer takes room
    in what this card sends it, a receive from a peer in what it receives
    from it, and an all-reduce or an all-gather both, with every peer.

    💡 An all-gather is given room for as much as it gives, every card's
    tensor: no peer sends more in one, whatever the fabric. Across a
    switch each sends its own tensor alone; on a grid a card sends its
    row's down its column, and a row's are no more than every card's.
    """
    with_every_card = (
        torch.ops.socpuppet.all_reduce.default,
        torch.ops.socpuppet.all_gather.default,
    )
    every = 0
    to: dict[int, int] = {}
    from_: dict[int, int] = {}
    for node in nodes:
        length = _aligned(math.prod(node.meta["val"].shape) * _BYTES)
        if node.target in with_every_card:
            every += length
        elif node.target is torch.ops.socpuppet.send.default:
            to[node.args[1]] = to.get(node.args[1], 0) + length
        else:
            from_[node.args[1]] = from_.get(node.args[1], 0) + length
    return every + max([*to.values(), *from_.values()], default=0)


def _aligned(length: int) -> int:
    """`length` taken up to a whole number of the window's pieces."""
    return -(-length // _ALIGNMENT) * _ALIGNMENT
