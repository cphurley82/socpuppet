"""🐧 The engines lab's Linux example says what the lab says to look at.

Step 5 of docs/labs/card-engines.md is examples/card_engines_linux.py, where two
users in a QEMU guest have an engine of a card each, and then one's fails. The
driver's page, docs/models/card-linux-driver.md, shows the first part of it. It
runs where test_qemu_guest.py's guests do.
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
def root(pytestconfig):
    """The checkout, as a path."""
    root = pathlib.Path(pytestconfig.rootpath)
    if not (root / "examples").exists():
        pytest.skip(
            "The examples are not here: these tests are being run away "
            "from the source tree, against an installed socpuppet."
        )
    return root


@pytest.fixture
def example(root):
    """The example, as a path."""
    return root / "examples/card_engines_linux.py"


@pytest.fixture
def the_pages_session(root):
    """What the driver's page says the guest prints."""
    page = root / "docs/models/card-linux-driver.md"
    section = page.read_text().partition("\n### An engine of one's own\n")[2]
    session = section.partition("```text\n")[2].partition("```")[0]
    assert session, "The section shows nothing printed."
    return session


@pytest.fixture
def the_labs_session(root):
    """What step 5 of the lab says the guest prints."""
    return shown_in((root / "docs/labs/card-engines.md").read_text(), 5)


@pytest.mark.long
@pytest.mark.skipif(
    (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
)
class TestWhenTwoUsersHaveAnEngineEachAndThenOnesFails:
    def test_the_session_is_the_one_the_lab_shows(
        self, example, the_labs_session
    ):
        result = run(example)

        assert result.returncode == 0, result.stdout + result.stderr
        assert the_labs_session in result.stdout, result.stdout


class TestWhenTheDriversPageShowsTheLabsSession:
    def test_it_is_the_beginning_of_it(
        self, the_pages_session, the_labs_session
    ):
        assert the_labs_session.startswith(the_pages_session)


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
