"""🧵 A board placed onto cores and run in step.

In step, every process runs to the same simulated moment, one step at a
time, and none goes past a step's end until all have reached it: what one
asks of another during a step is answered at its end. So a run repeats
exactly, line for line and time for time, which running free does not
promise: each free process keeps its own clock, held to the wall while it
is idle, so where a far process's lines fall in time is the wall's say.
"""

import os

import pytest

import socpuppet as sp
from a_run_of_its_own import a_run_of_its_own
from boards_of_several_socs import (
    WRITTEN,
    a_script_and_a_ram,
    the_host_and_its_ssds,
)
from cast import DISK_TEST, SSD
from disk_access import LIMIT, assert_it_read_and_wrote
from socpuppet import ztest

#: 2 MiB, as in test_host_and_ssd_firmware_together.py.
BLOCKS = 4096
#: A step a hundredth of the one a run in step takes unless told.
STEP = sp.us(10)


@pytest.mark.platform
class TestAScriptWritingToARamOnAnotherSocInStep:
    @pytest.mark.parametrize("cores", [1, 2])
    def test_reads_back_what_it_wrote_whatever_the_budget(
        self, tmp_path, cores
    ):
        run = sp.run_on_cores(
            a_script_and_a_ram,
            cores=cores,
            until=the_script_has_spoken,
            in_step=True,
            ram_writes_its_process_to=str(tmp_path / "ram"),
        )

        assert what("script", run.transcript.lines) == [f"read {WRITTEN:#x}"]

    def test_a_step_is_as_long_as_it_is_asked_to_be(self, tmp_path):
        # The write and the read each wait for the end of their step, and
        # the script's line is heard at the end of a step after them.
        run = sp.run_on_cores(
            a_script_and_a_ram,
            cores=2,
            until=the_script_has_spoken,
            in_step=True,
            step=STEP,
            ram_writes_its_process_to=str(tmp_path / "ram"),
        )

        [line] = [line for line in run.transcript.lines if line.who == "script"]
        assert line.time % STEP == 0
        assert line.time < sp.ms(1)

    def test_on_one_core_the_ram_is_in_this_process(self, tmp_path):
        sp.run_on_cores(
            a_script_and_a_ram,
            cores=1,
            until=the_script_has_spoken,
            in_step=True,
            ram_writes_its_process_to=str(tmp_path / "ram"),
        )

        assert int((tmp_path / "ram").read_text()) == os.getpid()


class TestAScriptWritingToARamOnAnotherSocOnOneCore:
    def test_in_step_changes_nothing(self, tmp_path):
        def run(in_step):
            return a_run_of_its_own(
                a_script_and_a_ram,
                until=the_script_has_spoken,
                cores=1,
                in_step=in_step,
                ram_writes_its_process_to=str(tmp_path / "ram"),
            )

        assert run(in_step=True) == run(in_step=False)


class TestZephyrsDiskTestInStepOnTwoCores:
    def test_passes_and_a_second_run_repeats_the_first_line_for_line(
        self, firmware
    ):
        def run():
            return a_run_of_its_own(
                the_host_and_its_ssds,
                until=the_host_has_given_its_verdict,
                cores=2,
                in_step=True,
                timeout=LIMIT,
                ssds=1,
                blocks=BLOCKS,
                host_image=str(firmware(DISK_TEST)),
                ssd_image=str(firmware(SSD)),
            )

        first = run()

        assert_it_read_and_wrote(what_was_said("host", first))
        assert run() == first


def the_script_has_spoken(transcript):
    return bool(what("script", transcript.lines))


def the_host_has_given_its_verdict(transcript):
    return ztest.verdict_of(what_was_said("host", transcript.lines)) is not None


def what(who, lines):
    """The lines `who`'s console said, of a transcript's `lines`."""
    return [line.text for line in lines if line.who == who]


def what_was_said(who, lines):
    """What `who`'s console said, as it printed it."""
    return "".join(f"{text}\n" for text in what(who, lines))
