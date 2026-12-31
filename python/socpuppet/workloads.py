"""🧵 Workloads that share cards: what each has there, and how it comes back.

🎓 A server's accelerators seldom do one thing. A model split across several
of them has a neighbour that needs a corner of one, and each belongs to a user
that knows nothing of the other. On cards with several engines
(docs/models/card-engines.md) neither has to wait: each has a data channel of
every card it is on, and its program activated, which sets an engine aside.

`Group` is a workload split across the cards, which has them to itself or
shares them. `Instances` is a model that fits on one card, whole on each card
it is started on, as a server of small requests has it.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from typing import NamedTuple

from socpuppet import transformer
from socpuppet.accelerator_host import (
    Activation,
    Card,
    CardChannel,
    CardUser,
    Handle,
)
from socpuppet.accelerator_program import Program
from socpuppet.collectives import (
    activate_together,
    deactivate_together,
    finish_together,
    load_together,
    start_together,
)
from socpuppet.errors import CardWasReset, StaleHandle
from socpuppet.ops import Steps

#: How the host's software says a line: on the scripted host's console, or
#: wherever a host outside the simulation keeps what it said.
type Say = Callable[[str], Steps[None]]


class Group:
    """🧵 The programs of a model that is split across all of `cards`.

    With the cards to itself, a group loads and runs its programs with the
    cards as they are. One that `shares` them has a channel of each, and has
    its programs activated: what `load` gives is then their activations.
    `users` is what to run them with, `run_together` for one.
    """

    def __init__(self, cards: Sequence[Card], *, shares: bool = False) -> None:
        self._cards = cards
        self._shares = shares
        self._channels: dict[int, CardChannel] = {}
        self._loaded: list[Handle] = []
        self._activations: list[Activation] = []

    @property
    def users(self) -> list[CardUser]:
        """Each card, or the group's channel of it, by rank.

        ⚠️ `load` opens the channels, and another where a reset took one: ask
        again after it.
        """
        return [
            self._channels.get(rank, card)
            for rank, card in enumerate(self._cards)
        ]

    def load(self, programs: Sequence[Program]) -> Steps[list[Handle]]:
        """Load a program on each card, and return what to run, by rank.

        ⚠️ If a group that shares its cards is refused an engine (NoEngine), it
        has none, and its programs stay loaded: `unload` them before the next
        try.
        """
        for rank in range(len(self._cards)):
            yield from self._have_a_channel_of(rank)
        self._loaded = []
        self._activations = []
        self._loaded = yield from load_together(
            self.users, [program.image() for program in programs]
        )
        if not self._shares:
            return list(self._loaded)
        self._activations = yield from activate_together(
            self.users, self._loaded
        )
        return [*self._activations]

    def load_one(self, rank: int, program: Program) -> Steps[Handle]:
        """Load the program of one card that was reset, and return what to run.

        The others keep theirs. Raises ValueError if they have none that can
        run, before a `load` or after one that failed: one card's program is
        no use alone.
        """
        if not (self._activations if self._shares else self._loaded):
            raise ValueError(
                "The group has nothing to run on its other cards: it has "
                "loaded none, or was refused an engine for them. unload() what "
                "it may have left, and load() the programs of every card."
            )
        yield from self._have_a_channel_of(rank)
        user = self.users[rank]
        self._loaded[rank] = yield from user.load(program.image())
        if not self._shares:
            return self._loaded[rank]
        self._activations[rank] = yield from user.activate(self._loaded[rank])
        return self._activations[rank]

    def unload(self) -> Steps[None]:
        """Unload its programs, once their runs have ended.

        A card that was reset holds its own no more, and is left alone. After
        a `load` that was refused an engine there are only programs to unload.
        ⚠️ After one that a card would not load a program of, there is nothing
        it knows of: the other cards hold theirs (`load_together`) until the
        group's channels are closed (`leave`), or the cards are reset.
        """
        if self._activations:
            yield from deactivate_together(self.users, self._activations)
        if self._loaded:
            for user, handle in zip(self.users, self._loaded, strict=True):
                with contextlib.suppress(StaleHandle, CardWasReset):
                    yield from user.unload(handle)
        self._loaded = []
        self._activations = []

    def leave(self) -> Steps[None]:
        """Close the channels of a group that shares its cards.

        What it had there goes with them. One that has the cards to itself has
        no channels: `unload` is what it needs.
        """
        for channel in self._channels.values():
            yield from channel.close()
        self._channels.clear()

    def _have_a_channel_of(self, rank: int) -> Steps[None]:
        """Open a channel of a card it shares, if it has none that works.

        🎓 A reset ends every user's channel, and each user opens another.
        """
        if not self._shares:
            return
        if rank in self._channels and not (
            yield from _is_lost(self._channels[rank])
        ):
            return
        self._channels[rank] = yield from self._cards[rank].open_channel()


def answer_around(
    meanwhile: Steps[None],
    users: Sequence[CardUser],
    handles: Sequence[int],
    output_lengths: Sequence[int],
    prompt: Sequence[int],
    count: int,
    *,
    cache: bool = False,
) -> Steps[list[int]]:
    """🧵 `transformer.answer_with`, its first run made to wait for `meanwhile`.

    The steps `meanwhile` are done while a run is under way on every card but
    the first, and the first card's is started after them.

    💡 However a model is split, the others wait for the first card's part,
    or for a card that does, so their runs are sure to be under way until
    then, whatever the cards' clocks do. An engine takes no simulated time but
    to wait, so nothing else would keep them there.
    """
    # With a cache, the run is the prompt's first token's; without, all of
    # the prompt's.
    given = transformer.next_input(prompt[:1] if cache else prompt, cache=cache)
    waiting = yield from start_together(
        users[1:],
        handles[1:],
        [given] * len(output_lengths[1:]),
        output_lengths[1:],
    )
    yield from meanwhile
    first = yield from users[0].execute(handles[0], given, output_lengths[0])
    outputs = yield from finish_together(users, [first, *waiting])
    before = (
        [] if cache else [transformer.next_token(outputs[-1], after=prompt)]
    )
    rest = yield from transformer.answer_with(
        users,
        handles,
        output_lengths,
        [*prompt, *before],
        count - len(before),
        cache=cache,
        cached=1 if cache else 0,
    )
    return [*before, *rest]


class _Instance(NamedTuple):
    channel: CardChannel
    activation: Activation


class Instances:
    """🧵 A model that one card holds whole, on several of `cards`.

    Each instance has a channel of its card, the model's `program` loaded
    there (`socpuppet.transformer`, without a cache), and an engine of the
    card for it alone. A request can go to any of them.
    """

    def __init__(self, cards: Sequence[Card], program: Program) -> None:
        self._cards = cards
        self._program = program
        self._image = program.image()
        self._instances: dict[int, _Instance] = {}

    @property
    def on(self) -> list[int]:
        """The numbers of the cards it has an instance on, as started."""
        return list(self._instances)

    def start(self, card: int) -> Steps[None]:
        """Start an instance on card number `card`, which has none yet.

        ⚠️ Raises NoEngine if the card has no idle engine for it, and then it
        has nothing there: its channel is given back. It does not wait for one.
        """
        channel = yield from self._cards[card].open_channel()
        try:
            handle = yield from channel.load(self._image)
            activation = yield from channel.activate(handle)
        except Exception:
            yield from channel.close()
            raise
        self._instances[card] = _Instance(channel, activation)

    def answer(
        self, card: int, prompt: Sequence[int], count: int
    ) -> Steps[list[int]]:
        """The `count` tokens the instance on `card` answers `prompt` with."""
        channel, activation = self._instances[card]
        try:
            return (
                yield from transformer.answer_with(
                    [channel],
                    [activation],
                    [self._program.output_length],
                    prompt,
                    count,
                )
            )
        except Exception as failure:
            # It ran as a group of one, whose only card is its first.
            failure.add_note(f"It was the instance on card {card}.")
            raise

    def forget_the_lost(self) -> Steps[list[int]]:
        """Forget its instances on cards that were reset, and say which.

        By the cards' numbers. `start` puts one there again, once the card is
        up.
        """
        lost = []
        for card, instance in self._instances.items():
            if (yield from _is_lost(instance.channel)):
                lost.append(card)
        for card in lost:
            del self._instances[card]
        return lost

    def leave(self, card: int) -> Steps[None]:
        """Stop the instance on `card`, whose engine is idle again."""
        yield from self._instances[card].channel.close()
        del self._instances[card]


class OtherUser:
    """🧵 The second user of the cards in a scenario, and what it says of it.

    It has the whole model on each card of `on` (`Instances`), and answers the
    prompt with each. With none in `on`, it is not there, and says nothing.
    `say` says a line.
    """

    def __init__(
        self, cards: Sequence[Card], on: Sequence[int], say: Say
    ) -> None:
        self._on = tuple(on)
        self._say = say
        self._instances = Instances(cards, transformer.Transformer().one_card())

    def start(self) -> Steps[None]:
        """Start its instances."""
        for card in self._on:
            yield from self._instances.start(card)

    def go_on(self) -> Steps[None]:
        """Say which instances a reset took, and answer with the others."""
        for card in (yield from self._instances.forget_the_lost()):
            yield from self._say(
                f"saw card {card}'s other user lose its channel, and its "
                "program and its engine with it"
            )
        yield from self.answer()

    def come_back(self) -> Steps[None]:
        """Start the instances again that a reset took."""
        for card in self._on:
            if card not in self._instances.on:
                yield from self._instances.start(card)
                yield from self._say(
                    f"did start card {card}'s other user again"
                )

    def answer(self) -> Steps[None]:
        """Answer the prompt with each instance there is."""
        for card in self._instances.on:
            tokens = yield from self._instances.answer(
                card,
                transformer.encode(transformer.PROMPT),
                transformer.TOKENS,
            )
            yield from self._say(
                f"beside card {card}'s other user: {transformer.decode(tokens)}"
            )


def _is_lost(channel: CardChannel) -> Steps[bool]:
    """Whether `channel` went with its card, which was reset."""
    try:
        # A plain number says nothing of when it was given, so this looks at
        # the channel alone.
        yield from channel.check(0)
    except CardWasReset:
        return True
    return False
