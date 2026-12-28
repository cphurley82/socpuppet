#!/usr/bin/env python3
"""Fetch the compiler for the dsp_core's firmware.

Usage:
  uv run tools/dsp_toolchain.py              # into build/dsp-toolchain
  uv run tools/dsp_toolchain.py --root DIR

🎓 The dsp_core is a DSP (digital signal processor) of the Hexagon
architecture, so its firmware wants a compiler that writes Hexagon's
instructions. This one is clang, with its linker and its headers for HVX,
the core's vector unit: the open toolchain_for_hexagon
(https://github.com/quic/toolchain_for_hexagon), which is LLVM, under the
Apache License 2.0 with LLVM's exceptions. It is fetched ready built, for
Linux on x86-64: 204 MB, and 500 MB unpacked. It needs no root, and nothing
is installed on the machine.

`cmake --preset qbox` finds it where this puts it. The archive is pinned by
its release and its SHA-256, and is checked before it is unpacked. A second
run fetches nothing.
"""

import argparse
import platform
import sys
import tempfile
from pathlib import Path

from build_guest import check_pin, command, download
from needs import Failed, not_installed

REPOSITORY = Path(__file__).resolve().parents[1]
#: Where the toolchain goes unless asked for elsewhere, from the top of the
#: repository. CMake looks for it there (cmake/Dependencies.cmake).
ROOT = Path("build") / "dsp-toolchain"
RELEASE = "23.1.6"
URL = (
    "https://artifacts.codelinaro.org/artifactory/"
    f"codelinaro-toolchain-for-hexagon/{RELEASE}/"
    f"clang+llvm-{RELEASE}-cross-hexagon-unknown-linux-musl"
    "_x86_64-linux-gnu.tar.zst"
)
#: The archive's, as the release's own SHA256SUMS has it.
SHA256 = "cfa906c906478b4a60ebb75cf6912470960d35086f075d3db4af7016481cd2d1"
#: The folder of the archive that is the toolchain.
INSIDE = Path(
    f"clang+llvm-{RELEASE}-cross-hexagon-unknown-linux-musl/x86_64-linux-gnu"
)
#: The file in the toolchain that says which archive it came from: the
#: archive's SHA-256.
STAMP = "socpuppet-fetched"
#: The machine the archive is for, as `uname -sm` says it.
MACHINE = "Linux x86_64"
# What fetching and unpacking it stops without: each program, and the Ubuntu
# package it comes in. tar unpacks a .zst with zstd's own program.
PROGRAMS = (("curl", "curl"), ("tar", "tar"), ("zstd", "zstd"))


def main() -> int:
    """Fetch the toolchain. Returns the exit status."""
    parser = argparse.ArgumentParser(
        prog="tools/dsp_toolchain.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPOSITORY / ROOT,
        help="where the toolchain goes (build/dsp-toolchain)",
    )
    args = parser.parse_args()
    # Each line is shown as it is printed, before the output of what runs
    # next, in a log as at a terminal.
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    try:
        fetch(args.root.resolve())
    except Failed as failure:
        print(f"dsp_toolchain.py: {failure}", file=sys.stderr)
        return 1
    return 0


def fetch(root: Path) -> None:
    """Fetch the toolchain into `root`, unless it is there already.

    It is unpacked beside `root` and moved there whole, so a fetch that
    fails leaves nothing behind. A toolchain of another pin is replaced.
    """
    if fetched(root):
        print(f"🧦 The DSP's compiler, {RELEASE}, is in {root} already.")
        return
    check_the_machine()
    print(f"🧦 Fetching the DSP's compiler, {RELEASE}: 204 MB")
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as staging:
        archive = Path(staging) / URL.rsplit("/", 1)[-1]
        download(URL, archive)
        check_pin(archive, SHA256)
        unpacked = Path(staging) / "unpacked"
        unpacked.mkdir()
        command("tar", "-xf", str(archive), "-C", str(unpacked))
        toolchain = unpacked / INSIDE
        (toolchain / STAMP).write_text(SHA256)
        if root.exists():
            root.rename(Path(staging) / "replaced")
        toolchain.rename(root)
    print(f"✅ The DSP's compiler is in {root}.")
    preset = "uv run cmake --preset qbox"
    if root != REPOSITORY / ROOT:
        preset += f" -DSOCPUPPET_DSP_TOOLCHAIN_DIR={root}"
    print(f"Next: {preset}")


def fetched(root: Path) -> bool:
    """Whether `root` has the toolchain of today's pin."""
    stamp = root / STAMP
    return stamp.is_file() and stamp.read_text() == SHA256


def check_the_machine() -> None:
    """Stop if the archive is not for this machine, or cannot be unpacked."""
    if (machine := this_machine()) != MACHINE:
        raise Failed(
            f"The DSP's compiler is built for {MACHINE} alone, and this "
            f"machine is {machine}. The rest of socpuppet works without it."
        )
    if missing := not_installed(PROGRAMS):
        raise Failed.without("The DSP's compiler cannot be fetched", missing)


def this_machine() -> str:
    """This machine's system and architecture, as `uname -sm` has them."""
    return f"{platform.system()} {platform.machine()}"


if __name__ == "__main__":
    sys.exit(main())
