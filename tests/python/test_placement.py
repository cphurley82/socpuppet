"""🧵 A board of several SoCs, described once and placed onto a budget of cores.

A board says what its SoCs are and what joins them, and `sp.run_on_cores`
places it: with a core for each SoC, each gets a process of its own; with
fewer, neighbours share a process and its kernel, joined there directly,
and only a link that leaves a process is a process bridge.
"""

import contextlib
import os
import signal
import time

import pytest

import socpuppet as sp
from boards_of_several_socs import (
    SWITCH_PORT,
    WRITTEN,
    Ear,
    a_scale_up_port_and_a_switch,
    a_script_a_relay_and_a_ram,
    a_script_and_a_ram,
    two_scripts_with_no_link,
    two_socs_each_with_an_ear,
)
from grid_talk import every_pair, what_was_reached
from processes import (
    ended_or_killed,
    ends_within,
    killed_at_the_end,
    run_python,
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
class TestABoardWhoseCallerAsksWhenItIsLoaded:
    # 🐧 A guest is started once the cards it will find are being served.
    @pytest.mark.parametrize("cores", [1, 2])
    def test_is_told_once_every_soc_is_and_before_it_runs(
        self, cores, tmp_path
    ):
        loaded = tmp_path / "loaded"
        happened = []

        def asked(transcript):
            happened.append("ran")
            return bool(the_script_said(transcript))

        sp.run_on_cores(
            a_script_and_a_ram,
            cores=cores,
            until=asked,
            once_loaded=lambda _: happened.append(
                "told, loaded" if loaded.exists() else "told, not loaded"
            ),
            ram_says_it_is_loaded_in=str(loaded),
        )

        assert happened.index("told, loaded") < happened.index("ran")

    def test_is_not_told_of_a_board_that_cannot_be_and_the_run_names_the_soc(
        self, tmp_path
    ):
        with pytest.raises(RuntimeError, match="holding ram ended with status"):
            run_the_script_and_the_ram(
                2,
                tmp_path,
                once_loaded=lambda _: pytest.fail("it was not loaded"),
                ram_cannot_be_loaded=True,
            )


@pytest.mark.platform
class TestASocToldALineByTheCallerOfTheRun:
    @pytest.mark.parametrize("cores", [1, 2])
    def test_hears_it_in_whichever_process_it_is(self, cores, tmp_path):
        file = tmp_path / "heard"
        heard = []

        # The run is not to end before the RAM's process has heard it.
        def tell_the_ram(tell):
            tell("ram", "spam")
            heard.append(what_is_written_to(file, within_seconds=30))

        run_until_the_script_has_spoken(
            a_script_and_a_ram,
            cores,
            once_loaded=tell_the_ram,
            ram_writes_what_it_hears_to=str(file),
        )

        assert heard == ["spam"]

    def test_that_hears_nothing_is_an_error_naming_it(self):
        with pytest.raises(ValueError, match="ram was told 'spam'"):
            run_until_the_script_has_spoken(
                a_script_and_a_ram,
                1,
                once_loaded=lambda tell: tell("ram", "spam"),
            )

    def test_whose_process_has_gone_leaves_the_run_to_say_so(self, tmp_path):
        def tell_it_once_it_has_gone(tell):
            ram = the_ram_s_process(tmp_path)
            os.kill(ram, signal.SIGKILL)
            os.waitid(os.P_PID, ram, os.WEXITED | os.WNOWAIT)
            tell("ram", "spam")

        with pytest.raises(RuntimeError, match=r"far end .* went away"):
            run_the_script_and_the_ram(
                2, tmp_path, once_loaded=tell_it_once_it_has_gone
            )

    # 🎓 A line comes from outside the simulation, at no step's end.
    @pytest.mark.parametrize("cores", [1, 2])
    def test_in_step_is_refused(self, cores, tmp_path):
        with pytest.raises(ValueError, match="ram was told 'spam' in step"):
            run_until_the_script_has_spoken(
                a_script_and_a_ram,
                cores,
                in_step=True,
                once_loaded=lambda tell: tell("ram", "spam"),
                ram_writes_what_it_hears_to=str(tmp_path / "heard"),
            )


@pytest.mark.platform
class TestAScriptWritingToARamTwoLinksAway:
    # 🎓 The goodbyes pass outward along the chain from this process.
    @pytest.mark.parametrize("cores", [1, 2, 3])
    def test_reads_back_what_it_wrote_and_every_process_ends(self, cores):
        run = run_until_the_script_has_spoken(a_script_a_relay_and_a_ram, cores)

        assert the_script_said(run.transcript) == [f"read {WRITTEN:#x}"]


@pytest.mark.platform
class TestARunWithAFarEndOfItsCallersOutsideTheSimulation:
    # 🧵 What tells the program that runs the board to stop is one.
    @pytest.mark.parametrize("cores", [1, 2])
    def test_hears_it_whatever_the_budget(self, cores, tmp_path):
        with told({"caller": b"spam"}, tmp_path):
            sp.run_on_cores(
                a_script_and_a_ram,
                cores=cores,
                until=lambda transcript: (
                    bool(heard(tmp_path)) and bool(the_script_said(transcript))
                ),
                far_ends=[Ear(tmp_path / "caller")],
            )

        assert heard(tmp_path) == {"caller": b"spam"}


@pytest.mark.platform
class TestSocsWithFarEndsOutsideTheSimulation:
    # 🐧 A QEMU guest's socket is one: what comes on it comes from no SoC.
    @pytest.mark.parametrize("cores", [1, 2])
    def test_each_hears_its_own_whatever_the_budget(self, cores, tmp_path):
        with told({"script": b"spam", "ram": b"eggs"}, tmp_path):
            sp.run_on_cores(
                two_socs_each_with_an_ear,
                cores=cores,
                until=lambda _: len(heard(tmp_path)) == 2,
                directory=str(tmp_path),
            )

        assert heard(tmp_path) == {"script": b"spam", "ram": b"eggs"}

    # 🎓 They keep to the wall, and a step's end is a simulated moment.
    @pytest.mark.parametrize("cores", [1, 2])
    def test_in_step_are_refused_before_anyone_is_told_they_are_loaded(
        self, cores, tmp_path
    ):
        with (
            told({"script": b"spam", "ram": b"eggs"}, tmp_path),
            pytest.raises(ValueError, match="cannot run in step"),
        ):
            sp.run_on_cores(
                two_socs_each_with_an_ear,
                cores=cores,
                until=lambda _: True,
                in_step=True,
                once_loaded=lambda _: pytest.fail("they were not refused"),
                directory=str(tmp_path),
            )


@pytest.mark.platform
class TestSocsWithNoLinkBetweenThem:
    # 🎓 The goodbyes go along the links, so a process that no link reaches
    # would not know when the run is over.
    def test_run_in_one_process(self):
        run = run_until_the_script_has_spoken(two_scripts_with_no_link, 1)

        assert "alone" in the_script_said(run.transcript)

    def test_are_refused_in_two_naming_the_one_that_is_not_reached(self):
        with pytest.raises(ValueError, match="No link joins other to script"):
            run_until_the_script_has_spoken(two_scripts_with_no_link, 2)


class TestAProcessAllowedFewerDescriptorsThanItsBoardHasLinksBetweenProcesses:
    # 🎓 A process may have so many descriptors open, and may raise that
    # itself as far as a second limit. macOS starts a process at 256. A 4
    # by 4 grid with a core for each SoC has 64 links between processes,
    # each a socket with two ends.
    def test_raises_what_it_is_allowed_and_runs(self):
        said = run_a_grid_of_4_by_4_on_17_cores(allowed_descriptors=64)

        assert what_was_reached(said) == every_pair(4, 4)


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


def run_a_grid_of_4_by_4_on_17_cores(*, allowed_descriptors):
    """What the grid's head node said, a line each, from a process that may
    have `allowed_descriptors` open until it raises that itself."""
    return run_python(
        f"""
        import resource
        import socpuppet as sp
        from grid_talk import (
            A_GRID_IS_STUCK,
            the_head_node_is_done,
            the_head_node_said,
        )
        from socpuppet.boards.grid import grid

        _, most = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(
            resource.RLIMIT_NOFILE, ({allowed_descriptors}, most)
        )
        run = sp.run_on_cores(
            grid, cores=17, rows=4, columns=4,
            until=the_head_node_is_done, timeout=A_GRID_IS_STUCK,
        )
        print(*the_head_node_said(run.transcript), sep="\\n")
        """
    ).splitlines()


def run_until_the_script_has_spoken(describe, cores, **arguments):
    """Runs the board `describe` on `cores` cores until its script speaks."""
    return sp.run_on_cores(
        describe,
        cores=cores,
        until=lambda transcript: bool(the_script_said(transcript)),
        **arguments,
    )


@contextlib.contextmanager
def told(words, directory):
    """Named pipes in `directory`, each with its word waiting in it."""
    with contextlib.ExitStack() as opened:
        for name, word in words.items():
            os.mkfifo(directory / name)
            pipe = os.open(directory / name, os.O_RDWR)
            opened.callback(os.close, pipe)
            os.write(pipe, word)
        yield


def heard(directory):
    """What each ear in `directory` has heard, by its pipe's name."""
    return {file.stem: file.read_bytes() for file in directory.glob("*.heard")}


def the_process_written_to(file, within_seconds):
    """The id of the process written to `file`, once it has been."""
    return int(what_is_written_to(file, within_seconds))


def what_is_written_to(file, within_seconds):
    """What `file` says, once it says something."""
    deadline = time.monotonic() + within_seconds
    while not file.exists() or not file.read_text():
        assert time.monotonic() < deadline, f"nothing was written to {file}"
        time.sleep(0.01)
    return file.read_text()


def the_ram_s_process(tmp_path):
    """The id of the process the RAM's SoC was built in."""
    return int((tmp_path / "ram").read_text())


def the_script_said(transcript):
    """What the script's console has said, line by line."""
    return [line.text for line in transcript.lines if line.who == "script"]
