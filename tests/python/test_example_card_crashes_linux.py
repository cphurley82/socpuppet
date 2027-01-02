"""🐧 The card crashes lab's Linux example says what the lab says to look at.

Step 8 of docs/labs/card-crashes.md is examples/card_crashes_linux.py, where a
workload crashes on a card in a QEMU guest, and the kernel has its dump. It runs
where test_qemu_guest.py's guests do.
"""

import pathlib
import subprocess
import sys

import pytest

from labs import shown_in
from processes import environment
from test_qemu_guest import what_is_missing

# ctest's code for "could not be run here", which is not a failure.
COULD_NOT_RUN = 77


@pytest.fixture
def example(pytestconfig):
    """The example, as a path."""
    example = (
        pathlib.Path(pytestconfig.rootpath) / "examples/card_crashes_linux.py"
    )
    if not example.exists():
        pytest.skip(
            "The examples are not here: these tests are being run away "
            "from the source tree, against an installed socpuppet."
        )
    return example


@pytest.fixture
def the_labs_session(pytestconfig):
    """What step 8 of the lab says the guest prints."""
    lab = pathlib.Path(pytestconfig.rootpath) / "docs/labs/card-crashes.md"
    return shown_in(lab.read_text(), 8)


@pytest.mark.long
@pytest.mark.skipif(
    (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
)
class TestWhenAWorkloadCrashesOnACardOfTheGuests:
    def test_the_session_is_the_one_the_lab_shows(
        self, example, the_labs_session
    ):
        result = run(example)

        assert result.returncode == 0, result.stdout + result.stderr
        assert the_labs_session in result.stdout, result.stdout


class TestWhenThisMachineCannotBootTheGuest:
    def test_it_says_where_the_commands_are_and_counts_as_not_run(
        self, example, tmp_path
    ):
        result = run(example, "--guest", str(tmp_path))

        assert result.returncode == COULD_NOT_RUN, result.stderr
        assert "Step 8 of docs/setup.md" in result.stdout


def run(example, *arguments):
    """Run the example as a program, and return the finished process."""
    return subprocess.run(
        [sys.executable, str(example), *arguments],
        env=environment(),
        capture_output=True,
        text=True,
    )
