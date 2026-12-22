"""tools/build_guest.py, which builds the QEMU guest the cards' host runs.

The tool runs in this process, with what it would fetch and run stood in
for: its downloads come from files the test made, and each command it runs
is noted and played by a stand-in that makes what the real one would. So
the tests say what it asks for without fetching or building Linux.
"""

import hashlib
import importlib.util
import io
import re
import shutil
import sys
import tarfile
import tomllib
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "build_guest.py"
#: The release the stand-in for the kernel's build says it is.
RELEASE = "6.0.1"
#: The card's driver's source, which the tool builds for the guest's kernel.
DRIVER = REPO / "drivers" / "accel" / "socpuppet"


def _tool():
    if str(SCRIPT.parent) not in sys.path:  # for its sibling, tools/needs.py
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("build_guest", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The kernel's options the tool asks for (tools/guest/linux.config).
WANTED = [
    line
    for line in (REPO / "tools" / "guest" / "linux.config")
    .read_text()
    .splitlines()
    if line.startswith("CONFIG_")
]
#: Those it asks to be off.
UNWANTED = [
    found[1]
    for found in re.finditer(
        r"^# (CONFIG_\w+) is not set$",
        (REPO / "tools" / "guest" / "linux.config").read_text(),
        re.MULTILINE,
    )
]


@dataclass(frozen=True)
class Link:
    """A symbolic link in a tarball, to `target`."""

    target: str


def tarball(files: dict[str, bytes | Link], compression: str) -> bytes:
    """A tarball of `files`, by name, compressed by `compression`.

    A file's folders come before it, as in Alpine's packages.
    """
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode=f"w:{compression}") as archive:
        folders: set[str] = set()
        for name, data in files.items():
            for parent in reversed(Path(name).parents[:-1]):
                if str(parent) not in folders:
                    folders.add(str(parent))
                    folder = tarfile.TarInfo(str(parent))
                    folder.type = tarfile.DIRTYPE
                    folder.mode = 0o755
                    archive.addfile(folder)
            entry = tarfile.TarInfo(name)
            if isinstance(data, Link):
                entry.type = tarfile.SYMTYPE
                entry.linkname = data.target
                archive.addfile(entry)
                continue
            entry.size = len(data)
            entry.mode = 0o755
            archive.addfile(entry, io.BytesIO(data))
    return made.getvalue()


#: What Alpine's packages hold, stood in for: each package's own
#: description comes along, as Alpine's does.
ALPINE = {
    "busybox-static": {".PKGINFO": b"", "bin/busybox.static": b"busybox"},
    "musl": {
        ".PKGINFO": b"",
        "lib/ld-musl-x86_64.so.1": b"musl",
        "lib/libc.musl-x86_64.so.1": Link("ld-musl-x86_64.so.1"),
    },
    "python3": {
        ".PKGINFO": b"",
        "usr/bin/python3.14": b"python",
        "usr/bin/python3": Link("python3.14"),
        "usr/lib/python3.14/os.py": b"",
    },
    "libffi": {".PKGINFO": b"", "usr/lib/libffi.so.8": b"libffi"},
    "zlib": {".PKGINFO": b"", "usr/lib/libz.so.1": b"zlib"},
}


#: What numpy's wheel holds, stood in for: its package, its own libraries
#: beside it, what a wheel says of itself, and what it carries that a
#: program has no use for.
NUMPY = {
    "numpy/__init__.py": b"",
    "numpy/_core/_multiarray_umath.so": b"numpy",
    "numpy/_core/tests/test_numeric.py": b"",
    "numpy/__init__.pyi": b"",
    "numpy.libs/libscipy_openblas64_.so": b"openblas",
    "numpy-1.0.dist-info/METADATA": b"",
    "numpy-1.0.dist-info/WHEEL": b"Tag: cp314-cp314-musllinux_1_2_x86_64\n",
}


def wheel(files: dict[str, bytes]) -> bytes:
    """A wheel of `files`: a zip."""
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return made.getvalue()


@dataclass
class Machine:
    """What the tool fetches from and runs on, stood in for."""

    tool: object
    root: Path
    #: What each URL serves.
    served: dict[str, bytes] = field(default_factory=dict)
    #: The URLs fetched, and the commands run, in order.
    fetched: list[str] = field(default_factory=list)
    ran: list[tuple[str, ...]] = field(default_factory=list)
    #: The kernel's options its configuration leaves out, whatever is asked.
    refused: frozenset[str] = frozenset()
    #: Those it turns on, whatever is asked, as when another selects them.
    selected: frozenset[str] = frozenset()

    def download(self, url: str, to: Path) -> None:
        self.fetched.append(url)
        to.write_bytes(self.served[url])

    def command(self, *argv: str) -> None:
        """Note a command, and make what it would."""
        self.ran.append(argv)
        out = next(
            (Path(arg[2:]) for arg in argv if arg.startswith("O=")), None
        )
        if "x86_64_defconfig" in argv:
            (out / ".config").write_text("CONFIG_64BIT=y\n")
        elif Path(argv[0]).name == "merge_config.sh":
            out = Path(argv[argv.index("-O") + 1])
            fragment = Path(argv[-1]).read_text().splitlines()
            with (out / ".config").open("a") as config:
                for line in fragment:
                    option = re.match(r"(?:# )?(CONFIG_\w+)[= ]", line)
                    if option and option[1] not in (
                        self.refused | self.selected
                    ):
                        config.write(line + "\n")
                for option in self.selected:
                    config.write(f"{option}=y\n")
        elif "bzImage" in argv:
            (out / "arch/x86/boot").mkdir(parents=True, exist_ok=True)
            (out / "arch/x86/boot/bzImage").write_bytes(b"kernel")
            (out / "usr").mkdir(exist_ok=True)
            (out / "usr/gen_init_cpio").write_text("")
            (out / "include/config").mkdir(parents=True, exist_ok=True)
            (out / "include/config/kernel.release").write_text(f"{RELEASE}\n")
        elif "modules" in argv:
            (out / "Module.symvers").write_text("")
        elif mo := next((a for a in argv if a.startswith("MO=")), None):
            # A module built apart from the kernel needs its symbols.
            if (out / "Module.symvers").exists():
                (Path(mo[3:]) / "socpuppet_accel.ko").write_bytes(b"driver")
        elif argv[0] == "cc":
            Path(argv[argv.index("-o") + 1]).write_text("register")
        elif Path(argv[0]).name == "gen_init_cpio":
            Path(argv[argv.index("-o") + 1]).write_text(
                Path(argv[-1]).read_text()
            )

    def run(self):
        """Build; returns what stopped it, if anything did."""
        try:
            self.tool.build(self.root)
        except self.tool.Failed as failure:
            return failure
        return None

    def commands_of(self, program: str) -> list[tuple[str, ...]]:
        return [argv for argv in self.ran if Path(argv[0]).name == program]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """An x86_64 Linux machine with what the tool needs, and pins of files
    the test made: a kernel's tarball and Alpine's packages."""
    tool = _tool()
    stand_ins = Machine(tool=tool, root=tmp_path / "guest")
    kernel = tarball(
        {
            "linux-6.0.1/Makefile": b"",
            "linux-6.0.1/scripts/kconfig/merge_config.sh": b"",
        },
        "xz",
    )
    packages = {name: tarball(files, "gz") for name, files in ALPINE.items()}
    monkeypatch.setattr(
        tool,
        "LINUX",
        {"version": "6.0.1", "sha256": hashlib.sha256(kernel).hexdigest()},
    )
    monkeypatch.setattr(
        tool,
        "ALPINE",
        {
            name: {
                "version": "1.0-r0",
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for name, data in packages.items()
        },
    )
    numpy = wheel(NUMPY)
    monkeypatch.setattr(
        tool,
        "WHEELS",
        {
            "numpy": {
                "version": "1.0",
                "url": "https://pypi.example/numpy-1.0.whl",
                "sha256": hashlib.sha256(numpy).hexdigest(),
            }
        },
    )
    stand_ins.served = {
        "https://pypi.example/numpy-1.0.whl": numpy,
        tool.kernel_url("6.0.1"): kernel,
        **{
            tool.alpine_url(name, "1.0-r0"): data
            for name, data in packages.items()
        },
    }
    monkeypatch.setattr(tool, "download", stand_ins.download)
    monkeypatch.setattr(tool, "command", stand_ins.command)
    monkeypatch.setattr(tool, "machine", lambda: "x86_64")
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tool, "pkg_config_finds", lambda library: True)
    return stand_ins


def test_it_puts_the_kernel_it_built_under_the_root(machine):
    assert machine.run() is None

    assert (machine.root / "bzImage").read_bytes() == b"kernel"


def test_its_linux_is_the_one_the_firmware_pins():
    pins = tomllib.loads((REPO / "firmware" / "versions.toml").read_text())

    assert pins["linux"] == _tool().LINUX


def test_its_initramfs_has_alpines_busybox_and_the_guests_init(machine):
    assert machine.run() is None

    listed = (machine.root / "initramfs.cpio").read_text()
    assert "/bin/busybox " in listed
    assert f"/init {REPO / 'tools' / 'guest' / 'init'} " in listed


def test_its_initramfs_has_alpines_python_where_the_package_puts_it(machine):
    assert machine.run() is None

    listed = (machine.root / "initramfs.cpio").read_text().splitlines()
    assert any(line.startswith("dir /usr/lib/python3.14 ") for line in listed)
    assert any(
        line.startswith("file /usr/lib/python3.14/os.py ") for line in listed
    )


def test_its_initramfs_keeps_the_packages_links_as_links(machine):
    assert machine.run() is None

    listed = (machine.root / "initramfs.cpio").read_text().splitlines()
    assert any(
        line.startswith("slink /usr/bin/python3 python3.14 ") for line in listed
    )
    assert any(
        line.startswith("slink /lib/libc.musl-x86_64.so.1 ld-musl-x86_64.so.1 ")
        for line in listed
    )


def test_its_initramfs_leaves_out_what_alpines_packages_say_of_themselves(
    machine,
):
    assert machine.run() is None

    assert ".PKGINFO" not in (machine.root / "initramfs.cpio").read_text()


def test_each_alpine_package_is_pinned_by_its_sha256():
    assert all(len(pin["sha256"]) == 64 for pin in _tool().ALPINE.values())


def test_each_wheel_is_pinned_by_its_sha256():
    assert all(len(pin["sha256"]) == 64 for pin in _tool().WHEELS.values())


def test_its_initramfs_has_numpy_and_its_libraries_where_pythons_packages_go(
    machine,
):
    assert machine.run() is None

    listed = (machine.root / "initramfs.cpio").read_text().splitlines()
    packages = "/usr/lib/python3.14/site-packages"
    for kept in (
        "numpy/__init__.py",
        "numpy/_core/_multiarray_umath.so",
        "numpy.libs/libscipy_openblas64_.so",
        "numpy-1.0.dist-info/METADATA",
    ):
        assert any(
            line.startswith(f"file {packages}/{kept} ") for line in listed
        ), kept


def test_its_initramfs_leaves_out_numpys_tests_and_type_stubs(machine):
    assert machine.run() is None

    listed = (machine.root / "initramfs.cpio").read_text().splitlines()
    packages = "/usr/lib/python3.14/site-packages"
    for left_out in ("numpy/_core/tests", "numpy/__init__.pyi"):
        assert not any(
            line.startswith(
                (f"file {packages}/{left_out}", f"dir {packages}/{left_out}")
            )
            for line in listed
        ), left_out


def test_a_wheel_built_for_another_python_than_alpines_is_refused_saying_both(
    machine, monkeypatch
):
    for_3_13 = wheel(
        {
            **NUMPY,
            "numpy-1.0.dist-info/WHEEL": (
                b"Tag: cp313-cp313-musllinux_1_2_x86_64\n"
            ),
        }
    )
    machine.served["https://pypi.example/numpy-1.0.whl"] = for_3_13
    monkeypatch.setitem(
        machine.tool.WHEELS["numpy"],
        "sha256",
        hashlib.sha256(for_3_13).hexdigest(),
    )

    failure = machine.run()

    assert "cp313" in str(failure)
    assert "cp314" in str(failure)
    assert not (machine.root / "initramfs.cpio").exists()


def test_a_wheel_that_is_not_what_was_pinned_is_refused(machine, monkeypatch):
    monkeypatch.setitem(machine.tool.WHEELS["numpy"], "sha256", "0" * 64)

    failure = machine.run()

    assert "0" * 64 in str(failure)
    assert not (machine.root / "initramfs.cpio").exists()


def test_its_initramfs_has_the_register_tool_built_static(machine):
    assert machine.run() is None

    (compiled,) = machine.commands_of("cc")
    assert "-static" in compiled
    assert str(REPO / "tools" / "guest" / "register.c") in compiled
    built = compiled[compiled.index("-o") + 1]
    listed = (machine.root / "initramfs.cpio").read_text()
    assert f"/bin/register {built} " in listed


def test_its_initramfs_has_the_cards_driver_where_its_kernel_looks(machine):
    assert machine.run() is None

    (built,) = [argv for argv in machine.ran if f"M={DRIVER}" in argv]
    module = Path(next(a for a in built if a.startswith("MO="))[3:])
    listed = (machine.root / "initramfs.cpio").read_text()
    assert (
        f"file /lib/modules/{RELEASE}/extra/socpuppet_accel.ko "
        f"{module / 'socpuppet_accel.ko'} "
    ) in listed


def test_the_cards_driver_is_built_with_warnings_as_errors(machine):
    assert machine.run() is None

    (built,) = [argv for argv in machine.ran if f"M={DRIVER}" in argv]
    assert "W=1" in built
    assert "KCFLAGS=-Werror" in built


def test_a_second_run_fetches_nothing(machine):
    machine.run()
    fetched = len(machine.fetched)

    assert machine.run() is None
    assert len(machine.fetched) == fetched


def test_a_download_that_is_not_what_was_pinned_is_refused(
    machine, monkeypatch
):
    monkeypatch.setitem(machine.tool.LINUX, "sha256", "0" * 64)

    failure = machine.run()

    assert "0" * 64 in str(failure)
    assert not (machine.root / "linux-6.0.1").exists()


def test_a_kernel_with_an_option_it_was_to_be_without_is_refused(machine):
    option = UNWANTED[0]
    machine.selected = frozenset({option})

    failure = machine.run()

    assert f"{option} is not set" in str(failure)
    assert not (machine.root / "bzImage").exists()


def test_a_kernel_that_leaves_out_an_option_asked_for_is_refused(machine):
    option = WANTED[0].partition("=")[0]
    machine.refused = frozenset({option})

    failure = machine.run()

    assert option in str(failure)
    assert not (machine.root / "bzImage").exists()


def test_on_a_machine_that_is_not_x86_64_it_stops_saying_which_it_builds(
    machine, monkeypatch
):
    monkeypatch.setattr(machine.tool, "machine", lambda: "aarch64")

    failure = machine.run()

    assert "x86_64" in str(failure)
    assert "aarch64" in str(failure)
    assert not machine.fetched


def test_without_flex_it_stops_and_names_the_package(machine, monkeypatch):
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "flex" else name
    )

    failure = machine.run()

    assert "sudo apt install flex" in str(failure)
    assert not machine.fetched
