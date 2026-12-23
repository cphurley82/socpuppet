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
- UIO, a module by itself, by which the driver wakes the program that waits
  for a scale-up link to change;
- the card's driver, as a module, with every warning an error;
- Alpine's Python for riscv64, with libffi, and its numpy, with the
  libraries that needs, of the release the firmware pins, whose C library
  (musl) is in the host's root already, all compiled to bytecode.

It lays them out in `share`, the directory a test hands the host to mount
by 9p: `modules/`, each module, and `load`, the order to load them in;
and `usr/`, Python and numpy. tests/python/test_linux_card_driver.py adds a
program.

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
    alpine_url,
    command,
    unpacked,
)
from needs import Failed

#: Where firmware/build.py builds: its Linux and its tools are in a folder
#: named for this machine, which holds `build_linux`.
FIRMWARE = REPOSITORY / "build" / "firmware"
LINUX_VERSION = VERSIONS["linux"]["version"]
#: What the host's kernel has beyond the firmware's build of it. ⚠️ Only
#: DRM's module and UIO's are built, so an option of the kernel itself, such as
#: the contiguous memory allocator the QEMU guest's driver takes big
#: buffers from, cannot be added here.
OPTIONS = ("CONFIG_DRM_ACCEL=y", "CONFIG_UIO=m")
#: The modules the driver needs, in the order they load: DRM's two
#: dependencies in RISC-V's defconfig, then DRM; and UIO.
MODULES = (
    "drivers/video/backlight/backlight.ko",
    "drivers/gpu/drm/drm_panel_orientation_quirks.ko",
    "drivers/gpu/drm/drm.ko",
    "drivers/uio/uio.ko",
)
#: Alpine's packages the share is made of, for riscv64: each one's version,
#: the repository it is in, and the SHA-256 of its file. Python and libffi
#: are at the versions the guest's are (build_guest.ALPINE).
#:
#: 🐧 numpy is Alpine's too, where the guest's is PyPI's wheel: PyPI has no
#: wheel of numpy's for riscv64. So the libraries a wheel carries come as
#: packages of their own: OpenBLAS, which multiplies numpy's matrices, and
#: the C++ and GCC runtimes. The zlib and libcrypto that Python's modules
#: load as numpy starts are in the host's root already. ⚠️ The repository
#: keeps only the newest build of each package: when Alpine rebuilds one,
#: pin that.
ALPINE = {
    "python3": {
        "version": build_guest.ALPINE["python3"]["version"],
        "repository": "main",
        "sha256": (
            "7f281c66dd18844124076a4b030f7fba6ed693cc60aabb5abfc148d899ceaa7f"
        ),
    },
    "libffi": {
        "version": build_guest.ALPINE["libffi"]["version"],
        "repository": "main",
        "sha256": (
            "160fb337ef77ac5d0dbedc9d5475a6564f4a596235b7c327bc0d136b9f1fb648"
        ),
    },
    "py3-numpy": {
        "version": "2.4.6-r0",
        "repository": "community",
        "sha256": (
            "c2c8bd22468aef3bfa7381674bd6c02ea550380582f4e7cf917d0a47c5c2f912"
        ),
    },
    "openblas": {
        "version": "0.3.30-r2",
        "repository": "community",
        "sha256": (
            "b001795f3ffab401589fa5baa4e0facff0cdb876e1242fe04c6c03c1cb35b011"
        ),
    },
    "libstdc++": {
        "version": "15.2.0-r5",
        "repository": "main",
        "sha256": (
            "dd2fe67cc1a9dd0e69bc1b6f7e51f699419c1073f105f740fa71f3ee502c2daf"
        ),
    },
    "libgcc": {
        "version": "15.2.0-r5",
        "repository": "main",
        "sha256": (
            "cff2a42ccdec635c115ccafb5efabf2b7c836df6a8eff133b63b98cd7c295cfa"
        ),
    },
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
    print("🐧 Building DRM, with its accelerators, UIO, and the driver")
    command(*make, f"-j{os.cpu_count() or 1}", *MODULES)
    out = built / "socpuppet_accel"
    out.mkdir(exist_ok=True)
    command(*make, *(f"M={DRIVER}", f"MO={out}", "W=1", "KCFLAGS=-Werror"))
    share = root / "share"
    if share.exists():
        shutil.rmtree(share)
    modules = share / "modules"
    modules.mkdir(parents=True)
    loaded = [built / module for module in MODULES] + [out / DRIVER_MODULE]
    for module in loaded:
        shutil.copy(module, modules / module.name)
    (modules / "load").write_text(
        "".join(f"{module.name}\n" for module in loaded)
    )
    for name, pin in ALPINE.items():
        package = unpacked(
            root / f"alpine-{name}-{pin['version']}-riscv64",
            alpine_url(
                name,
                pin["version"],
                repository=pin["repository"],
                architecture="riscv64",
            ),
            pin["sha256"],
        )
        shutil.copytree(package / "usr", share / "usr", dirs_exist_ok=True)
    compile_bytecode(share / "usr" / "lib")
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


def compile_bytecode(libraries: Path) -> None:
    """Compile Python's library and numpy, as the host would importing them.

    💡 On the host each instruction is interpreted, and compiling what
    numpy and socpuppet import takes it minutes, more than running it. This
    machine does it in a second, with the Python uv finds or fetches: any
    of the same minor version writes the bytecode Alpine's reads. ⚠️ Python
    trusts bytecode only while its source has the time it was compiled
    with, so a copy of the share must keep its files' times, as
    `shutil.copytree` does.
    """
    minor = ".".join(ALPINE["python3"]["version"].split(".")[:2])
    print(f"🧦 Compiling the share's Python with Python {minor}")
    command(
        *("uv", "run", "--no-project", "--python", minor),
        *("python", "-m", "compileall", "-q", "-j", "0"),
        str(libraries / f"python{minor}"),
    )


if __name__ == "__main__":
    sys.exit(main())
