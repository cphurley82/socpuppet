"""🧵 Workloads that share cards: what each has there, and how it comes back.

🎓 A server's accelerators seldom do one thing. A model split across several
of them has a neighbour that needs a corner of one, and each belongs to a user
that knows nothing of the other. On cards with several engines
(docs/models/card-engines.md) neither has to wait: each has a data channel of
every card it is on, and its program activated, which sets an engine aside.

`Instances` is a model that fits on one card, whole on each card it is started
on, as a server of small requests has it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from socpuppet import transformer
from socpuppet.accelerator_host import Activation, Card, CardChannel
from socpuppet.accelerator_program import Program
from socpuppet.ops import Steps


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

    def leave(self, card: int) -> Steps[None]:
        """Stop the instance on `card`, whose engine is idle again."""
        yield from self._instances[card].channel.close()
        del self._instances[card]
