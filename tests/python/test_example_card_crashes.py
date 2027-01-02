"""The card crashes lab's example prints what the lab says to look at.

docs/labs/card-crashes.md is a session with examples/card_crashes.py, a card on
which one user's workload crashes, and docs/models/card-crashes.md shows a dump
of its. With no arguments it is also a test of its own, as every example is
(tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys
import textwrap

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
    return (root / "docs/labs/card-crashes.md").read_text()


@pytest.fixture
def show(root):
    """Runs the example with `arguments`, and returns what it printed."""

    def show_it(*arguments):
        result = subprocess.run(
            [
                sys.executable,
                str(root / "examples/card_crashes.py"),
                *arguments,
            ],
            env=environment(),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return show_it


#: Each scenario, by the step of the lab that has it.
SCENARIOS = {2: "trap", 3: "dump", 4: "hang", 5: "past mending"}


class TestWhenAWorkloadOnACardCrashes:
    @pytest.mark.parametrize(("step", "scenario"), SCENARIOS.items())
    def test_it_prints_what_the_lab_shows(self, lab, show, step, scenario):
        assert show("--scenario", scenario) == shown_in(lab, step)

    def test_a_hang_is_what_it_shows_unasked(self, lab, show):
        assert show() == shown_in(lab, 4)

    def test_a_hangs_dump_is_the_one_that_the_page_on_crashes_shows(
        self, root, show
    ):
        page = (root / "docs/models/card-crashes.md").read_text()

        assert the_dump_in(page) in show("--scenario", "hang")


class TestWhenTheCardRunsTheRealPrograms:
    @pytest.fixture(autouse=True)
    def the_programs(self, firmware):
        """Skips where they are neither built nor to be fetched."""
        for name in THE_REAL_PROGRAMS:
            firmware(name)

    # The other two print a dump, which says where the firmware put things.
    @pytest.mark.parametrize("scenario", ["trap", "past mending"])
    def test_it_ends_as_on_the_stand_in(self, show, scenario):
        assert show("--real", "--scenario", scenario) == show(
            "--scenario", scenario
        )

    def test_a_traps_dump_tells_which_number_did_it(self, lab, show):
        said = show("--real", "--scenario", "dump")

        # What it comes to is the last line.
        assert said.splitlines()[-1] == shown_in(lab, 3).splitlines()[-1]

    def test_a_hang_is_mended_as_the_lab_shows(self, lab, show):
        said = show("--real", "--scenario", "hang")

        assert after_the_restart(said) == after_the_restart(shown_in(lab, 4))


def the_dump_in(page):
    """The crash dump that the page on crashes shows, as the example has it."""
    shown = page.partition("```text\n  Crash dump:")[2].partition("```")[0]
    assert shown, "The page shows no crash dump."
    dump = textwrap.dedent("  Crash dump:" + shown).rstrip()
    return textwrap.indent(dump, "   ")


def after_the_restart(said):
    """What the scenario of a hang prints from spam's restart on."""
    _, heading, rest = said.partition("4. spam restarts its workload\n")
    assert heading, said
    return rest
