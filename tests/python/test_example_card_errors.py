"""The card errors lab's example prints what the lab says to look at.

docs/labs/card-errors.md is a session with examples/card_errors.py, a card in
which things go wrong. With no arguments it is also a test of its own, as every
example is (tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys

import pytest

from labs import shown_in
from processes import environment

#: What the card with a CPU runs.
THE_REAL_PROGRAMS = (
    "rom_accelerator.elf",
    "loader_accelerator.elf",
    "accelerator_socpuppet_accelerator.elf",
)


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
    return (root / "docs/labs/card-errors.md").read_text()


@pytest.fixture
def run(root):
    """Runs the example with `arguments`, and returns the finished process."""

    def run_it(*arguments):
        return subprocess.run(
            [sys.executable, str(root / "examples/card_errors.py"), *arguments],
            env=environment(),
            capture_output=True,
            text=True,
        )

    return run_it


@pytest.fixture
def show(run):
    """Runs the example with `arguments`, and returns what it printed."""

    def show_it(*arguments):
        result = run(*arguments)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return show_it


#: Each scenario that needs no CPU, by the step of the lab that has it.
SCENARIOS = {
    2: "corrected",
    3: "contained",
    4: "storm",
    5: "death",
    6: "keeps dying",
    8: "link",
}


class TestWhenSomethingGoesWrongInACard:
    @pytest.mark.parametrize(("step", "scenario"), SCENARIOS.items())
    def test_it_prints_what_the_lab_shows(self, lab, show, step, scenario):
        assert show("--scenario", scenario) == shown_in(lab, step)

    def test_the_first_is_what_it_shows_unasked(self, lab, show):
        assert show() == shown_in(lab, 2)


class TestWhenTheCardRunsTheRealPrograms:
    @pytest.fixture(autouse=True)
    def the_programs(self, firmware):
        """Skips where they are neither built nor to be fetched."""
        for name in THE_REAL_PROGRAMS:
            firmware(name)

    def test_a_hang_ends_as_the_lab_shows(self, lab, show):
        said = show("--real", "--scenario", "hang")

        assert said == shown_in(lab, 7)

    # All but `keeps dying`, whose error has the card's boot log in it, and
    # that names the programs.
    @pytest.mark.parametrize(
        "scenario", ["corrected", "contained", "storm", "death", "link"]
    )
    def test_the_other_scenarios_end_as_on_the_stand_in(self, show, scenario):
        assert show("--real", "--scenario", scenario) == show(
            "--scenario", scenario
        )


class TestWhenAHangIsAskedOfTheStandIn:
    def test_it_says_that_it_takes_a_cpu(self, run):
        result = run("--scenario", "hang")

        assert result.returncode != 0
        assert "Add --real" in result.stderr
