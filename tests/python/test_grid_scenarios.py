"""🧵 Things go wrong on the grid, and its fabric manager mends it.

    column 0     1        2
    card  ══ card1 ══ card2      every chip is joined to every chip of its
     ║        ║        ║         row and of its column
    card3 ══ card4 ══ card5

The whole board (`socpuppet.boards.grid`), and a script for its head node
that brings the fabric up, does something to it behind the fabric manager's
back, and has the manager mend it. After each step every chip that can be
reached reads a word of every other's memory and writes one there.

🎓 Which way each access went is read from the forwarders' counters. A test
says the way of every pair, chip by chip, and so what each link should have
carried; were one access to go another way, some link would have carried
more than that and another less.

💡 `mend(timeout=0)` writes the detours, and resets what is down, and does
not wait for it: so what the chips do next goes by the detours, whatever
size of grid and however soon the link is back. The next `mend` sees that
it is.
"""

from collections import Counter
from typing import NamedTuple

import pytest

import socpuppet as sp
from card_with_a_cpu import boots_from_its_host
from cast import ROM_FOR_A_32_BIT_CPU
from counting_reads import ONLY_THE_RESET, CountingReads, idle_then_reset
from forwarding import last_refusal
from grid_talk import (
    GIVEN_ITS_ID,
    LATE,
    RESET,
    THE_DETOUR_OF_2_BY_3,
    how_the_pairs_did,
    how_they_do_with_a_link_down,
    how_they_do_without_a_chip,
)
from socpuppet import tensor_operations, transformer
from socpuppet.blade_scenarios import BEFORE_THE_FAULT
from socpuppet.boards.accelerator import card_registers, wait_for_an_interrupt
from socpuppet.boards.grid import (
    grid,
    load_every_pair,
    neighbours_of,
    pairs_that_do_not_reach,
)
from socpuppet.boards.scripted_host import WINDOWS_FOR_EVERY_BUS
from socpuppet.errors import AcceleratorError
from socpuppet.fabric_manager import IdGiven
from socpuppet.grid_fabric_manager import (
    CardCutOff,
    TableLost,
    forwarder_of,
)
from socpuppet.grid_scenarios import SCENARIOS, GridFaults, play
from socpuppet.regs import accelerator_response, scale_up_forwarder
from socpuppet.transformer import PROMPT, TOKENS

#: The chips' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: As test_grid.py's: a run that takes this long is stuck.
STUCK = sp.ms(60_000)
#: What a chip does to another: it reads a word of its memory, and writes one.
ACCESSES_A_PAIR = 2
#: What a chip sends each neighbour while the chips answer the prompt: a part
#: and an atomic that says it is there, for each block of each layer, for
#: each token.
ACCESSES_A_JOB = TOKENS * transformer.LAYERS * 2 * 2
#: The chip that is reset, or late.
UNLUCKY = 1
#: The sizes each scenario is played at, on 🎭 the stand-in for the chips'
#: firmware; and one of them on Zephyr.
SIZES = [
    pytest.param(2, 2, "the stand-in", id="2 by 2"),
    pytest.param(2, 3, "the stand-in", id="2 by 3"),
    pytest.param(3, 3, "the stand-in", id="3 by 3"),
    pytest.param(4, 4, "the stand-in", id="4 by 4"),
    pytest.param(3, 3, "Zephyr", id="3 by 3, on Zephyr"),
]


class Tried(NamedTuple):
    """What came of each chip trying to reach every other.

    `failed` has the pairs that did not, and `carried` how many accesses
    each link carried, one way, by the two chips it joins.
    """

    failed: list[tuple[int, int]]
    carried: Counter[tuple[int, int]]


@pytest.fixture
def the_head_node_does(firmware):
    """Runs a script of this module, or a scenario by its name, on the head
    node of a grid, and returns what it returns."""

    def run(
        script,
        rows,
        columns,
        chips="the stand-in",
        cores=1,
        cache=False,
        boots_from_host=False,
        beside=(),
    ):
        # A chip that is reset starts afresh from its ROM.
        runs = (
            {
                "card_image": str(firmware(IMAGE)),
                "card_rom": str(firmware(ROM_FOR_A_32_BIT_CPU)),
            }
            if chips == "Zephyr"
            else {}
        )
        if boots_from_host:
            runs = boots_from_its_host(firmware, chips)
        RETURNED.clear()
        sp.run_on_cores(
            grid_with_a_script,
            cores=cores,
            until=lambda transcript: (
                "done" in [line.text for line in transcript.lines]
            ),
            timeout=STUCK,
            rows=rows,
            columns=columns,
            **runs,
            script=script if isinstance(script, str) else script.__name__,
            cache=cache,
            beside=beside,
            # A second user needs a channel and an engine of its own.
            channels=2 if beside else 0,
            engines=2 if beside else 1,
        )
        (returned,) = RETURNED
        return returned

    return run


@pytest.fixture
def the_head_node_plays(the_head_node_does):
    """Plays one of `SCENARIOS` on a grid, and returns what the head node
    said, a `Heard` for each line."""

    def run(scenario, rows, columns, chips="the stand-in", **how):
        assert scenario in SCENARIOS
        return the_head_node_does(scenario, rows, columns, chips, **how)

    return run


@pytest.fixture(scope="module")
def numpy_s_answer():
    """The letters plain numpy answers the prompt with."""
    return transformer.decode(
        transformer.Transformer().generate(transformer.encode(PROMPT), TOKENS)
    )


@pytest.mark.platform
class TestALinkHeldDown:
    @pytest.mark.parametrize(("rows", "columns", "chips"), SIZES)
    def test_every_chip_reaches_every_other_by_the_detour_and_then_as_before(
        self, the_head_node_does, rows, columns, chips
    ):
        came_of_it = the_head_node_does(
            the_link_of_the_first_two_goes_down, rows, columns, chips
        )

        assert came_of_it.while_down == Tried(
            [], what_crosses(rows, columns, round_the_first_link(rows, columns))
        )
        assert came_of_it.after == Tried([], what_crosses(rows, columns))

    def test_until_it_is_mended_an_access_is_refused_where_it_is(
        self, the_head_node_does
    ):
        status, refusal = the_head_node_does(
            the_first_chip_tries_a_link_that_is_down, 3, 3
        )

        assert status == accelerator_response.STATUS_LINK_DOWN
        assert (refusal.reason, refusal.beyond) == (
            scale_up_forwarder.PORT_REFUSED_REASON_LINK_DOWN,
            False,
        )


@pytest.mark.platform
class TestTheScenarioOfALinkThatGoesDownForAnyHeadNode:
    def test_every_pair_is_reached_at_each_step_and_the_detour_spares_the_link(
        self, the_head_node_plays
    ):
        said = lines(the_head_node_plays("link down", 2, 3))

        assert how_the_pairs_did(said) == how_they_do_with_a_link_down(2, 3)
        assert THE_DETOUR_OF_2_BY_3 in said


@pytest.mark.platform
class TestAChipThatIsReset:
    @pytest.mark.parametrize(("rows", "columns", "chips"), SIZES)
    def test_the_others_go_round_it_while_it_is_away_and_then_as_before(
        self, the_head_node_does, rows, columns, chips
    ):
        came_of_it = the_head_node_does(
            the_second_chip_is_reset, rows, columns, chips
        )

        assert not came_of_it.ready_at_once
        assert {TableLost(UNLUCKY), CardCutOff(UNLUCKY)} <= set(
            came_of_it.while_away_said
        )
        assert came_of_it.while_away == Tried(
            [],
            what_crosses(
                rows, columns, round_the_second_chip(rows, columns), {UNLUCKY}
            ),
        )
        assert came_of_it.after == Tried([], what_crosses(rows, columns))

    def test_while_it_is_away_an_access_for_it_has_no_route(
        self, the_head_node_does
    ):
        refusal = the_head_node_does(
            the_first_chip_tries_one_that_is_away, 3, 3
        )

        assert refusal.reason == scale_up_forwarder.PORT_REFUSED_REASON_NO_ROUTE


@pytest.mark.platform
class TestAChipThatBootsFromTheHeadNodeAndIsReset:
    @pytest.mark.parametrize(
        ("chips", "cores"),
        [
            pytest.param("the stand-in", 1, id="in one kernel"),
            pytest.param("Zephyr", 5, id="on Zephyr, a core for each"),
        ],
    )
    def test_is_booted_again_and_reaches_every_other_as_before(
        self, the_head_node_does, chips, cores
    ):
        after = the_head_node_does(
            a_chip_is_reset, 2, 2, chips, cores, boots_from_host=True
        )

        assert after == Tried([], what_crosses(2, 2))


@pytest.mark.platform
class TestAChipThatIsLate:
    @pytest.mark.parametrize(("rows", "columns", "chips"), SIZES)
    def test_the_others_do_without_it_and_it_is_brought_in(
        self, the_head_node_does, rows, columns, chips
    ):
        came_of_it = the_head_node_does(
            the_second_chip_is_late, rows, columns, chips
        )

        assert came_of_it.left_out == [UNLUCKY]
        assert came_of_it.without == Tried(
            [],
            what_crosses(
                rows, columns, round_the_second_chip(rows, columns), {UNLUCKY}
            ),
        )
        assert UNLUCKY in [
            event.card
            for event in came_of_it.said
            if isinstance(event, IdGiven)
        ]
        assert came_of_it.after == Tried([], what_crosses(rows, columns))


@pytest.mark.platform
class TestTwoLinksDownAtOnce:
    def test_a_chip_with_no_link_along_its_row_goes_by_its_column(
        self, the_head_node_does
    ):
        while_down = the_head_node_does(
            the_first_chip_loses_its_whole_row, 3, 3
        )

        # Chip 0 is joined to chips 3 and 6 alone.
        round_it = {
            (0, 1): [3, 4, 1],
            (1, 0): [4, 3, 0],
            (0, 2): [3, 5, 2],
            (2, 0): [5, 3, 0],
            **{(0, to): [to - to % 3, to] for to in (4, 5, 7, 8)},
            **{(of, to): [of + to, to] for of in (1, 2) for to in (3, 6)},
        }
        assert while_down == Tried([], what_crosses(3, 3, round_it))


@pytest.mark.platform
class TestAChipThatTheManagerKeepsOut:
    @pytest.mark.parametrize(
        ("scenario", "whens"), [("chip reset", RESET), ("late chip", LATE)]
    )
    def test_is_gone_round_until_it_is_let_in(
        self, the_head_node_plays, scenario, whens
    ):
        said = lines(the_head_node_plays(scenario, 2, 3))

        assert how_the_pairs_did(said) == how_they_do_without_a_chip(
            2, 3, whens
        )
        assert GIVEN_ITS_ID in said


ON_BOTH = pytest.mark.parametrize("chips", ["the stand-in", "Zephyr"])


@pytest.mark.platform
class TestAModelOnAFourByFourGrid:
    """Something goes wrong with the grid, and its chips answer the prompt
    with the same tokens after it."""

    @ON_BOTH
    def test_answers_by_the_detour_when_a_link_goes_down_in_the_middle(
        self, the_head_node_plays, numpy_s_answer, chips
    ):
        heard = the_head_node_plays("link down mid-job", 4, 4, chips)

        # Every chip sends to its neighbours alone. The two whose link is
        # down still send to each other, and chip 2 forwards it.
        first_half = Carried(2 * ACCESSES_A_JOB, forwarded=0)
        second_half = Carried(2 * ACCESSES_A_JOB, forwarded=ACCESSES_A_JOB)
        nothing = Carried(0, forwarded=0)
        assert answers(heard) == [
            Answered(
                numpy_s_answer,
                the_plain_way()
                | {(0, 1): nothing, (0, 2): first_half, (2, 1): second_half}
                | {(1, 0): nothing, (1, 2): first_half, (2, 0): second_half},
            ),
            Answered(numpy_s_answer, the_plain_way()),
        ]

    @ON_BOTH
    def test_answers_once_a_chip_reset_in_the_middle_is_back(
        self, the_head_node_plays, numpy_s_answer, chips
    ):
        heard = the_head_node_plays("chip reset mid-job", 4, 4, chips)

        said = lines(heard)
        assert "saw card 1's run was lost to a reset of its card" in said
        # While it is away the first chip goes down its own column first to
        # the chips beneath it.
        assert said.index(
            "did write card 0's table: no way to card 1, to card 5 through "
            "card 4, to card 9 through card 8, to card 13 through card 12"
        ) < said.index(GIVEN_ITS_ID)
        assert answers(heard) == [Answered(numpy_s_answer, the_plain_way())]

    @ON_BOTH
    def test_needs_only_the_reset_chip_s_program_again_between_two_jobs(
        self, the_head_node_plays, numpy_s_answer, chips
    ):
        heard = the_head_node_plays("chip reset between jobs", 4, 4, chips)

        assert [
            line for line in lines(heard) if line.startswith("did load")
        ] == ["did load card 1's program again"]
        assert answers(heard) == [Answered(numpy_s_answer, the_plain_way())] * 2

    @ON_BOTH
    def test_answers_once_a_late_chip_has_been_brought_in(
        self, the_head_node_plays, numpy_s_answer, chips
    ):
        heard = the_head_node_plays("chip late for a job", 4, 4, chips)

        said = lines(heard)
        assert said.index("saw card 1 left out of the fabric") < said.index(
            GIVEN_ITS_ID
        )
        assert answers(heard) == [Answered(numpy_s_answer, the_plain_way())]


@pytest.mark.platform
class TestWhatGoesWrongWithOneUserOfTheChipsIsNothingToTheOther:
    """The second user has the whole model on chip 1, the unlucky one, and on
    chip 2. Its answers are numpy's whatever becomes of the first's job, and
    it loses only what a reset takes."""

    @ON_BOTH
    def test_a_link_that_goes_down_leaves_it_all_it_has(
        self, the_head_node_plays, numpy_s_answer, chips
    ):
        heard = the_head_node_plays(
            "link down mid-job", 2, 2, chips, beside=[UNLUCKY, 2]
        )

        beside = [
            f"beside card {number}'s other user: {numpy_s_answer}"
            for number in (UNLUCKY, 2)
        ]
        assert of_the_two_users(heard) == [
            # While the link is down,
            *beside,
            "did load every card's program again",
            # the first user twice once it is mended,
            f"tokens {numpy_s_answer}",
            f"tokens {numpy_s_answer}",
            # and at the end.
            *beside,
        ]

    @ON_BOTH
    def test_a_chip_reset_mid_job_takes_its_instance_there_alone(
        self, the_head_node_plays, numpy_s_answer, chips
    ):
        heard = the_head_node_plays(
            "chip reset mid-job", 2, 2, chips, beside=[UNLUCKY, 2]
        )

        assert of_the_two_users(heard) == [
            f"saw card {UNLUCKY}'s other user lose its channel, and its "
            "program and its engine with it",
            f"beside card 2's other user: {numpy_s_answer}",
            "did load every card's program again",
            f"did start card {UNLUCKY}'s other user again",
            f"tokens {numpy_s_answer}",
            f"beside card 2's other user: {numpy_s_answer}",
            f"beside card {UNLUCKY}'s other user: {numpy_s_answer}",
        ]


class TestAScenarioForOneUserOfTheChips:
    def test_is_not_played_with_a_second(self):
        steps = play(
            "late chip",
            cards=[],
            fabric=None,
            ids=[],
            faults=None,
            say=None,
            beside=[UNLUCKY],
        )

        with pytest.raises(ValueError, match="'late chip' has one user"):
            next(steps)


@pytest.mark.platform
class TestAModelWithACacheOnAFourByFourGrid:
    """A fault part way through an answer, with a key-value cache on the
    chips: what went with it is put back, and the answer is numpy's."""

    @ON_BOTH
    @pytest.mark.parametrize(
        ("scenario", "loaded_again"),
        [
            ("link down mid-job", "did load every card's program again"),
            ("chip reset mid-job", "did load every card's program again"),
            ("chip reset between jobs", "did load card 1's program again"),
        ],
    )
    def test_the_tokens_so_far_are_run_through_the_chips_again_and_it_answers(
        self, the_head_node_plays, numpy_s_answer, chips, scenario, loaded_again
    ):
        heard = the_head_node_plays(scenario, 4, 4, chips, cache=True)

        assert what_was_done_about_the_cache(heard) == [
            f"did answer with {BEFORE_THE_FAULT} of {TOKENS} tokens, "
            f"{numpy_s_answer[:BEFORE_THE_FAULT]}",
            loaded_again,
            f"did run {len(PROMPT) + BEFORE_THE_FAULT - 1} tokens through the "
            "cards again, for their caches",
        ]
        # 💡 The link that went down is let up after, and they answer again.
        assert {each.letters for each in answers(heard)} == {numpy_s_answer}

    def test_putting_the_cache_back_costs_a_link_a_run_for_each_token_before_the_last(
        self, the_head_node_plays
    ):
        heard = the_head_node_plays("chip reset between jobs", 4, 4, cache=True)

        # A run sends each neighbour a part and an atomic for each block of
        # each layer. The rest of the answer takes a run for each of its
        # tokens, as it would have; what the reset cost is the runs before
        # them, of tokens the chips had worked out once already.
        a_run = transformer.LAYERS * 2 * 2
        again = len(PROMPT) + BEFORE_THE_FAULT - 1
        (put_back,) = [
            each.carried for each in heard if each.line.startswith("did run")
        ]
        (answered,) = answers(heard)
        assert put_back[0, 2] == Carried(again * a_run, forwarded=0)
        assert answered.carried[0, 2] == Carried(
            (TOKENS - BEFORE_THE_FAULT) * a_run, forwarded=0
        )


@pytest.mark.platform
class TestAManagerThatWaitsForTheForwardersInterrupts:
    # On a core for each, a chip's message crosses from its process.
    @pytest.mark.parametrize(
        "cores",
        [
            pytest.param(1, id="on one core"),
            pytest.param(5, id="a core for each chip and the head node"),
        ],
    )
    def test_reads_nothing_while_no_link_changes_and_sees_a_chip_reset(
        self, the_head_node_does, cores
    ):
        watched = the_head_node_does(
            a_manager_waits_for_interrupts, 2, 2, cores=cores
        )

        assert watched == ONLY_THE_RESET


@pytest.mark.platform
class TestAGridWithACoreForEachChip:
    # Each chip's word that its link went down crosses from its process.
    @pytest.mark.parametrize(
        "script_name", ["a_link_goes_down_and_is_mended", "a_chip_is_reset"]
    )
    def test_is_mended_until_every_chip_reaches_every_other_as_before(
        self, the_head_node_does, script_name
    ):
        after = the_head_node_does(globals()[script_name], 2, 3, cores=7)

        assert after == Tried([], what_crosses(2, 3))


# ---- The head node's scripts. Each is given a Show, and what it returns is
# what the test asks about.


class Show(NamedTuple):
    """What a script has of the grid, and the faults it can do to it."""

    cards: list
    fabric: sp.GridFabricManager
    ids: list[int]
    faults: GridFaults
    forwarders: list
    columns: int

    def port(self, card, neighbour):
        """Which port of `card`'s forwarder `neighbour` is on, by the board."""
        rows = len(self.cards) // self.columns
        joined = neighbours_of(card, rows=rows, columns=self.columns)
        return joined.index(neighbour) + 1

    def hold_down(self, card, neighbour):
        """The fault: `card`'s end of its link to `neighbour` is held down."""
        yield from self.faults.hold_down(card, self.port(card, neighbour))


class Carried(NamedTuple):
    """What a link carried one way: how many accesses, and how many of them
    the chip that sent them forwarded for another."""

    accesses: int
    forwarded: int


class Heard(NamedTuple):
    """A line the head node said in a scenario, and what each link had
    carried since the line before, by the two chips it joins."""

    line: str
    carried: dict[tuple[int, int], Carried]


class Answered(NamedTuple):
    """The letters the chips answered the prompt with, and what each link
    carried meanwhile."""

    letters: str
    carried: dict[tuple[int, int], Carried]


def the_scenario(name, show, cache, beside):
    """Steps that play the scenario of that name, and return what was
    `Heard`."""
    heard = []
    so_far = {}

    def say(line):
        nonlocal so_far
        now = {
            (sent.card, sent.neighbour): Carried(
                accesses_of(sent), sent.forwarded
            )
            for sent in (yield from show.fabric.traffic())
        }
        nothing = Carried(0, 0)
        carried = {
            link: Carried(
                *(
                    count - before
                    for count, before in zip(
                        counts, so_far.get(link, nothing), strict=True
                    )
                )
            )
            for link, counts in now.items()
        }
        heard.append(Heard(line, carried))
        so_far = now

    yield from play(
        name,
        show.cards,
        show.fabric,
        show.ids,
        faults=show.faults,
        say=say,
        cache=cache,
        beside=beside,
    )
    return heard


def what_was_done_about_the_cache(heard):
    """What the head node says it did about a cache that was lost: how far
    the answer had got, what it loaded again, and what it ran again."""
    return [
        line
        for line in lines(heard)
        if line.startswith(("did answer", "did load", "did run"))
    ]


def of_the_two_users(heard):
    """What was said of what each of two users of the chips lost and has."""
    return [
        line
        for line in lines(heard)
        if line.startswith(("beside", "did load", "did start", "tokens"))
        or "other user lose" in line
    ]


def lines(heard):
    return [each.line for each in heard]


def answers(heard):
    return [
        Answered(each.line.removeprefix("tokens "), each.carried)
        for each in heard
        if each.line.startswith("tokens ")
    ]


def the_plain_way():
    """What the links of a 4 by 4 grid carry while its chips answer the
    prompt: each chip sends to its neighbours alone."""
    return {
        (chip, neighbour): Carried(ACCESSES_A_JOB, forwarded=0)
        for chip in range(16)
        for neighbour in neighbours_of(chip, rows=4, columns=4)
    }


class LinkDown(NamedTuple):
    while_down: Tried
    after: Tried


def the_link_of_the_first_two_goes_down(show):
    yield from show.fabric.bring_up(show.ids)
    yield from show.hold_down(0, 1)
    yield from show.fabric.mend(timeout=0)
    while_down = yield from everyone_tries(show)
    yield from show.fabric.mend()
    return LinkDown(while_down, (yield from everyone_tries(show)))


def the_first_chip_tries_a_link_that_is_down(show):
    yield from show.fabric.bring_up(show.ids)
    yield from show.hold_down(0, 1)
    loaded = yield from load_the_chips(show)
    with pytest.raises(AcceleratorError) as failure:
        yield from they_try(show, loaded)
    return failure.value.status, (
        yield from last_refusal(show.forwarders[0], 0)
    )


class ChipReset(NamedTuple):
    ready_at_once: bool
    while_away_said: list
    while_away: Tried
    after: Tried


def the_second_chip_is_reset(show):
    # While a chip is missing the fabric is not ready, and a new program that
    # uses the links is refused. Those the chips have already go on.
    yield from show.fabric.bring_up(show.ids)
    loaded = yield from load_the_chips(show, but=UNLUCKY)
    yield from show.faults.reset_card(UNLUCKY)
    ready = yield from show.fabric.ready()
    said = yield from show.fabric.mend(timeout=0)
    while_away = yield from they_try(show, loaded, but=UNLUCKY)
    yield from unload_the_chips(show, loaded, but=UNLUCKY)
    yield from show.fabric.mend_until_whole()
    return ChipReset(ready, said, while_away, (yield from everyone_tries(show)))


def the_first_chip_tries_one_that_is_away(show):
    yield from show.fabric.bring_up(show.ids)
    program = sp.Program()
    program.input(4)
    word = program.scratch(4)
    program.step(
        tensor_operations.COPY,
        [program.peer(show.ids[UNLUCKY], 0, 4)],
        word,
    )
    program.output(word)
    handle = yield from show.cards[0].load(program.image())
    yield from show.faults.reset_card(UNLUCKY)
    yield from show.fabric.mend(timeout=0)
    with pytest.raises(AcceleratorError):
        yield from show.cards[0].run(handle, bytes(4), 4)
    return (yield from last_refusal(show.forwarders[0], 0))


class LateChip(NamedTuple):
    left_out: list[int]
    without: Tried
    said: list
    after: Tried


def the_second_chip_is_late(show):
    rows = len(show.cards) // show.columns
    joined = neighbours_of(UNLUCKY, rows=rows, columns=show.columns)
    for neighbour in joined:
        yield from show.hold_down(UNLUCKY, neighbour)
    left_out = yield from show.fabric.bring_up(show.ids, degraded=True)
    without = yield from everyone_tries(show, but=UNLUCKY)
    for neighbour in joined:
        yield from show.faults.let_up(UNLUCKY, show.port(UNLUCKY, neighbour))
    assert (yield from show.fabric.watch())
    said = yield from show.fabric.mend()
    return LateChip(left_out, without, said, (yield from everyone_tries(show)))


def the_first_chip_loses_its_whole_row(show):
    yield from show.fabric.bring_up(show.ids)
    yield from show.hold_down(0, 1)
    yield from show.hold_down(2, 0)
    yield from show.fabric.mend(timeout=0)
    return (yield from everyone_tries(show))


def a_link_goes_down_and_is_mended(show):
    yield from show.fabric.bring_up(show.ids)
    yield from show.hold_down(0, 1)
    yield from show.fabric.mend()
    return (yield from everyone_tries(show))


def a_chip_is_reset(show):
    yield from show.fabric.bring_up(show.ids)
    yield from show.faults.reset_card(UNLUCKY)
    yield from show.fabric.mend_until_whole()
    return (yield from everyone_tries(show))


def a_manager_waits_for_interrupts(show):
    # A manager of its own, so that what it reads is counted.
    counted = [CountingReads(forwarder) for forwarder in show.forwarders]
    fabric = sp.GridFabricManager(
        counted,
        show.cards,
        columns=show.columns,
        interrupt=wait_for_an_interrupt,
    )
    yield from fabric.bring_up(show.ids)
    return (
        yield from idle_then_reset(
            fabric, counted, show.faults.reset_card(UNLUCKY)
        )
    )


def everyone_tries(show, but=None):
    """Steps in which every chip `but` one is given a program that reaches
    every other of them, and runs it; and what each link carried meanwhile."""
    loaded = yield from load_the_chips(show, but)
    tried = yield from they_try(show, loaded, but)
    yield from unload_the_chips(show, loaded, but)
    return tried


def the_chips(show, but):
    """The numbers of the chips `but` one."""
    return [chip for chip in range(len(show.cards)) if chip != but]


def load_the_chips(show, but=None):
    chips = the_chips(show, but)
    return load_every_pair(
        [show.cards[chip] for chip in chips], [show.ids[chip] for chip in chips]
    )


def they_try(show, loaded, but=None):
    chips = the_chips(show, but)
    before = yield from accesses_so_far(show)
    failed = yield from pairs_that_do_not_reach(
        [show.cards[chip] for chip in chips],
        [show.ids[chip] for chip in chips],
        loaded,
    )
    # A Counter keeps what is above 0: the links that carried something.
    return Tried(
        [(chips[one], chips[other]) for one, other in failed],
        (yield from accesses_so_far(show)) - before,
    )


def unload_the_chips(show, loaded, but=None):
    for handles in loaded:
        for chip, handle in zip(the_chips(show, but), handles, strict=True):
            yield from show.cards[chip].unload(handle)


def accesses_so_far(show):
    """Steps that read what every link has carried, each way."""
    return Counter(
        {
            (sent.card, sent.neighbour): accesses_of(sent)
            for sent in (yield from show.fabric.traffic())
        }
    )


def accesses_of(sent):
    return sent.reads + sent.writes + sent.atomics


#: What the last script returned. The head node is the board's first SoC, so
#: its script runs in this process however many cores the board is placed on.
RETURNED = []


def grid_with_a_script(board, *, script, columns, cache, beside, **arguments):
    """A grid whose head node runs the script of this module of that name,
    or plays the scenario, with a key-value cache on the chips or without, and
    with a second user on the chips `beside`, if any."""

    def on_the_head_node(cards, fabric, ids):
        registers = [
            card_registers(card, window=WINDOWS_FOR_EVERY_BUS.memory)
            for card in range(len(cards))
        ]
        forwarders = []
        for each in registers:
            forwarders.append((yield from forwarder_of(each)))
        faults = GridFaults(registers, forwarders)
        show = Show(cards, fabric, ids, faults, forwarders, columns)
        steps = (
            the_scenario(script, show, cache, beside)
            if script in SCENARIOS
            else globals()[script](show)
        )
        RETURNED.append((yield from steps))

    grid(board, columns=columns, script=on_the_head_node, **arguments)


# ---- Which way everything should have gone.


def what_crosses(rows, columns, detours=None, away=()):
    """What every link carries, each way, once every chip not `away` has
    reached every other: along the row and then the column, but for the
    pairs in `detours`, which has the chips each comes to instead."""
    detours = detours or {}
    chips = [chip for chip in range(rows * columns) if chip not in away]
    carried = Counter()
    for of in chips:
        for to in chips:
            if of == to:
                continue
            corner = of - of % columns + to % columns
            plain = [to] if corner in (of, to) else [corner, to]
            at = of
            for chip in detours.get((of, to), plain):
                carried[at, chip] += ACCESSES_A_PAIR
                at = chip
    return carried


def round_the_first_link(rows, columns):
    """The ways that change when the link of chips 0 and 1 is down.

    Between the two, by chip 2, or down to the next row and back where the
    row has only them. What either sends down the other's column goes down
    its own first.
    """
    if columns > 2:
        detours = {(0, 1): [2, 1], (1, 0): [2, 0]}
    else:
        detours = {(0, 1): [2, 3, 1], (1, 0): [3, 2, 0]}
    for first in range(columns, rows * columns, columns):
        detours[0, first + 1] = [first, first + 1]
        detours[1, first] = [first + 1, first]
    return detours


def round_the_second_chip(rows, columns):
    """The ways that change when chip 1 is away: what the rest of its row
    sends down its column goes down their own first."""
    return {
        (of, first + 1): [first + of, first + 1]
        for of in range(columns)
        if of != 1
        for first in range(columns, rows * columns, columns)
    }
