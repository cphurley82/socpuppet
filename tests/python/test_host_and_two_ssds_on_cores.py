"""🧵 A board of more SoCs than cores: the host and two SSDs on 1, 2 and 3.

The host runs Zephyr's disk test, which uses its first drive, "ssd", and
each SSD runs its own firmware: three SoCs. The board lists the host, the
second SSD, "ssd1", and then the first. On three cores each has a process of
its own; on two, the host and the second SSD share this process's kernel,
joined as in one kernel, and the first, the one the disk test reads and
writes, is across a process bridge; on one, all three are in one kernel.
The verdict is the same at each.
"""

import os

import pytest

import socpuppet as sp
from boards_of_several_socs import the_host_and_its_ssds
from cast import DISK_TEST, SSD
from disk_access import LIMIT, assert_it_read_and_wrote
from socpuppet import ztest
from ssd_zephyr_firmware import BANNER

#: 2 MiB each, as in test_host_and_ssd_firmware_together.py.
BLOCKS = 4096


@pytest.fixture
def the_disk_test_on(firmware, tmp_path):
    """Runs the disk test on the host and two SSDs, placed onto `cores` cores.

    Returns the run, once the host's firmware has given its verdict, and
    the id of the process each SoC was built in, by its name.
    """

    def run(cores):
        board_run = sp.run_on_cores(
            the_host_and_its_ssds,
            cores=cores,
            until=the_host_has_given_its_verdict,
            timeout=LIMIT,
            ssds=2,
            blocks=BLOCKS,
            host_image=str(firmware(DISK_TEST)),
            ssd_image=str(firmware(SSD)),
            processes_to=str(tmp_path),
        )
        return board_run, {
            soc: int((tmp_path / soc).read_text())
            for soc in ("host", "ssd", "ssd1")
        }

    return run


@pytest.mark.platform
class TestWhenZephyrsDiskTestRunsOnTheHostWithTwoSsdsOnOneTwoOrThreeCores:
    @pytest.mark.parametrize("cores", [1, 2, 3])
    def test_its_read_and_write_tests_pass_whatever_the_budget(
        self, the_disk_test_on, cores
    ):
        run, _ = the_disk_test_on(cores)

        assert_it_read_and_wrote(what("host", run.transcript))

    @pytest.mark.parametrize("cores", [1, 2, 3])
    def test_each_ssds_firmware_starts_whatever_the_budget(
        self, the_disk_test_on, cores
    ):
        run, _ = the_disk_test_on(cores)

        assert BANNER in what("ssd", run.transcript)
        assert BANNER in what("ssd1", run.transcript)

    def test_on_one_core_all_three_are_in_this_process(self, the_disk_test_on):
        _, processes = the_disk_test_on(1)

        assert set(processes.values()) == {os.getpid()}

    def test_on_two_cores_the_ssd_the_disk_test_uses_is_in_another_process(
        self, the_disk_test_on
    ):
        _, processes = the_disk_test_on(2)

        assert processes["host"] == processes["ssd1"] != processes["ssd"]

    def test_on_three_cores_each_is_in_a_process_of_its_own(
        self, the_disk_test_on
    ):
        _, processes = the_disk_test_on(3)

        assert len(set(processes.values())) == 3


def the_host_has_given_its_verdict(transcript):
    return ztest.verdict_of(what("host", transcript)) is not None


def what(who, transcript):
    """What `who`'s console said, as it printed it."""
    return "".join(
        f"{line.text}\n" for line in transcript.lines if line.who == who
    )
