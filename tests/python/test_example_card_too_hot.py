"""The example of a card that overheats prints what its page shows.

docs/models/card-telemetry.md shows all that examples/card_too_hot.py prints,
and a page that shows what a program no longer says teaches the wrong thing.
The example is also a test of its own, as every example is
(tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys

import pytest

from processes import environment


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
def printed(root):
    """What the example prints."""
    return subprocess.run(
        [sys.executable, str(root / "examples/card_too_hot.py")],
        env=environment(),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


class TestWhenACardOverheats:
    def test_the_example_prints_what_the_page_shows(self, root, printed):
        page = (root / "docs/models/card-telemetry.md").read_text()
        first = "The host would like to hear of it"
        shown = page.partition(f"```text\n{first}")[2].partition("```")[0]

        assert shown
        assert printed == first + shown
