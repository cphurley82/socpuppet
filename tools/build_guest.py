#!/usr/bin/env python3
"""Build the QEMU guest that is the accelerator cards' host: Linux and busybox.

Usage:
  uv run tools/build_guest.py              # into build/guest
  uv run tools/build_guest.py --root DIR

🐧 With sp.VfioUserHost (docs/models/vfio-user-host.md), a QEMU virtual
machine of this machine's own architecture is the cards' host: its Linux
finds them on its PCI bus, as it would cards in a slot. This builds what
QEMU boots there, two files in the root:

- `bzImage`, Linux at the version the firmware pins
  (firmware/versions.toml), built from source with x86_64's defconfig and
  tools/guest/linux.config: the compute accelerator subsystem, for the
  card's driver, and VFIO built in, with its no-IOMMU mode, for a program
  in the guest that drives a card from user space;
- `initramfs.cpio`, its root filesystem in memory: Alpine's static
  busybox and its Python, with the libraries Python needs (musl and
  libffi), all of the release the firmware pins; tools/guest/register.c,
  built static; the card's driver, drivers/accel/socpuppet, built as a
  module for the guest's kernel; and tools/guest/init, which says what the
  guest finds, loads the driver, runs a program of Python's if it was
  given one, and powers it off.

The program is added at boot, after this archive, by whoever boots the
guest: tests/python/test_qemu_guest.py adds tools/guest/drive_the_cards.py
with socpuppet's Python package as it is in the checkout, so neither is
ever a stale copy.

🚧 There is no released image of it yet, as there is of the firmware: it
is built here, by this recipe, which needs a C compiler and the kernel's
build tools, and no root. It is built for x86_64 alone so far.

Each download is checked against its pin's SHA-256, and kept: a second run
fetches nothing, and builds again only what changed.
"""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

from needs import Failed, Wanted, not_installed

REPOSITORY = Path(__file__).resolve().parents[1]
#: The recipe's own files: the kernel's options and the guest's init.
GUEST = REPOSITORY / "tools" / "guest"
OPTIONS = GUEST / "linux.config"
INIT = GUEST / "init"
REGISTER = GUEST / "register.c"
#: The card's driver, a kernel module, and where in the guest it goes: under
#: the kernel's release, where a distribution keeps a module built apart
#: from the kernel.
DRIVER = REPOSITORY / "drivers" / "accel" / "socpuppet"
DRIVER_MODULE = "socpuppet_accel.ko"
#: Where the firmware pins Linux and Alpine, which the guest shares.
VERSIONS = tomllib.loads(
    (REPOSITORY / "firmware" / "versions.toml").read_text()
)
LINUX = VERSIONS["linux"]
ALPINE_RELEASE = ".".join(VERSIONS["alpine"]["version"].split(".")[:2])
#: Alpine's packages the guest is made of, for x86_64, from the main
#: repository of that release: its static busybox, and its Python with
#: musl, the C library Python is built on, and libffi, which Python's
#: ctypes needs and socpuppet's package imports.
#: Alpine publishes no SHA-256 of a package's file, so each is of the file
#: as it was fetched when pinned. ⚠️ The repository keeps only the newest
#: build of each package: when Alpine rebuilds one, pin that.
ALPINE = {
    "busybox-static": {
        "version": "1.37.0-r35",
        "sha256": (
            "c20eb385b7b283b15141ffbe78c9bbe8684a6fda9c4a28f0c0a9052e1c46d8da"
        ),
    },
    "musl": {
        "version": "1.2.6-r3",
        "sha256": (
            "e142255d0fa397f14318996bc10378093dcc069dc3dd1b6818c8f28a789c21da"
        ),
    },
    "python3": {
        "version": "3.14.11-r0",
        "sha256": (
            "3dc2d992ef64c95061ce07b0c555dcedfeb422360f08d65bec919e59bdcaa5d6"
        ),
    },
    "libffi": {
        "version": "3.8.3-r0",
        "sha256": (
            "b20cb6ad84888133688e3b90e3bf10dcb11d2264e74465bcda9b728f2ffacbe4"
        ),
    },
}
#: The one architecture the guest is built for so far.
ARCHITECTURE = "x86_64"

# What building Linux stops without: each program, and the Ubuntu package
# it comes in.
PROGRAMS = (
    ("curl", "curl"),
    ("make", "make"),
    ("cc", "build-essential"),
    ("flex", "flex"),
    ("bison", "bison"),
    ("bc", "bc"),
)
# The libraries x86_64's kernel is built against, which pkg-config finds:
# each, and the Ubuntu package it comes in.
LIBRARIES = (("libelf", "libelf-dev"), ("openssl", "libssl-dev"))


def main() -> int:
    """Build the guest. Returns the exit status."""
    parser = argparse.ArgumentParser(
        prog="tools/build_guest.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPOSITORY / "build" / "guest",
        help="where the downloads, the build and the guest go (build/guest)",
    )
    args = parser.parse_args()
    # Each line is shown as it is printed, before the output of what runs
    # next, in a log as at a terminal.
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    try:
        build(args.root.resolve())
    except Failed as failure:
        print(f"build_guest.py: {failure}", file=sys.stderr)
        return 1
    return 0


def build(root: Path) -> None:
    """Fetch what the guest is made of, and build its kernel and its root."""
    if (found := machine()) != ARCHITECTURE:
        raise Failed(
            f"The guest is built for {ARCHITECTURE} alone so far, and this "
            f"machine is {found}: its QEMU runs a guest of its own "
            "architecture, so a guest for this one needs a recipe of its own."
        )
    check_the_machine()
    root.mkdir(parents=True, exist_ok=True)
    source = unpacked(
        root / f"linux-{LINUX['version']}",
        kernel_url(LINUX["version"]),
        LINUX["sha256"],
        inside=f"linux-{LINUX['version']}",
    )
    alpine = {
        name: unpacked(
            root / f"alpine-{name}-{pin['version']}",
            alpine_url(name, pin["version"]),
            pin["sha256"],
        )
        for name, pin in ALPINE.items()
    }
    built = root / "build_linux"
    built.mkdir(exist_ok=True)
    configure(source, built)
    print(f"🐧 Building Linux {LINUX['version']} for the guest")
    command(*make(source, built), f"-j{os.cpu_count() or 1}", "bzImage")
    shutil.copy(built / "arch" / "x86" / "boot" / "bzImage", root / "bzImage")
    module = driver(source, built, built / "socpuppet_accel")
    register = built / "register"
    command("cc", "-static", "-Os", "-o", str(register), str(REGISTER))
    initramfs(
        built,
        alpine["busybox-static"] / "bin" / "busybox.static",
        register,
        module,
        [tree for name, tree in alpine.items() if name != "busybox-static"],
        root,
    )
    print(f"✅ The guest is in {root}: bzImage and initramfs.cpio.")


def machine() -> str:
    """This machine's architecture, as Linux names it."""
    return platform.machine()


def check_the_machine() -> None:
    """Stop, naming the packages to install, if anything is missing."""
    if lacking := missing():
        raise Failed.without("The guest's kernel cannot be built", lacking)


def missing() -> list[Wanted]:
    """The programs and libraries this machine lacks, with their packages."""
    return [
        *not_installed(PROGRAMS),
        *((name, apt) for name, apt in LIBRARIES if not pkg_config_finds(name)),
    ]


def pkg_config_finds(library: str) -> bool:
    """Whether pkg-config finds `library`'s headers."""
    return subprocess.run(["pkg-config", "--exists", library]).returncode == 0


def kernel_url(version: str) -> str:
    """Where kernel.org has Linux `version`'s tarball."""
    major = version.split(".")[0]
    return (
        f"https://cdn.kernel.org/pub/linux/kernel/v{major}.x/"
        f"linux-{version}.tar.xz"
    )


def alpine_url(name: str, version: str) -> str:
    """Where Alpine has its package `name` at `version`, for x86_64."""
    return (
        f"https://dl-cdn.alpinelinux.org/alpine/v{ALPINE_RELEASE}/main/"
        f"x86_64/{name}-{version}.apk"
    )


def unpacked(tree: Path, url: str, sha256: str, *, inside: str = "") -> Path:
    """`tree`, unpacked from the tarball at `url`: fetched if need be.

    The tarball is checked against `sha256` before it is unpacked, and is
    unpacked beside `tree` and moved there whole, so that a fetch that
    fails leaves nothing behind. `inside` is the folder in the tarball
    that is the tree, if it has one.

    🐧 An Alpine package is a gzipped tar of its files, after its
    signature and what it says of itself, which come along too.
    """
    if tree.is_dir():
        return tree
    print(f"🧦 Fetching {url.rsplit('/', 1)[-1]}")
    with tempfile.TemporaryDirectory(dir=tree.parent) as staging:
        fetched = Path(staging) / url.rsplit("/", 1)[-1]
        download(url, fetched)
        with fetched.open("rb") as file:
            actual = hashlib.file_digest(file, "sha256").hexdigest()
        if actual != sha256:
            raise Failed(
                f"{fetched.name}'s SHA-256 is {actual}, not the {sha256} it "
                "was pinned with. Run this again; if it fails the same way, "
                "the file was changed where it is kept, and its pin is "
                "for whoever looks after the guest to settle."
            )
        unpacking = Path(staging) / "unpacked"
        with tarfile.open(fetched) as archive:
            archive.extractall(unpacking, filter="tar")
        (unpacking / inside).rename(tree)
    return tree


def download(url: str, to: Path) -> None:
    """Fetch one file, stopping if the server says no."""
    command(
        *("curl", "--fail", "--silent", "--show-error", "--location"),
        *("--output", str(to), url),
    )


def make(source: Path, built: Path) -> tuple[str, ...]:
    """The kernel's make, building out of `source` into `built`."""
    return ("make", "-C", str(source), f"O={built}", "ARCH=x86_64")


def configure(source: Path, built: Path) -> None:
    """Configure the kernel: x86_64's defconfig, with the guest's options.

    Stops, naming them, if the kernel leaves out any of the options asked
    for, as it does one whose dependencies are not met.
    """
    command(*make(source, built), "x86_64_defconfig")
    command(
        str(source / "scripts" / "kconfig" / "merge_config.sh"),
        *("-m", "-O", str(built)),
        str(built / ".config"),
        str(OPTIONS),
    )
    command(*make(source, built), "olddefconfig")
    have = set((built / ".config").read_text().splitlines())
    wanted = [
        line
        for line in OPTIONS.read_text().splitlines()
        if line.startswith("CONFIG_")
    ]
    if left_out := [line for line in wanted if line not in have]:
        raise Failed(
            "Linux's configuration left out what the guest asks for: "
            f"{', '.join(left_out)}. Its dependencies are not met in "
            f"x86_64's defconfig; {OPTIONS.relative_to(REPOSITORY)} needs "
            "them too."
        )


def driver(source: Path, built: Path, out: Path) -> Path:
    """The card's driver, built as a module for the kernel in `built`.

    🐧 A module built apart from the kernel's tree needs the kernel's list
    of the symbols it exports, which `make modules` writes, and is built
    into `out`, leaving the driver's source as it is. Returns the module.
    """
    print("🐧 Building the card's driver for the guest's kernel")
    command(*make(source, built), f"-j{os.cpu_count() or 1}", "modules")
    out.mkdir(exist_ok=True)
    command(
        *make(source, built),
        *(f"M={DRIVER}", f"MO={out}", "W=1", "KCFLAGS=-Werror"),
    )
    return out / DRIVER_MODULE


def initramfs(
    built: Path,
    busybox: Path,
    register: Path,
    module: Path,
    packages: list[Path],
    root: Path,
) -> None:
    """The guest's root, as a cpio: busybox, `register`, the driver, Alpine.

    The driver is its `module`, which goes where a distribution keeps a
    module built apart from the kernel. Alpine's is the files of each of
    its `packages`, each unpacked in its tree.
    🐧 An initramfs is a small root filesystem the kernel unpacks into
    memory and runs `/init` from, before it has any disk. It is made by
    the kernel's own tool, `usr/gen_init_cpio`, from a list of what goes
    in, and left uncompressed.
    """
    release = (built / "include/config/kernel.release").read_text().strip()
    modules = f"/lib/modules/{release}"
    extra = f"{modules}/extra"
    listed = built / "initramfs.list"
    listed.write_text(
        "\n".join(
            (
                "dir /dev 0755 0 0",
                "nod /dev/console 0600 0 0 c 5 1",
                "dir /bin 0755 0 0",
                f"file /bin/busybox {busybox} 0755 0 0",
                "slink /bin/sh busybox 0777 0 0",
                f"file /bin/register {register} 0755 0 0",
                *(
                    f"dir {folder} 0755 0 0"
                    for folder in ("/lib", "/lib/modules", modules, extra)
                ),
                f"file {extra}/{module.name} {module} 0644 0 0",
                f"file /init {INIT} 0755 0 0",
                *(line for tree in packages for line in listed_tree(tree)),
            )
        )
        + "\n"
    )
    command(
        str(built / "usr" / "gen_init_cpio"),
        *("-o", str(root / "initramfs.cpio")),
        str(listed),
    )


def listed_tree(tree: Path) -> list[str]:
    """`gen_init_cpio`'s lines for an unpacked package's files, at the root.

    Each folder comes before what is in it, and a link stays a link. What
    the package says of itself, its files named with a dot at its top, is
    left out.
    """
    lines = []
    for folder, folders, files in os.walk(tree):
        folders.sort()
        at = Path(folder)
        for name in [*folders, *sorted(files)]:
            path = at / name
            inside = path.relative_to(tree)
            if inside.parts[0].startswith("."):
                continue
            mode = f"{path.lstat().st_mode & 0o7777:04o}"
            if path.is_symlink():
                lines.append(f"slink /{inside} {os.readlink(path)} 0777 0 0")
            elif path.is_dir():
                lines.append(f"dir /{inside} {mode} 0 0")
            else:
                lines.append(f"file /{inside} {path} {mode} 0 0")
    return lines


def command(*argv: str) -> None:
    """Run a command, its output to the terminal, and stop if it fails."""
    if subprocess.run(argv).returncode != 0:
        raise Failed(f"{' '.join(argv)} failed")


if __name__ == "__main__":
    sys.exit(main())
