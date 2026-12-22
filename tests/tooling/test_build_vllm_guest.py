"""tools/build_vllm_guest.py, which builds the vLLM guest's root disk.

The tool runs in this process, with what it would fetch and run stood in
for: its downloads come from files the test made, and each command it runs
is noted and played by a stand-in that makes what the real one would. The
stand-in for mke2fs writes the list of what the root holds in place of the
disk, so the tests say what goes on it without fetching or installing
gigabytes.
"""

import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "build_vllm_guest.py"


def _tool():
    if str(SCRIPT.parent) not in sys.path:  # for its siblings in tools/
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("build_vllm_guest", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The Python the root has, at the version the tool pins.
VERSION = _tool().PYTHON_VERSION
#: Where the root's Python and its packages are, as the guest sees them.
PYTHON = f"usr/local/bin/python{VERSION}"
LIBRARY = f"usr/local/lib/python{VERSION}"


@dataclass(frozen=True)
class Link:
    """A symbolic link in a tarball, to `target`."""

    target: str


@dataclass(frozen=True)
class Device:
    """A character device in a tarball, as a root filesystem's /dev has."""


def tarball(files: dict[str, bytes | Link | Device], mode: str) -> bytes:
    """A tarball of `files`, by name, written in `mode` ("w:gz", "w")."""
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode=mode) as archive:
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
            elif isinstance(data, Device):
                entry.type = tarfile.CHRTYPE
                entry.devmajor, entry.devminor = 1, 3
                archive.addfile(entry)
            else:
                entry.size = len(data)
                entry.mode = 0o755
                archive.addfile(entry, io.BytesIO(data))
    return made.getvalue()


#: Ubuntu's base, stood in for: a library, a link, and a device of /dev.
UBUNTU = {
    "./usr/lib/x86_64-linux-gnu/libc.so.6": b"glibc",
    "./bin": Link("usr/bin"),
    "./sbin": Link("usr/sbin"),
    "./usr/bin/bash": b"bash",
    "./usr/sbin/ldconfig": b"ldconfig",
    "./dev/null": Device(),
}
#: The standalone Python, as its tarball has it: under python/.
STANDALONE = {
    f"python/bin/python{VERSION}": b"python",
    f"python/lib/python{VERSION}/os.py": b"",
}
#: libnuma's package: 🎭 a tarball of its files, which the stand-in for
#: dpkg-deb unpacks.
NUMA = {"./usr/lib/x86_64-linux-gnu/libnuma.so.1": b"libnuma"}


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

    def download(self, url: str, to: Path) -> None:
        self.fetched.append(url)
        to.write_bytes(self.served[url])

    def command(self, *argv: str) -> None:
        """Note a command, and make what it would."""
        self.ran.append(argv)
        if argv[:2] == ("uv", "export"):
            Path(argv[argv.index("--output-file") + 1]).write_text(
                "vllm==0.35.0 --hash=sha256:0\n"
            )
        elif argv[:3] == ("uv", "pip", "install"):
            # Each package the requirements name, into the Python named.
            python = Path(argv[argv.index("--python") + 1])
            wanted = Path(argv[argv.index("--requirements") + 1])
            for line in wanted.read_text().splitlines():
                package = (
                    python.parents[1]
                    / f"lib/python{VERSION}/site-packages"
                    / line.partition("==")[0]
                )
                package.mkdir(parents=True)
                (package / "__init__.py").write_text("")
        elif argv[1:4] == ("-m", "compileall", "-q"):
            # Each module's bytecode, which holds its path as -s and -p
            # make it.
            stripped = argv[argv.index("-s") + 1]
            prefix = argv[argv.index("-p") + 1]
            for source in Path(argv[-1]).rglob("*.py"):
                cache = source.parent / "__pycache__"
                cache.mkdir(exist_ok=True)
                (cache / f"{source.stem}.pyc").write_text(
                    prefix + str(source.relative_to(stripped))
                )
        elif argv[0] == "dpkg-deb":
            with tarfile.open(argv[-2]) as package:
                package.extractall(argv[-1], filter="tar")
        elif argv[0] == "mke2fs":
            tree = Path(argv[argv.index("-d") + 1])
            Path(argv[-2]).write_text(
                json.dumps(
                    {
                        "label": argv[argv.index("-L") + 1],
                        **{
                            f"/{path.relative_to(tree)}": (
                                f"-> {path.readlink()}"
                                if path.is_symlink()
                                else path.read_bytes().decode()
                                if path.is_file()
                                else "/"
                            )
                            for path in sorted(tree.rglob("*"))
                        },
                    }
                )
            )

    def run(self):
        """Build; returns what stopped it, if anything did."""
        try:
            self.tool.build(self.root)
        except self.tool.Failed as failure:
            return failure
        return None

    def disk(self) -> dict[str, str]:
        """What the root disk holds, by path: a file's contents, a link's
        target after an arrow, or a slash for a folder; and its label."""
        return json.loads((self.root / "root.ext4").read_text())

    def commands_of(self, *program: str) -> list[tuple[str, ...]]:
        return [argv for argv in self.ran if argv[: len(program)] == program]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """An x86_64 Linux machine with what the tool needs, and pins of files
    the test made."""
    tool = _tool()
    stand_ins = Machine(tool=tool, root=tmp_path / "vllm-guest")
    files = {
        "UBUNTU": tarball(UBUNTU, "w:gz"),
        "PYTHON": tarball(STANDALONE, "w:gz"),
        "LIBNUMA": tarball(NUMA, "w:gz"),
    }
    for pin, data in files.items():
        monkeypatch.setitem(
            getattr(tool, pin), "sha256", hashlib.sha256(data).hexdigest()
        )
        stand_ins.served[getattr(tool, pin)["url"]] = data
    monkeypatch.setattr(tool, "download", stand_ins.download)
    monkeypatch.setattr(tool, "command", stand_ins.command)
    monkeypatch.setattr(tool, "machine", lambda: "x86_64")
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    return stand_ins


def test_its_root_is_ubuntus_base_with_its_links(machine):
    assert machine.run() is None

    disk = machine.disk()
    assert disk["/usr/lib/x86_64-linux-gnu/libc.so.6"] == "glibc"
    assert disk["/bin"] == "-> usr/bin"


def test_its_root_leaves_out_the_devices_ubuntus_base_has(machine):
    assert machine.run() is None

    assert "/dev/null" not in machine.disk()


def test_its_python_is_the_standalone_one_under_usr_local(machine):
    assert machine.run() is None

    assert machine.disk()[f"/{PYTHON}"] == "python"


def test_its_packages_are_the_vllm_groups_as_uv_lock_pins_them(machine):
    assert machine.run() is None

    (exported,) = machine.commands_of("uv", "export")
    assert "--frozen" in exported
    assert exported[exported.index("--only-group") + 1] == "vllm"
    (installed,) = machine.commands_of("uv", "pip", "install")
    assert "--require-hashes" in installed
    assert "--no-deps" in installed
    assert f"/{LIBRARY}/site-packages/vllm/__init__.py" in machine.disk()


def test_socpuppets_own_plugin_is_left_to_come_from_the_checkout(machine):
    assert machine.run() is None

    (exported,) = machine.commands_of("uv", "export")
    assert exported[exported.index("--no-emit-package") + 1] == (
        "socpuppet-vllm"
    )


def test_its_python_is_compiled_with_the_paths_the_guest_sees(machine):
    assert machine.run() is None

    assert machine.disk()[f"/{LIBRARY}/__pycache__/os.pyc"] == (
        f"/{LIBRARY}/os.py"
    )


def test_its_root_has_libnuma_from_ubuntus_package(machine):
    assert machine.run() is None

    assert machine.disk()["/usr/lib/x86_64-linux-gnu/libnuma.so.1"] == (
        "libnuma"
    )


def test_its_init_is_the_guests_where_linux_looks_first(machine):
    assert machine.run() is None

    # Through Ubuntu's link from /sbin.
    assert (
        machine.disk()["/usr/sbin/init"]
        == (REPO / "tools" / "vllm_guest" / "init").read_text()
    )


def test_its_root_has_where_the_program_and_the_model_are_mounted(machine):
    assert machine.run() is None

    disk = machine.disk()
    assert disk["/program"] == "/"
    assert disk["/model"] == "/"


def test_its_disk_is_labelled_vllm_guest(machine):
    assert machine.run() is None

    assert machine.disk()["label"] == "vllm-guest"


def test_the_tree_the_disk_was_made_from_is_taken_away(machine):
    assert machine.run() is None

    (made,) = machine.commands_of("mke2fs")
    assert not Path(made[made.index("-d") + 1]).exists()


def test_a_second_run_fetches_nothing(machine):
    machine.run()
    fetched = len(machine.fetched)

    assert machine.run() is None
    assert len(machine.fetched) == fetched


def test_a_download_that_is_not_what_was_pinned_is_refused(
    machine, monkeypatch
):
    monkeypatch.setitem(machine.tool.UBUNTU, "sha256", "0" * 64)

    failure = machine.run()

    assert "0" * 64 in str(failure)
    assert not (machine.root / "root.ext4").exists()


def test_on_a_machine_that_is_not_x86_64_it_stops_saying_which_it_builds(
    machine, monkeypatch
):
    monkeypatch.setattr(machine.tool, "machine", lambda: "aarch64")

    failure = machine.run()

    assert "x86_64" in str(failure)
    assert "aarch64" in str(failure)
    assert not machine.fetched


def test_without_dpkg_deb_it_stops_and_names_the_package(machine, monkeypatch):
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "dpkg-deb" else name
    )

    failure = machine.run()

    assert "sudo apt install dpkg" in str(failure)
    assert not machine.fetched
