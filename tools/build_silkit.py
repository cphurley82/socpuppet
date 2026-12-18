#!/usr/bin/env python3
"""Build Vector's SIL Kit, the process bridge's second pipe.

Usage:
  uv run tools/build_silkit.py                 # into build/silkit/install
  uv run tools/build_silkit.py --root DIR --jobs N

SIL Kit (https://github.com/vectorgrp/sil-kit) is open middleware for
simulators that talk to each other: a registry that introduces them, and
messages between them, on one machine or across a network. socpuppet's
process bridge can carry its messages over it, which is what will join
processes on two machines. It is MIT-licensed and needs nothing but a
compiler, CMake and Ninja; it is not part of the wheel, so whoever wants it
builds it here, from source, with no root, where `cmake --preset silkit`
looks for it. `uv run` puts uv's CMake and Ninja on the path.

SIL Kit is pinned to a release. A second run builds again what changed and
fetches nothing.
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from needs import Failed, not_installed

REPOSITORY = Path(__file__).resolve().parents[1]
#: Where SIL Kit's source, build and install go unless asked for elsewhere,
#: from the top of the repository.
ROOT = Path("build") / "silkit"
#: The newest release. The blade spike measured a build of SIL Kit's main
#: branch after it, which called itself 5.0.9 and was never released; a
#: release is what a reader can find again.
SILKIT_COMMIT = "52ad61d5399483c395585d5feee89d2e89fc74b1"  # v5.0.8, 2026-10-14
#: The libraries SIL Kit carries as git submodules and builds into itself.
#: Its fourth, googletest, is for its own tests, which are not built.
SUBMODULES = ("ThirdParty/asio", "ThirdParty/fmt", "ThirdParty/spdlog")

# What SIL Kit's build stops without: each program, the Ubuntu package it
# comes in, and the Homebrew formula.
PROGRAMS = (
    ("git", "git", "git"),
    ("cmake", "cmake", "cmake"),
    ("ninja", "ninja-build", "ninja"),
)


def main() -> int:
    """Build and install SIL Kit. Returns the exit status."""
    parser = argparse.ArgumentParser(
        prog="tools/build_silkit.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPOSITORY / ROOT,
        help="where SIL Kit's source, build and install go (build/silkit)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 4,
        help="how many files a build compiles at once (default: every core)",
    )
    args = parser.parse_args()
    # Each line is shown as it is printed, before the output of what runs
    # next, in a log as at a terminal.
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    root = args.root.resolve()
    try:
        build(root, args.jobs)
    except Failed as failure:
        print(f"build_silkit.py: {failure}", file=sys.stderr)
        return 1
    preset = "uv run cmake --preset silkit"
    if root != REPOSITORY / ROOT:
        preset += f" -DSOCPUPPET_SILKIT_DIR={install_of(root)}"
    print(f"Next: {preset}")
    return 0


def install_of(root: Path) -> Path:
    """Where SIL Kit is installed, built with `root` as the build's root."""
    return root / "install"


def build(root: Path, jobs: int) -> None:
    """Fetch SIL Kit at its pin, then build and install it under `root`."""
    if missing := not_installed(PROGRAMS):
        raise Failed.without("SIL Kit cannot be built", missing)
    started = time.monotonic()
    source = root / "src"
    if not (source / ".git").is_dir():
        git(
            "clone",
            "--quiet",
            "https://github.com/vectorgrp/sil-kit.git",
            str(source),
        )
    head = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if head != SILKIT_COMMIT:
        git("-C", str(source), "fetch", "--quiet", "origin", SILKIT_COMMIT)
        git("-C", str(source), "checkout", "--quiet", "--force", SILKIT_COMMIT)
    git(
        *("-C", str(source), "submodule", "update", "--init", "--quiet"),
        *SUBMODULES,
    )
    print(f"🧦 SIL Kit at {SILKIT_COMMIT[:8]}, in {source}")
    tree = root / "build"
    install = install_of(root)
    # A release build of the library and its registry, the program that
    # introduces participants to each other. None of SIL Kit's tests or
    # demos, nor its dashboard's client, which socpuppet does not use.
    command(
        *("cmake", "-S", str(source), "-B", str(tree), "-G", "Ninja"),
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_INSTALL_PREFIX={install}",
        "-DSILKIT_BUILD_TESTS=OFF",
        "-DSILKIT_BUILD_DEMOS=OFF",
        "-DSILKIT_BUILD_UTILITIES=ON",
        "-DSILKIT_BUILD_DASHBOARD=OFF",
    )
    command("cmake", "--build", str(tree), "--parallel", str(jobs))
    command("cmake", "--install", str(tree))
    took = round(time.monotonic() - started)
    print(f"✅ SIL Kit is installed in {install}, in {took} s.")


def git(*args: str) -> None:
    """Run git, and stop if it fails."""
    command("git", *args)


def command(*argv: str) -> None:
    """Run a command, its output to the terminal, and stop if it fails."""
    if subprocess.run(argv).returncode != 0:
        raise Failed(f"{' '.join(argv)} failed")


if __name__ == "__main__":
    sys.exit(main())
