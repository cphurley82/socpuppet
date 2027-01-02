"""🧵 Collectives across the scale-up link: what NCCL is to NVIDIA's GPUs.

When a model is split across cards, the cards have to combine their parts
of its work: add up what each worked out (an all-reduce), put each one's
share of a result side by side (an all-gather), or hand one another their
results (a send, and a receive). A library of collectives
says how, and the cards carry them out among themselves, across the
scale-up link, with no host in the way. 🎓 NCCL is NVIDIA's, and every
framework that splits a model calls one: PyTorch's `torch.distributed`,
and vLLM through it.

A card's work is a program it keeps (`sp.Program`), so a collective is
steps written into each card's program: a `Communicator` writes them, one
for each card of a group, each told its rank, its place in the group:

    program = sp.Program()
    part = program.input(length)
    communicator = sp.Communicator(program, rank=rank, ids=ids)
    program.output(communicator.all_reduce(part))

`ids` are the group's cards' accelerator IDs, by rank, as the fabric
manager gave them. Every card's program makes the same calls in the same
order, as NCCL asks of its ranks, and the host loads the programs
together (`load_together`) and runs them together (`run_together`).

How it works: every program of a group of two cards or more exports a
window (`Program.export`): a word for each rank that may send to it,
then room for what each of them sends, `capacity` bytes from each. Those
are the ranks of the group, or on a grid the ones of its row and its
column. A send writes a tensor into the peer's room for this rank,
across the link, then adds one to the peer's word for this rank; a
receive waits for its word from that peer (`Program.wait_for`), takes
the one back, and reads the tensor from its own window. Each call has
room of its own, so nothing is written over before it is read.

🎓 Which cards send to which follows the fabric they are on. Through a
blade's switch every card is as near as any other, and an all-reduce is
every card to every other. On a grid (docs/grid.md) a card is joined to
the cards of its row and of its column alone, and a third card would have
to forward the rest: told `columns`, how many cards are in a row, a
communicator adds the parts up along each row and then down each column,
and gathers them the same way, and no send of either needs forwarding.
"""

from __future__ import annotations

import contextlib
import copy
from collections.abc import Sequence

from socpuppet import tensor_operations
from socpuppet.accelerator_host import (
    Activation,
    CardUser,
    FabricsAsked,
    Handle,
    Job,
    status_name,
)
from socpuppet.accelerator_program import Program, Tensor
from socpuppet.errors import (
    AcceleratorError,
    CardTooHot,
    CardWasReset,
    CollectiveError,
    FabricNotReady,
    NoEngine,
    StaleHandle,
    WorkloadCrashed,
)
from socpuppet.grid_routing import GridShape
from socpuppet.ops import Steps

#: How a card's run of a group ended: its output, the AcceleratorError it
#: ended with, or CardWasReset.
type Outcome = bytes | AcceleratorError | CardWasReset

#: How many bytes a peer's word takes in the window.
_WORD = 4
#: Where each piece of the window starts: at a multiple of this, as the
#: program's own tensors do.
_ALIGNMENT = 16
#: How much room each rank has for what one peer sends it in one run, in
#: bytes, unless the communicator is told otherwise.
CAPACITY = 64 * 1024
#: Adding this to a 32-bit word takes one from it: it wraps.
_TAKE_ONE = 0xFFFF_FFFF


class Communicator:
    """🧵 The collectives of one card of a group, written into its program.

    `rank` is the card's place in the group, and `ids` the accelerator IDs
    of the group's cards, by rank. `capacity` is how many bytes one peer
    may send this card in one run of the program, all its sends together.
    Each entry of a program (`sp.Program.entry`) has the whole of it, as a
    run is of one entry.
    `columns` is for a group that is a whole grid, its ranks row by row: how
    many cards are in a row (`GridFabricManager.columns`), the same for every
    card of the group. ⚠️ A card then has room for its neighbours alone, and
    a `send` to another is refused. With None, every card reaches every other
    alike, as through a switch.
    ⚠️ In a group of two or more it exports the program's window, so the
    program exports nothing else. A group of one has nobody to receive from,
    exports nothing, and leaves the card's one window to another program.
    """

    def __init__(
        self,
        program: Program,
        *,
        rank: int,
        ids: Sequence[int],
        capacity: int = CAPACITY,
        columns: int | None = None,
    ) -> None:
        self._program = program
        self.rank = rank
        self._ids = tuple(ids)
        #: The grid the group is: without `columns`, one row of them all.
        self._shape = GridShape(
            self.size, self.size if columns is None else columns
        )
        if self.size % self._shape.columns:
            raise ValueError(
                f"The communicator was given {self.size} cards in rows of "
                f"{columns}, and the last row is not full. Give it the IDs "
                "of the whole grid, row by row, and how many are in a row."
            )
        self._capacity = _aligned(capacity)
        rooms = len(self._with_a_room_at(rank))
        self._room_from = _aligned(rooms * _WORD)
        self._window = (
            program.export(self._room_from + rooms * self._capacity)
            if self.size > 1
            else None
        )
        #: How far into its room for this rank each peer's sends have got,
        #: and how far into this rank's room for each peer its receives.
        self._sent = [0] * self.size
        self._received = [0] * self.size
        #: How many entries the program had when those were counted.
        self._entries = program.entries
        #: Where each step on a word puts the word's value, which nothing
        #: reads.
        self._seen = program.scratch(_WORD)

    @property
    def size(self) -> int:
        """How many cards the group has."""
        return len(self._ids)

    def in_a_copy(self, program: Program) -> Communicator:
        """This communicator, writing to `program`: a copy of its own.

        For another entry of the copy (`sp.Program.copy`), with the same
        window, which the copy has too, and its whole capacity. This one
        still writes to its own program.
        """
        other = copy.copy(self)
        other._program = program
        other._entries = program.entries
        other._sent = [0] * self.size
        other._received = [0] * self.size
        return other

    def send(self, tensor: Tensor, *, peer: int) -> None:
        """Send `tensor` to the card of rank `peer`, which `receive`s it."""
        at = self._room(self._sent, peer, tensor.length)
        mine = self._with_a_room_at(peer).index(self.rank)
        self._program.step(
            tensor_operations.COPY,
            [tensor],
            self._program.peer(
                self._ids[peer],
                self._room_from + mine * self._capacity + at,
                tensor.length,
            ),
        )
        self._program.atomic_add(
            self._program.peer(self._ids[peer], mine * _WORD, _WORD),
            1,
            self._seen,
        )

    def receive(self, length: int, *, peer: int) -> Tensor:
        """The `length` bytes the card of rank `peer` sends, once they come."""
        at = self._room(self._received, peer, length)
        theirs = self._with_a_room_at(self.rank).index(peer)
        assert self._window is not None, "Only a group of one has none."
        word = self._program.part(self._window, theirs * _WORD, _WORD)
        self._program.wait_for(word, at_least=1, seen=self._seen)
        self._program.atomic_add(word, _TAKE_ONE, self._seen)
        return self._program.part(
            self._window,
            self._room_from + theirs * self._capacity + at,
            length,
        )

    def all_reduce(self, tensor: Tensor) -> Tensor:
        """The sum of `tensor` over every card of the group: 32-bit floats.

        Every card adds the same parts up in the same order, so every
        card's sum is the same, to the last bit. That is the order of their
        ranks; or, on a grid, each row's parts in that order, and then the
        rows' sums from the top row down. ⚠️ Floats added in another order
        round differently, so the two orders' last bits may differ.

        🎓 Every card sends its whole part to every other of its row and
        then of its column, which is the fastest way for a small tensor and
        the costliest of the link for a big one: NCCL passes big ones
        around a ring, or up and down a tree, so each card sends about two
        parts in all, however many cards.
        """
        row_sum = self._all_reduce_among(self._shape.row_of(self.rank), tensor)
        return self._all_reduce_among(self._shape.column_of(self.rank), row_sum)

    def _all_reduce_among(self, ranks: Sequence[int], tensor: Tensor) -> Tensor:
        """The sum of `tensor` over `ranks`, this card's among them.

        Each sends its whole part to each other, and adds the parts up in
        the order of `ranks`.
        """
        if len(ranks) == 1:
            return tensor
        parts = self._parts_among(ranks, tensor)
        total = self._program.scratch(tensor.length)
        floats = tensor.length // _WORD
        self._program.step(
            tensor_operations.ADD, parts[:2], total, parameters=(1, floats)
        )
        for part in parts[2:]:
            self._program.step(
                tensor_operations.ADD,
                [total, part],
                total,
                parameters=(1, floats),
            )
        return total

    def all_gather(self, tensor: Tensor) -> Tensor:
        """Every card's `tensor`, one after another in the order of their ranks.

        Every card gives the same number of bytes, and has them all: the
        group's size times as many. 🎓 It is NCCL's `ncclAllGather`, and
        what `torch.distributed.all_gather` gives as a list. A model split
        across cards calls it where each card has worked out a share of a
        result: the logits of its share of the vocabulary, say.

        Through a switch, each card sends its own tensor to every other
        and nothing else. On a grid it sends its own to the cards of its
        row, and then its row's, by then gathered, down its column: every
        tensor reaches every card by one link along a row and one down a
        column, and none is forwarded.
        """
        of_its_row = self._all_gather_among(
            self._shape.row_of(self.rank), tensor
        )
        return self._all_gather_among(
            self._shape.column_of(self.rank), of_its_row
        )

    def _all_gather_among(self, ranks: Sequence[int], tensor: Tensor) -> Tensor:
        """Each of `ranks`' `tensor`, in their order, this card's among them.

        Each sends its own to each other, and puts them side by side.
        """
        if len(ranks) == 1:
            return tensor
        gathered = self._program.scratch(len(ranks) * tensor.length)
        for place, part in enumerate(self._parts_among(ranks, tensor)):
            self._program.step(
                tensor_operations.COPY,
                [part],
                self._program.part(
                    gathered, place * tensor.length, tensor.length
                ),
            )
        return gathered

    def _parts_among(
        self, ranks: Sequence[int], tensor: Tensor
    ) -> list[Tensor]:
        """Each of `ranks`' `tensor`, in their order, this card's among them.

        This card sends its own to each other first, and then receives
        theirs: every card's sends are written before any of its receives.
        """
        for peer in ranks:
            if peer != self.rank:
                self.send(tensor, peer=peer)
        return [
            tensor
            if peer == self.rank
            else self.receive(tensor.length, peer=peer)
            for peer in ranks
        ]

    def _with_a_room_at(self, rank: int) -> list[int]:
        """The ranks that have a word and a room in rank `rank`'s window.

        In their order there: the cards of its row and of its column, which
        without a grid is all of them. ⚠️ It has one for itself too, which
        nothing is sent to.
        """
        return sorted([rank, *self._shape.neighbours(rank)])

    def _room(self, used: list[int], peer: int, length: int) -> int:
        """Where the next `length` bytes between this rank and `peer` go.

        `used` is how far into the room for them the calls have got, which
        this moves on.
        """
        if peer == self.rank:
            raise ValueError(
                f"The communicator of rank {self.rank} was asked to pass "
                f"{length} bytes between it and itself. A card's program has "
                "its own tensors already: name another rank."
            )
        if peer not in range(self.size):
            raise ValueError(
                f"The communicator of rank {self.rank} was asked to pass "
                f"{length} bytes between it and rank {peer}, and its group "
                f"has ranks 0 to {self.size - 1}."
            )
        if peer not in self._with_a_room_at(self.rank):
            raise ValueError(
                f"The communicator of rank {self.rank} was asked to pass "
                f"{length} bytes between it and rank {peer}, which is no "
                f"neighbour of its on a grid of {self._shape.columns} columns. "
                "Pass it by way of a rank that shares a row with one and a "
                "column with the other; or leave out columns=, and the "
                "fabric forwards it."
            )
        if self._program.entries != self._entries:
            # Another entry is another run, and its rooms start empty.
            # 💡 Emptied where they are: `used` is one of the two lists.
            self._entries = self._program.entries
            self._sent[:] = [0] * self.size
            self._received[:] = [0] * self.size
        at = used[peer]
        if at + length > self._capacity:
            raise ValueError(
                f"The communicator of rank {self.rank} was asked to pass "
                f"{length} bytes between it and rank {peer}, after {at}, "
                f"and has a capacity of {self._capacity} for each peer in "
                "a run. Give it more: sp.Communicator(..., capacity=...)."
            )
        used[peer] = at + _aligned(length)
        return at


def load_together(
    cards: Sequence[CardUser], images: Sequence[bytes]
) -> Steps[list[Handle]]:
    """🧵 Load a group's programs, one on each card, side by side.

    `cards` are the cards, or a user's channel of each (`sp.CardChannel`), as
    they are to everything here that takes a group's.
    `images` are the programs, in the cards' order. Every card is sent
    its program before any is waited for, so the cards load at the same
    time: 🎓 a card clears and checks what it is given with its own CPU,
    and a host that waited for each before it sent the next would have
    all but one stand idle. Returns each card's handle, by rank.

    ⚠️ If a card will not load its program, the rest are waited for all
    the same, and then this raises that card's AcceleratorError, the
    first by rank if there are several. The other cards hold their
    programs by then, as the ones before it did when a host loaded them
    one by one. A card whose fabric is not ready for its program is sent
    nothing, nor is any after it: the ones before it are waited for, and
    then this raises its FabricNotReady. Each fabric is asked once, before
    the first card on it is sent anything, and what it says stands for the
    group: ⚠️ a card reset while the programs are being sent is not seen
    here.
    """
    loadings = []
    failures: list[Exception] = []
    fabrics_asked = FabricsAsked()
    try:
        for card, image in zip(cards, images, strict=True):
            loadings.append(
                (yield from card.start_load(image, fabrics_asked=fabrics_asked))
            )
    except FabricNotReady as not_sent:
        failures.append(not_sent)
    handles = []
    for card, loading in zip(cards, loadings, strict=False):
        try:
            handles.append((yield from card.finish_load(loading)))
        except AcceleratorError as refusal:
            failures.append(refusal)
    if failures:
        raise failures[0]
    return handles


def activate_together(
    cards: Sequence[CardUser], handles: Sequence[int]
) -> Steps[list[Activation]]:
    """🧵 Set an engine of each card aside for a group's programs.

    `handles` are the programs, in the cards' order. Returns each one's
    activation, by rank, to be run in the program's place, and given back
    with `deactivate_together`.

    ⚠️ It is all of them or none: a group with an engine of some cards could
    not run, and would keep them from a workload that could. So if one card
    refuses, or was reset, the engines had so far are given back, and this
    raises that card's error: NoEngine, naming the card, if it has no idle
    engine. It does not wait for one. A card that does not take its engine
    back is told of in a note on that error.
    """
    activations: list[Activation] = []
    try:
        for card, handle in zip(cards, handles, strict=True):
            activations.append((yield from card.activate(handle)))
    except Exception as failure:
        rank = len(activations)
        named: Exception = failure
        if isinstance(failure, NoEngine):
            named = no_engine_of(rank, failure)
        else:
            named.add_note(f"It was card {rank} of the group (by rank).")
        try:
            yield from deactivate_together(cards[:rank], activations)
        except Exception as not_given_back:
            named.add_note(
                "The group may still have an engine of a card before it, which "
                f"did not take it back: {not_given_back}"
            )
        if named is failure:
            raise
        raise named from failure
    return activations


def no_engine_of(rank: int, refusal: NoEngine) -> NoEngine:
    """`refusal`, as a group is told of it: which of its cards it was."""
    return NoEngine(
        f"Card {rank} of the group (by rank) has no engine for it, so the "
        f"group cannot run. {refusal}",
        status=refusal.status,
        detail=refusal.detail,
    )


def deactivate_together(
    cards: Sequence[CardUser], activations: Sequence[int]
) -> Steps[None]:
    """🧵 Give the engines back that a group has by `activate_together`.

    The programs stay loaded. A card that was reset since has forgotten the
    activation, and its engine is idle already. A card that refuses does not
    keep the others' engines: its error is raised once all were asked.

    ⚠️ It stops nothing: each card waits for the runs that were sent to its
    activation. So end those first, with `finish_together`, which aborts the
    others' if one card's failed.
    """
    refusals: list[Exception] = []
    for card, activation in zip(cards, activations, strict=True):
        try:
            yield from card.deactivate(activation)
        except (StaleHandle, CardWasReset):
            continue
        except (AcceleratorError, ValueError) as refusal:
            refusals.append(refusal)
    if refusals:
        raise refusals[0]


def run_together(
    cards: Sequence[CardUser],
    handles: Sequence[int],
    inputs: Sequence[bytes],
    output_lengths: Sequence[int],
    *,
    entries: Sequence[int] | None = None,
) -> Steps[list[bytes]]:
    """🧵 Run a group's programs, one on each card, together.

    `handles` are the programs, `inputs` their inputs and `output_lengths`
    how long each one's output is, in the cards' order, and `entries`
    which of its entries each program is run from: its first, if none are
    given. ⚠️ What one card's entry sends, another's must receive: the
    entries are the same piece of the model on every card, whatever
    number each program knows its own by. It is
    `start_together` and then `finish_together`: ⚠️ so the next runs of
    the group start only once all of these are done, which the
    communicators' rooms rely on. Returns each card's output.
    """
    jobs = yield from start_together(
        cards, handles, inputs, output_lengths, entries=entries
    )
    return (yield from finish_together(cards, jobs))


def start_together(
    cards: Sequence[CardUser],
    handles: Sequence[int],
    inputs: Sequence[bytes],
    output_lengths: Sequence[int],
    *,
    entries: Sequence[int] | None = None,
) -> Steps[list[Job]]:
    """🧵 Start a group's runs, one on each card, and return the jobs.

    Each program is run from its entry of `entries`, in the cards' order:
    its first, if none are given.
    Every run is started before any is waited for, since a card's run
    waits for its peers'. ⚠️ If a card has been reset since its handle was
    given, none is started: a run whose peer will never come would wait
    for ever. It raises StaleHandle, naming every such card, of a user's
    channels too, which went with the card: that user opens another there.
    """
    stale = []
    for rank, (card, handle) in enumerate(zip(cards, handles, strict=True)):
        try:
            yield from card.check(handle)
        except (StaleHandle, CardWasReset):
            stale.append(rank)
    if stale:
        named = ", ".join(f"card {rank}" for rank in stale)
        raise StaleHandle(
            f"The group's runs were not started: {named} (by rank) was "
            "reset after its program was loaded, and holds it no more. Load "
            "its program again, on a new channel if it was on one, and start "
            "the group with the new handle."
        )
    jobs: list[Job] = []
    for card, handle, input_, length, entry in zip(
        cards,
        handles,
        inputs,
        output_lengths,
        entries or [0] * len(cards),
        strict=True,
    ):
        jobs.append(
            (yield from card.execute(handle, input_, length, entry=entry))
        )
    return jobs


def finish_together(
    cards: Sequence[CardUser], jobs: Sequence[Job]
) -> Steps[list[bytes]]:
    """🧵 Wait for a group's runs, and return each card's output, by rank.

    ⚠️ If a card's run fails, or its card is reset under it, the others
    are aborted (`Card.abort`), since they may be waiting for it, and this
    raises CollectiveError once every card has stopped, with how each
    one's run ended. 🎓 As NCCL's communicator is aborted when one of its
    ranks fails.
    """
    outcomes: dict[int, Outcome] = {}
    going = set(range(len(cards)))
    failed = False
    while going:
        progressed = False
        for rank in sorted(going):
            card, job = cards[rank], jobs[rank]
            if not (yield from card.finished(job)):
                continue
            going.discard(rank)
            progressed = True
            try:
                outcomes[rank] = yield from card.wait(job)
            except (AcceleratorError, CardWasReset) as failure:
                outcomes[rank] = failure
                if not failed:
                    failed = True
                    for other in going:
                        # A user's channel that was lost to a reset has no
                        # run to abort: its outcome says so.
                        with contextlib.suppress(CardWasReset):
                            yield from cards[other].abort(jobs[other])
        if going and not progressed:
            # Any card's interrupt wakes the host, and so does a while.
            yield from cards[min(going)].interrupted()
    by_rank = [outcomes[rank] for rank in range(len(cards))]
    if failed:
        raise CollectiveError(
            "The group's runs did not all finish, and the rest were "
            "aborted: "
            + "; ".join(
                f"card {rank}'s run {how_it_ended(outcome)}"
                for rank, outcome in enumerate(by_rank)
            )
            + ". Each card's is in this error's `outcomes`.",
            outcomes=by_rank,
        )
    return [outcome for outcome in by_rank if isinstance(outcome, bytes)]


def how_it_ended(outcome: Outcome) -> str:
    """How a card's run ended, in a few words.

    That is "finished", "ended ABORTED at step 3", "was lost to a reset of
    its card", or "was lost as its card died" and what the card died of. Of a
    crash there may be no step to say, and a card that is too hot may have
    refused the run.
    """
    if isinstance(outcome, CardTooHot) and outcome.was_refused:
        return "was refused, its card being too hot"
    if isinstance(outcome, WorkloadCrashed) and outcome.step is None:
        return (
            "was refused, for a crash before it"
            if outcome.was_refused
            else "ended CRASHED, at a step its engine could not say"
        )
    if isinstance(outcome, AcceleratorError):
        return f"ended {status_name(outcome.status)} at step {outcome.detail}"
    if isinstance(outcome, CardWasReset) and outcome.death is not None:
        return f"was lost as its card died ({outcome.death})"
    if isinstance(outcome, CardWasReset):
        return "was lost to a reset of its card"
    return "finished"


def _aligned(offset: int) -> int:
    return -(-offset // _ALIGNMENT) * _ALIGNMENT
