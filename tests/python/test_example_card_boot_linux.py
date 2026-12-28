"""🐧 The card boot lab's last example says what the lab says to look at.

docs/labs/card-boot.md ends with examples/card_boot_linux.py, which boots
Linux in a QEMU guest whose driver boots a card with no flash. It runs where
test_qemu_guest.py's guests do, and needs the firmware too.
"""

import pathlib
import re
import subprocess
import sys

import pytest

from processes import environment
from test_qemu_guest import what_is_missing

# ctest's code for "could not be run here", which is not a failure.
COULD_NOT_RUN = 77

#: What differs from one run, or one build of the card's programs, to the
#: next: the kernel's clock, and each program's size and where it goes.
VARIES = re.compile(r"\[ *\d+\.\d+\]|\b\d+ bytes|\b0x[0-9a-f]+")


@pytest.fixture
def example(pytestconfig):
    """The example, as a path."""
    example = (
        pathlib.Path(pytestconfig.rootpath) / "examples/card_boot_linux.py"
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
    lab = pathlib.Path(pytestconfig.rootpath) / "docs/labs/card-boot.md"
    step = lab.read_text().partition("\n## 8. ")[2]
    session = step.partition("```text\n")[2].partition("```")[0]
    assert session, "Step 8 of the lab shows no session."
    return session


@pytest.fixture
def the_cards_programs(firmware):
    """The real programs, or the test is skipped where they are not built."""
    for name in (
        "rom_accelerator.elf",
        "loader_accelerator.elf",
        "accelerator_socpuppet_accelerator.elf",
    ):
        firmware(name)


@pytest.mark.long
@pytest.mark.skipif(
    (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
)
class TestWhenLinuxBootsTheCard:
    def test_it_prints_what_the_lab_shows(
        self, example, the_labs_session, the_cards_programs
    ):
        result = run(example)

        assert result.returncode == 0, result.stdout + result.stderr
        assert steady(the_labs_session) in steady(result.stdout), result.stdout


class TestWhenThisMachineCannotBootTheGuest:
    def test_it_says_where_the_commands_are_and_counts_as_not_run(
        self, example, tmp_path
    ):
        result = run(example, "--guest", str(tmp_path))

        assert result.returncode == COULD_NOT_RUN, result.stderr
        assert "Step 8 of docs/setup.md" in result.stdout


def steady(said):
    """`said`, without what varies."""
    return VARIES.sub("…", said)


def run(example, *arguments):
    """Run the example as a program, and return the finished process."""
    return subprocess.run(
        [sys.executable, str(example), *arguments],
        env=environment(),
        capture_output=True,
        text=True,
    )
