"""tools/macos_ccache.sh: how a macOS wheel's build has ccache.

cibuildwheel runs it once, before the first wheel (pyproject.toml's
before-all). A stand-in for curl on the PATH "fetches" an archive the test
made, and the home directory is the test's own.
"""

import hashlib
import re
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "macos_ccache.sh"
with (REPO / "pyproject.toml").open("rb") as _pyproject:
    #: The PATH a macOS wheel's build has, of the PATH and HOME it started with.
    BUILDS_PATH = tomllib.load(_pyproject)["tool"]["cibuildwheel"]["macos"][
        "environment"
    ]["PATH"]
#: The programs of the system's the script runs.
TOOLS = ("cp", "gzip", "mkdir", "mktemp", "rm", "shasum", "tar")


@pytest.fixture
def mac(tmp_path):
    """A machine with no ccache, whose PATH holds the script's tools alone."""
    return Machine(tmp_path)


class TestWhereThereIsNoCcache:
    def test_ccaches_own_build_is_fetched_to_where_the_wheels_build_finds_it(
        self, mac
    ):
        mac.runs_the_script_naming_the_sum_of_what_curl_fetches()

        (asked,) = mac.asked_of_curl()
        assert "github.com/ccache/ccache/releases/download/" in asked
        assert mac.what_a_wheels_build_runs_as_ccache_says() == "spam"

    def test_what_is_fetched_is_refused_if_its_sum_is_not_the_one_named(
        self, mac
    ):
        ran = mac.runs_the_script()

        assert ran.returncode != 0
        assert "its SHA-256 is not the one" in ran.stderr
        assert not (mac.home / ".local").exists()


class TestWhereCcacheIsInstalledAlready:
    def test_it_fetches_nothing(self, mac):
        mac.has("ccache", "exit 0")

        ran = mac.runs_the_script()

        assert ran.returncode == 0, ran.stderr
        assert mac.asked_of_curl() == []


class Machine:
    """A PATH, a home directory, and a curl that writes down its requests.

    What curl fetches is an archive laid out as ccache's for macOS, of a
    ccache that says "spam".
    """

    def __init__(self, directory):
        self.home = directory / "home"
        self._bin = directory / "bin"
        self._asked = directory / "asked"
        self._archive = directory / "archive"
        self._script = directory / SCRIPT.name
        self.home.mkdir()
        self._bin.mkdir()
        for tool in TOOLS:
            (self._bin / tool).symlink_to(shutil.which(tool))
        self.has(
            "curl",
            f"""
            echo "$*" >> {self._asked}
            while [ "$1" != --output ]; do shift; done
            cp {self._archive} "$2"
            """,
        )
        self._make_the_archive(directory)

    def has(self, program, script):
        """Put a shell script on the PATH as `program`."""
        a_program(self._bin / program, script)

    def runs_the_script(self, script=SCRIPT):
        """Run it as cibuildwheel does. Returns how it went."""
        return self._shell(f'/bin/sh "{script}"')

    def runs_the_script_naming_the_sum_of_what_curl_fetches(self):
        """Run it as it would be if the archive were ccache's release."""
        digest = hashlib.sha256(self._archive.read_bytes()).hexdigest()
        named, times = re.subn(
            r"(?m)^sha256=.*$", f"sha256={digest}", SCRIPT.read_text()
        )
        assert times == 1
        self._script.write_text(named)
        ran = self.runs_the_script(self._script)
        assert ran.returncode == 0, ran.stderr

    def asked_of_curl(self):
        """What curl was asked, one line for each time."""
        if not self._asked.exists():
            return []
        return self._asked.read_text().splitlines()

    def what_a_wheels_build_runs_as_ccache_says(self):
        """What `ccache` prints, on the PATH pyproject.toml gives a build."""
        ran = self._shell(f'PATH="{BUILDS_PATH}"; ccache')
        assert ran.returncode == 0, ran.stderr
        return ran.stdout.strip()

    def _shell(self, command):
        return subprocess.run(
            ["/bin/sh", "-c", command],
            env={"PATH": f"{self._bin}", "HOME": str(self.home)},
            capture_output=True,
            text=True,
            check=False,
        )

    def _make_the_archive(self, directory):
        (version,) = re.findall(r"(?m)^version=(.*)$", SCRIPT.read_text())
        name = f"ccache-{version}-darwin"
        program = directory / name / "ccache"
        program.parent.mkdir()
        a_program(program, "echo spam")
        with tarfile.open(self._archive, "w:gz") as tar:
            tar.add(program.parent, arcname=name)


def a_program(path, script):
    """A shell script at `path` that does what `script` says."""
    lines = (line.strip() for line in script.strip().splitlines())
    path.write_text("#!/bin/sh\n" + "\n".join(lines) + "\n")
    path.chmod(0o755)
