"""🧵 What goes wrong on the blade, and how its host's software mends it.

Five scenarios (`SCENARIOS`, docs/blade.md#when-things-go-wrong): in each,
something goes wrong with four cards on a scale-up link, and the host's
software, the runtime (`socpuppet.accelerator_host.Card`) and the fabric
manager, mends it until the cards answer the prompt of the small
transformer (`socpuppet.transformer`) again.

With a key-value cache on the cards (`cache`), a fault comes part way
through a request, after `BEFORE_THE_FAULT` of its tokens, and what was
lost with it is the cards' caches: so the host runs the tokens so far
through the cards again before it goes on (`take_up_again`).

In some (`SHARED_SCENARIOS`) the cards may have a second user, whose model is
whole on each card it is on (`beside`): what goes wrong with the first's job is
nothing to it.

`play` is the host's steps in a scenario, and `Faults` is what goes wrong,
done by the host as a person at its console would do it. The steps are the
same on every host, which only carries them out: the blade's scripted host
in the simulation (`socpuppet.boards.blade`), and, outside it, a
`socpuppet.user_space.UserSpaceHost`. 💡 So nothing here imports the
simulator, which a program outside it need not have.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from socpuppet import transformer
from socpuppet.accelerator_host import (
    Card,
    CardUser,
    Handle,
    reset_through_its_register,
)
from socpuppet.accelerator_program import Program
from socpuppet.collectives import (
    Communicator,
    finish_together,
    how_it_ended,
    run_together,
    start_together,
)
from socpuppet.errors import CardWasReset, CollectiveError, StaleHandle
from socpuppet.fabric_manager import (
    LOOKS,
    FabricManager,
    FabricRegisters,
    IdGiven,
    hold_port_down,
    let_port_up,
)
from socpuppet.ops import Steps
from socpuppet.transformer import PROMPT, TOKENS, Split, programs
from socpuppet.workloads import Group, OtherUser, Say

#: What can go wrong on the blade, each a scenario of its own
#: (docs/blade.md#when-things-go-wrong).
type Scenario = Literal[
    "link down",
    "card reset",
    "card reset mid-job",
    "route to nobody",
    "late card",
]
SCENARIOS: tuple[Scenario, ...] = (
    "link down",
    "card reset",
    "card reset mid-job",
    "route to nobody",
    "late card",
)
#: The ones that a second user of the cards can be there for.
SHARED_SCENARIOS: tuple[Scenario, ...] = (
    "link down",
    "card reset",
    "card reset mid-job",
)
#: The card each scenario goes wrong on, and the switch's port it is on.
UNLUCKY = 2
LATE = 3
#: An accelerator ID no route leads to.
NOBODY = 0x3FF
#: With a cache on the cards, how many tokens of the answer the cards have
#: given when the fault comes.
BEFORE_THE_FAULT = TOKENS // 2


class Faults:
    """🧵 What goes wrong in a scenario, done to the blade by its host.

    As a person at the host's console would do it: a card reset through its
    own register, behind its runtime's back, and a port of the switch's
    held down through the switch's register, behind the fabric manager's,
    which takes it for a fault, as it would a cable pulled out. `cards` is
    where the host placed each card's registers, by number, and `switch`
    the driver of the switch's management function.
    """

    def __init__(self, cards: Sequence[int], switch: FabricRegisters) -> None:
        self._cards = tuple(cards)
        self._switch = switch

    def reset_card(self, number: int) -> Steps[None]:
        """Reset card `number` through its register."""
        yield from reset_through_its_register(self._cards[number])

    def hold_down(self, port: int) -> Steps[None]:
        """Have the switch hold `port`'s link down."""
        yield from hold_port_down(self._switch, port)

    def let_up(self, port: int) -> Steps[None]:
        """Have the switch let `port`'s link up again."""
        yield from let_port_up(self._switch, port)


def play(
    scenario: Scenario,
    cards: Sequence[Card],
    fabric: FabricManager,
    faults: Faults,
    *,
    ids: Sequence[int],
    split: Split,
    say: Say,
    cache: bool = False,
    beside: Sequence[int] = (),
) -> Steps[None]:
    """🧵 The host's steps in `scenario`, on any host that carries them out.

    The four cards are enabled, and `fabric` is their manager; the fabric is
    not yet up, and is given the cards' accelerator IDs `ids`, in their
    order. `faults` does what goes wrong, and `say` says each line of what
    the host saw and did. With `cache`, the cards keep a key-value cache.

    `beside` is the cards that a second user has the whole model on, each an
    instance (`socpuppet.workloads.Instances`), in one of `SHARED_SCENARIOS`.
    Both users then have a channel of each card they are on and an engine of
    their own there: those cards need two of each. What goes wrong with the
    first's job is nothing to the second, but where its own card was reset.
    """
    if beside and scenario not in SHARED_SCENARIOS:
        raise ValueError(
            f"The scenario {scenario!r} has one user of the cards. A second "
            "can be beside it in "
            f"{', '.join(repr(each) for each in SHARED_SCENARIOS)}."
        )
    show = _Scenarios(
        cards,
        fabric,
        faults,
        ids=ids,
        split=split,
        say=say,
        cache=cache,
        beside=beside,
    )
    yield from {
        "link down": show.link_down,
        "card reset": show.card_reset,
        "card reset mid-job": show.card_reset_mid_job,
        "route to nobody": show.route_to_nobody,
        "late card": show.late_card,
    }[scenario]()
    yield from say("done")


def break_mid_job(
    cards: Sequence[CardUser],
    programs: Sequence[Program],
    handles: Sequence[int],
    fault: Steps[None],
    *,
    say: Say,
    cache: bool = False,
) -> Steps[list[int]]:
    """🧵 Do `fault` in the middle of a group's runs, and say how each ends.

    `programs` are the model's (`socpuppet.transformer`), one for each of
    `cards`, loaded already: `handles`. They are run on the prompt. With
    `cache`, they first answer with `BEFORE_THE_FAULT` tokens, and the
    runs the fault comes in are the next token's. Returns the tokens
    answered before the fault: none without a cache.

    💡 The last card's run is started after the fault: the others' wait for
    its part, so none is over when the fault comes, on a host whose cards'
    clocks run free of its own too.
    """
    lengths = [program.output_length for program in programs]
    before: list[int] = []
    if cache:
        before = yield from answer_before_the_fault(
            cards, handles, lengths, say=say
        )
    given = transformer.next_input(
        [*transformer.encode(PROMPT), *before], cache=cache
    )
    jobs = yield from start_together(
        cards[:-1], handles[:-1], [given] * len(handles[:-1]), lengths[:-1]
    )
    yield from fault
    jobs.append((yield from cards[-1].execute(handles[-1], given, lengths[-1])))
    try:
        yield from finish_together(cards, jobs)
    except CollectiveError as failure:
        yield from _say_how_each_ended(failure, say)
    return before


def answer_before_the_fault(
    cards: Sequence[CardUser],
    handles: Sequence[int],
    output_lengths: Sequence[int],
    *,
    say: Say,
) -> Steps[list[int]]:
    """🧵 The first `BEFORE_THE_FAULT` tokens of the answer, from the cache.

    What a request has got to when a fault comes part way through it.
    """
    before = yield from transformer.answer_with(
        cards,
        handles,
        output_lengths,
        transformer.encode(PROMPT),
        BEFORE_THE_FAULT,
        cache=True,
    )
    yield from say(
        f"did answer with {len(before)} of {TOKENS} tokens, "
        f"{transformer.decode(before)}"
    )
    return before


def take_up_again(
    cards: Sequence[CardUser],
    handles: Sequence[int],
    output_lengths: Sequence[int],
    before: Sequence[int],
    *,
    say: Say,
    cache: bool,
    lost: bool = True,
) -> Steps[list[int]]:
    """🧵 Answer the prompt, from where a fault left it: the whole answer.

    `before` is the tokens answered before the fault, none for a request
    that starts afresh. With a cache that was `lost`, to a card's reset or
    to programs loaded again, the prompt and the tokens `before` are run
    through the cards again first, all but the last, whose run is the
    next: that puts the cache back.

    🎓 Under tensor parallelism one card's cache cannot be put back alone:
    what a layer is given is the sum of every card's part of the layer
    before, so every card runs every token again, and those that had lost
    nothing write the same rows over.
    """
    so_far = [*transformer.encode(PROMPT), *before]
    cached = len(so_far) - 1 if before else 0
    if cached and lost:
        yield from transformer.answer_with(
            cards, handles, output_lengths, so_far, 0, cache=True
        )
        yield from say(
            f"did run {cached} tokens through the cards again, for their caches"
        )
    rest = yield from transformer.answer_with(
        cards,
        handles,
        output_lengths,
        so_far,
        TOKENS - len(before),
        cache=cache,
        cached=cached,
    )
    return [*before, *rest]


def _say_how_each_ended(failure: CollectiveError, say: Say) -> Steps[None]:
    """Say how each card's run of a failed group ended."""
    for number, outcome in enumerate(failure.outcomes):
        yield from say(f"saw card {number}'s run {how_it_ended(outcome)}")


class _Scenarios:
    """The host's software in each scenario, and what they share."""

    def __init__(
        self,
        cards: Sequence[Card],
        fabric: FabricManager,
        faults: Faults,
        *,
        ids: Sequence[int],
        split: Split,
        say: Say,
        cache: bool,
        beside: Sequence[int],
    ) -> None:
        self._cards = list(cards)
        self._group = Group(cards, shares=bool(beside))
        self._other = OtherUser(cards, beside, say)
        self._fabric = fabric
        self._faults = faults
        self._ids = tuple(ids)
        self._split = split
        self._say = say
        self._cache = cache
        self._programs = programs(
            split, transformer.Transformer(), self._ids, cache=cache
        )

    def link_down(self) -> Steps[None]:
        """The switch takes a card's link down in the middle of a job.

        💡 Every run ends, saying why. Which step each was at, and whether
        its own card saw the link go down or it was aborted, depends on
        the moment, which in one kernel is the same every time.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._other.start()
        handles = yield from self._load(self._programs)
        before = yield from self._break_mid_job(
            handles, self._hold_down(UNLUCKY)
        )
        yield from self._other.go_on()
        handles = yield from self._mend_and_load_again()
        yield from self._other.come_back()
        yield from self._answer_with(handles, before)
        yield from self._other.answer()

    def card_reset(self) -> Steps[None]:
        """A card is reset by someone other than the host's runtime.

        The runtime notices as it next starts a run, and the fabric
        manager as it next looks at the links: the card is given its ID
        and its program again, and the other three keep theirs.

        With a cache, the reset comes between two tokens of one request:
        no run was cut short, and still the request cannot go on from
        where it was, for the card's cache went with its program.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._other.start()
        handles = yield from self._load(self._programs)
        before: list[int] = []
        if self._cache:
            before = yield from answer_before_the_fault(
                self._group.users,
                handles,
                self._output_lengths(),
                say=self._say,
            )
        else:
            yield from self._answer_with(handles)
        yield from self._reset(UNLUCKY, "behind the runtime's back")
        try:
            yield from self._answer_with(handles, before, lost=False)
        except StaleHandle:
            yield from self._other.go_on()
            handles = yield from self._mend_and_load_the_stale(handles)
            yield from self._other.come_back()
            yield from self._answer_with(handles, before)
            yield from self._other.answer()

    def card_reset_mid_job(self) -> Steps[None]:
        """A card is reset while the four are in the middle of a collective.

        Its run is lost, for the card has forgotten it. The others wait for
        its part and are aborted, or fail first if they send to it. The
        fabric manager gives the card its ID again, every program is loaded
        again, and the four answer. 💡 Where the others' runs are depends on
        the moment, as in
        `link_down`.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._other.start()
        handles = yield from self._load(self._programs)
        before = yield from self._break_mid_job(
            handles, self._reset(UNLUCKY, "mid-job")
        )
        yield from self._other.go_on()
        handles = yield from self._mend_and_load_again()
        yield from self._other.come_back()
        yield from self._answer_with(handles, before)
        yield from self._other.answer()

    def route_to_nobody(self) -> Steps[None]:
        """A card's program names an accelerator ID that has no route.

        Its run ends at the step that sends there, the others' that wait
        for it are aborted, and the right programs loaded afterwards
        answer.
        """
        yield from self._fabric.bring_up(self._ids)
        wrong = list(self._ids)
        wrong[LATE] = NOBODY
        mistaken = list(self._programs)
        mistaken[UNLUCKY] = programs(
            self._split, transformer.Transformer(), wrong, cache=self._cache
        )[UNLUCKY]
        yield from self._say(
            f"fault: card {UNLUCKY}'s program names ID {NOBODY:#x} for card "
            f"{LATE}, and no route leads there"
        )
        handles = yield from self._load(mistaken)
        try:
            yield from self._answer_with(handles)
        except CollectiveError as failure:
            yield from _say_how_each_ended(failure, self._say)
            handles = yield from self._mend_and_load_again()
        yield from self._answer_with(handles)

    def late_card(self) -> Steps[None]:
        """A card's link comes up after the fabric was made without it.

        The work runs on the three cards that are there; once the fourth's
        link comes up the fabric manager brings it in, and what the three
        hold is not disturbed: they all-reduce again, and then the four
        answer.
        """
        yield from self._say(f"fault: card {LATE}'s link is not in yet")
        yield from self._faults.hold_down(LATE)
        left_out = yield from self._fabric.bring_up(self._ids, degraded=True)
        for number in left_out:
            yield from self._say(f"saw card {number} left out of the fabric")
        three = Group(self._cards[:LATE])
        summing = [_summing(rank, self._ids[:LATE]) for rank in range(LATE)]
        handles = yield from three.load(summing)
        yield from self._all_reduce_on(three.users, handles)
        yield from self._say(f"fault: card {LATE}'s link is in")
        yield from self._faults.let_up(LATE)
        yield from self._bring_the_late_card_in()
        yield from self._all_reduce_on(three.users, handles)
        yield from three.unload()
        yield from self._answer_with((yield from self._load(self._programs)))

    def _break_mid_job(
        self, handles: Sequence[int], fault: Steps[None]
    ) -> Steps[list[int]]:
        """Do `fault` in the middle of the group's runs, and see how each ends.

        The runs are the first of the model's, on the prompt; or with a
        cache one token's, part way through the answer. Returns the tokens
        answered before the fault.
        """
        return (
            yield from break_mid_job(
                self._group.users,
                self._programs,
                handles,
                fault,
                say=self._say,
                cache=self._cache,
            )
        )

    def _hold_down(self, port: int) -> Steps[None]:
        """The fault: the switch holds `port` down, mid-job."""
        yield from self._say(
            f"fault: the switch holds port {port} down, mid-job"
        )
        yield from self._faults.hold_down(port)

    def _reset(self, number: int, when: str) -> Steps[None]:
        """The fault: card `number` is reset through its register, `when`."""
        yield from self._say(
            f"fault: card {number} is reset through its register, {when}"
        )
        yield from self._faults.reset_card(number)

    def _load(self, loading: Sequence[Program]) -> Steps[list[Handle]]:
        """Load each card's program, by rank, and return what to run."""
        return (yield from self._group.load(loading))

    def _answer_with(
        self,
        handles: Sequence[int],
        before: Sequence[int] = (),
        *,
        lost: bool = True,
    ) -> Steps[None]:
        """Answer the prompt with the loaded programs, and say the tokens.

        `before` is the tokens a fault left the answer at, and `lost`
        whether the cards' caches went with it (`take_up_again`).
        """
        answer = yield from take_up_again(
            self._group.users,
            handles,
            self._output_lengths(),
            before,
            say=self._say,
            cache=self._cache,
            lost=lost,
        )
        yield from self._say(f"tokens {transformer.decode(answer)}")

    def _output_lengths(self) -> list[int]:
        """How long each card's program's output is, by rank."""
        return [program.output_length for program in self._programs]

    def _mend_and_load_again(self) -> Steps[list[Handle]]:
        """Mend the fabric, and load every card's program again.

        🎓 An aborted collective leaves its flags half counted, so every
        program of the group is loaded afresh, as NCCL's communicators are
        made again after one is aborted.
        """
        yield from self._mend()
        yield from self._group.unload()
        yield from self._say("did load every card's program again")
        return (yield from self._load(self._programs))

    def _mend_and_load_the_stale(
        self, handles: Sequence[Handle]
    ) -> Steps[list[Handle]]:
        """Mend the fabric, and load the reset cards' programs again.

        The other cards keep theirs.
        """
        stale = []
        for number, (user, handle) in enumerate(
            zip(self._group.users, handles, strict=True)
        ):
            try:
                yield from user.check(handle)
            except (StaleHandle, CardWasReset):
                yield from self._say(
                    f"saw card {number} was reset: its program's handle is "
                    "stale"
                )
                stale.append(number)
        yield from self._mend()
        fresh = list(handles)
        for number in stale:
            fresh[number] = yield from self._group.load_one(
                number, self._programs[number]
            )
            yield from self._say(f"did load card {number}'s program again")
        return fresh

    def _bring_the_late_card_in(self) -> Steps[None]:
        """Watch the fabric, and mend it, until the late card is in it.

        💡 A late card is not missed, so `mend_until_whole` would not wait
        for it: whoever wants it watches for it. One `watch` may not be
        enough: on a host outside the simulation its time is the wall's,
        and on a busy machine the card may take longer.
        """
        for _ in range(LOOKS):
            if not (yield from self._fabric.watch()):
                continue
            yield from self._say("saw a link change")
            events = yield from self._fabric.mend()
            for event in events:
                yield from self._say(str(event))
            if any(
                isinstance(event, IdGiven) and event.card == LATE
                for event in events
            ):
                return
        raise TimeoutError(
            f"The late card, card {LATE}, was not brought into the fabric "
            f"in {LOOKS} looks. Is its firmware running, and its port let up?"
        )

    def _mend(self) -> Steps[None]:
        """Mend the fabric until it is whole, and say what was done."""
        for event in (yield from self._fabric.mend_until_whole()):
            yield from self._say(str(event))

    def _all_reduce_on(
        self, cards: Sequence[CardUser], handles: Sequence[int]
    ) -> Steps[None]:
        """All-reduce on `cards`, and say whether the sums are numpy's."""
        import numpy as np

        parts = [
            np.arange(_SUMMED, dtype="<f4") * (rank + 1)
            for rank in range(len(cards))
        ]
        outputs = yield from run_together(
            cards,
            handles,
            [part.tobytes() for part in parts],
            [_SUMMED * 4] * len(cards),
        )
        total = parts[0]
        for part in parts[1:]:
            total = total + part
        named = ", ".join(str(number) for number in range(len(cards) - 1))
        verdict = (
            "as numpy adds"
            if all(output == total.tobytes() for output in outputs)
            else "not as numpy adds"
        )
        yield from self._say(
            f"did all-reduce on cards {named} and {len(cards) - 1}, {verdict}"
        )


def _summing(rank: int, ids: Sequence[int]) -> Program:
    """The program of card `rank` of `ids` that all-reduces its input."""
    program = Program()
    part = program.input(_SUMMED * 4)
    program.output(Communicator(program, rank=rank, ids=ids).all_reduce(part))
    return program


#: How many floats the late card's scenario all-reduces.
_SUMMED = 4
