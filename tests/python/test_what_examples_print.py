"""What a page shows an example print is what it prints.

Two pages do: docs/models/card-crashes.md has the crash dump that
examples/card_crashes.py prints, and docs/models/card-telemetry.md all that
examples/card_too_hot.py does. Each is also a test of its own, as every example
is (tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys
import textwrap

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
def printed_by(root):
    """What the example of a name prints."""

    def run(name):
        return subprocess.run(
            [sys.executable, str(root / "examples" / name)],
            env=environment(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    return run


class TestWhenAnEngineOfOneUserHangs:
    def test_the_example_prints_the_dump_that_the_page_shows(
        self, root, printed_by
    ):
        page = (root / "docs/models/card-crashes.md").read_text()
        shown = page.partition("```text\n  Crash dump:")[2].partition("```")[0]

        printed = printed_by("card_crashes.py")

        assert shown
        expected = textwrap.dedent("  Crash dump:" + shown).rstrip()
        assert textwrap.indent(expected, "   ") in printed


class TestWhenACardOverheats:
    def test_the_example_prints_what_the_page_shows(self, root, printed_by):
        page = (root / "docs/models/card-telemetry.md").read_text()
        first = "The host would like to hear of it"
        shown = page.partition(f"```text\n{first}")[2].partition("```")[0]

        printed = printed_by("card_too_hot.py")

        assert shown
        assert printed == first + shown
