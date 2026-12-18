"""🧵 The host's firmware with the SSD's, each SoC in a process of its own.

It is test_host_and_ssd_firmware_together.py with the PCIe link between the
host and the SSD made a process bridge: the host in this process, and the
SSD in another, started for it. Neither image was built again: the host
cannot tell that its drive is in another process.

Each process runs free on its own clock, as fast as it can while it works
and as the wall does while it is idle, and the two clocks do not agree.
What the test can say is what each firmware says.
"""

import functools

import pytest

import socpuppet as sp
from cast import DISK_TEST, SSD, boot
from disk_access import LIMIT, assert_it_read_and_wrote
from socpuppet import ztest
from socpuppet.boards.drive import add_drive_across_a_process_bridge
from socpuppet.boards.host import host
from ssd_in_a_process_of_its_own import ssd_with_its_firmware
from ssd_zephyr_firmware import BANNER

#: 2 MiB, as in test_host_and_ssd_firmware_together.py.
BLOCKS = 4096

#: The far side has said goodbye by the time the host's run ends, so it has
#: only to exit: a hang here, not a slow machine, is what this catches.
ENDS_WITHIN = 60


@pytest.fixture
def the_host_with_the_ssd_far_away(firmware):
    """Runs the disk test on the host, with the SSD in a process of its own.

    Returns the host and the transcript of both consoles, and the SSD's
    process, which has ended.
    """
    ssd = sp.FarSide.start(
        ssd_with_its_firmware, blocks=BLOCKS, image=str(firmware(SSD))
    )
    board = host(
        drive_blocks=BLOCKS,
        drive=functools.partial(
            add_drive_across_a_process_bridge, socket=ssd.socket
        ),
    )
    boot(board, firmware, host=DISK_TEST)
    transcript = sp.Transcript(
        board.platform, {"host": board.uart}, far_sides=[ssd]
    )

    def a_verdict_or_too_long():
        transcript.listen()
        return (
            ztest.verdict_of(board.uart.output) is not None
            or board.platform.time >= LIMIT
        )

    board.platform.run_free(until=a_verdict_or_too_long)
    ssd.wait(timeout=ENDS_WITHIN)
    transcript.listen()
    return board, transcript, ssd


@pytest.mark.platform
class TestWhenZephyrsDiskTestRunsOnTheHostWithTheSsdInAnotherProcess:
    def test_its_read_and_write_tests_pass(
        self, the_host_with_the_ssd_far_away
    ):
        board, _, _ = the_host_with_the_ssd_far_away

        assert_it_read_and_wrote(board.uart.output)

    def test_one_transcript_has_what_both_consoles_said(
        self, the_host_with_the_ssd_far_away
    ):
        _, transcript, _ = the_host_with_the_ssd_far_away
        said = {(line.who, line.text) for line in transcript.lines}

        assert any(
            who == "ssd" and text.startswith(BANNER) for who, text in said
        )
        assert any(
            who == "host" and ztest.verdict_of(text) is not None
            for who, text in said
        )

    def test_the_ssds_process_ends_cleanly_once_the_host_is_done(
        self, the_host_with_the_ssd_far_away
    ):
        _, _, ssd = the_host_with_the_ssd_far_away

        assert ssd.returncode == 0
