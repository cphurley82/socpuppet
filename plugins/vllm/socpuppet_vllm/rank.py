"""🧵 A rank's part in a step the whole group runs, faults and all.

A step is one run on every card at once, or several, one after another,
and each card's run waits for its peers'. The cards belong to four of
vLLM's workers, processes that cannot reach each other's cards, so no one
of them can do what a runtime that has all four does when one fails
(`socpuppet.collectives`): stop the others', mend, load again, and go on.
A `Rank` is one worker's part in doing it together.

Two things join the ranks. What they know they pool, in step: `everyone`
gives each rank what every rank said (vLLM's group does it, by gloo). And
what they cannot know, that the fabric changed, or that a peer failed while
they still wait for it, they read in the operator's record
(`socpuppet_vllm.fabric`), whose **generation** goes up each time.

A step, then, in each rank, is:

1. **Join** the fabric's newest generation, if it is not the one this rank
   is in: enable the card if it was reset, give it its ID if it lost it and
   the operator has let the card go, say it is well, and wait until the
   operator says the generation is ready. Go on once every rank is in the same
   one.
2. **Load** the program again, if the card has forgotten it, or the run
   before this was stopped halfway, and say so to every rank.
3. **Run** it, once for each of the step's runs the cards do not hold,
   each from the entry of the program it names (`Run`), watching the
   record: a run still going when the generation moves on is aborted,
   since a peer it waits for may never come.
4. **Agree**, after each run. If every rank's run finished, that run is
   done. If one did not, all start again from 1. A rank whose card failed
   told the operator at once, which is what stops the others' runs.

🎓 A program may keep something on its card from run to run: a key-value
cache keeps each token's keys and values, so that a run is of the tokens
that are new and no others (`socpuppet_vllm.step`). A step's runs are
then every run its answer rests on, from the first that left something
the cards still need, and the caller says how many of them the cards
**hold** from its earlier steps.
A program loaded again starts with nothing kept, and every rank's part of
the cache is needed, so once any rank loads, every rank runs them all
again from the first: `ran_again` counts them. 💡 A step that keeps
nothing is one run, and running it again gives what the first would have.

⚠️ The ranks stay in step because each calls `everyone` the same number of
times. So whatever goes wrong in one between two calls is caught, and
pooled at the next: nothing may be raised there. What a rank does on its
own before a run, such as working out what the run is given, goes through
`each` for the same reason, and what every rank must have been told alike
is checked once, with `told_alike`.

A step that is not done in the time it is given, or after `ATTEMPTS`,
is `StepFailed`, in every rank together, and the next step starts at 1.
A try that ended only because the generation moved on is not counted: what went
wrong may be another vLLM's, with a card in common, and nothing of this step's.

The operator waits for the word of the ranks that are in the middle of a step,
and of no others. So a rank has a word in the record from a step's start to its
end: between two it may be a long time until vLLM is asked anything, and
another vLLM may have work for the same cards.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from socpuppet.accelerator_host import status_name
from socpuppet.errors import (
    AcceleratorError,
    CardTooHot,
    CardWasReset,
    FabricNotReady,
    StaleHandle,
    WorkloadCrashed,
)
from socpuppet.ops import Steps
from socpuppet.regs import accelerator_response
from socpuppet_vllm.cards import OpenCard
from socpuppet_vllm.fabric import Standing, Word

if TYPE_CHECKING:
    from socpuppet.torch_backend import CardBackend

#: How many times a step is tried: a fault may come while the one before it
#: is being mended, and a program that fails each time is not a fault. Tries
#: that ended only because the fabric's generation moved on are not among them.
ATTEMPTS = 3
#: How long to wait between two looks at the operator's record, in seconds.
_A_MOMENT = 0.01
#: How long a run is given to end once it is aborted, in seconds: far longer
#: than its card's firmware takes to answer.
_STOPS_WITHIN = 10.0
#: What a fault of the card, or of the fabric, raises from the runtime. The
#: card's driver in Linux says OSError of a card reset as it is asked.
_FAULTS = (
    AcceleratorError,
    CardWasReset,
    FabricNotReady,
    StaleHandle,
    OSError,
)


class StepFailed(RuntimeError):
    """A step was not done, on any rank, and could not be mended in time."""


class _NotTogether(Exception):
    """A part of a step was not done by every rank: it may be tried again.

    `only_moved_on` says that no rank reported a failure of its own: the
    fabric's generation moved on, and ended it on each that did not do it.
    """

    def __init__(self, how: str, *, only_moved_on: bool) -> None:
        super().__init__(how)
        self.only_moved_on = only_moved_on


class _Ended(NamedTuple):
    """How a part of a step that was not done ended, as its rank tells all."""

    words: str
    is_a_fault: bool
    only_moved_on: bool


class Run(NamedTuple):
    """One run of a rank's program: all a card is told to do it."""

    #: Which entry of the program it runs.
    entry: int
    #: What it is given, the entry's input.
    given: bytes
    #: How many bytes the entry's output is.
    output_length: int


class Rank:
    """🧵 One rank of a group, its card and its program, in step with the rest.

    `backend` has the rank's program (`CardBackend`), and `everyone` gives
    back what every rank called it with, by rank: every rank calls it the
    same number of times. `patience` is how many seconds a step is given,
    its mending with it.
    """

    def __init__(
        self,
        opened: OpenCard,
        backend: CardBackend,
        *,
        rank: int,
        everyone: Callable[[Any], list[Any]],
        patience: float,
    ) -> None:
        self._host, self._card, self._record = (
            opened.host,
            opened.card,
            opened.record,
        )
        self._id = opened.ids[rank]
        self._backend = backend
        self._rank = rank
        self._everyone = everyone
        self._patience = patience
        #: The generation of the fabric this rank is in, and the first one
        #: it could run a step in: a later one, once something went wrong.
        self._joined = 0
        self._needs = 1
        #: The last word of something that went wrong, until a generation
        #: after it is joined: the operator may not have heard it.
        self._unheard: Word | None = None
        self._must_load = False
        #: How many runs this rank has done again: runs its card had done
        #: once, and lost what they left when its program, or a peer's, was
        #: loaded again.
        self.ran_again = 0

    def join(self) -> None:
        """Be in the fabric's newest generation, every rank together.

        Raises StepFailed, in every rank, if they are not in time.
        """
        with self._under_way():
            self._join(time.monotonic() + self._patience)

    def told_alike(self, told: Mapping[str, Any]) -> None:
        """Check that every rank was told the same of what shapes a run.

        `told` is what this rank was, by name: the shapes its program is
        compiled for, the size of a block, and whatever else must be one
        thing on every rank for their runs to fit each other. Every rank
        calls it together. Raises RuntimeError, in every rank, with what
        each was told, unless they are the same.
        """
        everyone = self._everyone(dict(told))
        if any(each != everyone[0] for each in everyone):
            raise RuntimeError(
                "vLLM's workers were not told the same of what shapes a "
                "run, so their cards' programs would not fit each other: "
                + "; ".join(
                    f"rank {rank}: {each}" for rank, each in enumerate(everyone)
                )
                + ". Give every worker the same environment and the same "
                "configuration of vLLM's."
            )

    def each[Result](self, part: Callable[[], Result]) -> Result:
        """Do `part`, which runs nothing on a card, as every rank does its own.

        Returns what this rank's returned. Every rank calls it together.
        If any rank's raised, every rank's call raises: this rank's own
        error as it is, and a RuntimeError that says whose it was in the
        others. 💡 So no rank goes on to a run that a peer will not
        start, and waits for it for ever.
        """
        result: Result | None = None
        raised: Exception | None = None
        try:
            result = part()
        except Exception as error:
            raised = error
        ended = self._everyone(None if raised is None else _in_words(raised))
        if raised is not None:
            raise raised
        failed = [
            f"rank {rank}: {words}"
            for rank, words in enumerate(ended)
            if words is not None
        ]
        if failed:
            raise RuntimeError(
                "A step was not made ready on every rank: " + "; ".join(failed)
            )
        return cast("Result", result)

    def run(self, runs: Sequence[Run], held: int) -> list[bytes]:
        """Do each of `runs` of the group's program in turn.

        The cards hold what the first `held` of them left there, fewer
        than there are, and those are not run again; unless any rank's
        program was loaded again since, which loses it, and then every
        rank runs them all from the first. Returns the output of each
        run after the first `held`, in order. Every rank calls it
        together. Raises StepFailed, in every rank, if it could not be
        done.
        """
        with self._under_way():
            return self._do(runs, held)

    def _do(self, runs: Sequence[Run], held: int) -> list[bytes]:
        deadline = time.monotonic() + self._patience
        failures: list[str] = []
        stopped: list[str] = []
        #: How many of the runs have been done once, on any try: one done
        #: after that is done again.
        done = held
        while len(failures) < ATTEMPTS:
            self._look_for_a_reset()
            try:
                self._join(deadline)
                loaded = self._together(self._load_if_it_must)
                # 💡 A try that failed has every rank load again, so only
                # the first try can start past the runs the cards hold.
                first = 0 if any(self._everyone(loaded)) else held
                outputs = []
                for at in range(first, len(runs)):
                    output = self._together(
                        partial(self._run, runs[at], deadline)
                    )
                    self.ran_again += at < done
                    done = max(done, at + 1)
                    if at >= held:
                        outputs.append(output)
                return outputs
            except _NotTogether as failure:
                # 💡 One not counted cannot go on for ever: the next has to
                # join a later generation, which it may not past the deadline.
                tries = stopped if failure.only_moved_on else failures
                tries.append(str(failure))
            except StepFailed as late:
                failures.append(str(late))
                break
        if stopped:
            failures.append(
                f"{len(stopped)} more of its tries ended as the fabric's "
                f"generation moved on, the last so: {stopped[-1]}"
            )
        raise StepFailed(" Then: ".join(failures))

    # ---- Joining a generation.

    def _join(self, deadline: float) -> None:
        while True:
            newest = max(
                self._everyone(max(self._needs, self._standing().generation))
            )
            if newest != self._joined:
                self._enter(newest, deadline)
            joined = self._everyone((self._joined, self._is_past(deadline)))
            if {generation for generation, _ in joined} == {newest}:
                return
            if any(late for _, late in joined):
                raise StepFailed(
                    f"The fabric was not mended within {self._patience} s. "
                    "Is its operator tending it (TheFabric.tended), and is "
                    "every card's link let up? The next request tries again."
                )

    def _enter(self, generation: int, deadline: float) -> None:
        """Be in `generation`, or a later one, if it is ready in time."""
        while (now := self._standing()).generation < generation:
            if self._is_past(deadline):
                return
            time.sleep(_A_MOMENT)
        try:
            self._host.carry_out(
                self._make_the_card_well(gives_its_id=not now.cards_are_kept)
            )
        except Exception as fault:
            self._over(now.generation, _in_words(fault))
            return
        self._say(Word(now.generation))
        entering = now.generation
        while now.generation == entering:
            if now.ready:
                self._joined = entering
                self._unheard = None
                return
            if self._is_past(deadline):
                return
            time.sleep(_A_MOMENT)
            now = self._standing()

    def _make_the_card_well(self, *, gives_its_id: bool) -> Steps[None]:
        """Enable the card if a reset disabled it, and see that it has its ID.

        🎓 The fabric manager gave it, and if it has kept the card it gives it
        again. If it has not, this does (`gives_its_id`): the ID is still the
        one the manager chose, which the record has.
        """
        yield from self._card.recover()
        if not gives_its_id:
            return
        identity = yield from self._card.identify()
        if identity.accelerator_id != self._id:
            yield from self._card.assign_id(self._id)

    # ---- A step.

    def _look_for_a_reset(self) -> None:
        """See whether the card has forgotten the program since it ran."""
        if self._must_load:
            return
        handle, _ = self._backend.loaded()
        try:
            self._host.carry_out(self._card.check(handle))
        except StaleHandle:
            self._must_load = True
            self._over(
                self._joined,
                "the card was reset, and has lost its ID and its program",
            )
        except _FAULTS as fault:
            self._must_load = True
            self._over(self._joined, _in_words(fault))

    def _load_if_it_must(self) -> bool:
        """Load the program again if it must be: whether it was."""
        if not self._must_load:
            return False
        self._backend.load_again()
        self._must_load = False
        return True

    def _run(self, run: Run, deadline: float) -> bytes:
        """One run, stopped if the fabric changes under it, or it is late."""
        handle, _ = self._backend.loaded()
        carry_out = self._host.carry_out
        job = carry_out(
            self._card.execute(
                handle, run.given, run.output_length, entry=run.entry
            )
        )
        stops_by = None
        while not carry_out(self._card.finished(job)):
            if stops_by is None:
                if (
                    self._is_past(deadline)
                    or self._standing().generation != self._joined
                ):
                    carry_out(self._card.abort(job))
                    stops_by = time.monotonic() + _STOPS_WITHIN
            elif self._is_past(stops_by):
                raise TimeoutError(
                    f"The card did not stop its run within {_STOPS_WITHIN} s "
                    "of being told to. Is its firmware running?"
                )
            carry_out(self._card.interrupted())
        return carry_out(self._card.wait(job))

    def _together[Result](self, part: Callable[[], Result]) -> Result:
        """Do `part` as every rank does its own: what this one's returned.

        Raises _NotTogether, in every rank, unless every rank's was done.
        What is no fault of a card's or the fabric's is a mistake in the
        software, which trying again does not mend: it is raised as it is,
        and in the other ranks as a RuntimeError.
        """
        result: Result | None = None
        raised: Exception | None = None
        ending: _Ended | None = None
        try:
            result = part()
        except Exception as error:
            raised = error
            # ⚠️ Before the operator is told: this failure moves the
            # generation on too.
            ending = _Ended(
                _in_words(error),
                is_a_fault=isinstance(error, _FAULTS),
                only_moved_on=self._only_moved_on(error),
            )
            # 💡 Told before the ranks agree: a peer's run may be waiting for
            # this one's, and only the next generation stops it.
            self._over(self._joined, ending.words)
        ended = self._everyone(ending)
        failed = {
            rank: each for rank, each in enumerate(ended) if each is not None
        }
        if not failed:
            return cast("Result", result)
        how = "The step was not done on every card: " + "; ".join(
            f"card {rank}: {each.words}" for rank, each in failed.items()
        )
        if not all(each.is_a_fault for each in failed.values()):
            if raised is not None and not isinstance(raised, _FAULTS):
                raise raised
            raise RuntimeError(how)
        # 🎓 A collective stopped halfway leaves its words half counted, so
        # every rank loads its program again, as NCCL's communicators are
        # made again once one is aborted.
        self._must_load = True
        self._needs = self._joined + 1
        raise _NotTogether(
            how,
            only_moved_on=all(each.only_moved_on for each in failed.values()),
        )

    def _only_moved_on(self, raised: Exception) -> bool:
        """Whether the fabric's next generation is all that `raised` is about.

        It is why `_run` stops a run, and until it is ready the runtime loads
        no program that crosses the link.
        """
        is_stopped = (
            isinstance(raised, AcceleratorError)
            and raised.status == accelerator_response.STATUS_ABORTED
        )
        return (
            is_stopped or isinstance(raised, FabricNotReady)
        ) and self._standing().generation != self._joined

    # ---- The operator's record.

    def _standing(self) -> Standing:
        """How the fabric stands: no generation, while no operator says."""
        try:
            return self._record.standing()
        except OSError:
            return Standing((), generation=0, ready=False)

    @contextlib.contextmanager
    def _under_way(self) -> Iterator[None]:
        """Within it, the operator hears of this rank, and waits for it.

        💡 The operator may have been away as a run failed, and no link says
        that one did: so what went wrong is said again.
        """
        self._say(self._unheard or Word(self._joined))
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                self._record.rest(self._rank)

    def _over(self, generation: int, fault: str) -> None:
        """`fault` ended `generation` here: tell the operator so."""
        self._unheard = Word(generation, fault)
        self._say(self._unheard)
        self._needs = generation + 1

    def _say(self, word: Word) -> None:
        # A word that cannot be written is one the operator never reads, and
        # the step's patience ends the wait for it.
        with contextlib.suppress(OSError):
            self._record.say(self._rank, word)

    def _is_past(self, deadline: float) -> bool:
        return time.monotonic() >= deadline


def _in_words(raised: Exception) -> str:
    """What was raised, in a few words, for the operator and the log."""
    if isinstance(raised, (CardTooHot, WorkloadCrashed)):
        # Their `detail` may be no step, and the runtime says which it is.
        return str(raised)
    if isinstance(raised, AcceleratorError):
        status = status_name(raised.status)
        return f"the card answered {status}, detail {raised.detail}"
    if isinstance(raised, CardWasReset):
        return "the card was reset before its run ended"
    # Some errors say nothing of themselves.
    return str(raised) or repr(raised)
