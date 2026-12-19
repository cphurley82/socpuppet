"""🧵 The blade: a host and four accelerator cards answer a prompt, placed.

    host ══ pcie ══ card, card1, card2, card3 ═ scale_up ═╗
     ║                                                   🎭 switch
     ╚═══ pcie_switch ═══════════════════════════════════╝

The board is `socpuppet.boards.blade`'s, its six SoCs placed onto one
core, five, or two (docs/placement.md). The host's script has the four
cards answer a prompt with the small transformer, split one way or the
other, and the answer must be numpy's whatever the placement. Each run's
wall time and what crossed the scale-up link go into the test report
(`report`), for a reader to compare: no test asserts on a wall time.

What each test runs on: the answers are had with the cards on 🎭 the
Python stand-in for their firmware and on Zephyr, at every placement; the
refusals and the link's traffic with the stand-in, in one kernel. The
host is a script throughout.
Every run is free-running: none of these must repeat to the nanosecond,
only give the same tokens, and they do whatever the clocks do.
"""

import time

import pytest

import socpuppet as sp
from socpuppet import transformer
from socpuppet.boards.blade import (
    CARDS,
    PROMPT,
    SPLITS,
    TOKENS,
    blade,
)

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: How long a run may take, of the host's simulated time, before it is
#: called stuck.
STUCK = sp.ms(5000)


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

    def run(split, cores, card_image=None, **arguments):
        started = time.perf_counter()
        board_run = sp.run_on_cores(
            blade,
            cores=cores,
            until=the_host_is_done,
            timeout=STUCK,
            split=split,
            card_image=card_image,
            **arguments,
        )
        wall = time.perf_counter() - started
        firmware = "Zephyr" if card_image else "the stand-in"
        record_property(
            "report",
            "\n".join(
                [
                    f"🧦 the blade, {split}, on {cores} "
                    f"core{'s' if cores > 1 else ''}, cards on {firmware}: "
                    f"{wall:.2f} s by the wall clock",
                    *(
                        f"   {line}"
                        for line in what_the_host_said(
                            board_run.transcript, "sent"
                        )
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


class TestTheBladeBoard:
    def test_asked_to_split_its_model_a_way_it_does_not_know_is_refused(self):
        with pytest.raises(ValueError, match=r"'spam'.*'tensor parallel'"):
            blade(sp.Board(), split="spam")


def the_host_is_done(transcript):
    return bool(what_the_host_said(transcript, "done"))


def what_the_host_said(transcript, about):
    """What the host's console said after `about` on each line that has it."""
    return [
        line.text.removeprefix(about).strip()
        for line in transcript.lines
        if line.who == "host" and line.text.startswith(about)
    ]
