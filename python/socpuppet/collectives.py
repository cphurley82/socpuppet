"""🧵 Collectives across the scale-up link: what NCCL is to NVIDIA's GPUs.

When a model is split across cards, the cards have to combine their parts
of its work: add up what each worked out (an all-reduce), or hand one
another their results (a send, and a receive). A library of collectives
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
order, as NCCL asks of its ranks, and the host runs the programs together
(`run_together`).

How it works: every program exports the same window (`Program.export`): a
word for each rank of the group, then room for what each rank sends it,
`capacity` bytes from each. A send writes a tensor into the peer's room
for this rank, across the link, then adds one to the peer's word for this
rank; a receive waits for its word from that peer (`Program.wait_for`),
takes the one back, and reads the tensor from its own window. Each call
has room of its own, so nothing is written over before it is read.
"""

from __future__ import annotations

from collections.abc import Sequence

from socpuppet import tensor_operations
from socpuppet.accelerator_host import Card, Job
from socpuppet.accelerator_program import Program, Tensor
from socpuppet.ops import Steps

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
    ⚠️ It exports the program's window, so the program exports nothing
    else.
    """

    def __init__(
        self,
        program: Program,
        *,
        rank: int,
        ids: Sequence[int],
        capacity: int = CAPACITY,
    ) -> None:
        self._program = program
        self.rank = rank
        self._ids = tuple(ids)
        self._capacity = _aligned(capacity)
        self._room_from = _aligned(self.size * _WORD)
        self._window = program.export(
            self._room_from + self.size * self._capacity
        )
        #: How far into its room for this rank each peer's sends have got,
        #: and how far into this rank's room for each peer its receives.
        self._sent = [0] * self.size
        self._received = [0] * self.size
        #: Where each step on a word puts the word's value, which nothing
        #: reads.
        self._seen = program.scratch(_WORD)

    @property
    def size(self) -> int:
        """How many cards the group has."""
        return len(self._ids)

    def send(self, tensor: Tensor, *, peer: int) -> None:
        """Send `tensor` to the card of rank `peer`, which `receive`s it."""
        at = self._room(self._sent, peer, tensor.length)
        self._program.step(
            tensor_operations.COPY,
            [tensor],
            self._program.peer(
                self._ids[peer],
                self._room_from + self.rank * self._capacity + at,
                tensor.length,
            ),
        )
        self._program.atomic_add(
            self._program.peer(self._ids[peer], self.rank * _WORD, _WORD),
            1,
            self._seen,
        )

    def receive(self, length: int, *, peer: int) -> Tensor:
        """The `length` bytes the card of rank `peer` sends, once they come."""
        at = self._room(self._received, peer, length)
        word = self._program.part(self._window, peer * _WORD, _WORD)
        self._program.wait_for(word, at_least=1, seen=self._seen)
        self._program.atomic_add(word, _TAKE_ONE, self._seen)
        return self._program.part(
            self._window, self._room_from + peer * self._capacity + at, length
        )

    def all_reduce(self, tensor: Tensor) -> Tensor:
        """The sum of `tensor` over every card of the group: 32-bit floats.

        Every card adds the parts up in the order of their ranks, so every
        card's sum is the same, to the last bit.

        🎓 Every card sends its whole part to every other, which is the
        fastest way for a small tensor and the costliest of the link for a
        big one: NCCL passes big ones around a ring, or up and down a tree,
        so each card sends about two parts in all, however many cards.
        """
        for peer in range(self.size):
            if peer != self.rank:
                self.send(tensor, peer=peer)
        parts = [
            tensor
            if peer == self.rank
            else self.receive(tensor.length, peer=peer)
            for peer in range(self.size)
        ]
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

    def _room(self, used: list[int], peer: int, length: int) -> int:
        """Where the next `length` bytes between this rank and `peer` go.

        `used` is how far into the room for them the calls have got, which
        this moves on.
        """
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


def run_together(
    cards: Sequence[Card],
    handles: Sequence[int],
    inputs: Sequence[bytes],
    output_lengths: Sequence[int],
) -> Steps[list[bytes]]:
    """🧵 Run a group's programs, one on each card, together.

    `handles` are the programs, `inputs` their inputs and `output_lengths`
    how long each one's output is, in the cards' order. Every run is
    started before any is waited for, since a card's run waits for its
    peers', and each has finished before this returns:
    ⚠️ so the next runs of the group start only once all of these are
    done, which the communicators' rooms rely on. Returns each card's
    output.
    """
    jobs: list[Job] = []
    for card, handle, input_, length in zip(
        cards, handles, inputs, output_lengths, strict=True
    ):
        jobs.append((yield from card.execute(handle, input_, length)))
    outputs = []
    for card, job in zip(cards, jobs, strict=True):
        outputs.append((yield from card.wait(job)))
    return outputs


def _aligned(offset: int) -> int:
    return -(-offset // _ALIGNMENT) * _ALIGNMENT
