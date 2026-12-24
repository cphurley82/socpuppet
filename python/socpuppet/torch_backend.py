"""🧵 A backend for `torch.compile` that runs a PyTorch model on the cards.

🎓 It stands for the compiler and runtime an inference card's vendor puts
under PyTorch: IBM's Spyre, say, whose vLLM plugin compiles a model once,
at warm-up, through a `torch.compile` backend, for fixed shapes, into a
program the card keeps, and then talks to the card once a step. Here the
program is `sp.Program`'s, for socpuppet's accelerator card, and the
backend's work is `socpuppet.lowering`'s:

    model = torch.compile(model, backend=CardBackend(host, card),
                          dynamic=False, fullgraph=True)
    logits = model(tokens)       # the first call compiles, and loads it

The first call hands PyTorch's graph of the model to the backend, which
lowers it to the card's steps, with the model's weights as the program's
constants, and loads it on the card: once. Each call after is one run of
it on the card, through `host` (`socpuppet.user_space.UserSpaceHost`),
with the tokens in and the logits out. ⚠️ The weights are the card's from
then on: change the model's, and compile it again. And the shapes are
fixed: a backend loads one program, and a call with others is refused.

A model split across cards is a model for each card, each of which calls
the collectives (`socpuppet.lowering.all_reduce`, `send` and `receive`)
where its part meets the others', as vLLM's tensor-parallel layers do
(`socpuppet.llama` splits a Llama so). A `CardGroup` compiles each card's,
and runs them together.

⚠️ PyTorch is not one of socpuppet's own dependencies: `uv sync --group
pytorch`, or `pip install torch`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import torch
from torch._decomp import core_aten_decompositions
from torch._functorch.aot_autograd import aot_module_simplified
from torch._subclasses.fake_tensor import unset_fake_temporarily
from torch.fx import GraphModule

from socpuppet.accelerator_host import Card
from socpuppet.accelerator_program import Program
from socpuppet.collectives import Communicator, run_together
from socpuppet.errors import StaleHandle
from socpuppet.lowering import Collectives, Lowered, LoweringError, lower
from socpuppet.user_space import UserSpaceHost

#: What a backend hands torch.compile: the compiled graph's function.
type _Compiled = Callable[..., Any]

_NOTHING_LOADED = (
    "The backend has loaded nothing on its card yet: call the model "
    "torch.compile made with it once first."
)


def capture(
    model: torch.nn.Module,
    *inputs: torch.Tensor,
    collectives: Collectives = None,
    after: Lowered | None = None,
) -> Lowered:
    """🧵 `model`, lowered for `inputs`' shapes, and run nowhere.

    It is what `CardBackend` loads on a card, for a test, or a look at the
    program. `collectives` makes the communicator of a model that calls
    the collectives. With `after`, the model lowered already for other
    shapes, the program has both, this one as another entry
    (`socpuppet.lowering.lower`).
    """
    made: list[Lowered] = []

    def keep(lowered: Lowered) -> _Compiled:
        made.append(lowered)
        return lambda *args: (torch.zeros(lowered.output_shape),)

    compiled = torch.compile(
        model,
        backend=_Backend(keep, collectives, lambda: after),
        dynamic=False,
        fullgraph=True,
    )
    with torch.no_grad():
        try:
            compiled(*inputs)
        except torch._dynamo.exc.BackendCompilerFailed as failed:
            # Dynamo wraps what a backend raises: the lowering's own says
            # what to do.
            if isinstance(failed.inner_exception, LoweringError):
                raise failed.inner_exception from None
            raise
    (lowered,) = made
    return lowered


class CardBackend:
    """🧵 A `torch.compile` backend that runs the model on `card`.

    `host` carries out the card's steps. For a model split across a group
    of cards, `rank` is this card's place in it and `ids` the group's
    accelerator IDs, by rank; `CardGroup` makes them so. For a group that
    is a whole grid, `columns` is how many cards are in a row, and the
    cards add up along each row and then down each column
    (`sp.Communicator`).
    """

    def __init__(
        self,
        host: UserSpaceHost,
        card: Card,
        *,
        rank: int = 0,
        ids: Sequence[int] = (),
        columns: int | None = None,
    ) -> None:
        self._host = host
        self._card = card
        self._rank = rank
        self._ids = tuple(ids)
        self._columns = columns
        self._held_back = False
        #: The program it loaded, and the card's handle for it.
        self.lowered: Lowered | None = None
        self.handle: int | None = None
        #: The input of the last call held back: the program's, in bytes.
        self.held = b""

    def __call__(
        self, graph: GraphModule, example_inputs: list[torch.Tensor]
    ) -> _Compiled:
        """Compile `graph`, as torch.compile asks of a backend."""
        collectives: Collectives = None
        if self._ids:
            rank, ids, columns = self._rank, self._ids, self._columns

            def collectives(program: Program, capacity: int) -> Communicator:
                return Communicator(
                    program,
                    rank=rank,
                    ids=ids,
                    capacity=capacity,
                    columns=columns,
                )

        return _Backend(self._load, collectives, lambda: None)(
            graph, example_inputs
        )

    @contextlib.contextmanager
    def held_back(self) -> Iterator[None]:
        """Within it, a call runs nothing: it keeps the run's input, `held`.

        The first call still compiles and loads the model. 🎓 A group's
        cards must be started together: so each card's model is called
        held back, one by one, and the cards run together after, each on
        the input it kept (`CardGroup`). vLLM warms a model up so too,
        with a run of the shapes it will be given.
        """
        self._held_back = True
        try:
            yield
        finally:
            self._held_back = False

    def loaded(self) -> tuple[int, Lowered]:
        """The card's handle for the program it loaded, and the program."""
        if self.lowered is None or self.handle is None:
            raise RuntimeError(_NOTHING_LOADED)
        return self.handle, self.lowered

    def unload(self) -> None:
        """Have the card forget the program, and give its memory back.

        A card that was reset has forgotten it already.
        """
        if self.handle is not None:
            with contextlib.suppress(StaleHandle):
                self._host.carry_out(self._card.unload(self.handle))
            self.handle = None

    def load_again(self) -> None:
        """Load the program on the card afresh, and run that one from now on.

        For a card that was reset and has forgotten it, or a program that
        was part of an aborted collective, whose words are left half
        counted. A copy the card still has is unloaded first. ⚠️ What the
        program kept from run to run, a key-value cache, say, starts
        again as it was compiled: the card has lost it.
        """
        if self.lowered is None:
            raise RuntimeError(_NOTHING_LOADED)
        self.unload()
        self.handle = self._host.carry_out(
            self._card.load(self.lowered.program.image())
        )

    def _load(self, lowered: Lowered) -> _Compiled:
        if self.lowered is not None:
            raise LoweringError(
                "The model was called with inputs of other shapes than it "
                f"was compiled for ({self.lowered.output_shape} out), and a "
                "backend loads one program on its card: compile it with a "
                "backend for each shape, or pad the inputs to one."
            )
        self.lowered = lowered
        self.handle = self._host.carry_out(
            self._card.load(lowered.program.image())
        )

        def compiled(*args: torch.Tensor) -> tuple[torch.Tensor]:
            given = lowered.input_bytes(
                [args[index] for index in lowered.given]
            )
            if self._held_back:
                self.held = given
                return (torch.zeros(lowered.output_shape),)
            output = self._host.carry_out(
                self._card.run(
                    self.loaded()[0], given, lowered.program.output_length
                )
            )
            return (lowered.output_tensor(output),)

        return compiled


class CardGroup:
    """🧵 A model split across `cards`, a part on each, run together.

    `ids` are the cards' accelerator IDs, by rank, as the fabric manager
    gave them, and `host` carries out their steps. `columns` is for cards
    that are a whole grid, row by row: how many are in a row
    (`GridFabricManager.columns`), so that an all-reduce goes by rows and
    then columns and no card passes anything on.

        group = CardGroup(host, cards, ids)
        group.compile(parts, tokens)      # a part of the model for each card
        outputs = group(tokens)           # each card's answer, by rank
    """

    def __init__(
        self,
        host: UserSpaceHost,
        cards: Sequence[Card],
        ids: Sequence[int],
        *,
        columns: int | None = None,
    ) -> None:
        self._host = host
        self._cards = list(cards)
        self.backends = [
            CardBackend(host, card, rank=rank, ids=ids, columns=columns)
            for rank, card in enumerate(cards)
        ]
        self._compiled: list[Callable[..., Any]] = []

    def compile(
        self, parts: Sequence[torch.nn.Module], *inputs: torch.Tensor
    ) -> None:
        """Compile each card's part of the model for `inputs`, and load it."""
        self._compiled = [
            torch.compile(part, backend=backend, dynamic=False, fullgraph=True)
            for part, backend in zip(parts, self.backends, strict=True)
        ]
        # 💡 The parts are one model's, so their code is the same, and
        # Dynamo keeps what it compiled of one piece of code for 8 models
        # unless it is told: here, one for each card.
        limit = max(torch._dynamo.config.recompile_limit, len(parts))
        with torch._dynamo.config.patch(recompile_limit=limit):
            self._held(*inputs)
        capacities = [lowered.capacity for _, lowered in self._loaded()]
        if len(set(capacities)) > 1:
            self.unload()
            raise LoweringError(
                "The parts pass different amounts between their cards in a "
                f"run ({capacities} bytes with any one peer, by rank), and "
                "every card's window must be cut alike: give every part's "
                "collectives tensors of the same sizes."
            )

    def __call__(self, *inputs: torch.Tensor) -> list[torch.Tensor]:
        """One run of every card's part on `inputs`: each one's answer."""
        if not self._compiled:
            raise RuntimeError(
                "The group has not compiled its parts yet: call its "
                "compile(parts, *inputs) first."
            )
        held = self._held(*inputs)
        loaded = self._loaded()
        outputs = self._host.carry_out(
            run_together(
                self._cards,
                [handle for handle, _ in loaded],
                held,
                [lowered.program.output_length for _, lowered in loaded],
            )
        )
        return [
            lowered.output_tensor(output)
            for (_, lowered), output in zip(loaded, outputs, strict=True)
        ]

    def _held(self, *inputs: torch.Tensor) -> list[bytes]:
        """Each card's input for a run on `inputs`, its part called held back.

        💡 Each part's program takes what its graph takes of the inputs,
        and that is the graph's to say: a pipeline's later stages, say,
        take none of the tokens.
        """
        held = []
        for compiled, backend in zip(
            self._compiled, self.backends, strict=True
        ):
            with torch.no_grad(), backend.held_back():
                compiled(*inputs)
            held.append(backend.held)
        return held

    def _loaded(self) -> list[tuple[int, Lowered]]:
        return [backend.loaded() for backend in self.backends]

    def unload(self) -> None:
        """Have every card forget its part."""
        for backend in self.backends:
            backend.unload()


class _Backend:
    """The backend proper: core ATen by AOT Autograd, then the lowering.

    `then` is handed what the lowering made, and makes the compiled
    graph's function. `after` gives the graph lowered before this one
    into the same program, if there is one.
    """

    def __init__(
        self,
        then: Callable[[Lowered], _Compiled],
        collectives: Collectives,
        after: Callable[[], Lowered | None],
    ) -> None:
        self._then = then
        self._collectives = collectives
        self._after = after

    def __call__(
        self, graph: GraphModule, example_inputs: list[torch.Tensor]
    ) -> _Compiled:
        # Dynamo marks the model's weights, its parameters and buffers, as
        # static inputs: those the program carries.
        weights = [
            getattr(each, "_dynamo_static_input_type", None) is not None
            for each in example_inputs
        ]

        def compile_forward(
            aten_graph: GraphModule, _: list[torch.Tensor]
        ) -> _Compiled:
            # AOT Autograd traces with tensors that have shapes and no
            # numbers; folding needs the weights' numbers.
            with unset_fake_temporarily():
                return self._then(
                    lower(
                        aten_graph,
                        example_inputs,
                        weights=weights,
                        collectives=self._collectives,
                        after=self._after(),
                    )
                )

        return aot_module_simplified(
            graph,
            example_inputs,
            fw_compiler=compile_forward,
            decompositions=core_aten_decompositions(),
            # 💡 A buffer the model writes to stays a write in the graph, a
            # copy_ at its end, which the lowering makes a write to the
            # card's own tensor; without this, AOT Autograd would hand the
            # buffer's new value back to this machine each call.
            keep_inference_input_mutations=True,
        )
