"""The tooling tests' git stays in the tests' own repositories.

⚠️ git hands the commands it runs for itself (a hook, `git rebase --exec`)
the repository it is working on, in `GIT_DIR` and its kin. A git run by a
test under one of those would follow them into the contributor's own
repository: a throwaway `git init --bare` makes it bare, and a tag of a
test's lands among the real ones. The tests' conftest clears them.
"""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_a_git_run_by_a_test_works_in_the_directory_it_is_run_in(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)

    found = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    assert Path(found) == tmp_path / ".git"


def test_under_a_rebase_exec_the_tests_leave_the_repository_alone(tmp_path):
    contributors = tmp_path / "contributors"
    subprocess.run(["git", "init", "--quiet", str(contributors)], check=True)
    config = contributors / ".git" / "config"
    before = config.read_bytes()

    result = run_as_a_rebase_exec(
        test_a_git_run_by_a_test_works_in_the_directory_it_is_run_in,
        contributors,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert config.read_bytes() == before


def run_as_a_rebase_exec(
    test: Callable[..., None], repository: Path
) -> subprocess.CompletedProcess[str]:
    """Run `test` of this file's as `git rebase --exec` runs a command.

    That is, with `repository`, the one being rebased, named in git's
    environment.
    """
    return subprocess.run(
        [
            sys.executable,
            *("-m", "pytest", "-q", "-n", "0"),
            *("-p", "no:cacheprovider", "-p", "no:randomly"),
            f"{__file__}::{test.__name__}",
        ],
        cwd=REPO,
        env={
            **os.environ,
            "GIT_DIR": str(repository / ".git"),
            "GIT_WORK_TREE": str(repository),
            "GIT_INDEX_FILE": str(repository / ".git" / "index"),
        },
        capture_output=True,
        text=True,
    )
