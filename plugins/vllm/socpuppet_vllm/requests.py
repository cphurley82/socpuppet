"""🧵 The requests a worker serves, step by step, and the runs it keeps.

vLLM's scheduler hands a worker a step at a time: which requests are new,
which ended, and how many tokens of each to run
(`socpuppet_vllm.scheduled`). `Requests` keeps what a worker has to
remember from one step to the next:

- **Each request's tokens, its blocks and how far the cards have run it**,
  from which a step is what it asks of each request
  (`socpuppet_vllm.step.Asked`).
- **The runs the cards hold**: every run whose keys and values a request
  still served may read. After a fault that loads a card's program again
  the pools are empty, and the ranks do the held runs again, in their
  order (`socpuppet_vllm.rank`).

💡 **A run is let go once no request of its step is served**, so what is
kept is bounded by the requests in flight. Doing the rest again, in the
order they were first done in, leaves every row a served request reads as
that request wrote it:

- **A request reads its own rows alone.** vLLM gives a block to one
  request at a time, and a request reads the rows of its blocks up to its
  own position, each of which it wrote itself, in a run of a step it was
  in. Those runs are all held while it is served.
- **Letting a run go takes writes away, and never reorders them.** A
  block's earlier owner wrote it before its next owner's first run, so
  with or without the earlier owner's runs, the last write of a row a
  served request reads is its own.
- **A slot does not depend on another request's.** A held run may have
  slots of a request that ended, whose earlier runs are gone: done again,
  those slots read rows nobody put back, and work out numbers nobody
  wants. Each slot reads its own request's rows alone, so the other slots
  of the run are as they were; the ranks drop a held run's output; and
  the rows such a slot writes are of blocks the ended request had, which
  a later owner writes before it reads them, in a later run.
- **A request vLLM stops for want of blocks** stays served until it comes
  again or ends, so its runs stay held, though the blocks are another's
  by then: that owner's writes come later in the order.

⚠️ All of it rests on no request starting from blocks another filled,
which `socpuppet_vllm.scheduled` refuses.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence

from socpuppet_vllm.scheduled import Scheduled
from socpuppet_vllm.step import Asked


@dataclasses.dataclass
class _Served:
    """A request being served."""

    #: Its tokens so far: its prompt, and what it was answered.
    tokens: list[int]
    #: Its blocks of the pool, in the order of its positions.
    blocks: list[int]
    #: How many of its tokens the cards have run.
    done: int = 0


class Requests[Run]:
    """The requests a worker serves, and the runs the cards hold for them.

    For each step: `step` with what the scheduler handed out, which gives
    what the step asks of each request; then, once the cards have done
    the step's runs, `answered` with those runs and the tokens. A step
    the cards could not do is left at that: vLLM's scheduler ends its
    requests, and says so in a later step.
    """

    def __init__(self) -> None:
        self._served: dict[str, _Served] = {}
        #: The runs the cards hold, in the order they were done in, each
        #: with the requests of its step.
        self._held: list[tuple[Run, frozenset[str]]] = []
        #: How many tokens of each request the step in hand runs.
        self._counts: dict[str, int] = {}
        #: How many times a request was started over: handed out as new
        #: while it was served.
        self.started_over = 0

    def step(self, handed: Scheduled) -> list[Asked]:
        """Take the step `handed` out, and say what it asks of each request.

        In the scheduler's order, which `names` gives. A new request under
        a name already served is that request from its first token again,
        in other blocks: vLLM had stopped it for want of blocks.
        """
        for name in handed.finished:
            # 💡 A request that ended before any step ran it is not here.
            self._served.pop(name, None)
        for new in handed.new:
            self.started_over += new.name in self._served
            self._served[new.name] = _Served(list(new.tokens), list(new.blocks))
        for name, more in handed.more_blocks.items():
            self._served[name].blocks.extend(more)
        self._held = [
            (run, requests)
            for run, requests in self._held
            if not requests.isdisjoint(self._served)
        ]
        self._counts = dict(handed.counts)
        return [
            Asked(
                list(self._served[name].tokens),
                self._served[name].done,
                count,
                list(self._served[name].blocks),
            )
            for name, count in self._counts.items()
        ]

    @property
    def names(self) -> list[str]:
        """The requests of the step in hand, in the scheduler's order."""
        return list(self._counts)

    @property
    def held(self) -> list[Run]:
        """The runs the cards hold, in the order they were done in."""
        return [run for run, _ in self._held]

    def answered(
        self, runs: Sequence[Run], answers: Mapping[int, int]
    ) -> list[list[int]]:
        """Take it that the cards did the step in hand, in `runs`.

        `answers` is the next token of each request the step answered, by
        its number in the step. The runs are held from now on, and each
        request is as far as the step ran it. Returns each request's new
        tokens, in the step's order: one, or none for a request whose
        prompt is not all run yet.
        """
        requests = frozenset(self._counts)
        self._held.extend((run, requests) for run in runs)
        sampled = []
        for which, (name, count) in enumerate(self._counts.items()):
            served = self._served[name]
            served.done += count
            sampled.append([answers[which]] if which in answers else [])
            served.tokens.extend(sampled[-1])
        return sampled
