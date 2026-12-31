"""The channels lab's examples print what the lab says to look at.

docs/labs/channels.md is a session with examples/card_users.py, a card that
several users share, and with examples/blade_show.py, whose cards two users
share. With no arguments each is also a test of its own, as every example is
(tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys

import pytest

from labs import shown_in
from processes import environment


@pytest.fixture
def lab(pytestconfig):
    """The lab, as text."""
    root = pathlib.Path(pytestconfig.rootpath)
    if not (root / "examples").exists():
        pytest.skip(
            "The examples are not here: these tests are being run away "
            "from the source tree, against an installed socpuppet."
        )
    return (root / "docs/labs/channels.md").read_text()


@pytest.fixture
def ran(pytestconfig):
    """Runs an example with `arguments`, to its end."""

    def run(example, *arguments):
        path = pathlib.Path(pytestconfig.rootpath) / "examples" / example
        return subprocess.run(
            [sys.executable, str(path), *arguments],
            env=environment(),
            capture_output=True,
            text=True,
        )

    return run


@pytest.fixture
def show(ran):
    """Runs an example with `arguments`, and returns what it printed."""

    def run(example, *arguments):
        result = ran(example, *arguments)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return run


@pytest.fixture
def refused(ran):
    """Runs an example with `arguments` that it refuses, and returns why."""

    def run(example, *arguments):
        result = ran(example, *arguments)
        assert result.returncode == 2, result.stdout + result.stderr
        return result.stderr

    return run


class TestWhenUsersShareACard:
    @pytest.mark.parametrize(
        ("step", "arguments"),
        [
            pytest.param(2, [], id="two at once"),
            pytest.param(3, ["--scenario", "a user leaves"], id="one leaves"),
            pytest.param(4, ["--scenario", "no room"], id="no room"),
            pytest.param(5, ["--scenario", "reset"], id="reset"),
        ],
    )
    def test_it_prints_what_the_lab_shows(self, lab, show, step, arguments):
        assert show("card_users.py", *arguments) == shown_in(lab, step)


class TestWhenTwoUsersShareACardOfTheBlade:
    def test_the_host_says_what_the_lab_shows(self, lab, show):
        said = show("blade_show.py", "--cores", "1", "--two-users")

        assert said == shown_in(lab, 6)

    def test_each_with_an_engine_says_what_the_lab_shows(self, lab, show):
        said = show(
            "blade_show.py", "--cores", "1", "--two-users", "--engines", "2"
        )

        assert said == shown_in(lab, 6, nth=2)

    def test_a_reset_under_both_says_what_the_lab_shows(self, lab, show):
        said = show(
            "blade_show.py",
            *("--cores", "1", "--two-users", "--engines", "2"),
            *("--scenario", "card reset mid-job"),
        )

        assert said == shown_in(lab, 6, nth=3)

    def test_a_scenario_that_has_one_user_is_refused(self, refused):
        said = refused(
            "blade_show.py",
            *("--two-users", "--engines", "2", "--scenario", "late card"),
        )

        assert "'late card' has one user" in said

    def test_a_scenario_with_one_engine_a_card_is_refused(self, refused):
        said = refused(
            "blade_show.py", "--two-users", "--scenario", "link down"
        )

        assert "--engines 2" in said
