#!/usr/bin/env python3
"""Build the vLLM guest's root disk: Ubuntu's base, Python, PyTorch and vLLM.

Usage:
  uv run tools/build_vllm_guest.py              # into build/vllm-guest
  uv run tools/build_vllm_guest.py --root DIR

🐧 The vLLM guest is the QEMU guest that tools/build_guest.py builds, its
kernel booted with this root disk in place of its initramfs, so that vLLM
runs in it as it is (docs/vllm-in-the-guest.md, and
tests/python/test_vllm_in_the_guest.py boots it). The initramfs's Python
is Alpine's, on musl, for which PyTorch has no wheels; this root is
glibc's. It is made, with no root and no container, of:

- Ubuntu 24.04's base (its C library, glibc 2.39, which vLLM's wheel asks
  for, and what a Linux userland needs), from Ubuntu's own tarball of it;
- CPython, the standalone build that uv installs for the checkout
  (python-build-standalone), at /usr/local, pinned at the release the
  checkout's virtual environment has: keep the two in step, since the
  packages' binaries are built for one Python;
- the `vllm` dependency group's packages at the versions uv.lock pins,
  each checked by the hash uv.lock has for it, installed into that
  Python: so the guest runs the PyTorch and the vLLM that this machine's
  tests of the plugin run;
- libnuma, which vLLM's own C++ for the CPU links, from Ubuntu's package,
  unpacked by dpkg-deb;
- tools/vllm_guest/init, the guest's first program, at /sbin/init.

It writes `root.ext4`, an ext4 filesystem the guest mounts read-only from
a virtio disk, made by mke2fs from a folder (`-d`), and the list of the
packages in it, `requirements.txt`. socpuppet's own Python package, its
vLLM plugin and the card's driver are not on it: whoever boots the guest
gives it them from the checkout, on a share, so they are never a stale
copy.

Licences, of what is fetched to make it: Ubuntu's packages each their own
(glibc LGPL-2.1, libnuma LGPL-2.1, the rest as Ubuntu's copyright files
in the root say); CPython the PSF licence; PyTorch BSD-3-Clause; vLLM
Apache-2.0; the other packages theirs, as their metadata in the root says.
The disk is for this machine, and is not published.

Each download is checked against its pin's SHA-256, and kept: a second run
fetches nothing. The disk is made afresh each run, in about a minute.
"""

import argparse
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

from build_guest import ARCHITECTURE, check_pin, command, download, machine
from needs import Failed, Wanted, not_installed

REPOSITORY = Path(__file__).resolve().parents[1]
#: The recipe's own file: the guest's init.
INIT = REPOSITORY / "tools" / "vllm_guest" / "init"
#: Ubuntu's base for x86-64: the release, and its tarball's SHA-256 as
#: Ubuntu's SHA256SUMS beside it says.
UBUNTU = {
    "url": (
        "https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/"
        "ubuntu-base-24.04.5-base-amd64.tar.gz"
    ),
    "sha256": (
        "e77b6f10c2590cef872b33ee9f635a0e3fd1f57fb074c0e52b5c7f56147a0c86"
    ),
}
#: The standalone CPython that uv installs for the checkout, stripped of
#: its debugging symbols, as its release's SHA256SUMS says.
PYTHON = {
    "url": (
        "https://github.com/astral-sh/python-build-standalone/releases/"
        "download/20261013/cpython-3.13.16%2B20261013-x86_64-unknown-linux-"
        "gnu-install_only_stripped.tar.gz"
    ),
    "sha256": (
        "d0080766b6b74aeb81e1949ef0d9a20e6c17f7b160fb295a69b936ccb17660be"
    ),
}
#: Where that Python is in the root, and its version.
PYTHON_VERSION = "3.13"
PYTHON_IN_ROOT = Path("usr/local/bin") / f"python{PYTHON_VERSION}"
#: Ubuntu 24.04's libnuma, as its archive's index says.
LIBNUMA = {
    "url": (
        "http://archive.ubuntu.com/ubuntu/pool/main/n/numactl/"
        "libnuma1_2.0.18-1ubuntu0.24.04.1_amd64.deb"
    ),
    "sha256": (
        "f333b8edf6f0b705c19f2a67008194df66f7aab0fa2350dc98510569a033ff29"
    ),
}
#: The dependency group whose packages go in, and the one of them that
#: comes from the checkout instead.
GROUP = "vllm"
PLUGIN = "socpuppet-vllm"
#: Where the guest mounts the shares it is given: the folders its init
#: (tools/vllm_guest/init) mounts them on, which a read-only root must have.
MOUNT_POINTS = ("program", "model")
#: The disk, and its label.
IMAGE = "root.ext4"
LABEL = "vllm-guest"
MIB = 1024 * 1024
#: Room on the disk past what the root holds, besides a tenth more.
HEADROOM_MIB = 256

#: What it stops without: each program, and the Ubuntu package it comes in.
PROGRAMS: tuple[Wanted, ...] = (
    ("curl", "curl"),
    ("dpkg-deb", "dpkg"),
    ("mke2fs", "e2fsprogs"),
)


def main() -> int:
    """Build the vLLM guest's root disk. Returns the exit status."""
    parser = argparse.ArgumentParser(
        prog="tools/build_vllm_guest.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPOSITORY / "build" / "vllm-guest",
        help="where the downloads and the disk go (build/vllm-guest)",
    )
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    try:
        build(args.root.resolve())
    except Failed as failure:
        print(f"build_vllm_guest.py: {failure}", file=sys.stderr)
        return 1
    return 0


def build(root: Path) -> None:
    """Fetch what the root is made of, and make its disk in `root`."""
    if (found := machine()) != ARCHITECTURE:
        raise Failed(
            f"The vLLM guest is built for {ARCHITECTURE} alone so far, and "
            f"this machine is {found}: its QEMU runs a guest of its own "
            "architecture, so a guest for this one needs a recipe of its own."
        )
    if lacking := not_installed(PROGRAMS):
        raise Failed.without("The vLLM guest cannot be built", lacking)
    downloads = root / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    ubuntu, python, libnuma = (
        fetched(pin, downloads) for pin in (UBUNTU, PYTHON, LIBNUMA)
    )
    tree = root / "tree"
    shutil.rmtree(tree, ignore_errors=True)
    tree.mkdir()
    print("🐧 Unpacking Ubuntu's base, Python and libnuma")
    unpack(ubuntu, tree)
    unpack(python, tree / "usr" / "local", inside="python")
    unpack_package(libnuma, tree)
    print(f"🧵 Installing the {GROUP} group's packages, as uv.lock pins them")
    install_packages(tree, root / "requirements.txt")
    compile_bytecode(tree)
    # 🐧 Where Linux looks for its first program first; Ubuntu's /sbin is
    # a link to /usr/sbin.
    shutil.copy(INIT, tree / "sbin" / "init")
    for folder in MOUNT_POINTS:
        (tree / folder).mkdir()
    print(f"💽 Making {IMAGE}")
    image = root / IMAGE
    image.unlink(missing_ok=True)
    command(
        "mke2fs",
        # 💡 The guest mounts it read-only, so it needs no journal.
        *("-q", "-t", "ext4", "-O", "^has_journal", "-L", LABEL),
        *("-d", str(tree)),
        str(image),
        f"{disk_size_mib(tree)}M",
    )
    shutil.rmtree(tree)
    print(f"✅ The vLLM guest's root is {image}.")


def fetched(pin: dict[str, str], downloads: Path) -> Path:
    """The file `pin` names, in `downloads`: fetched and checked if need be.

    A file that is not what was pinned is refused, and not kept.
    """
    kept = downloads / pin["url"].rsplit("/", 1)[-1]
    if kept.exists():
        return kept
    print(f"🧦 Fetching {kept.name}")
    with tempfile.TemporaryDirectory(dir=downloads) as staging:
        fetching = Path(staging) / kept.name
        download(pin["url"], fetching)
        check_pin(fetching, pin["sha256"])
        fetching.rename(kept)
    return kept


def unpack(tarball: Path, into: Path, *, inside: str = "") -> None:
    """Unpack a tarball into `into`, or what it has in its folder `inside`.

    Links stay links. Devices are left out: only root may make them, and
    the guest's /dev is the kernel's own.
    """
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball) as archive:
        members = []
        for member in archive.getmembers():
            if member.isdev():
                continue
            if inside:
                name = Path(member.name)
                if name.parts[:1] != (inside,) or len(name.parts) == 1:
                    continue
                member.name = str(Path(*name.parts[1:]))
            members.append(member)
        archive.extractall(into, members=members, filter="tar")


def unpack_package(deb: Path, into: Path) -> None:
    """Unpack a Debian package's files into `into`, as dpkg-deb does.

    ⚠️ dpkg-deb puts a folder where the root has a link to one, as Ubuntu's
    /lib is to /usr/lib: so only a package whose files are all under /usr
    unpacks rightly this way, as libnuma's are.
    """
    command("dpkg-deb", "--extract", str(deb), str(into))


def install_packages(tree: Path, requirements: Path) -> None:
    """Install the dependency group's packages into the root's Python.

    They are as uv.lock pins them: uv writes the group's pins out with
    each file's hash, and installs exactly those files, resolving nothing.
    The plugin is left out.
    """
    command(
        "uv",
        "export",
        *("--quiet", "--frozen", "--only-group", GROUP, "--no-emit-project"),
        *("--no-emit-package", PLUGIN, "--emit-index-url"),
        *("--project", str(REPOSITORY)),
        *("--output-file", str(requirements)),
    )
    command(
        "uv",
        "pip",
        "install",
        *("--python", str(tree / PYTHON_IN_ROOT), "--break-system-packages"),
        *("--require-hashes", "--no-deps"),
        # 💡 PyTorch's CPU builds are on its own index, the rest on PyPI:
        # each from whichever index has the version pinned.
        *("--index-strategy", "unsafe-best-match"),
        *("--requirements", str(requirements)),
    )


def compile_bytecode(tree: Path) -> None:
    """Compile the root's Python, as the guest would at each first import.

    💡 The root is read-only in the guest, which could keep no bytecode it
    compiled, and under QEMU's translation compiling vLLM's imports again
    in each of its processes takes minutes. Each file's path is written as
    the guest sees it, so that a traceback there finds its source.
    """
    command(
        str(tree / PYTHON_IN_ROOT),
        *("-m", "compileall", "-q", "-j", "0"),
        *("-s", str(tree), "-p", "/"),
        str(tree / "usr" / "local" / "lib" / f"python{PYTHON_VERSION}"),
    )


def disk_size_mib(tree: Path) -> int:
    """How big a disk `tree` fits on, in MiB.

    That is what its files hold, a tenth more for the filesystem's own, and
    some room.
    """
    held = sum(
        (Path(folder) / name).lstat().st_size
        for folder, _, names in os.walk(tree)
        for name in names
    )
    return held * 11 // 10 // MIB + HEADROOM_MIB


if __name__ == "__main__":
    sys.exit(main())
