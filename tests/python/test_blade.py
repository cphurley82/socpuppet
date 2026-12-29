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

import shutil
import time

import pytest

import socpuppet as sp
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
#: What the host says it did about a cache that was lost: the first words
#: of each line.
WITH_A_CACHE_LOST = ("answer with", "load", "run ")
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


class TestTheBladeBoard:
    def test_asked_to_split_its_model_a_way_it_does_not_know_is_refused(self):
        with pytest.raises(ValueError, match=r"'spam'.*'tensor parallel'"):
            blade(sp.Board(), split="spam")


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
