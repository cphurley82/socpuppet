"""tools/build_silkit.py, which builds Vector's SIL Kit for the process bridge.

The script is run for real, with stand-ins for git, cmake and ninja on its
path. Each stand-in writes the command it was given to a log, so the tests
can say what the script asked for without fetching SIL Kit or building it.
"""

import importlib.util
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "build_silkit.py"


def _tool():
    if str(SCRIPT.parent) not in sys.path:  # for its sibling, tools/needs.py
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("build_silkit", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The commit SIL Kit is pinned to, as the tool says.
PIN = _tool().SILKIT_COMMIT

# A git that clones by making the directory, and checks out by noting the
# commit as HEAD.
GIT = """
from pathlib import Path
args = sys.argv[1:]
tree = Path.cwd()
if args[0] == "-C":
    tree, args = Path(args[1]), args[2:]
if args[0] == "clone":
    (Path(args[-1]) / ".git").mkdir(parents=True)
elif args[:2] == ["rev-parse", "HEAD"]:
    head = tree / ".git" / "HEAD"
    print(head.read_text() if head.exists() else "0" * 40)
elif args[0] == "checkout":
    (tree / ".git" / "HEAD").write_text(args[-1])
"""


@dataclass
class Machine:
    """A machine of stand-ins to run the script on.

    `root` is where the script is told to put SIL Kit.
    """

    bin: Path
    log: Path
    root: Path

    def run(
        self, *args: str, missing: frozenset[str] = frozenset()
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Run the script; returns its result and the commands it ran."""
        for program in missing:
            (self.bin / program).unlink()
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), *args],
            env={**os.environ, "PATH": str(self.bin)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        )
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return result, lines


@pytest.fixture
def machine(tmp_path):
    """A machine of stand-ins for git, cmake and ninja."""
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    log = tmp_path / "log"
    logger = f"open({str(log)!r}, 'a').write(' '.join(sys.argv) + '\\n')\n"
    for name, body in {"git": GIT, "cmake": "", "ninja": ""}.items():
        program = bin_directory / name
        program.write_text(f"#!{sys.executable}\nimport sys\n{logger}{body}")
        program.chmod(0o755)
    return Machine(bin_directory, log, tmp_path / "silkit")


def test_a_first_run_checks_silkit_out_at_its_pin(machine):
    result, lines = machine.run()

    assert result.returncode == 0, result.stdout
    assert calls(lines, "git", "checkout", PIN)


def test_a_first_run_fetches_the_libraries_silkit_builds_in_and_not_its_tests(
    machine,
):
    result, lines = machine.run()

    assert result.returncode == 0, result.stdout
    assert calls(
        lines,
        "git",
        "submodule",
        "ThirdParty/asio",
        "ThirdParty/fmt",
        "ThirdParty/spdlog",
    )
    assert not calls(lines, "git", "submodule", "ThirdParty/googletest")


def test_a_first_run_builds_the_library_and_its_registry_without_tests_or_demos(
    machine,
):
    result, lines = machine.run()

    assert result.returncode == 0, result.stdout
    assert calls(
        lines,
        "cmake",
        "-DSILKIT_BUILD_TESTS=OFF",
        "-DSILKIT_BUILD_DEMOS=OFF",
        "-DSILKIT_BUILD_UTILITIES=ON",
        "-DSILKIT_BUILD_DASHBOARD=OFF",
    )


def test_a_first_run_installs_silkit_under_its_root(machine):
    result, lines = machine.run()

    assert result.returncode == 0, result.stdout
    assert calls(
        lines, "cmake", f"-DCMAKE_INSTALL_PREFIX={machine.root / 'install'}"
    )
    assert calls(lines, "cmake", "--install")


def test_after_a_build_elsewhere_it_says_to_configure_with_the_silkit_preset_and_where(
    machine,
):
    result, _ = machine.run()

    assert (
        "uv run cmake --preset silkit "
        f"-DSOCPUPPET_SILKIT_DIR={machine.root / 'install'}"
    ) in result.stdout


def test_a_second_run_fetches_nothing_when_the_checkout_is_at_the_pin(
    machine,
):
    _, before = machine.run()
    result, after = machine.run()

    assert result.returncode == 0, result.stdout
    assert len(calls(after, "git", "fetch")) == len(
        calls(before, "git", "fetch")
    )


def test_without_cmake_it_stops_and_names_the_package(machine):
    result, lines = machine.run(missing=frozenset({"cmake"}))

    assert result.returncode != 0
    assert "sudo apt install cmake" in result.stdout
    assert not calls(lines, "git")


def calls(lines, program, *words):
    """The logged commands of `program` that contain every one of `words`."""
    return [
        line
        for line in lines
        if Path(line.split()[0]).name == program
        and all(word in line.split() for word in words)
    ]
