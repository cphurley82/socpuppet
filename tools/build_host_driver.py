#!/usr/bin/env python3
"""Build the card's Linux driver for the simulated RISC-V host, and a share.

Usage:
  uv run tools/build_host_driver.py              # into build/host-driver
  uv run tools/build_host_driver.py --root DIR --firmware DIR

🐧 The host board's Linux is the firmware's: a stock kernel, built by
firmware/build.py from RISC-V's defconfig, which builds DRM as a module
and leaves out its compute accelerator subsystem, which the card's driver
(drivers/accel/socpuppet) registers each card with. So this builds, against
a copy of the firmware's own build of that kernel and with the same LLVM:

- DRM's module again, with `CONFIG_DRM_ACCEL=y`, and the two modules it
  needs, which load into the released kernel as they are: the subsystem
  is DRM's alone, and nothing else in the kernel changes;
- the card's driver, as a module, with every warning an error;
- Alpine's Python for riscv64, with libffi, of the release the firmware
  pins, whose C library (musl) is in the host's root already.

It lays them out in `share`, the directory a test hands the host to mount
by 9p: `modules/`, each module, and `load`, the order to load them in;
and `usr/`, Python. tests/python/test_linux_card_driver.py adds a program.

🚧 Building these into the firmware itself would change the released
kernel's modules and the root filesystem, which is the firmware's to
decide: this needs the firmware built from source (firmware/build.py), not
the released images alone.

Each download is checked against its pin's SHA-256, and kept: a second run
fetches nothing, and builds again only what changed.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

import build_guest
from build_guest import (
    DRIVER,
    DRIVER_MODULE,
    REPOSITORY,
    VERSIONS,
    command,
    unpacked,
)
from needs import Failed

#: Where firmware/build.py builds: its Linux and its tools are in a folder
#: named for this machine, which holds `build_linux`.
FIRMWARE = REPOSITORY / "build" / "firmware"
LINUX_VERSION = VERSIONS["linux"]["version"]
#: What the host's kernel has beyond the firmware's build of it. ⚠️ Only
#: DRM's module is built again, so an option of the kernel itself, such as
#: the contiguous memory allocator the QEMU guest's driver takes big
#: buffers from, cannot be added here.
OPTIONS = ("CONFIG_DRM_ACCEL=y",)
#: The modules the driver needs, in the order they load: DRM's two
#: dependencies in RISC-V's defconfig, then DRM.
DRM_MODULES = (
    "drivers/video/backlight/backlight.ko",
    "drivers/gpu/drm/drm_panel_orientation_quirks.ko",
    "drivers/gpu/drm/drm.ko",
)
#: Alpine's packages that Python is, at the versions the guest's are
#: (build_guest.ALPINE), and the SHA-256 of each one's file for riscv64.
ALPINE = {
    name: {"version": build_guest.ALPINE[name]["version"], "sha256": sha256}
    for name, sha256 in (
        (
            "python3",
            "7f281c66dd18844124076a4b030f7fba6ed693cc60aabb5abfc148d899ceaa7f",
        ),
        (
            "libffi",
            "160fb337ef77ac5d0dbedc9d5475a6564f4a596235b7c327bc0d136b9f1fb648",
        ),
    )
}


def main() -> int:
    """Build the driver and the share. Returns the exit status."""
    parser = argparse.ArgumentParser(
        prog="tools/build_host_driver.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPOSITORY / "build" / "host-driver",
        help="where the build and the share go (build/host-driver)",
    )
    parser.add_argument(
        "--firmware",
        type=Path,
        default=FIRMWARE,
        help="where firmware/build.py built Linux (build/firmware)",
    )
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    try:
        build(args.root.resolve(), args.firmware.resolve())
    except Failed as failure:
        print(f"build_host_driver.py: {failure}", file=sys.stderr)
        return 1
    return 0


def build(root: Path, firmware: Path) -> None:
    """Build the modules and lay out the share."""
    stock = next(iter(sorted(firmware.glob("*/build_linux"))), None)
    if stock is None:
        raise Failed(
            f"There is no build of the host's Linux in {firmware}. Build "
            "the firmware from source first: uv run python firmware/build.py"
        )
    machine = stock.parent
    source = machine / f"linux-{LINUX_VERSION}"
    llvm = machine / f"llvm-{VERSIONS['sdk']['version']}" / "bin"
    root.mkdir(parents=True, exist_ok=True)
    # Named for the version, as the firmware's source is, so that a pin
    # changed is copied afresh; and copied again if the firmware's kernel
    # was built again since.
    built = root / f"build_linux-{LINUX_VERSION}"
    if (
        built.is_dir()
        and (stock / "vmlinux").exists()
        and (stock / "vmlinux").stat().st_mtime
        > (built / "vmlinux").stat().st_mtime
    ):
        shutil.rmtree(built)
    if not built.is_dir():
        print(f"🐧 Copying the firmware's build of Linux from {stock}")
        shutil.copytree(stock, built, symlinks=True)
    make = (
        *("make", "-C", str(source), f"O={built}", "ARCH=riscv"),
        f"LLVM={llvm}/",
        f"CC={llvm}/clang -Wno-missing-multilib",
        *("HOSTCC=cc", "HOSTCXX=c++"),
    )
    configure(source, built, make)
    print("🐧 Building DRM, with the accelerator subsystem, and the driver")
    command(*make, f"-j{os.cpu_count() or 1}", *DRM_MODULES)
    out = built / "socpuppet_accel"
    out.mkdir(exist_ok=True)
    command(*make, *(f"M={DRIVER}", f"MO={out}", "W=1", "KCFLAGS=-Werror"))
    share = root / "share"
    if share.exists():
        shutil.rmtree(share)
    modules = share / "modules"
    modules.mkdir(parents=True)
    loaded = [built / module for module in DRM_MODULES] + [out / DRIVER_MODULE]
    for module in loaded:
        shutil.copy(module, modules / module.name)
    (modules / "load").write_text(
        "".join(f"{module.name}\n" for module in loaded)
    )
    for name, pin in ALPINE.items():
        package = unpacked(
            root / f"alpine-{name}-{pin['version']}-riscv64",
            alpine_url(name, pin["version"]),
            pin["sha256"],
        )
        shutil.copytree(package / "usr", share / "usr", dirs_exist_ok=True)
    print(f"✅ The share is in {share}: modules/ and usr/.")


def configure(source: Path, built: Path, make: tuple[str, ...]) -> None:
    """Add `OPTIONS` to the kernel's configuration, and check it kept them."""
    options = built / "host-driver.config"
    options.write_text("".join(f"{line}\n" for line in OPTIONS))
    command(
        str(source / "scripts" / "kconfig" / "merge_config.sh"),
        *("-m", "-O", str(built)),
        str(built / ".config"),
        str(options),
    )
    command(*make, "olddefconfig")
    have = set((built / ".config").read_text().splitlines())
    if left_out := [line for line in OPTIONS if line not in have]:
        raise Failed(
            "Linux's configuration left out what the driver needs: "
            f"{', '.join(left_out)}."
        )


def alpine_url(name: str, version: str) -> str:
    """Where Alpine has its package `name` at `version`, for riscv64.

    💡 build_guest.alpine_url's, for the host's architecture: that tool
    builds for x86_64 alone, and is left as it is.
    """
    return build_guest.alpine_url(name, version).replace(
        "/x86_64/", "/riscv64/"
    )


if __name__ == "__main__":
    sys.exit(main())
