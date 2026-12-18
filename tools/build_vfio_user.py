#!/usr/bin/env python3
"""Build libvfio-user, for socpuppet's vfio_user_host.

Usage:
  uv run tools/build_vfio_user.py              # into build/vfio-user
  uv run tools/build_vfio_user.py --root DIR

🐧 libvfio-user (https://github.com/nutanix/libvfio-user) is a library
that lets a program be a PCI device for a virtual machine: QEMU, its
client, reaches the device over a UNIX socket by the vfio-user protocol.
With it, a QEMU guest of this machine's own is the host of the puppet's
accelerator cards. It is BSD-3-Clause, and Linux's alone (it is built on
Linux's VFIO headers and eventfds). It is built here, from source, as a
static library, where `cmake --preset vfio-user` looks for it. Building it
needs meson, ninja, a C compiler and json-c's headers, and no root.

libvfio-user is pinned, and every change made to it is a patch in
cmake/patches/ with an entry in docs/upstream.md. A second run builds again
what changed, and fetches and applies nothing twice.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from needs import Failed, not_installed

REPOSITORY = Path(__file__).resolve().parents[1]
PATCHES = REPOSITORY / "cmake" / "patches"
VFIO_USER_COMMIT = "37491ed9af828fc161238dacd82e83ea35a09f87"  # v0.8
#: Where the build goes, and where it is installed, under the root.
BUILD = Path("build")
INSTALL = Path("install")

# What libvfio-user's build stops without: each program, and the Ubuntu
# package it comes in.
PROGRAMS = (
    ("git", "git"),
    ("cc", "build-essential"),
    ("meson", "meson"),
    ("ninja", "ninja-build"),
    ("pkg-config", "pkg-config"),
)
# The libraries it is built against, which pkg-config finds: each, its
# Ubuntu package, and its Homebrew formula (for the doctor's list; the
# library is Linux's alone).
LIBRARIES = (("json-c", "libjson-c-dev", "json-c"),)


def main() -> int:
    """Fetch libvfio-user and build it. Returns the exit status."""
    parser = argparse.ArgumentParser(
        prog="tools/build_vfio_user.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPOSITORY / "build" / "vfio-user",
        help="where libvfio-user's checkout, build and install go "
        "(build/vfio-user)",
    )
    args = parser.parse_args()
    # Each line is shown as it is printed, before the output of what runs
    # next, in a log as at a terminal.
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    try:
        build(args.root.resolve())
    except Failed as failure:
        print(f"build_vfio_user.py: {failure}", file=sys.stderr)
        return 1
    return 0


def build(root: Path) -> None:
    """Fetch libvfio-user at its pin, patch it, build and install it."""
    on_linux()
    check_the_machine()
    tree = root / "src"
    if not (tree / ".git").is_dir():
        git(
            "clone",
            "--quiet",
            "https://github.com/nutanix/libvfio-user.git",
            str(tree),
        )
    head = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if head != VFIO_USER_COMMIT:
        git("-C", str(tree), "fetch", "--quiet", "origin", VFIO_USER_COMMIT)
        git("-C", str(tree), "checkout", "--quiet", "--force", VFIO_USER_COMMIT)
    print(f"🧦 libvfio-user at {VFIO_USER_COMMIT[:8]}, in {tree}")
    for patch in sorted(PATCHES.glob("libvfio-user-*.patch")):
        apply(tree, patch)
    built = root / BUILD
    if not (built / "build.ninja").exists():
        # Release, since meson's debug build adds -Werror; static, so that
        # socpuppet's extension carries it and nothing is installed on the
        # machine.
        command(
            "meson",
            "setup",
            "-Ddefault_library=static",
            "--buildtype=release",
            f"--prefix={root / INSTALL}",
            "--libdir=lib",
            str(built),
            str(tree),
        )
    # The library alone: its unit tests do not build with every compiler,
    # and its samples are other devices.
    command("ninja", "-C", str(built), "lib/libvfio-user.a")
    command("meson", "install", "-C", str(built), "--no-rebuild", "--quiet")
    print(f"✅ libvfio-user is in {root / INSTALL}.")
    preset = "uv run cmake --preset vfio-user"
    if root != REPOSITORY / "build" / "vfio-user":
        preset += f" -DSOCPUPPET_VFIO_USER_DIR={root / INSTALL}"
    print(f"Next: {preset}")


def on_linux() -> None:
    """Stop if this machine is not Linux."""
    system = subprocess.run(
        ["uname", "-s"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if system != "Linux":
        raise Failed(
            f"libvfio-user is Linux's, and this machine runs {system}: it is "
            "built on Linux's VFIO headers and eventfds."
        )


def check_the_machine() -> None:
    """Stop, naming the packages to install, if anything is missing."""
    if missing := not_installed(PROGRAMS):
        raise Failed.without("libvfio-user cannot be built", missing)
    if missing := [
        (name, apt)
        for name, apt, _ in LIBRARIES
        if subprocess.run(["pkg-config", "--exists", name]).returncode != 0
    ]:
        raise Failed.without("libvfio-user cannot be built", missing)


def apply(tree: Path, patch: Path) -> None:
    """Apply a patch unless it is there already, and stop if it is neither.

    A patch that is neither was changed since `tree` was patched: a new
    checkout of the pin, with `git -C TREE checkout --force .`, takes it.
    """
    if applies(tree, patch):
        git("-C", str(tree), "apply", str(patch))
        print(f"  patched: {patch.name}")
    elif not applies(tree, patch, reverse=True):
        raise Failed(
            f"{patch.name} does not apply to {tree}, which an older patch "
            f"changed.\nPut it back with `git -C {tree} checkout --force .`, "
            "discarding any edits of yours there, and run this again."
        )


def applies(tree: Path, patch: Path, *, reverse: bool = False) -> bool:
    """Whether `patch` applies to `tree`, or with `reverse`, comes out."""
    return (
        subprocess.run(
            [
                "git",
                "-C",
                str(tree),
                "apply",
                *(["--reverse"] if reverse else []),
                "--check",
                str(patch),
            ],
            capture_output=True,
        ).returncode
        == 0
    )


def git(*args: str) -> None:
    """Run git, and stop if it fails."""
    command("git", *args)


def command(*argv: str) -> None:
    """Run a command, its output to the terminal, and stop if it fails."""
    if subprocess.run(argv).returncode != 0:
        raise Failed(f"{' '.join(argv)} failed")


if __name__ == "__main__":
    sys.exit(main())
