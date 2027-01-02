"""🧵 The blade: a host and four accelerator cards answer a prompt, placed.

    host ══ pcie ══ card, card1, card2, card3 ═ scale_up ═╗
     ║                                                   🎭 switch
     ╚═══ switch_management ═════════════════════════════╝

The board is `socpuppet.boards.blade`'s, its six SoCs placed onto one
core, five, or two (docs/placement.md). The host's script has the four
cards answer a prompt with the small transformer, split one way or the
other, and the answer must be numpy's whatever the placement. Each run's
wall time and what crossed the scale-up link go into the test report
(`report`), for a reader to compare: no test asserts on a wall time.

What each test runs on: the answers are had with the cards on 🎭 the
Python stand-in for their firmware and on Zephyr, at every placement; the
refusals and the link's traffic with the stand-in, in one kernel. When
things go wrong, each scenario runs on both firmwares, in one kernel, and
those that do not depend on the moment on five cores too. The host is a
script throughout.
With a key-value cache on the cards (`cache=True`), a run is one token's:
the answer must be the same, what crosses the link is far less, and a
fault part way through a request costs the cards' caches, which the host
puts back.
Every run is free-running: none of these must repeat to the nanosecond,
only give the same tokens, and they do whatever the clocks do.
"""

import re
import shutil
import time

import pytest

import socpuppet as sp
from a_card_in_trouble import (
    COOL,
    RAN_WELL,
    WARM,
    the_cards_of,
    what_each_card_says,
    with_a_crash,
    with_a_warm_card,
    with_an_error,
)
from a_card_in_trouble import (
    UNLUCKY as IN_TROUBLE,
)
from card_kinds import (
    CARD_KINDS,
    KINDS_THAT_CONTAIN_A_CRASH,
    KINDS_THAT_LOOK_AT_THEIR_SENSORS,
)
from card_with_a_cpu import FIRMWARE, LOADER, ROM, boots_from_its_host
from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet import transformer
from socpuppet.blade_scenarios import (
    BEFORE_THE_FAULT,
    LATE,
    NOBODY,
    UNLUCKY,
    Faults,
    play,
)
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_firmware,
    wait_for_an_interrupt,
)
from socpuppet.boards.blade import CARDS, IDS, SHARED, blade
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.collectives import (
    finish_together,
    load_together,
    start_together,
)
from socpuppet.fabric_manager import look_until
from socpuppet.regs import accelerator_program, tensor_descriptor
from socpuppet.transformer import PROMPT, SPLITS, TOKENS, programs

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: What the host says that goes into a run's report: what went wrong, what
#: its software saw and did about it, its answer and the link's traffic.
REPORTED = ("fault", "saw", "did", "tokens", "sent")
#: How long a run may take, of the host's simulated time, before it is
#: called stuck.
STUCK = sp.ms(5000)
#: How long a run that has an engine is given to end, of simulated time,
#: before it is taken to be waiting for one: many times what it needs.
A_WHILE = sp.ms(20)
#: What the host says it did about a cache that was lost: the first words
#: of each line.
WITH_A_CACHE_LOST = ("answer with", "load", "run ")
#: A card of the second user's that nothing happens to: the one after the card
#: the users share, which is the unlucky one.
ELSEWHERE = SHARED + 1
#: What the blade is given for a second user in a scenario, with an instance
#: on each of those two.
SHARING = {"channels": 2, "engines": 2, "instances": 2}
#: What the host says of the instance on the unlucky card once it was reset.
INSTANCE_LOST = (
    f"saw card {UNLUCKY}'s other user lose its channel, and its program and "
    "its engine with it"
)
#: What it says, in such a scenario, of what each user lost and has.
OF_THE_TWO_USERS = (
    f"saw card {UNLUCKY}'s other user",
    f"saw card {ELSEWHERE}'s other user",
    "beside",
    "did load",
    "did start",
    "tokens",
)
#: With a cache, how many times the cards' programs are run to answer the
#: prompt: once for each of its tokens, and for each of the answer's but
#: the last.
RUNS_WITH_A_CACHE = len(PROMPT) + TOKENS - 1


@pytest.fixture(scope="module")
def numpy_s_answer():
    """The tokens plain numpy answers the prompt with, as letters."""
    model = transformer.Transformer()
    tokens = model.generate(transformer.encode(PROMPT), TOKENS)
    return transformer.decode(tokens)


@pytest.fixture
def the_blade(record_property):
    """Runs the blade on `cores` cores, the model split as `split` says,
    and reports the run's wall time and what crossed the link. Returns the
    run's transcript."""

    def run(split, cores, card_image=None, scenario=None, **arguments):
        started = time.perf_counter()
        board_run = sp.run_on_cores(
            blade,
            cores=cores,
            until=the_host_is_done,
            timeout=STUCK,
            split=split,
            card_image=card_image,
            scenario=scenario,
            **arguments,
        )
        wall = time.perf_counter() - started
        firmware = "Zephyr" if card_image else "the stand-in"
        record_property(
            "report",
            "\n".join(
                [
                    f"🧦 the blade, {split}"
                    f"{', with a cache' if arguments.get('cache') else ''}"
                    f"{f', {scenario}' if scenario else ''}, on {cores} "
                    f"core{'s' if cores > 1 else ''}, cards on {firmware}: "
                    f"{wall:.2f} s by the wall clock",
                    *(
                        f"   {line.text}"
                        for line in board_run.transcript.lines
                        if line.who == "host" and line.text.startswith(REPORTED)
                    ),
                ]
            ),
        )
        return board_run.transcript

    return run


@pytest.fixture
def blade_said():
    """Runs the blade that `describe` describes, and returns what its host
    said."""

    def run(describe, cores=1, **arguments):
        transcript = sp.run_on_cores(
            describe,
            cores=cores,
            until=the_host_is_done,
            timeout=STUCK,
            **arguments,
        ).transcript
        return what_the_host_said(transcript, "")

    return run


@pytest.mark.platform
class TestTheBladePlaced:
    @pytest.mark.parametrize("cores", [1, 5, 2])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_the_prompt_with_numpy_s_tokens_wherever_it_is_placed(
        self, the_blade, firmware, numpy_s_answer, split, cards_run, cores
    ):
        card_image = str(firmware(IMAGE)) if cards_run == "Zephyr" else None

        transcript = the_blade(split, cores, card_image=card_image)

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]

    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_it_with_the_same_tokens_from_a_cache_on_the_cards(
        self, the_blade, firmware, numpy_s_answer, split, cards_run, cores
    ):
        card_image = str(firmware(IMAGE)) if cards_run == "Zephyr" else None

        transcript = the_blade(split, cores, card_image=card_image, cache=True)

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]


@pytest.mark.platform
class TestTheBladeWhoseCardsHaveAChannelForEachOfTwoUsers:
    """The host's fabric manager keeps the cards, one user has the four of
    them answer the prompt, and another has one of the four answer it too,
    by itself, a run beside each of the first's."""

    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_each_is_answered_with_numpy_s_tokens(
        self, the_blade, firmware, numpy_s_answer, split, cards_run, cores
    ):
        card_image = str(firmware(IMAGE)) if cards_run == "Zephyr" else None

        transcript = the_blade(split, cores, card_image=card_image, channels=2)

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]
        assert what_the_host_said(transcript, "beside") == [
            f"card {SHARED}'s other user: {numpy_s_answer}"
        ]

    def test_each_is_answered_with_them_from_a_cache_on_the_cards_too(
        self, the_blade, numpy_s_answer
    ):
        transcript = the_blade("tensor parallel", 1, cache=True, channels=2)

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]
        assert what_the_host_said(transcript, "beside") == [
            f"card {SHARED}'s other user: {numpy_s_answer}"
        ]

    def test_only_the_card_they_share_has_a_second_channel_in_use(
        self, the_blade
    ):
        transcript = the_blade("tensor parallel", 1, channels=2)

        in_use = ["channel 1"] * CARDS
        in_use[SHARED] = "channels 1 and 2"
        assert what_the_host_said(transcript, "in use") == [
            ", ".join(
                f"card{number or ''} {channels}"
                for number, channels in enumerate(in_use)
            )
        ]

    def test_the_second_is_refused_a_program_that_other_cards_reach(
        self, the_blade
    ):
        transcript = the_blade("tensor parallel", 1, channels=2)

        (refusal,) = what_the_host_said(
            transcript, f"refused card {SHARED}'s other user"
        )
        assert "one export window" in refusal

    def test_a_card_reset_is_mended_as_on_a_blade_with_no_data_channels(
        self, the_blade, numpy_s_answer
    ):
        transcript = the_blade(
            "tensor parallel", 1, scenario="card reset", channels=2
        )

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer] * 2


@pytest.mark.platform
class TestTheBladeWhoseCardsHaveAnEngineForEachOfTwoUsers:
    """Each user has its programs activated, with an engine of their own on
    each card they are on. So one has its whole answer from the card they
    share while a run of the other's waits there for another card."""

    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_one_is_answered_while_the_other_s_run_waits_and_then_the_other_is(
        self, the_blade, firmware, numpy_s_answer, split, cards_run, cores
    ):
        transcript = the_blade(
            split, cores, channels=2, engines=2, **cards(firmware, cards_run)
        )

        assert the_host_s_lines(transcript, ("beside", "tokens")) == [
            f"beside card {SHARED}'s other user: {numpy_s_answer}",
            f"tokens {numpy_s_answer}",
        ]

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_the_fabric_manager_reads_that_card_and_the_switch_meanwhile(
        self, the_blade, firmware, cards_run
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            channels=2,
            engines=2,
            **cards(firmware, cards_run),
        )

        # Card 0's run is the one not started yet, so it has sent nothing.
        assert what_the_host_said(transcript, "meanwhile") == [
            f"the fabric manager finds card{SHARED} is number {SHARED}, and "
            "that card has sent 0 bytes"
        ]

    def test_each_is_answered_from_a_cache_on_the_cards_too(
        self, the_blade, numpy_s_answer
    ):
        transcript = the_blade(
            "tensor parallel", 1, cache=True, channels=2, engines=2
        )

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]
        assert what_the_host_said(transcript, "beside") == [
            f"card {SHARED}'s other user: {numpy_s_answer}"
        ]

    def test_only_the_card_they_share_has_no_engine_idle(self, the_blade):
        transcript = the_blade("tensor parallel", 1, channels=2, engines=2)

        idle = [1] * CARDS
        idle[SHARED] = 0
        assert what_the_host_said(transcript, "engines idle:") == [
            of_each_card(idle, engines=2)
        ]


@pytest.mark.platform
class TestTheBladeWhoseCardsHaveSeveralEngines:
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_its_one_workload_has_one_of_each_card_and_numpy_s_tokens(
        self, the_blade, firmware, numpy_s_answer, cards_run
    ):
        transcript = the_blade(
            "tensor parallel", 1, engines=3, **cards(firmware, cards_run)
        )

        assert what_the_host_said(transcript, "engines idle:") == [
            of_each_card([2] * CARDS, engines=3)
        ]
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]


@pytest.mark.platform
class TestTheBladeWhoseSecondUserHasSeveralInstances:
    """The second user has the whole model on several of the cards, each an
    instance of its own, which any request of its can go to."""

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_each_instance_answers_while_the_first_user_s_run_waits(
        self, the_blade, firmware, numpy_s_answer, cards_run
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            channels=2,
            engines=2,
            instances=CARDS,
            **cards(firmware, cards_run),
        )

        in_order = [(SHARED + n) % CARDS for n in range(CARDS)]
        assert the_host_s_lines(transcript, ("beside", "tokens")) == [
            *(
                f"beside card {number}'s other user: {numpy_s_answer}"
                for number in in_order
            ),
            f"tokens {numpy_s_answer}",
        ]

    def test_each_has_an_engine_of_its_card(self, the_blade):
        transcript = the_blade(
            "tensor parallel", 1, channels=2, engines=2, instances=CARDS
        )

        assert what_the_host_said(transcript, "engines idle:") == [
            of_each_card([0] * CARDS, engines=2)
        ]

    def test_every_engine_is_idle_again_once_the_users_have_gone(
        self, the_blade
    ):
        transcript = the_blade(
            "tensor parallel", 1, channels=2, engines=2, instances=2
        )

        assert what_the_host_said(transcript, "engines idle again:") == [
            of_each_card([2] * CARDS, engines=2)
        ]


@pytest.mark.platform
class TestTheBladeWithAThirdUser:
    """A third user wants an engine of the card the first two share."""

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_is_refused_one_until_the_second_leaves_which_goes_on_elsewhere(
        self, the_blade, firmware, numpy_s_answer, cards_run
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            channels=3,
            engines=2,
            instances=2,
            **cards(firmware, cards_run),
        )

        (refusal,) = what_the_host_said(
            transcript, f"refused card {SHARED}'s third user:"
        )
        assert "NO_ENGINE" in refusal
        assert what_the_host_said(transcript, "did") == [
            f"take card {SHARED}'s other user off it, which has 1 of its 2 "
            "instances left"
        ]
        assert what_the_host_said(transcript, "then") == [
            f"card {SHARED}'s third user: {numpy_s_answer}",
            f"card {SHARED + 1}'s other user: {numpy_s_answer}",
        ]

    def test_is_refused_nothing_by_a_card_with_an_engine_for_each(
        self, the_blade, numpy_s_answer
    ):
        transcript = the_blade("tensor parallel", 1, channels=3, engines=3)

        third = f"refused card {SHARED}'s third user"
        assert what_the_host_said(transcript, third) == []
        assert what_the_host_said(transcript, "then") == [
            f"card {number}'s {user} user: {numpy_s_answer}"
            for number, user in ((SHARED, "third"), (SHARED, "other"))
        ]


@pytest.mark.platform
class TestARunBesideOneThatWaitsForAnotherCard:
    """What the blade's two users have of a second engine: the same steps on
    cards with one, and with two."""

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize(
        ("engines", "answered_beside"), [(1, False), (2, True)]
    )
    def test_is_answered_beside_it_only_if_the_card_has_an_engine_for_each(
        self, firmware, numpy_s_answer, cards_run, engines, answered_beside
    ):
        beside, afterwards = a_run_beside_one_that_waits(
            engines, firmware(IMAGE) if cards_run == "Zephyr" else None
        )

        assert beside is answered_beside
        assert afterwards == [numpy_s_answer[0]] * 2


@pytest.mark.platform
class TestTheBladeWhoseCardsBootFromTheirHost:
    # The stand-in's in one kernel, and the real programs' with a process
    # for each card.
    @pytest.mark.parametrize(
        ("cards_run", "cores"), [("the stand-in", 1), ("Zephyr", 5)]
    )
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, the_blade, firmware, numpy_s_answer, split, cards_run, cores
    ):
        transcript = the_blade(
            split, cores, **cards(firmware, cards_run, from_host=True)
        )

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]

    def test_given_a_rom_it_is_the_one_they_start_in(
        self, the_blade, firmware, numpy_s_answer, tmp_path
    ):
        # The firmware and the loader are in a directory with no ROM, so the
        # ROM can only be the one that is given.
        for program in (LOADER, FIRMWARE):
            shutil.copy(firmware(program), tmp_path)

        transcript = the_blade(
            "tensor parallel",
            1,
            boots_from_host=True,
            card_image=str(tmp_path / FIRMWARE),
            card_rom=str(firmware(ROM)),
        )

        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]


@pytest.mark.platform
class TestTheBladeInOneKernel:
    def test_a_program_loaded_before_the_fabric_is_up_is_refused(
        self, the_blade
    ):
        transcript = the_blade("tensor parallel", 1)

        (refusal,) = what_the_host_said(transcript, "refused")
        assert "fabric" in refusal

    def test_a_card_whose_link_is_held_down_is_named_and_nothing_is_answered(
        self, the_blade
    ):
        transcript = the_blade("tensor parallel", 1, held_down=2)

        refusals = what_the_host_said(transcript, "refused")
        # The board gives card n the serial number n.
        assert any("serial numbers [2]" in refusal for refusal in refusals)
        assert what_the_host_said(transcript, "tokens") == []

    def test_split_layer_by_layer_each_card_sends_each_other_its_part_after_every_block(
        self, the_blade
    ):
        transcript = the_blade("tensor parallel", 1)

        # Each token, each card sends its part of each layer's two blocks
        # to each of the three others, and adds one to a word of theirs.
        sends = TOKENS * transformer.LAYERS * 2 * (CARDS - 1)
        part = transformer.CONTEXT * transformer.WIDTH * 4
        assert what_the_host_said(transcript, "sent") == [
            f"card{number or ''}: {sends} writes, {sends} atomics, "
            f"0 reads, {sends * (part + 4)} bytes"
            for number in range(CARDS)
        ]

    def test_as_a_pipeline_each_card_but_the_last_sends_the_next_its_activations(
        self, the_blade
    ):
        transcript = the_blade("pipeline parallel", 1)

        activations = transformer.CONTEXT * transformer.WIDTH * 4
        sent = (
            f"{TOKENS} writes, {TOKENS} atomics, 0 reads, "
            f"{TOKENS * (activations + 4)} bytes"
        )
        assert what_the_host_said(transcript, "sent") == [
            f"card: {sent}",
            f"card1: {sent}",
            f"card2: {sent}",
            "card3: 0 writes, 0 atomics, 0 reads, 0 bytes",
        ]

    def test_with_a_cache_each_card_sends_one_positions_part_where_it_sent_the_contexts(
        self, the_blade
    ):
        transcript = the_blade("tensor parallel", 1, cache=True)

        # A run is one token's, and there is one for each token of the
        # prompt too: more sends, each a thirty-second the size.
        sends = RUNS_WITH_A_CACHE * transformer.LAYERS * 2 * (CARDS - 1)
        part = transformer.WIDTH * 4
        assert what_the_host_said(transcript, "sent") == [
            f"card{number or ''}: {sends} writes, {sends} atomics, "
            f"0 reads, {sends * (part + 4)} bytes"
            for number in range(CARDS)
        ]

    def test_with_a_cache_a_pipeline_hands_on_one_positions_activations(
        self, the_blade
    ):
        transcript = the_blade("pipeline parallel", 1, cache=True)

        activations = transformer.WIDTH * 4
        sent = (
            f"{RUNS_WITH_A_CACHE} writes, {RUNS_WITH_A_CACHE} atomics, "
            f"0 reads, {RUNS_WITH_A_CACHE * (activations + 4)} bytes"
        )
        assert what_the_host_said(transcript, "sent") == [
            f"card: {sent}",
            f"card1: {sent}",
            f"card2: {sent}",
            "card3: 0 writes, 0 atomics, 0 reads, 0 bytes",
        ]


@pytest.mark.platform
@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
class TestTheBladeWhenThingsGoWrong:
    """Each scenario on both firmwares. 💡 The link taken down and the card
    reset mid-job depend on the moment, so they run in one kernel; the
    others do not, and run placed onto five cores too."""

    def test_a_link_down_mid_job_ends_every_cards_run_saying_why_and_it_answers_again(
        self, the_blade, firmware, numpy_s_answer, cards_run
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            scenario="link down",
            **cards(firmware, cards_run),
        )

        saw = what_the_host_said(transcript, "saw")
        ended = [line for line in saw if "'s run ended" in line]
        assert len(ended) == CARDS
        assert all("LINK_DOWN" in line or "ABORTED" in line for line in ended)
        assert any("LINK_DOWN" in line for line in ended)
        assert f"card {UNLUCKY}'s link go down, on port {UNLUCKY}" in saw
        assert f"reset port {UNLUCKY}, and its link trained again" in (
            what_the_host_said(transcript, "did")
        )
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]

    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("boots", ["from_rom", "from_host"])
    def test_a_card_reset_is_noticed_given_its_id_and_program_again_and_it_answers(
        self, the_blade, firmware, numpy_s_answer, cards_run, boots, cores
    ):
        transcript = the_blade(
            "tensor parallel",
            cores,
            scenario="card reset",
            **cards(firmware, cards_run, **{boots: True}),
        )

        saw = what_the_host_said(transcript, "saw")
        did = what_the_host_said(transcript, "did")
        assert f"card {UNLUCKY} was reset: its program's handle is stale" in saw
        assert f"give card {UNLUCKY} its ID {IDS[UNLUCKY]:#x}" in did
        assert [line for line in did if line.startswith("load")] == [
            f"load card {UNLUCKY}'s program again"
        ]
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer] * 2

    @pytest.mark.parametrize("boots", ["from_rom", "from_host"])
    def test_a_card_reset_mid_job_loses_its_run_and_it_answers_again(
        self, the_blade, firmware, numpy_s_answer, cards_run, boots
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            scenario="card reset mid-job",
            **cards(firmware, cards_run, **{boots: True}),
        )

        saw = what_the_host_said(transcript, "saw")
        did = what_the_host_said(transcript, "did")
        assert f"card {UNLUCKY}'s run was lost to a reset of its card" in saw
        assert sum("'s run " in line for line in saw) == CARDS
        assert f"give card {UNLUCKY} its ID {IDS[UNLUCKY]:#x}" in did
        assert "load every card's program again" in did
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]

    @pytest.mark.parametrize("cores", [1, 5])
    def test_a_route_to_nobody_ends_the_job_naming_the_step_and_it_answers_after(
        self, the_blade, firmware, numpy_s_answer, cards_run, cores
    ):
        transcript = the_blade(
            "tensor parallel",
            cores,
            scenario="route to nobody",
            **cards(firmware, cards_run),
        )

        ended = [
            line
            for line in what_the_host_said(transcript, "saw")
            if "'s run ended" in line
        ]
        assert (
            f"card {UNLUCKY}'s run ended NO_ROUTE at step {the_step_naming_nobody()}"
            in ended
        )
        assert [line.split(" at step ")[0] for line in ended] == [
            f"card {number}'s run ended ABORTED"
            if number != UNLUCKY
            else f"card {number}'s run ended NO_ROUTE"
            for number in range(CARDS)
        ]
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]

    @pytest.mark.parametrize("cores", [1, 5])
    def test_a_late_card_is_brought_in_without_disturbing_the_others(
        self, the_blade, firmware, numpy_s_answer, cards_run, cores
    ):
        transcript = the_blade(
            "tensor parallel",
            cores,
            scenario="late card",
            **cards(firmware, cards_run),
        )

        saw = what_the_host_said(transcript, "saw")
        did = what_the_host_said(transcript, "did")
        assert f"card {LATE} left out of the fabric" in saw
        assert f"card {LATE}'s link come up, on port {LATE}" in saw
        assert f"give card {LATE} its ID {IDS[LATE]:#x}" in did
        assert did.count("all-reduce on cards 0, 1 and 2, as numpy adds") == 2
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]


@pytest.mark.platform
class TestWhatGoesWrongWithOneUserOfTheCardsIsNothingToTheOther:
    """The second user has the whole model on card `UNLUCKY`, and on card
    `ELSEWHERE`. Its answers are numpy's whatever becomes of the first's job, and
    it loses only what a reset takes."""

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_link_that_goes_down_leaves_it_all_it_has(
        self, the_blade, firmware, numpy_s_answer, cards_run
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            scenario="link down",
            **SHARING,
            **cards(firmware, cards_run),
        )

        answers = [
            f"beside card {number}'s other user: {numpy_s_answer}"
            for number in (UNLUCKY, ELSEWHERE)
        ]
        assert the_host_s_lines(transcript, OF_THE_TWO_USERS) == [
            # While the link is down,
            *answers,
            "did load every card's program again",
            f"tokens {numpy_s_answer}",
            # and once it is up.
            *answers,
        ]

    @pytest.mark.parametrize("cache", [False, True])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_card_reset_mid_job_takes_its_instance_there_alone(
        self, the_blade, firmware, numpy_s_answer, cards_run, cache
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            scenario="card reset mid-job",
            cache=cache,
            **SHARING,
            **cards(firmware, cards_run, from_rom=True),
        )

        assert the_host_s_lines(transcript, OF_THE_TWO_USERS) == [
            INSTANCE_LOST,
            f"beside card {ELSEWHERE}'s other user: {numpy_s_answer}",
            "did load every card's program again",
            f"did start card {UNLUCKY}'s other user again",
            f"tokens {numpy_s_answer}",
            f"beside card {ELSEWHERE}'s other user: {numpy_s_answer}",
            f"beside card {UNLUCKY}'s other user: {numpy_s_answer}",
        ]

    @pytest.mark.parametrize("cores", [1, 5])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_card_reset_between_jobs_costs_each_what_it_had_on_that_card(
        self, the_blade, firmware, numpy_s_answer, cards_run, cores
    ):
        transcript = the_blade(
            "tensor parallel",
            cores,
            scenario="card reset",
            **SHARING,
            **cards(firmware, cards_run, from_rom=True),
        )

        assert the_host_s_lines(transcript, OF_THE_TWO_USERS) == [
            f"tokens {numpy_s_answer}",
            INSTANCE_LOST,
            f"beside card {ELSEWHERE}'s other user: {numpy_s_answer}",
            f"did load card {UNLUCKY}'s program again",
            f"did start card {UNLUCKY}'s other user again",
            f"tokens {numpy_s_answer}",
            f"beside card {ELSEWHERE}'s other user: {numpy_s_answer}",
            f"beside card {UNLUCKY}'s other user: {numpy_s_answer}",
        ]


@pytest.mark.platform
class TestAScenarioForOneUserOfTheCards:
    @pytest.mark.parametrize("scenario", ["route to nobody", "late card"])
    def test_has_one_on_cards_with_room_for_two(
        self, the_blade, numpy_s_answer, scenario
    ):
        transcript = the_blade(
            "tensor parallel", 1, scenario=scenario, channels=2, engines=2
        )

        assert the_host_s_lines(transcript, ("beside", "tokens")) == [
            f"tokens {numpy_s_answer}"
        ]

    def test_is_not_played_with_a_second(self):
        steps = play(
            "late card",
            cards=[],
            fabric=None,
            faults=None,
            ids=IDS,
            split="tensor parallel",
            say=None,
            beside=[SHARED],
        )

        with pytest.raises(ValueError, match="'late card' has one user"):
            next(steps)


@pytest.mark.platform
class TestALateCardWhoseLinkTakesLongToComeUp:
    # As it may on a host outside the simulation, whose watch is timed by
    # the wall while the cards' simulation runs as fast as it can.
    def test_is_watched_for_again_and_brought_in(self, numpy_s_answer):
        said = play_the_late_card(LetUpAfterAWatch)

        assert f"did give card {LATE} its ID {IDS[LATE]:#x}" in said
        assert f"tokens {numpy_s_answer}" in said

    def test_is_given_up_on_by_name_if_it_never_does(self):
        said = play_the_late_card(NeverLetUp)

        assert "gave up" in said[-1]
        assert f"card {LATE}" in said[-1]


@pytest.mark.platform
@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
class TestTheBladeWithACacheWhenThingsGoWrong:
    """A fault part way through a request, with a key-value cache on the
    cards: the tokens so far are run through the cards again, and the
    answer is the one numpy gives. In one kernel, as the faults that depend
    on the moment are."""

    @pytest.mark.parametrize("scenario", ["link down", "card reset mid-job"])
    def test_a_fault_mid_job_costs_the_caches_and_the_tokens_so_far_are_run_again(
        self, the_blade, firmware, numpy_s_answer, cards_run, scenario
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            scenario=scenario,
            cache=True,
            **cards(firmware, cards_run, from_rom=True),
        )

        did = what_the_host_said(transcript, "did")
        assert the_order_of(did, WITH_A_CACHE_LOST) == [
            f"answer with {BEFORE_THE_FAULT} of {TOKENS} tokens, "
            f"{numpy_s_answer[:BEFORE_THE_FAULT]}",
            "load every card's program again",
            f"run {len(PROMPT) + BEFORE_THE_FAULT - 1} tokens through the "
            "cards again, for their caches",
        ]
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]

    def test_a_card_reset_between_two_tokens_has_every_card_run_the_tokens_so_far_again(
        self, the_blade, firmware, numpy_s_answer, cards_run
    ):
        transcript = the_blade(
            "tensor parallel",
            1,
            scenario="card reset",
            cache=True,
            **cards(firmware, cards_run, from_rom=True),
        )

        did = what_the_host_said(transcript, "did")
        assert the_order_of(did, WITH_A_CACHE_LOST) == [
            f"answer with {BEFORE_THE_FAULT} of {TOKENS} tokens, "
            f"{numpy_s_answer[:BEFORE_THE_FAULT]}",
            f"load card {UNLUCKY}'s program again",
            f"run {len(PROMPT) + BEFORE_THE_FAULT - 1} tokens through the "
            "cards again, for their caches",
        ]
        assert what_the_host_said(transcript, "tokens") == [numpy_s_answer]


@pytest.mark.platform
class TestTheBladeOneOfWhoseCardsIsInTrouble:
    @pytest.mark.parametrize("cores", [1, 6])
    @pytest.mark.parametrize("kind", CARD_KINDS)
    def test_an_error_is_in_the_errors_of_that_card_alone(
        self, blade_said, firmware, kind, cores
    ):
        said = blade_said(
            blade_with_an_error, cores=cores, **the_cards_of(kind, firmware)
        )

        errors = what_each_card_says(said, CARDS)
        assert "ENGINE CONTAINED" in errors.pop(IN_TROUBLE)
        assert errors == ["no errors"] * len(errors)

    @pytest.mark.parametrize("kind", KINDS_THAT_CONTAIN_A_CRASH)
    def test_a_crash_leaves_its_dump_with_that_card_alone(
        self, blade_said, firmware, kind
    ):
        said = blade_said(blade_with_a_crash, **the_cards_of(kind, firmware))

        ended = what_each_card_says(said, CARDS)
        assert re.fullmatch(
            r"crashed, dumps of runs \[\d+\]", ended.pop(IN_TROUBLE)
        )
        assert ended == [RAN_WELL] * len(ended)

    @pytest.mark.parametrize("kind", KINDS_THAT_LOOK_AT_THEIR_SENSORS)
    def test_each_card_says_how_warm_it_is_itself(
        self, blade_said, firmware, kind
    ):
        said = blade_said(
            blade_with_a_warm_card, **the_cards_of(kind, firmware)
        )

        warm = [str(COOL)] * CARDS
        warm[IN_TROUBLE] = str(WARM)
        assert what_each_card_says(said, CARDS) == warm


class TestTheBladeBoard:
    def test_asked_to_split_its_model_a_way_it_does_not_know_is_refused(self):
        with pytest.raises(ValueError, match=r"'spam'.*'tensor parallel'"):
            blade(sp.Board(), split="spam")

    @pytest.mark.parametrize(
        "more",
        [
            {"split": "tensor parallel"},
            {"scenario": "card reset"},
            {"held_down": 1},
            {"cache": True},
            {"instances": 2},
        ],
    )
    def test_given_a_script_and_what_the_host_does_without_one_is_refused(
        self, more
    ):
        with pytest.raises(ValueError, match="Leave out script="):
            blade(sp.Board(), script=does_nothing, **more)

    def test_told_nothing_for_its_host_to_do_is_refused(self):
        with pytest.raises(ValueError, match=r"split=.* or a script="):
            blade(sp.Board())

    def test_has_no_card_to_give_until_it_is_placed_and_says_so(self):
        placed = blade(sp.Board(), split="tensor parallel")

        with pytest.raises(LookupError, match=r"Card 2 is not .*none.*cores=1"):
            placed[2]

    @pytest.mark.parametrize("instances", [0, CARDS + 1])
    def test_asked_for_an_instance_more_than_it_has_cards_or_none_is_refused(
        self, instances
    ):
        with pytest.raises(ValueError, match=f"{instances} instances"):
            blade(
                sp.Board(),
                split="tensor parallel",
                channels=2,
                engines=2,
                instances=instances,
            )

    def test_asked_for_instances_in_a_scenario_for_one_user_is_refused(self):
        with pytest.raises(ValueError, match="'late card', which has one"):
            blade(
                sp.Board(),
                split="tensor parallel",
                scenario="late card",
                channels=2,
                engines=2,
                instances=2,
            )

    @pytest.mark.parametrize(("channels", "engines"), [(2, 1), (0, 2)])
    def test_asked_for_instances_of_a_user_with_no_engine_of_its_own_is_refused(
        self, channels, engines
    ):
        with pytest.raises(ValueError, match="channels=2, engines=2"):
            blade(
                sp.Board(),
                split="tensor parallel",
                channels=channels,
                engines=engines,
                instances=2,
            )


def blade_with_an_error(board, **arguments):
    """A blade `with_an_error` on one of its cards."""
    with_an_error(blade, board, **arguments)


def blade_with_a_crash(board, **arguments):
    """A blade `with_a_crash` on one of its cards."""
    with_a_crash(blade, board, **arguments)


def blade_with_a_warm_card(board, **arguments):
    """A blade `with_a_warm_card` on one of its cards."""
    with_a_warm_card(blade, board, **arguments)


def does_nothing(cards, fabric, ids):
    """A script for the blade's host."""
    yield from ()


def of_each_card(idle, *, engines):
    """The host's words for so many `idle` of each card's `engines`."""
    return ", ".join(
        f"card{number or ''}: {count} of {engines}"
        for number, count in enumerate(idle)
    )


def a_run_beside_one_that_waits(engines, image):
    """Start the split model on every card but the first, which the others
    wait for, and the whole model on card `SHARED` too: nothing is activated,
    so each run has an engine if one is idle. Returns whether the whole
    model's run was over before the first card's was started, and the first
    letter each then answered with, the split model's first."""
    found = []

    def host():
        opened = yield from bring_up_the_cards()
        fabric = sp.FabricManager((yield from bring_up_the_switch()), opened)
        yield from fabric.bring_up(IDS)
        spam = []
        for card in opened:
            spam.append((yield from card.open_channel()))
        eggs = yield from opened[SHARED].open_channel()
        model = transformer.Transformer()
        split = programs("tensor parallel", model, IDS)
        whole = model.one_card()
        handles = yield from load_together(
            spam, [program.image() for program in split]
        )
        whole_model = yield from eggs.load(whole.image())
        prompt = transformer.encode(PROMPT)
        given = transformer.context(prompt)
        lengths = [program.output_length for program in split]
        waiting = yield from start_together(
            spam[1:], handles[1:], [given] * (CARDS - 1), lengths[1:]
        )
        run = yield from eggs.execute(whole_model, given, whole.output_length)
        found.append(
            (yield from look_until(lambda: eggs.finished(run), timeout=A_WHILE))
        )
        first = yield from spam[0].execute(handles[0], given, lengths[0])
        # The split model's logits are every card's: the last's will do.
        outputs = yield from finish_together(spam, [first, *waiting])
        found.append(
            [
                transformer.decode(
                    [transformer.next_token(output, after=prompt)]
                )
                for output in (outputs[-1], (yield from eggs.wait(run)))
            ]
        )

    board = accelerator(
        host=host,
        cards=CARDS,
        scale_up=True,
        firmware=(
            None
            if image
            else [scripted_firmware().script for _ in range(CARDS)]
        ),
        channels=2,
        engines=engines,
    )
    board.platform.build()
    for card in board.cards if image else ():
        load_firmware(board.platform, image, via=card.cpu.socket)
    board.platform.run_until(lambda: len(found) == 2, timeout=STUCK)
    return found


def play_the_late_card(faults_of):
    """Play the late card's scenario on the stand-in's blade, what goes wrong
    done by a `faults_of`. Returns what the host said, the last line being
    "done", or that it gave up and why."""
    said = []

    def say(line):
        yield from ()
        said.append(line)

    def host():
        opened = yield from bring_up_the_cards()
        switch = yield from bring_up_the_switch()
        faults = faults_of(
            [card_registers(number) for number in range(CARDS)], switch
        )
        fabric = AManagerThatTells(
            faults, switch, opened, interrupt=wait_for_an_interrupt
        )
        try:
            yield from play(
                "late card",
                opened,
                fabric,
                faults,
                ids=IDS,
                split="tensor parallel",
                say=say,
            )
        except TimeoutError as failure:
            said.append(f"gave up: {failure}")

    board = accelerator(
        host=host,
        cards=CARDS,
        scale_up=True,
        firmware=[scripted_firmware().script for _ in range(CARDS)],
    )
    board.platform.build()
    board.platform.run_until(
        lambda: said and said[-1].startswith(("done", "gave up")),
        timeout=2 * STUCK,
    )
    return said


class LetUpAfterAWatch(Faults):
    """🎭 A blade whose links take long to come back: one that is let up is
    so only once the manager has next finished a watch (`watched`)."""

    def __init__(self, cards, switch):
        super().__init__(cards, switch)
        self._late = []

    def let_up(self, port):
        yield from ()
        self._late.append(port)

    def watched(self):
        while self._late:
            yield from super().let_up(self._late.pop())


class NeverLetUp(LetUpAfterAWatch):
    """🎭 A blade whose link, once down, stays down."""

    def watched(self):
        yield from ()


class AManagerThatTells(sp.FabricManager):
    """A fabric manager that tells `faults` each time it has watched."""

    def __init__(self, faults, switch, cards, **arguments):
        super().__init__(switch, cards, **arguments)
        self._faults = faults

    def watch(self, **arguments):
        changed = yield from super().watch(**arguments)
        yield from self._faults.watched()
        return changed


def cards(firmware, cards_run, *, from_rom=False, from_host=False):
    """What the blade is given for its cards' firmware: nothing for the
    stand-in, or Zephyr's image, and with `from_rom` the ROM it boots from
    too. Or `from_host`, that its cards have no flash and boot from it."""
    if from_host:
        return boots_from_its_host(firmware, cards_run)
    if cards_run == "the stand-in":
        return {}
    return {
        "card_image": str(firmware(IMAGE)),
        **(
            {"card_rom": str(firmware(ROM_FOR_A_32_BIT_CPU))}
            if from_rom
            else {}
        ),
    }


def the_host_s_lines(transcript, starts):
    """What the host said that starts with one of `starts`, in order."""
    return [
        line.text
        for line in transcript.lines
        if line.who == "host" and line.text.startswith(starts)
    ]


def the_order_of(did, starts):
    """The lines of `did` that start with one of `starts`, in their order."""
    return [line for line in did if line.startswith(starts)]


def the_step_naming_nobody():
    """The first step of the unlucky card's program that names `NOBODY`:
    the first where its program for the blade's IDs and for IDs with
    `NOBODY` in the late card's place differ."""
    model = transformer.Transformer()
    wrong = list(IDS)
    wrong[LATE] = NOBODY
    right = programs("tensor parallel", model, IDS)[UNLUCKY].image()
    mistaken = programs("tensor parallel", model, wrong)[UNLUCKY].image()
    steps_at = int.from_bytes(
        right[accelerator_program.STEPS_OFFSET :][:4], "little"
    )
    differs_at = next(
        at
        for at, (a, b) in enumerate(zip(right, mistaken, strict=True))
        if a != b
    )
    return (differs_at - steps_at) // tensor_descriptor.SIZE


def the_host_is_done(transcript):
    return bool(what_the_host_said(transcript, "done"))


def what_the_host_said(transcript, about):
    """What the host's console said after `about` on each line that has it."""
    return [
        line.text.removeprefix(about).strip()
        for line in transcript.lines
        if line.who == "host" and line.text.startswith(about)
    ]
