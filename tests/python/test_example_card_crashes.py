"""The crash dump that the page on a card's crashes shows is a real one.

docs/models/card-crashes.md prints the start of what
examples/card_crashes.py says, which is also a test of its own, as every
example is (tests/python/CMakeLists.txt).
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


class TestWhenAnEngineOfOneUserHangs:
    def test_the_example_prints_the_dump_that_the_page_shows(self, root):
        page = (root / "docs/models/card-crashes.md").read_text()
        shown = page.partition("```text\n  Crash dump:")[2].partition("```")[0]

        printed = subprocess.run(
            [sys.executable, str(root / "examples/card_crashes.py")],
            env=environment(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        assert shown
        expected = textwrap.dedent("  Crash dump:" + shown).rstrip()
        assert textwrap.indent(expected, "   ") in printed
