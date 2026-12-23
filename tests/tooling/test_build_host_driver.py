"""tools/build_host_driver.py, which builds the card's driver for the
simulated RISC-V host, and the share the host mounts.

The tool runs in this process, with what it would fetch and run stood in
for: each command it runs is noted and played by a stand-in that makes
what the real one would, and each package it would fetch is a folder the
stand-in makes. So the tests say what it asks for without building Linux.
"""

import importlib.util
import os
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "build_host_driver.py"
DRIVER = REPO / "drivers" / "accel" / "socpuppet"
VERSIONS = tomllib.loads((REPO / "firmware" / "versions.toml").read_text())
#: What the firmware's build of Linux is configured with, here.
STOCK_CONFIG = "CONFIG_DRM=m\n"


def _tool():
    if str(SCRIPT.parent) not in sys.path:  # for its siblings
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("build_host_driver", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Machine:
    """🎭 The firmware's build of Linux, and what the tool runs on it."""

    def __init__(self, tmp_path: Path, *, keeps_accel: bool = True) -> None:
        self.tool = _tool()
        self.firmware = tmp_path / "firmware"
        tools = self.firmware / "linux-x86_64"
        self.stock = tools / "build_linux"
        self.stock.mkdir(parents=True)
        (self.stock / ".config").write_text(STOCK_CONFIG)
        self.llvm = tools / f"llvm-{VERSIONS['sdk']['version']}" / "bin"
        self.root = tmp_path / "host-driver"
        self.keeps_accel = keeps_accel
        self.ran: list[tuple[str, ...]] = []
        self.fetched: list[str] = []
        #: Each folder compiled to bytecode, and the version of Python that
        #: compiled it.
        self.compiled: dict[Path, str] = {}

    def command(self, *argv: str) -> None:
        self.ran.append(argv)
        built = next(
            (Path(a[2:]) for a in argv if a.startswith("O=")), self.root
        )
        if argv[0].endswith("merge_config.sh") and self.keeps_accel:
            config = Path(argv[-2])
            config.write_text(config.read_text() + Path(argv[-1]).read_text())
        elif "compileall" in argv:
            self.compiled[Path(argv[-1])] = argv[argv.index("--python") + 1]
        elif mo := next((a for a in argv if a.startswith("MO=")), None):
            (Path(mo[3:]) / "socpuppet_accel.ko").write_bytes(b"driver")
        else:
            for module in (a for a in argv if a.endswith(".ko")):
                (built / module).parent.mkdir(parents=True, exist_ok=True)
                (built / module).write_bytes(b"module")

    def unpacked(self, tree: Path, url: str, sha256: str) -> Path:
        self.fetched.append(url)
        # A package's file is its name, its version and its build:
        # `python3-3.14.11-r0.apk`.
        name = url.rsplit("/", 1)[-1].rsplit("-", 2)[0]
        (tree / "usr" / "lib").mkdir(parents=True, exist_ok=True)
        (tree / "usr" / "lib" / f"{name}.so").write_bytes(b"library")
        return tree

    def run(self) -> None:
        self.tool.command = self.command
        self.tool.unpacked = self.unpacked
        self.tool.build(self.root, self.firmware)


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


class TestWhenTheToolBuildsAgainstTheFirmwaresLinux:
    def test_the_share_has_the_modules_and_the_order_they_load_in(
        self, machine
    ):
        machine.run()

        modules = machine.root / "share" / "modules"
        assert (modules / "load").read_text().split() == [
            "backlight.ko",
            "drm_panel_orientation_quirks.ko",
            "drm.ko",
            "uio.ko",
            "socpuppet_accel.ko",
        ]
        assert all(
            (modules / name).is_file()
            for name in (modules / "load").read_text().split()
        )

    def test_the_modules_are_built_by_the_firmwares_llvm(self, machine):
        machine.run()

        makes = [argv for argv in machine.ran if argv[0] == "make"]
        assert makes
        assert all(f"LLVM={machine.llvm}/" in argv for argv in makes)

    def test_the_firmwares_own_build_is_left_as_it_was(self, machine):
        machine.run()

        assert (machine.stock / ".config").read_text() == STOCK_CONFIG

    def test_the_kernel_is_given_the_accelerator_subsystem(self, machine):
        machine.run()

        (config,) = machine.root.glob("build_linux-*/.config")
        assert "CONFIG_DRM_ACCEL=y" in config.read_text().splitlines()

    def test_the_driver_is_built_with_warnings_as_errors(self, machine):
        machine.run()

        (driver,) = [argv for argv in machine.ran if f"M={DRIVER}" in argv]
        assert "W=1" in driver
        assert "KCFLAGS=-Werror" in driver

    def test_the_share_has_alpines_python_for_riscv64(self, machine):
        machine.run()

        assert machine.fetched
        assert all("/riscv64/" in url for url in machine.fetched)
        assert (machine.root / "share" / "usr" / "lib" / "python3.so").is_file()

    def test_the_share_has_numpy_and_each_library_it_needs(self, machine):
        # 🐧 What Alpine's numpy says it needs beside Python and musl.
        machine.run()

        libraries = machine.root / "share" / "usr" / "lib"
        for name in ("py3-numpy", "openblas", "libstdc++", "libgcc"):
            assert (libraries / f"{name}.so").is_file(), name

    def test_the_shares_python_is_compiled_by_a_python_of_its_version(
        self, machine
    ):
        # ⚠️ One minor version of Python cannot read another's bytecode.
        version = machine.tool.ALPINE["python3"]["version"]
        minor = ".".join(version.split(".")[:2])

        machine.run()

        assert machine.compiled == {
            machine.root / "share/usr/lib" / f"python{minor}": minor
        }


class TestWhenTheFirmwaresLinuxIsBuiltAgain:
    def test_the_copy_is_made_again_from_it(self, machine):
        (machine.stock / "vmlinux").write_bytes(b"kernel")
        machine.run()
        (machine.stock / ".config").write_text(STOCK_CONFIG + "CONFIG_EGGS=y\n")
        (machine.stock / "vmlinux").write_bytes(b"kernel again")
        later = (machine.stock / "vmlinux").stat().st_mtime + 10
        os.utime(machine.stock / "vmlinux", (later, later))

        machine.run()

        (copy,) = machine.root.glob("build_linux-*")
        assert "CONFIG_EGGS=y" in (copy / ".config").read_text().splitlines()


def test_a_kernel_that_leaves_the_subsystem_out_stops_the_build(tmp_path):
    machine = Machine(tmp_path, keeps_accel=False)

    with pytest.raises(machine.tool.Failed, match="CONFIG_DRM_ACCEL=y"):
        machine.run()


def test_with_no_build_of_the_firmwares_linux_it_says_to_build_it(tmp_path):
    tool = _tool()

    with pytest.raises(tool.Failed, match=r"firmware/build\.py"):
        tool.build(tmp_path / "host-driver", tmp_path / "nothing")
