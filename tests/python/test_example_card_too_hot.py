"""The example of a card that overheats prints what its pages show.

docs/labs/card-telemetry.md is a session with examples/card_too_hot.py, a
scenario at a time, and docs/models/card-telemetry.md shows what it prints when
asked for none. A page that shows what a program no longer says teaches the
wrong thing. The example is also a test of its own, as every example is
(tests/python/CMakeLists.txt).
"""

import importlib
import pathlib
import re
import subprocess
import sys

import pytest

import socpuppet as sp
from labs import shown_in
from processes import environment

#: What the card with a CPU runs.
THE_REAL_PROGRAMS = (
    "rom_accelerator.elf",
    "loader_accelerator.elf",
    "accelerator_socpuppet_accelerator.elf",
)
#: Each scenario, by the step of the lab that has it on 🎭 the stand-ins.
SCENARIOS = {
    2: "overheats",
    3: "warning",
    4: "too hot",
    5: "silent",
    6: "limits",
    7: "stuck bus",
}
#: How much longer a run may take by chance, in us: as much as the contract's
#: own suite allows (test_accelerator_telemetry_contract.py), a few of the
#: ticks of Zephyr's clock, which are 100 us.
A_FEW_TICKS = 300

#: Moments after the end of a look, from before the next begins until it is
#: over. A look takes 1.8 ms, and begins 100 ms after the one before it did.
AROUND_A_LOOK = [sp.ms(98) + step * sp.us(300) for step in range(10)]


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
    return (root / "docs/labs/card-telemetry.md").read_text()


@pytest.fixture
def show(root):
    """Runs the example with `arguments`, and returns what it printed."""

    def show_it(*arguments):
        result = subprocess.run(
            [
                sys.executable,
                str(root / "examples/card_too_hot.py"),
                *arguments,
            ],
            env=environment(),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return show_it


class TestWhenTheStandInRunsTheCard:
    @pytest.mark.parametrize(("step", "scenario"), SCENARIOS.items())
    def test_it_prints_what_the_lab_shows(self, lab, show, step, scenario):
        assert show("--scenario", scenario) == shown_in(lab, step)

    def test_it_prints_what_the_page_on_telemetry_shows_unasked(
        self, root, show
    ):
        page = (root / "docs/models/card-telemetry.md").read_text()

        assert show() == the_example_in(page)


class TestWhenTheCardIsWarmedUpInTheMiddleOfALook:
    def test_what_the_example_then_says_is_how_hot_it_is_now(
        self, root, monkeypatch
    ):
        monkeypatch.syspath_prepend(str(root / "examples"))
        example = importlib.import_module("card_too_hot")
        said, heard = [], []

        def warm_it_up(rig):
            for degrees, later in enumerate(AROUND_A_LOOK, start=50):
                looks = (yield from rig.card.telemetry()).looks
                while (yield from rig.card.telemetry()).looks == looks:
                    yield sp.wait(sp.us(50))
                yield sp.wait(later)
                rig.sensors.engines.celsius = degrees
                said.append(degrees)
                now = yield from example.after_a_look(rig.card)
                heard.append(now.engines.celsius)

        example.show(warm_it_up)

        assert heard == said


class TestWhenTheCardRunsTheRealPrograms:
    @pytest.fixture(autouse=True)
    def the_programs(self, firmware):
        """Skips where they are neither built nor to be fetched."""
        for name in THE_REAL_PROGRAMS:
            firmware(name)

    # The other one says how long things took, which is the firmware's own.
    @pytest.mark.parametrize(
        "scenario", ["overheats", "warning", "too hot", "silent", "limits"]
    )
    def test_it_prints_what_the_stand_in_does(self, show, scenario):
        assert show("--real", "--scenario", scenario) == show(
            "--scenario", scenario
        )

    def test_a_stuck_bus_is_as_the_lab_shows_but_for_the_times(self, lab, show):
        said = show("--real", "--scenario", "stuck bus")

        assert without_times(said) == without_times(shown_in(lab, 7, nth=2))

    def test_a_run_takes_no_longer_while_the_bus_is_stuck(self, show):
        well, stuck = the_slowest_runs(
            show("--real", "--scenario", "stuck bus")
        )

        # 🎭 The stand-in's take none: it is no CPU that runs instructions.
        assert 0 < stuck <= well + A_FEW_TICKS


def the_example_in(page):
    """What the page on telemetry shows the example to print."""
    first = "The host would like to hear of it"
    _, found, rest = page.partition(f"```text\n{first}")
    assert found, "The page does not show what the example prints."
    return first + rest.partition("```")[0]


def without_times(said):
    """What was said of a stuck bus, without how long and how many."""
    return re.sub(r"\d+ (ms|us|runs)\b", r"some \1", said)


def the_slowest_runs(said):
    """How long the slowest run took, in us, each time that was said."""
    return [int(us) for us in re.findall(r"the slowest in (\d+) us", said)]
