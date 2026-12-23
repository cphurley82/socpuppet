"""🧵 A placed board across machines, each machine's SoCs on its own cores.

`sp.run_on_cores(..., other_machines=[...])` places a board onto this
machine's cores and each other machine's (`sp.place_onto_machines`),
starts each far process on its machine, and carries every link between
two processes over SIL Kit, whose registry this run starts where the other
machines reach it (docs/placement.md). Here each other machine is 🎭 a
stand-in, processes of this one that share nothing with the run's but the
network (`another_machine.py`).
"""

from pathlib import Path

import pytest

import socpuppet as sp
from another_machine import AStandInMachine
from boards_of_several_socs import WRITTEN, a_script_and_a_ram
from grid_talk import (
    A_GRID_IS_STUCK,
    EACH_WAY,
    every_pair,
    the_answer,
    the_head_node_is_done,
    the_head_node_said,
    what_was_reached,
    what_was_sent,
)
from processes import children_of_this_process
from socpuppet import _core, transformer
from socpuppet.boards.blade import blade
from socpuppet.boards.grid import grid
from socpuppet.boards.grid_model import grid_model
from socpuppet.transformer import PROMPT, SPLITS, TOKENS

needs_silkit = pytest.mark.skipif(
    not _core.has_silkit,
    reason="this build has no SIL Kit: see docs/setup.md, step 7",
)

#: Each run across machines is made free-running, and in step.
paces = pytest.mark.parametrize(
    "in_step", [False, True], ids=["running free", "in step"]
)


@needs_silkit
@pytest.mark.platform
class TestAScriptWritingToARamOnAnotherMachine:
    @paces
    def test_reads_back_what_it_wrote_from_a_process_there(
        self, tmp_path, in_step
    ):
        there = AStandInMachine(cores=1, directory=tmp_path)

        run = sp.run_on_cores(
            a_script_and_a_ram,
            cores=1,
            other_machines=[there],
            until=lambda transcript: bool(what("script", transcript)),
            in_step=in_step,
            # A path from where the RAM's process runs: there, if it is.
            ram_writes_its_process_to="ram",
        )

        assert what("script", run.transcript) == [f"read {WRITTEN:#x}"]
        assert (there.directory / "ram").is_file()

    def test_a_process_there_that_ends_badly_fails_the_run_naming_its_machine(
        self, tmp_path
    ):
        with pytest.raises(
            RuntimeError,
            match="holding ram, on the stand-in machine, ended with status 3",
        ):
            sp.run_on_cores(
                a_script_and_a_ram,
                cores=1,
                other_machines=[AStandInMachine(cores=1, directory=tmp_path)],
                until=lambda transcript: bool(what("script", transcript)),
                ram_writes_its_process_to="ram",
                ram_s_process_ends_with=3,
            )


@needs_silkit
@pytest.mark.platform
class TestTheBladeWithItsCardsOnAnotherMachine:
    # 🎓 The host and the switch on two cores here, a card on each of four
    # cores there: every PCIe link and every scale-up link crosses.
    @paces
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, tmp_path, firmware, split, cards_run, in_step
    ):
        card_image = (
            str(firmware(CARD_IMAGE)) if cards_run == "Zephyr" else None
        )

        run = sp.run_on_cores(
            blade,
            cores=2,
            other_machines=[AStandInMachine(cores=4, directory=tmp_path)],
            until=lambda transcript: bool(the_host_said(transcript, "done")),
            timeout=STUCK,
            in_step=in_step,
            split=split,
            card_image=card_image,
        )

        assert the_host_said(run.transcript, "tokens") == [numpy_s_answer()]


@needs_silkit
@pytest.mark.platform
@pytest.mark.long
class TestAnEightByEightGridWithFourOfItsRowsOnAnotherMachine:
    # 🎓 Sixty-five SoCs on eight cores are the head node and row 0, and
    # then a row to a process: four here and four there. Every chip here
    # has a link to each of the four chips of its column there, so 128
    # scale-up links cross to the other machine, and 32 PCIe links, from
    # the head node to each chip there.
    @pytest.mark.parametrize("chips_run", ["the stand-in", "Zephyr"])
    def test_answers_the_prompt_with_numpy_s_tokens_and_no_chip_forwards(
        self, tmp_path, firmware, chips_run
    ):
        card_image = (
            str(firmware(CARD_IMAGE)) if chips_run == "Zephyr" else None
        )

        run = sp.run_on_cores(
            grid_model,
            cores=4,
            other_machines=[AStandInMachine(cores=4, directory=tmp_path)],
            until=the_head_node_is_done,
            timeout=A_GRID_IS_STUCK,
            rows=8,
            columns=8,
            card_image=card_image,
        )

        said = the_head_node_said(run.transcript)
        assert the_answer(said) == [numpy_s_answer()]
        # Sixty-four chips with seven neighbours along the row and seven
        # along the column.
        assert list(what_was_sent(said).values()) == [EACH_WAY] * (64 * 14)


@needs_silkit
@pytest.mark.platform
class TestAMachineThatCannotHoldItsPart:
    """Each other machine is asked first whether it can hold its part of the
    board, and one that cannot is refused before anything starts, saying
    what it lacks and how to give it."""

    def test_whose_python_cannot_import_socpuppet_is_refused(self, tmp_path):
        # 💡 This Python finds socpuppet by its path alone: the checkout's
        # is not installed into it.
        there = AStandInMachine(cores=1, directory=tmp_path, python_path=[])
        before = children_of_this_process()

        with pytest.raises(
            RuntimeError, match=r"the stand-in machine.*cannot import socpuppet"
        ):
            run_the_script_and_the_ram_on(there)

        assert children_of_this_process() == before

    def test_whose_python_cannot_import_the_board_is_refused(self, tmp_path):
        python_only = [str(Path(sp.__file__).parents[1])]
        there = AStandInMachine(
            cores=1, directory=tmp_path, python_path=python_only
        )

        with pytest.raises(
            RuntimeError,
            match=r"cannot import the board's function "
            r"boards_of_several_socs:a_script_and_a_ram",
        ):
            run_the_script_and_the_ram_on(there)

    def test_without_a_file_the_board_is_given_is_refused_naming_it(
        self, tmp_path, firmware, monkeypatch
    ):
        image = firmware(CARD_IMAGE)
        # A path from the directory each machine runs in: the image's,
        # here, and one without it there.
        monkeypatch.chdir(image.parent)

        with pytest.raises(RuntimeError, match=rf"no file {CARD_IMAGE}"):
            sp.run_on_cores(
                blade,
                cores=2,
                other_machines=[AStandInMachine(cores=1, directory=tmp_path)],
                until=lambda transcript: True,
                split=SPLITS[0],
                card_image=image.name,
            )

    def test_given_more_cores_than_it_has_is_refused(self, tmp_path):
        it_has = AStandInMachine(cores=1, directory=tmp_path).cores_it_has()
        there = AStandInMachine(cores=it_has + 1, directory=tmp_path)

        with pytest.raises(
            RuntimeError,
            match=rf"has {it_has} cores, and was given {it_has + 1}",
        ):
            run_the_script_and_the_ram_on(there)

    def test_that_cannot_be_asked_is_refused_saying_what_it_said(
        self, tmp_path
    ):
        there = AnUnreachableMachine(cores=1, directory=tmp_path)

        with pytest.raises(
            RuntimeError, match=r"status 255, saying 'ssh: .* refused'"
        ):
            run_the_script_and_the_ram_on(there)


class AnUnreachableMachine(AStandInMachine):
    """A machine whose command fails as ssh does when it cannot reach it."""

    def command(self, arguments):
        return [
            "sh",
            "-c",
            "echo 'ssh: connect to host spam port 22: Connection refused' >&2;"
            " exit 255",
        ]


@needs_silkit
@pytest.mark.platform
class TestAMachineWhoseProcessesAreAllowedFewerDescriptorsThanTheirLinksTake:
    # 🎓 A process there starts with what its machine allows it, whatever
    # this one has: 256 descriptors on macOS, until it raises that itself.
    # Of a 4 by 4 grid on a core here and one there, two rows are there,
    # and 24 links cross, each of which takes the process there a
    # descriptor or two over SIL Kit: more than the 40 it starts with.
    def test_have_them_raise_what_they_are_allowed_and_run(self, tmp_path):
        there = AMachineOfFewDescriptors(cores=1, directory=tmp_path)

        run = sp.run_on_cores(
            grid,
            cores=1,
            other_machines=[there],
            until=the_head_node_is_done,
            timeout=A_GRID_IS_STUCK,
            rows=4,
            columns=4,
        )

        assert what_was_reached(the_head_node_said(run.transcript)) == (
            every_pair(4, 4)
        )


class AMachineOfFewDescriptors(AStandInMachine):
    """A machine whose processes start allowed 40 descriptors, and may
    raise that as far as this machine's processes may."""

    def command(self, arguments):
        return [
            "sh",
            "-c",
            'ulimit -S -n 40 && exec "$@"',
            "sh",
            *super().command(arguments),
        ]


class TestALocalSocketAcrossMachines:
    def test_is_refused_saying_that_sil_kit_carries_a_board_across(
        self, tmp_path
    ):
        with pytest.raises(ValueError, match=r"a local socket.*SIL Kit"):
            sp.run_on_cores(
                a_script_and_a_ram,
                cores=1,
                other_machines=[AStandInMachine(cores=1, directory=tmp_path)],
                pipe="socket",
                until=lambda transcript: True,
                ram_writes_its_process_to="ram",
            )


#: The cards' firmware, built for their board, and how long a blade's run
#: may take of the host's simulated time before it is called stuck: as in
#: test_blade.py.
CARD_IMAGE = "accelerator_socpuppet_accelerator.elf"
STUCK = sp.ms(5000)


def numpy_s_answer():
    """The tokens plain numpy answers the blade's prompt with, as letters."""
    model = transformer.Transformer()
    return transformer.decode(
        model.generate(transformer.encode(PROMPT), TOKENS)
    )


def the_host_said(transcript, about):
    """What the host's console said after `about`, on each line that has it."""
    return [
        line.text.removeprefix(about).strip()
        for line in transcript.lines
        if line.who == "host" and line.text.startswith(about)
    ]


def run_the_script_and_the_ram_on(there):
    """Runs the script here and the RAM on the machine `there`."""
    return sp.run_on_cores(
        a_script_and_a_ram,
        cores=1,
        other_machines=[there],
        until=lambda transcript: bool(what("script", transcript)),
        ram_writes_its_process_to="ram",
    )


def what(who, transcript):
    """What `who`'s console said, line by line."""
    return [line.text for line in transcript.lines if line.who == who]
