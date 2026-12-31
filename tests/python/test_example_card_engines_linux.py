"""🐧 The engines' Linux example prints what the driver's page says it does.

It is examples/card_engines_linux.py, where two users in a QEMU guest have an
engine of a card each (docs/models/card-linux-driver.md). It runs where
test_qemu_guest.py's guests do.
"""

import pathlib
import subprocess
import sys

import pytest

from processes import environment
from test_qemu_guest import what_is_missing

# ctest's code for "could not be run here", which is not a failure.
COULD_NOT_RUN = 77


@pytest.fixture
def example(pytestconfig):
    """The example, as a path."""
    example = (
        pathlib.Path(pytestconfig.rootpath) / "examples/card_engines_linux.py"
    )
    if not example.exists():
        pytest.skip(
            "The examples are not here: these tests are being run away "
            "from the source tree, against an installed socpuppet."
        )
    return example


@pytest.fixture
def the_pages_session(pytestconfig):
    """What the driver's page says the guest prints."""
    page = pathlib.Path(pytestconfig.rootpath) / (
        "docs/models/card-linux-driver.md"
    )
    section = page.read_text().partition("\n### An engine of one's own\n")[2]
    session = section.partition("```text\n")[2].partition("```")[0]
    assert session, "The section shows nothing printed."
    return session


@pytest.mark.long
@pytest.mark.skipif(
    (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
)
class TestWhenTwoUsersOfACardHaveAnEngineEach:
    def test_the_session_is_the_one_the_page_shows(
        self, example, the_pages_session
    ):
        result = run(example)

        assert result.returncode == 0, result.stdout + result.stderr
        assert the_pages_session in result.stdout, result.stdout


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
