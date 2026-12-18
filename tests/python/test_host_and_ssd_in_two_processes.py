"""🧵 The host's firmware with the SSD's, one board placed onto one or two cores.

It is test_host_and_ssd_firmware_together.py with the board described once,
as two SoCs and the PCIe link between them (`the_host_and_its_ssds`), and
placed by `sp.run_on_cores`: on one core both are in this process's kernel,
joined as they always were; on two the SSD is in a process of its own, and
the link is a process bridge. Neither image was built again: the host cannot
tell where its drive is.

On two cores each process runs free on its own clock, as fast as it can
while it works and as the wall does while it is idle, and the two clocks do
not agree. What the test can say is what each firmware says.
"""

import pytest

import socpuppet as sp
from boards_of_several_socs import the_host_and_its_ssds
from cast import DISK_TEST, SSD
from disk_access import LIMIT, assert_it_read_and_wrote
from socpuppet import ztest
from ssd_zephyr_firmware import BANNER

#: 2 MiB, as in test_host_and_ssd_firmware_together.py.
BLOCKS = 4096


@pytest.fixture
def the_disk_test_on(firmware):
    """Runs the disk test on the host and the SSD, placed onto `cores` cores.

    Returns the run, once the host's firmware has given its verdict.
    """

    def run(cores):
        return sp.run_on_cores(
            the_host_and_its_ssds,
            cores=cores,
            until=the_host_has_given_its_verdict,
            timeout=LIMIT,
            ssds=1,
            blocks=BLOCKS,
            host_image=str(firmware(DISK_TEST)),
            ssd_image=str(firmware(SSD)),
        )

    return run


@pytest.mark.platform
class TestWhenZephyrsDiskTestRunsOnTheHostAndTheSsdOnOneCoreOrTwo:
    @pytest.mark.parametrize("cores", [1, 2])
    def test_its_read_and_write_tests_pass_whatever_the_budget(
        self, the_disk_test_on, cores
    ):
        run = the_disk_test_on(cores)

        assert_it_read_and_wrote(what("host", run.transcript))

    @pytest.mark.parametrize("cores", [1, 2])
    def test_one_transcript_has_what_both_consoles_said_whatever_the_budget(
        self, the_disk_test_on, cores
    ):
        run = the_disk_test_on(cores)

        assert BANNER in what("ssd", run.transcript)
        assert the_host_has_given_its_verdict(run.transcript)


def the_host_has_given_its_verdict(transcript):
    return ztest.verdict_of(what("host", transcript)) is not None


def what(who, transcript):
    """What `who`'s console said, as it printed it."""
    return "".join(
        f"{line.text}\n" for line in transcript.lines if line.who == who
    )
