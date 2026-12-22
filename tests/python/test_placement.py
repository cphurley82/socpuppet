"""🧵 A board of several SoCs, described once and placed onto a budget of cores.

A board says what its SoCs are and what joins them, and `sp.run_on_cores`
places it: with a core for each SoC, each gets a process of its own; with
fewer, neighbours share a process and its kernel, joined there directly,
and only a link that leaves a process is a process bridge.
"""

import os
import time

import pytest

import socpuppet as sp
from boards_of_several_socs import (
    SWITCH_PORT,
    WRITTEN,
    a_scale_up_port_and_a_switch,
    a_script_a_relay_and_a_ram,
    a_script_and_a_ram,
)
from processes import (
    ended_or_killed,
    ends_within,
    killed_at_the_end,
    start_python,
)


class TestPlacingSocsOntoABudgetOfCores:
    def test_with_a_core_for_each_soc_each_has_a_process_of_its_own(self):
        assert sp.place_onto_cores(["host", "ssd0", "ssd1"], cores=3) == (
            ("host",),
            ("ssd0",),
            ("ssd1",),
        )

    def test_with_fewer_cores_neighbours_share_runs_of_nearly_equal_size(
        self,
    ):
        # 🎓 Eight into three is three, three and two, as the blade spike
        # placed them: the SoCs in the order the board lists them, so that
        # neighbours in the list share a kernel.
        assert sp.place_onto_cores(list("abcdefgh"), cores=3) == (
            ("a", "b", "c"),
            ("d", "e", "f"),
            ("g", "h"),
        )

    def test_a_budget_of_one_is_one_kernel(self):
        assert sp.place_onto_cores(["host", "ssd"], cores=1) == (
            ("host", "ssd"),
        )

    def test_cores_beyond_one_for_each_soc_go_unused(self):
        assert sp.place_onto_cores(["host", "ssd"], cores=8) == (
            ("host",),
            ("ssd",),
        )

    def test_a_budget_of_no_cores_is_refused(self):
        with pytest.raises(ValueError, match="at least one core"):
            sp.place_onto_cores(["host"], cores=0)


#: The blade's SoCs, in the order it lists them.
BLADE = ["host", "switch", "card", "card1", "card2", "card3"]


class TestPlacingSocsOntoSeveralMachines:
    # 🎓 Placed as onto every machine's cores at once, and the processes
    # then fill the machines in order, this one first: neighbours in the
    # board's list share a machine as they share a kernel.
    @pytest.mark.parametrize(
        ("cores", "placed"),
        [
            pytest.param(
                [2, 4],
                (
                    (("host",), ("switch",)),
                    (("card",), ("card1",), ("card2",), ("card3",)),
                ),
                id="a core for each SoC",
            ),
            pytest.param(
                [1, 2],
                (
                    (("host", "switch"),),
                    (("card", "card1"), ("card2", "card3")),
                ),
                id="fewer cores than SoCs",
            ),
        ],
    )
    def test_each_machine_holds_a_process_for_each_of_its_cores_in_the_board_s_order(
        self, cores, placed
    ):
        assert sp.place_onto_machines(BLADE, cores=cores) == placed

    def test_a_machine_past_the_last_soc_holds_none(self):
        assert sp.place_onto_machines(["host", "ssd"], cores=[2, 4]) == (
            (("host",), ("ssd",)),
            (),
        )

    def test_a_machine_of_no_cores_is_refused(self):
        with pytest.raises(ValueError, match="machine 1 was given 0 cores"):
            sp.place_onto_machines(BLADE, cores=[2, 0])


@pytest.mark.platform
class TestAScriptWritingToARamOnAnotherSoc:
    @pytest.mark.parametrize("cores", [1, 2])
    def test_reads_back_what_it_wrote_whatever_the_budget(
        self, cores, tmp_path
    ):
        run = run_the_script_and_the_ram(cores, tmp_path)

        assert the_script_said(run.transcript) == [f"read {WRITTEN:#x}"]

    def test_on_one_core_the_ram_is_in_this_process(self, tmp_path):
        run_the_script_and_the_ram(1, tmp_path)

        assert the_ram_s_process(tmp_path) == os.getpid()

    def test_on_two_cores_the_ram_is_in_a_process_of_its_own(self, tmp_path):
        run = run_the_script_and_the_ram(2, tmp_path)

        assert the_ram_s_process(tmp_path) != os.getpid()
        assert run.placement == (("script",), ("ram",))

    def test_a_far_process_ends_when_the_process_that_started_it_goes_even_stuck(
        self, tmp_path
    ):
        ram = tmp_path / "ram"
        starter = start_python(
            f"""
            import socpuppet as sp
            from boards_of_several_socs import a_script_and_a_ram
            sp.run_on_cores(a_script_and_a_ram, cores=2, until=lambda _: False,
                            ram_writes_its_process_to={str(ram)!r},
                            ram_s_process_sticks=True)
            """
        )
        with ended_or_killed(starter):
            # Time to start Python and import socpuppet, on a busy machine.
            far = the_process_written_to(ram, within_seconds=30)
        assert far != starter.pid

        with killed_at_the_end(far):
            # Far more than the end of its standard input takes to come.
            assert ends_within(far, seconds=10)

    def test_a_far_process_that_ends_badly_fails_the_run_naming_its_socs(
        self, tmp_path
    ):
        with pytest.raises(
            RuntimeError, match="holding ram ended with status 3"
        ):
            run_the_script_and_the_ram(2, tmp_path, ram_s_process_ends_with=3)


@pytest.mark.platform
class TestAScriptWritingToARamTwoLinksAway:
    # 🎓 The goodbyes pass outward along the chain from this process.
    @pytest.mark.parametrize("cores", [1, 2, 3])
    def test_reads_back_what_it_wrote_and_every_process_ends(self, cores):
        run = run_until_the_script_has_spoken(a_script_a_relay_and_a_ram, cores)

        assert the_script_said(run.transcript) == [f"read {WRITTEN:#x}"]


@pytest.mark.platform
class TestACardsScaleUpPortWithTheSwitchOnAnotherSoc:
    # 🎓 Training is a message of the link's own, an extension of the
    # access: a bridge that did not carry it would leave the link down.
    @pytest.mark.parametrize("cores", [1, 2])
    def test_trains_the_link_and_finds_its_port_whatever_the_budget(
        self, cores
    ):
        run = run_until_the_script_has_spoken(
            a_scale_up_port_and_a_switch, cores
        )

        assert the_script_said(run.transcript) == [f"up on port {SWITCH_PORT}"]


def run_the_script_and_the_ram(cores, tmp_path, **arguments):
    """Runs the script and the RAM on `cores` cores until the script speaks."""
    return run_until_the_script_has_spoken(
        a_script_and_a_ram,
        cores,
        ram_writes_its_process_to=str(tmp_path / "ram"),
        **arguments,
    )


def run_until_the_script_has_spoken(describe, cores, **arguments):
    """Runs the board `describe` on `cores` cores until its script speaks."""
    return sp.run_on_cores(
        describe,
        cores=cores,
        until=lambda transcript: bool(the_script_said(transcript)),
        **arguments,
    )


def the_process_written_to(file, within_seconds):
    """The id of the process written to `file`, once it has been."""
    deadline = time.monotonic() + within_seconds
    while not file.exists() or not file.read_text():
        assert time.monotonic() < deadline, f"nothing was written to {file}"
        time.sleep(0.01)
    return int(file.read_text())


def the_ram_s_process(tmp_path):
    """The id of the process the RAM's SoC was built in."""
    return int((tmp_path / "ram").read_text())


def the_script_said(transcript):
    """What the script's console has said, line by line."""
    return [line.text for line in transcript.lines if line.who == "script"]
