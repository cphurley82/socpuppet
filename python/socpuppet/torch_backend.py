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
then on: change the model's, and compile it again. And each program's
shapes are fixed: a call with others compiles the model for them too, as
another **entry** of the one program (`sp.Program.entry`), which shares
the weights and what the model keeps, and loads the program again with
it. ⚠️ What the program kept on the card starts again at each load, so
call the model with every shape it will be given before the runs that
matter: a warm-up, as vLLM's is.

A model split across cards is a model for each card, each of which calls
the collectives (`socpuppet.lowering.all_reduce`, `all_gather`, `send` and
`receive`) where its part meets the others', as vLLM's tensor-parallel
layers do (`socpuppet.llama` splits a Llama so). A `CardGroup` compiles
each card's, and runs them together.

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

from socpuppet.accelerator_host import Activation, CardUser, Handle
from socpuppet.accelerator_program import Program
from socpuppet.collectives import (
    Communicator,
    no_engine_of,
    run_together,
)
from socpuppet.errors import (
    AcceleratorError,
    CardMemoryError,
    CardTooHot,
    CardWasReset,
    CollectiveError,
    NoEngine,
    StaleHandle,
    WorkloadCrashed,
)
from socpuppet.lowering import Collectives, Lowered, LoweringError, lower
from socpuppet.user_space import UserSpaceHost

#: What a backend hands torch.compile: the compiled graph's function.
type _Compiled = Callable[..., Any]

_NOTHING_LOADED = (
    "The backend has loaded nothing on its card yet: call the model "
    "torch.compile made with it once first."
)
_UNLOADED = (
    "The backend's program was unloaded, and the backend is sealed: a call "
    "does not load it again by itself, since what the program kept on the "
    "card is lost. Call the backend's load_again() if it can start afresh."
)
_CUT_SHORT = (
    "A run of the backend's program was cut short, as its card or another of "
    "its group's failed, and the backend is sealed: a call does not "
    "load the program again by itself, since what it kept on the card, such "
    "as a key-value cache, is lost. Call load_again() on the backend, or on "
    "each of a group's `backends`, and start afresh: a cache from position 0."
)
_SEALED = (
    "torch.compile asked the cards' backend to compile the model again, and "
    "the backend is sealed: that would load the card's program again, and "
    "lose what it kept there. The model was called with shapes it was not "
    "compiled for, or something torch.compile assumed of it has changed "
    "since (an attribute of the model, say). Call it with every shape "
    "before sealing the backend, and change nothing of the model after."
)


@contextlib.contextmanager
def keeping_as_many_shapes_as(count: int) -> Iterator[None]:
    """Within it, torch.compile compiles one model for `count` sets of shapes.

    🎓 Dynamo keeps what it compiled of one piece of code for 8 sets of
    shapes (its `recompile_limit`), and with `fullgraph=True` fails at
    the next. This raises that to `count` while it lasts, if it is more.
    """
    limit = max(torch._dynamo.config.recompile_limit, count)
    with torch._dynamo.config.patch(recompile_limit=limit):
        yield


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

    Each set of shapes the model is called with is an entry of the one
    program, and a card keeps 16. ⚠️ Each is also a load of the program,
    which starts what it kept on the card afresh: `seal` once every shape
    is compiled, and a later one is refused. ⚠️ Dynamo stops at 8 of one
    model unless it is told to keep more (`keeping_as_many_shapes_as`);
    `CardGroup` tells it.

    With `activates`, the program is activated as it is loaded, which sets
    an engine of the card's aside for it, on a card that others use too
    (docs/models/card-engines.md): `card` is then most likely a channel of
    the card (`sp.Card.open_channel`). `unload` gives the engine back. If the
    card has none idle, compiling the model fails with NoEngine, and leaves
    nothing of it on the card: 🎓 torch.compile wraps what a backend raises,
    in a BackendCompilerFailed whose `inner_exception` it is. Nothing waits
    for one: call the model again when there may be. ⚠️ A load of the program
    again, for a new set of shapes, say, gives the engine back and asks for
    one, and another user may have it by then: one more reason to call the
    model with every shape first.

    If a run is cut short half way, by a crash of its engine (WorkloadCrashed),
    an error of the card's memory (CardMemoryError) or the card's heat
    (CardTooHot), the next call loads the program again before it runs it,
    unless the backend is sealed.
    """

    def __init__(
        self,
        host: UserSpaceHost,
        card: CardUser,
        *,
        rank: int = 0,
        ids: Sequence[int] = (),
        columns: int | None = None,
        activates: bool = False,
    ) -> None:
        self._host = host
        self._card = card
        self._rank = rank
        self._ids = tuple(ids)
        self._columns = columns
        self._activates = activates
        self._held_back = False
        self._sealed = False
        #: Each graph it lowered, one for each set of shapes the model was
        #: called with, in order: the entries of its program.
        self.entries: list[Lowered] = []
        #: The card's handle for the program, and the program's activation if
        #: it has an engine of its own.
        self._program: Handle | None = None
        self._activation: Activation | None = None
        #: Whether a run of it was cut short, and left its memory as it was
        #: at that moment: it is not to be run again as it is.
        self._cut_short = False
        #: The input of the last call held back: the program's, in bytes;
        #: and which entry that call was of.
        self.held = b""
        self.held_entry: Lowered | None = None

    @property
    def lowered(self) -> Lowered | None:
        """The last graph it lowered, whose program has every entry.

        That program is the one on the card.
        """
        return self.entries[-1] if self.entries else None

    @property
    def handle(self) -> Handle | None:
        """What a run names, if the card has the program.

        The program's activation, or the card's handle for it if it has none.
        """
        if self._activation is not None:
            return self._activation
        return self._program

    def __call__(
        self, graph: GraphModule, example_inputs: list[torch.Tensor]
    ) -> _Compiled:
        """Compile `graph`, as torch.compile asks of a backend.

        Raises RuntimeError if the backend is sealed.
        """
        if self._sealed:
            raise RuntimeError(_SEALED)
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

        return _Backend(self._load, collectives, lambda: self.lowered)(
            graph, example_inputs
        )

    @contextlib.contextmanager
    def held_back(self) -> Iterator[None]:
        """Within it, a call runs nothing: it keeps the run's input, `held`.

        A call with shapes that are new to it still compiles the model
        for them, and loads it. 🎓 A group's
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

    def seal(self) -> None:
        """Compile nothing more: from now on, being asked to is an error.

        🎓 torch.compile compiles a model again whenever a call does not
        fit what it compiled: other shapes, or anything else it assumed
        of the model then (PyTorch calls them guards), an attribute that
        has changed, say. Each time is another entry, and the program is
        loaded again, so what it kept on the card is lost, with nothing
        to say so. A caller whose program keeps something it cannot lose
        calls the model with every shape first, and then seals.
        """
        self._sealed = True

    def loaded(self) -> tuple[Handle, Lowered]:
        """What a run of the program it loaded names, and the program.

        That is the card's handle for it, or its activation. The program is
        `lowered`'s: the last graph's, with every entry.
        """
        if self.lowered is None or self.handle is None:
            raise RuntimeError(_NOTHING_LOADED)
        return self.handle, self.lowered

    def unload(self) -> None:
        """Have the card forget the program, and give its memory back.

        And its engine, if it has one of its own. A card that was reset has
        forgotten it already. A call that runs the model loads it again,
        unless the backend is sealed.
        """
        if self._program is None:
            return
        with contextlib.suppress(StaleHandle, CardWasReset):
            if self._activation is not None:
                self._host.carry_out(self._card.deactivate(self._activation))
                self._activation = None
            self._host.carry_out(self._card.unload(self._program))
        self._program = self._activation = None

    def note_cut_short(self) -> None:
        """Take note that a run of the program was, half way through its work.

        Its own engine crashed, say, or another card's of its group failed.
        The next call loads the program again before it runs it.
        """
        self._cut_short = True

    def make_ready(self) -> None:
        """Load the program again, if it has to be before it is run.

        That is if it was unloaded, or if a run of it was cut short. Raises
        RuntimeError if the backend is sealed: whoever sealed it is to know
        that what the program kept is lost.
        """
        if self.handle is not None and not self._cut_short:
            return
        if self._sealed:
            raise RuntimeError(_CUT_SHORT if self._cut_short else _UNLOADED)
        self.load_again()

    def load_again(self) -> None:
        """Load the program on the card afresh, and run that one from now on.

        For a card that was reset and has forgotten it, or a program that
        was part of an aborted collective, whose words are left half
        counted. A copy the card still has is unloaded first. ⚠️ What the
        program kept from run to run, a key-value cache, say, starts
        again as it was compiled: the card has lost it.

        One that `activates` activates it again too. If it is refused an
        engine (NoEngine), it leaves nothing on the card.
        """
        if self.lowered is None:
            raise RuntimeError(_NOTHING_LOADED)
        self.unload()
        self._program = self._host.carry_out(
            self._card.load(self.lowered.program.image())
        )
        self._cut_short = False
        if not self._activates:
            return
        try:
            self._activation = self._host.carry_out(
                self._card.activate(self._program)
            )
        except Exception:
            self.unload()
            raise

    def _load(self, lowered: Lowered) -> _Compiled:
        """Load the program that has `lowered` as its newest entry.

        In place of the one the card has, if it has one: so what that one
        kept is gone. If the card will not load it, the one it had is
        loaded again, and the backend is as it was but for that: unless
        another user has its engine by now, and then a later call loads it.
        """
        self.entries.append(lowered)
        try:
            self.load_again()
        except Exception:
            self.entries.pop()
            if self.entries:
                with contextlib.suppress(NoEngine):
                    self.load_again()
            raise

        def compiled(*args: torch.Tensor) -> tuple[torch.Tensor]:
            given = lowered.input_bytes(
                [args[index] for index in lowered.given]
            )
            if self._held_back:
                # 💡 Loaded or not: vLLM's ranks load in step with each other,
                # and not in a call like this.
                self.held, self.held_entry = given, lowered
                return (torch.zeros(lowered.output_shape),)
            self.make_ready()
            try:
                output = self._host.carry_out(
                    self._card.run(
                        self.loaded()[0],
                        given,
                        lowered.output_length,
                        entry=lowered.entry,
                    )
                )
            except (WorkloadCrashed, CardMemoryError):
                self.note_cut_short()
                raise
            except CardTooHot as hot:
                if not hot.was_refused:
                    self.note_cut_short()
                raise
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

    A call with inputs of other shapes compiles every part for them too,
    as another entry of each card's program (`CardBackend`), and runs the
    cards' entries for them together. ⚠️ The programs are loaded again
    with it, so what they kept starts again: call the group with every
    shape first. A call whose shapes are refused raises, and the shapes from
    before still run; but some of the cards may have loaded again by then
    and others not, so if the parts keep anything, have every one of
    `backends` `load_again` before the next run.

    With `activates`, each card's program is activated as it is loaded
    (`CardBackend`), and `cards` are most likely a user's channels of them.
    The group has an engine of every card or of none: if one card has none
    idle it gives the others' back, unloads every part, and raises NoEngine,
    which names the card. When there may be one, `compile` the parts again,
    or call the group if they were compiled.

    ⚠️ If one card's run fails, its engine having crashed, say, or the card
    being too hot, the call raises CollectiveError, which says which card and
    why. The others were adding up with it, and have counted parts that never
    came: so the next call loads every card's program again before it runs
    them, and what they kept starts again. If the `backends` are sealed it
    raises RuntimeError instead, until each has been told to `load_again`.
    """

    def __init__(
        self,
        host: UserSpaceHost,
        cards: Sequence[CardUser],
        ids: Sequence[int],
        *,
        columns: int | None = None,
        activates: bool = False,
    ) -> None:
        self._host = host
        self._cards = list(cards)
        self.backends = [
            CardBackend(
                host,
                card,
                rank=rank,
                ids=ids,
                columns=columns,
                activates=activates,
            )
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
        try:
            self._held(*inputs)
        except Exception:
            self.unload()
            raise

    def __call__(self, *inputs: torch.Tensor) -> list[torch.Tensor]:
        """One run of every card's part on `inputs`: each one's answer."""
        if not self._compiled:
            raise RuntimeError(
                "The group has not compiled its parts yet: call its "
                "compile(parts, *inputs) first."
            )
        held = self._held(*inputs)
        entries = self._held_entries()
        try:
            outputs = self._host.carry_out(
                run_together(
                    self._cards,
                    [handle for handle, _ in self._loaded()],
                    held,
                    [lowered.output_length for lowered in entries],
                    entries=[lowered.entry for lowered in entries],
                )
            )
        except CollectiveError:
            for backend in self.backends:
                backend.note_cut_short()
            raise
        return [
            lowered.output_tensor(output)
            for lowered, output in zip(entries, outputs, strict=True)
        ]

    def _held(self, *inputs: torch.Tensor) -> list[bytes]:
        """Each card's input for a run on `inputs`, its part called held back.

        💡 Each part's program takes what its graph takes of the inputs,
        and that is the graph's to say: a pipeline's later stages, say,
        take none of the tokens.

        Inputs of shapes that are new to the parts are compiled, each
        part's as another entry of its card's program, and loaded.
        """
        held = []
        # 💡 The parts are one model's, so their code is the same, and
        # Dynamo counts them as one: each card's, for each set of shapes.
        compiled_so_far = sum(len(each.entries) for each in self.backends)
        with keeping_as_many_shapes_as(compiled_so_far + len(self.backends)):
            for rank, (compiled, backend) in enumerate(
                zip(self._compiled, self.backends, strict=True)
            ):
                try:
                    with torch.no_grad(), backend.held_back():
                        compiled(*inputs)
                    backend.make_ready()
                except (
                    NoEngine,
                    torch._dynamo.exc.BackendCompilerFailed,
                ) as failure:
                    refusal = getattr(failure, "inner_exception", failure)
                    if not isinstance(refusal, NoEngine):
                        raise
                    self.unload()
                    raise no_engine_of(rank, refusal) from refusal
                except CardWasReset as lost:
                    # A user of its channel has to open another there.
                    lost.add_note(f"It is card {rank} of the group, by rank.")
                    raise
                held.append(backend.held)
        capacities = [lowered.capacity for lowered in self._held_entries()]
        if len(set(capacities)) > 1:
            raise LoweringError(
                "The parts pass different amounts between their cards in a "
                f"run ({capacities} bytes with any one peer, by rank), and "
                "every card's window must be cut alike: give every part's "
                "collectives tensors of the same sizes."
            )
        return held

    def _held_entries(self) -> list[Lowered]:
        """Which entry of its program each card's last call was of."""
        entries = [backend.held_entry for backend in self.backends]
        assert all(each is not None for each in entries)
        return [each for each in entries if each is not None]

    def _loaded(self) -> list[tuple[int, Lowered]]:
        return [backend.loaded() for backend in self.backends]

    def unload(self) -> None:
        """Have every card forget its part, and give its engine back.

        A card that refuses does not keep the others from it: its error is
        raised once all were asked.
        """
        refusals: list[Exception] = []
        for backend in self.backends:
            try:
                backend.unload()
            except (AcceleratorError, ValueError) as refusal:
                refusals.append(refusal)
        if refusals:
            raise refusals[0]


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
