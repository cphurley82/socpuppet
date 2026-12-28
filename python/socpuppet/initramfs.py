"""🐧 Files for a QEMU guest's root, as a cpio archive Linux unpacks.

An initramfs is a cpio archive in the "newc" format, and Linux unpacks
several one after the other as one: so whoever boots the guest that
tools/build_guest.py built adds files of their own by putting an archive of
them after that guest's. They are the files as they are when the guest
boots, never a copy from when it was built.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

#: Each entry's header starts with this.
MAGIC = b"070701"
#: What a folder and a file are, with who may do what.
FOLDER = 0o040755
FILE = 0o100644


def archive(files: Mapping[str, bytes]) -> bytes:
    """A newc archive of `files`, by their paths from the root.

    Each file's folders come before it.
    """
    made = bytearray()
    folders: set[PurePosixPath] = set()
    for number, (name, data) in enumerate(files.items(), start=1):
        path = PurePosixPath(name)
        for folder in reversed(path.parents[:-1]):
            if folder not in folders:
                folders.add(folder)
                made += _entry(str(folder), b"", FOLDER, inode=0)
        made += _entry(name, data, FILE, inode=number)
    made += _entry("TRAILER!!!", b"", 0, inode=0)
    return bytes(made)


def what_the_init_runs(program: Path) -> dict[str, bytes]:
    """The files the guest's init (tools/guest/init) runs `program` from.

    By their paths from the root, for `archive`. The init runs `/program`,
    whose `__main__.py` is the program. Beside it are the programs in the
    same folder, which it may import from, and this package's pure Python:
    the simulator's extension stays here.
    """
    package = Path(__file__).parent
    return {
        "program/__main__.py": program.read_bytes(),
        **{
            f"program/{path.name}": path.read_bytes()
            for path in sorted(program.parent.glob("*.py"))
        },
        **{
            f"program/socpuppet/{path.relative_to(package)}": path.read_bytes()
            for path in sorted(package.rglob("*.py"))
        },
    }


def _entry(name: str, data: bytes, mode: int, *, inode: int) -> bytes:
    """One entry: its header, its name and its data, each padded to 4."""
    named = name.encode() + b"\0"
    fields = (inode, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(named), 0)
    header = MAGIC + "".join(f"{field:08X}" for field in fields).encode()
    return _padded(header + named) + _padded(data)


def _padded(data: bytes) -> bytes:
    return data + bytes(-len(data) % 4)
