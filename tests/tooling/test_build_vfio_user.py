"""tools/build_vfio_user.py, which builds libvfio-user for VfioUserHost.

The script is run for real, with stand-ins for git, meson, ninja,
pkg-config and uname on its path. Each stand-in writes the command it was
given to a log, so the tests can say what the script asked for without
fetching or building libvfio-user.
"""

import importlib.util
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "build_vfio_user.py"
PATCHES = sorted((REPO / "cmake" / "patches").glob("libvfio-user-*.patch"))


def _tool():
    if str(SCRIPT.parent) not in sys.path:  # for its sibling, tools/needs.py
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("build_vfio_user", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The commit libvfio-user is pinned to, as the tool says.
PIN = _tool().VFIO_USER_COMMIT

# A git that clones by making the directory, checks out by noting the
# commit as HEAD, and applies a patch by noting its name: a patch noted
# applies in reverse and not forwards.
GIT = """
from pathlib import Path
args = sys.argv[1:]
tree = Path.cwd()
if args[0] == "-C":
    tree, args = Path(args[1]), args[2:]
applied = tree / ".git" / "applied"
if args[0] == "clone":
    (Path(args[-1]) / ".git").mkdir(parents=True)
elif args[:2] == ["rev-parse", "HEAD"]:
    head = tree / ".git" / "HEAD"
    print(head.read_text() if head.exists() else "0" * 40)
elif args[0] == "checkout":
    (tree / ".git" / "HEAD").write_text(args[-1])
    applied.unlink(missing_ok=True)
elif args[0] == "apply":
    patch = Path(args[-1]).name
    done = applied.read_text().split() if applied.exists() else []
    if "--check" in args:
        sys.exit(0 if (patch in done) == ("--reverse" in args) else 1)
    applied.write_text(" ".join([*done, patch]))
"""

# A meson that makes the build directory it is asked to set up.
MESON = """
from pathlib import Path
if sys.argv[1] == "setup":
    (Path(sys.argv[-2]) / "build.ninja").parent.mkdir(parents=True)
    (Path(sys.argv[-2]) / "build.ninja").write_text("")
"""

# A pkg-config that finds json-c unless the environment says it is not
# there.
PKG_CONFIG = """
import os
sys.exit(1 if os.environ.get("NO_JSON_C") else 0)
"""

# A uname that says what the environment says: the system.
UNAME = """
import os
print(os.environ["SYSTEM"])
"""


@dataclass
class Machine:
    """A machine of stand-ins to run the script on.

    `root` is where the script is told to put libvfio-user.
    """

    bin: Path
    log: Path
    root: Path

    def run(
        self,
        *,
        system: str = "Linux",
        json_c: bool = True,
        missing: frozenset[str] = frozenset(),
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Run the script; returns its result and the commands it ran."""
        for program in missing:
            (self.bin / program).unlink()
        environment = {
            **os.environ,
            "PATH": str(self.bin),
            "SYSTEM": system,
        }
        if not json_c:
            environment["NO_JSON_C"] = "1"
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root)],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        )
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return result, lines


@pytest.fixture
def machine(tmp_path):
    """A machine of stand-ins."""
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    log = tmp_path / "log"
    logger = f"open({str(log)!r}, 'a').write(' '.join(sys.argv) + '\\n')\n"
    for name, body in {
        "git": GIT,
        "meson": MESON,
        "ninja": "",
        "pkg-config": PKG_CONFIG,
        "cc": "",
        "uname": UNAME,
    }.items():
        program = bin_directory / name
        program.write_text(f"#!{sys.executable}\nimport sys\n{logger}{body}")
        program.chmod(0o755)
    return Machine(bin_directory, log, tmp_path / "vfio-user")


def test_a_first_run_checks_libvfio_user_out_at_its_pin_and_patches_it(
    machine,
):
    result, lines = machine.run()

    assert result.returncode == 0, result.stdout
    assert calls(lines, "git", "checkout", PIN)
    assert patched(lines) == [str(patch) for patch in PATCHES]


def test_it_builds_the_library_alone_static_and_installs_it_under_the_root(
    machine,
):
    result, lines = machine.run()

    assert result.returncode == 0, result.stdout
    assert calls(
        lines,
        "meson",
        "setup",
        "-Ddefault_library=static",
        "--buildtype=release",
        f"--prefix={machine.root / 'install'}",
        "--libdir=lib",
    )
    assert calls(lines, "ninja", "lib/libvfio-user.a")
    assert calls(lines, "meson", "install", "--no-rebuild")


def test_after_a_build_it_says_to_configure_with_the_vfio_user_preset(
    machine,
):
    result, _ = machine.run()

    assert result.returncode == 0, result.stdout
    assert "uv run cmake --preset vfio-user" in result.stdout


def test_a_second_run_fetches_nothing_patches_nothing_and_configures_nothing(
    machine,
):
    _, before = machine.run()
    result, after = machine.run()

    assert result.returncode == 0, result.stdout
    for command in (("git", "fetch"), ("meson", "setup")):
        assert len(calls(after, *command)) == len(calls(before, *command))
    assert len(patched(after)) == len(patched(before))


def test_without_json_c_it_stops_and_names_its_package(machine):
    result, lines = machine.run(json_c=False)

    assert result.returncode != 0
    assert "sudo apt install libjson-c-dev" in result.stdout
    assert not calls(lines, "git")


def test_without_meson_it_stops_and_names_the_package(machine):
    result, lines = machine.run(missing=frozenset({"meson"}))

    assert result.returncode != 0
    assert "sudo apt install meson" in result.stdout
    assert not calls(lines, "git")


def test_on_a_machine_that_is_not_linux_it_stops_saying_vfio_user_is_linuxs(
    machine,
):
    result, lines = machine.run(system="Darwin")

    assert result.returncode != 0
    assert "libvfio-user is Linux's" in result.stdout
    assert not calls(lines, "git")


def calls(lines, program, *words):
    """The logged commands of `program` that contain every one of `words`."""
    return [
        line
        for line in lines
        if Path(line.split()[0]).name == program
        and all(word in line.split() for word in words)
    ]


def patched(lines):
    """The patches git was asked to apply, not only to check, in order."""
    return [
        line.split()[-1]
        for line in calls(lines, "git", "apply")
        if "--check" not in line.split()
    ]
