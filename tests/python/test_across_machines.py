"""🧵 A placed board across machines, each machine's SoCs on its own cores.

`sp.run_on_cores(..., other_machines=[...])` places a board onto this
machine's cores and each other machine's (`sp.place_onto_machines`),
starts each far process on its machine, and carries every link between
two processes over SIL Kit, whose registry this run starts where the other
machines reach it (docs/placement.md). Here each other machine is 🎭 a
stand-in, processes of this one that share nothing with the run's but the
network (`another_machine.py`).
"""

import pytest

import socpuppet as sp
from another_machine import AStandInMachine
from boards_of_several_socs import WRITTEN, a_script_and_a_ram
from socpuppet import _core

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


def what(who, transcript):
    """What `who`'s console said, line by line."""
    return [line.text for line in transcript.lines if line.who == who]
