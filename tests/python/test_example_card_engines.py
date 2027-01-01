"""The engines lab's example prints what the lab says to look at.

docs/labs/card-engines.md is a session with examples/card_engines.py, a card of
two engines that several users share. With no arguments it is also a test of
its own, as every example is (tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys

import pytest

from labs import shown_in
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
def lab(root):
    """The lab, as text."""
    return (root / "docs/labs/card-engines.md").read_text()


@pytest.fixture
def show(root):
    """Runs the example with `arguments`, and returns what it printed."""

    def run(*arguments):
        result = subprocess.run(
            [
                sys.executable,
                str(root / "examples/card_engines.py"),
                *arguments,
            ],
            env=environment(),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return run


class TestWhenACardHasAnEngineForEachOfTwoUsers:
    def test_it_prints_what_the_lab_shows(self, lab, show):
        assert show() == shown_in(lab, 2)


class TestWhenAnEngineOfOneUsersFails:
    def test_it_prints_what_the_lab_shows(self, lab, show):
        assert show("--scenario", "an engine fails") == shown_in(lab, 3)
