"""🧵 What goes wrong on the grid, and how its head node mends it.

Seven scenarios (`SCENARIOS`, docs/grid.md#when-things-go-wrong). In three
of them the chips read and write each other's memory, on a grid of 2 by 2 or
bigger. In the four that name a job
they answer the prompt of the small transformer (`socpuppet.transformer`),
on a grid it can be split across: 2, 4, 8, 16, 32 or 64 chips. With a
key-value cache on the chips (`cache`), the fault of a job comes part way
through its answer, and the head node runs the tokens so far through the
chips again before it goes on, as the blade's host does
(`socpuppet.blade_scenarios.take_up_again`).

In two (`SHARED_SCENARIOS`) the chips may have a second user (`beside`), as the
blade's cards may.

`play` is the head node's steps in a scenario, and `GridFaults` is what
goes wrong, the grid's own of `socpuppet.blade_scenarios.Faults`: behind the
back of the fabric manager, which is told nothing and has to find out. The
steps are the same on any head node: the scripted one of the simulation, or
Linux in a QEMU guest (tools/guest/mend_the_grid.py).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from socpuppet import transformer
from socpuppet.accelerator_host import (
    Card,
    Handle,
    reset_through_its_register,
)
from socpuppet.accelerator_program import Program
from socpuppet.blade_scenarios import (
    answer_before_the_fault,
    break_mid_job,
    take_up_again,
)
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.grid import (
    Say,
    load_every_pair,
    pairs_that_do_not_reach,
)
from socpuppet.fabric_manager import LOOKS, FabricRegisters, IdGiven
from socpuppet.grid_fabric_manager import (
    GridFabricManager,
    hold_link_down,
    let_link_up,
)
from socpuppet.grid_routing import GridShape
from socpuppet.ops import Steps
from socpuppet.workloads import Group, OtherUser

#: What can go wrong on the grid, each a scenario of its own
#: (docs/grid.md#when-things-go-wrong).
type Scenario = Literal[
    "link down",
    "chip reset",
    "late chip",
    "link down mid-job",
    "chip reset mid-job",
    "chip reset between jobs",
    "chip late for a job",
]
SCENARIOS: tuple[Scenario, ...] = (
    "link down",
    "chip reset",
    "late chip",
    "link down mid-job",
    "chip reset mid-job",
    "chip reset between jobs",
    "chip late for a job",
)
#: The ones that a second user of the chips can be there for.
SHARED_SCENARIOS: tuple[Scenario, ...] = (
    "link down mid-job",
    "chip reset mid-job",
)
#: The chip that is reset, or late. The link that goes down is its link to
#: the first chip.
UNLUCKY = 1
#: The chip at the other end of that link.
FIRST = 0


class GridFaults:
    """🧵 What goes wrong on a grid, as a person at its head node would do it.

    A chip reset through its own register, and a scale-up link held down
    through the register of the forwarder at one end of it, which is as
    near as the model comes to a cable pulled out. `cards` is where the
    head node placed each chip's registers, by number, and `forwarders` has
    each one's forwarder.
    """

    def __init__(
        self, cards: Sequence[int], forwarders: Sequence[FabricRegisters]
    ) -> None:
        self._cards = tuple(cards)
        self._forwarders = tuple(forwarders)

    def reset_card(self, number: int) -> Steps[None]:
        """Reset card `number` through its register."""
        yield from reset_through_its_register(self._cards[number])

    def hold_down(self, card: int, port: int) -> Steps[None]:
        """Have `card`'s forwarder hold down the link on its `port`."""
        yield from hold_link_down(self._forwarders[card], port)

    def let_up(self, card: int, port: int) -> Steps[None]:
        """Have `card`'s forwarder let the link on its `port` up again."""
        yield from let_link_up(self._forwarders[card], port)


def play(
    scenario: Scenario,
    cards: Sequence[Card],
    fabric: GridFabricManager,
    ids: Sequence[int],
    *,
    faults: GridFaults,
    say: Say,
    cache: bool = False,
    beside: Sequence[int] = (),
) -> Steps[None]:
    """🧵 The head node's steps in `scenario`, on any host that is one.

    The first three arguments after it are what a grid's script is given
    (`socpuppet.boards.grid.HeadNodeScript`): the fabric is not yet up.
    `faults` does what goes wrong, and `say` says each line of what the head
    node saw and did. With `cache`, the chips keep a key-value cache.

    `beside` is the chips that a second user has the whole model on, in one
    of `SHARED_SCENARIOS`, as on the blade (`socpuppet.blade_scenarios.play`).
    Each user then has a channel and an engine of its own on every chip it is
    on: those chips need two of each, and the others one.
    """
    if beside and scenario not in SHARED_SCENARIOS:
        raise ValueError(
            f"The scenario {scenario!r} has one user of the chips. A second "
            "can be beside it in "
            f"{', '.join(repr(each) for each in SHARED_SCENARIOS)}."
        )
    show = _Scenarios(
        cards,
        fabric,
        ids,
        faults=faults,
        say=say,
        cache=cache,
        beside=beside,
    )
    yield from {
        "link down": show.link_down,
        "chip reset": show.chip_reset,
        "late chip": show.late_chip,
        "link down mid-job": show.link_down_mid_job,
        "chip reset mid-job": show.chip_reset_mid_job,
        "chip reset between jobs": show.chip_reset_between_jobs,
        "chip late for a job": show.chip_late_for_a_job,
    }[scenario]()


class _Scenarios:
    """The head node's software in each scenario, and what they share."""

    def __init__(
        self,
        cards: Sequence[Card],
        fabric: GridFabricManager,
        ids: Sequence[int],
        *,
        faults: GridFaults,
        say: Say,
        cache: bool,
        beside: Sequence[int],
    ) -> None:
        self._cards = cards
        self._group = Group(cards, shares=bool(beside))
        self._other = OtherUser(cards, beside, say)
        self._fabric = fabric
        self._ids = ids
        self._faults = faults
        self._say = say
        self._cache = cache
        self._shape = GridShape(len(cards), fabric.columns)

    # ---- The chips read and write each other's memory.

    def link_down(self) -> Steps[None]:
        """The first two chips' link goes down, and the manager mends it.

        Then the manager holds the same link down itself, so that the
        detour stays, and lets it up. 💡 A mend that finds a link down resets
        it, so the detour round a fault may be gone again before a chip has
        used it. A link that the manager holds down is left so.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._try_every_pair("brought up")
        yield from self._take_the_link_down("")
        yield from self._mend()
        yield from self._try_every_pair("mended")
        yield from self._fabric.hold_down(FIRST, UNLUCKY)
        yield from self._mend()
        yield from self._try_every_pair("held down")
        yield from self._fabric.let_up(FIRST, UNLUCKY)
        yield from self._mend()
        yield from self._try_every_pair("let up")

    def chip_reset(self) -> Steps[None]:
        """A chip is reset, kept out while the others go round it, and let in.

        The manager holds the chip's links down, as an operator who wants to
        look at it first would. 💡 Otherwise the chip may be back before the
        others have tried to do without it.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._try_every_pair("brought up")
        yield from self._reset_the_chip("")
        for neighbour in self._shape.neighbours(UNLUCKY):
            yield from self._fabric.hold_down(UNLUCKY, neighbour)
        yield from self._mend()
        yield from self._try_every_pair(
            f"without {card_name(UNLUCKY)}", but=UNLUCKY
        )
        for neighbour in self._shape.neighbours(UNLUCKY):
            yield from self._fabric.let_up(UNLUCKY, neighbour)
        yield from self._mend_until_whole()
        yield from self._try_every_pair("brought back")

    def late_chip(self) -> Steps[None]:
        """A chip's links are late: the others do without it until it comes."""
        yield from self._bring_up_without_the_late_chip()
        yield from self._try_every_pair(
            f"without {card_name(UNLUCKY)}", but=UNLUCKY
        )
        yield from self._bring_the_late_chip_in()
        yield from self._try_every_pair("brought in")

    # ---- They answer a prompt.

    def link_down_mid_job(self) -> Steps[None]:
        """The first two chips' link goes down in the middle of a job.

        The manager keeps the link down, as one to be looked at, and the
        chips answer by the detour. Then it lets the link up, and they
        answer again with the programs they have.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._other.start()
        handles = yield from self._load()
        before = yield from self._break(
            handles, self._take_the_link_down(", mid-job")
        )
        yield from self._other.go_on()
        yield from self._fabric.hold_down(FIRST, UNLUCKY)
        yield from self._mend()
        handles = yield from self._load_again()
        yield from self._answer_with(handles, before)
        yield from self._fabric.let_up(FIRST, UNLUCKY)
        yield from self._mend()
        yield from self._answer_with(handles)
        yield from self._other.answer()

    def chip_reset_mid_job(self) -> Steps[None]:
        """A chip is reset in the middle of a job.

        Its run is lost, and the others' are aborted, or fail if they send
        to it. The manager brings the chip back in, every program is loaded
        again, and the chips answer.
        """
        yield from self._fabric.bring_up(self._ids)
        yield from self._other.start()
        handles = yield from self._load()
        before = yield from self._break(
            handles, self._reset_the_chip(", mid-job")
        )
        yield from self._other.go_on()
        yield from self._mend_until_whole()
        handles = yield from self._load_again()
        yield from self._other.come_back()
        yield from self._answer_with(handles, before)
        yield from self._other.answer()

    def chip_reset_between_jobs(self) -> Steps[None]:
        """A chip is reset when no job is running.

        No run was cut short, so the others' programs are as good as they
        were, and only the chip's own is loaded again.

        With a cache, the reset comes between two tokens of one job: still
        no run was cut short and only the chip's program is loaded again,
        but its cache went with it, and every chip takes part in putting
        it back.
        """
        yield from self._fabric.bring_up(self._ids)
        handles = yield from self._load()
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
        yield from self._reset_the_chip(", between two jobs")
        yield from self._mend_until_whole()
        handles[UNLUCKY] = yield from self._group.load_one(
            UNLUCKY, self._programs()[UNLUCKY]
        )
        yield from self._say(f"did load card {UNLUCKY}'s program again")
        yield from self._answer_with(handles, before)

    def chip_late_for_a_job(self) -> Steps[None]:
        """A chip's links are late, and there is a job to do.

        Every chip has a share of every layer, so the others cannot answer
        without it: the job starts once the manager has brought it in.
        """
        yield from self._bring_up_without_the_late_chip()
        yield from self._bring_the_late_chip_in()
        yield from self._answer_with((yield from self._load()))

    # ---- What goes wrong.

    def _take_the_link_down(self, when: str) -> Steps[None]:
        """The fault: the first chip's forwarder holds the link down."""
        yield from self._say(
            f"fault: {card_name(FIRST)}'s forwarder holds its link to "
            f"{card_name(UNLUCKY)} down{when}"
        )
        yield from self._faults.hold_down(FIRST, self._port(FIRST, UNLUCKY))

    def _reset_the_chip(self, when: str) -> Steps[None]:
        """The fault: the chip is reset through its register."""
        yield from self._say(
            f"fault: {card_name(UNLUCKY)} is reset through its register{when}"
        )
        yield from self._faults.reset_card(UNLUCKY)

    def _bring_up_without_the_late_chip(self) -> Steps[None]:
        """The fault: every link of the chip's is down as the fabric comes up.

        The fabric is made of the others.
        """
        yield from self._say(f"fault: {card_name(UNLUCKY)}'s links are late")
        for neighbour in self._shape.neighbours(UNLUCKY):
            yield from self._faults.hold_down(
                UNLUCKY, self._port(UNLUCKY, neighbour)
            )
        left_out = yield from self._fabric.bring_up(self._ids, degraded=True)
        for card in left_out:
            yield from self._say(f"saw card {card} left out of the fabric")

    def _bring_the_late_chip_in(self) -> Steps[None]:
        """Its links come up at last, and the manager finds that they have.

        💡 A late chip is not missed, so `mend_until_whole` would not wait
        for it: whoever wants it watches for it.
        """
        for neighbour in self._shape.neighbours(UNLUCKY):
            yield from self._faults.let_up(
                UNLUCKY, self._port(UNLUCKY, neighbour)
            )
        for _ in range(LOOKS):
            yield from self._fabric.watch()
            events = yield from self._fabric.mend()
            for event in events:
                yield from self._say(str(event))
            if any(
                isinstance(event, IdGiven) and event.card == UNLUCKY
                for event in events
            ):
                return
        raise TimeoutError(
            f"The late chip, card {UNLUCKY}, was not brought into the fabric "
            f"in {LOOKS} looks. Is its firmware running?"
        )

    def _port(self, card: int, neighbour: int) -> int:
        """Which port of `card`'s forwarder `neighbour` is on, by the board."""
        return self._shape.neighbours(card).index(neighbour) + 1

    # ---- What the head node does about it.

    def _mend(self) -> Steps[None]:
        """Mend the fabric once, and say what was seen and done."""
        for event in (yield from self._fabric.mend()):
            yield from self._say(str(event))

    def _mend_until_whole(self) -> Steps[None]:
        """Mend the fabric until no chip is missing, and say what was done."""
        for event in (yield from self._fabric.mend_until_whole()):
            yield from self._say(str(event))

    def _try_every_pair(
        self, when: str, *, but: int | None = None
    ) -> Steps[None]:
        """Have every chip `but` one read and write every other's memory.

        It says how many pairs that reached, and how often the first two
        chips' link was used: not once, if everything went round it.
        """
        chips = [chip for chip in range(len(self._cards)) if chip != but]
        cards = [self._cards[chip] for chip in chips]
        ids = [self._ids[chip] for chip in chips]
        before = yield from self._used()
        loaded = yield from load_every_pair(cards, ids)
        wrong = yield from pairs_that_do_not_reach(cards, ids, loaded)
        for handles in loaded:
            for card, handle in zip(cards, handles, strict=True):
                yield from card.unload(handle)
        pairs = len(cards) * (len(cards) - 1)
        yield from self._say(
            f"{when}: reached {pairs - len(wrong)} of {pairs} pairs, and "
            f"{card_name(FIRST)} sent {card_name(UNLUCKY)} "
            f"{(yield from self._used()) - before} accesses"
        )

    def _used(self) -> Steps[int]:
        """How many accesses the first chip has sent straight to the second."""
        [accesses] = [
            sent.reads + sent.writes + sent.atomics
            for sent in (yield from self._fabric.traffic())
            if (sent.card, sent.neighbour) == (FIRST, UNLUCKY)
        ] or [0]
        return accesses

    def _programs(self) -> list[Program]:
        """The model's, one for each chip."""
        return transformer.programs(
            "tensor parallel",
            transformer.Transformer(),
            self._ids,
            columns=self._fabric.columns,
            cache=self._cache,
        )

    def _output_lengths(self) -> list[int]:
        """How long each chip's program's output is."""
        return [program.output_length for program in self._programs()]

    def _load(self) -> Steps[list[Handle]]:
        """Load each chip's program, and return the handles."""
        return (yield from self._group.load(self._programs()))

    def _load_again(self) -> Steps[list[Handle]]:
        """Load every chip's program afresh, in place of those it has.

        🎓 A run that was cut short leaves its flags half counted, as
        `socpuppet.blade_scenarios` has it.
        """
        yield from self._group.unload()
        yield from self._say("did load every card's program again")
        return (yield from self._load())

    def _break(
        self, handles: Sequence[Handle], fault: Steps[None]
    ) -> Steps[list[int]]:
        """Do `fault` in the middle of the job, and say how each run ends.

        Returns the tokens answered before it: none without a cache.
        """
        return (
            yield from break_mid_job(
                self._group.users,
                self._programs(),
                handles,
                fault,
                say=self._say,
                cache=self._cache,
            )
        )

    def _answer_with(
        self, handles: Sequence[Handle], before: Sequence[int] = ()
    ) -> Steps[None]:
        """Answer the prompt, and say the letters.

        `before` is the tokens a fault left the answer at, whose cache is
        lost (`take_up_again`). Then it says how often the first two
        chips' link was used.
        """
        used = yield from self._used()
        answer = yield from take_up_again(
            self._group.users,
            handles,
            self._output_lengths(),
            before,
            say=self._say,
            cache=self._cache,
        )
        yield from self._say(f"tokens {transformer.decode(answer)}")
        yield from self._say(
            f"for them {card_name(FIRST)} sent {card_name(UNLUCKY)} "
            f"{(yield from self._used()) - used} accesses"
        )
