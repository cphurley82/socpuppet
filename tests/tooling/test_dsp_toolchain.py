"""tools/dsp_toolchain.py, which fetches the compiler for the dsp_core.

The tool is given a small archive of the tests' own, at a `file:` URL which
curl reads as it does the web, in place of the 204 MB it is pinned to.
"""

import hashlib
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))

import dsp_toolchain  # noqa: E402

#: What the tool stops without, when it fetches the archive it is pinned to.
PROGRAMS_FOR_THE_PINNED_ARCHIVE = dsp_toolchain.PROGRAMS
#: The tests' archive is gzip's, and not zstd's as the pinned one is, so a
#: machine without zstd can run them.
PROGRAMS_FOR_THE_TESTS_ARCHIVE = tuple(
    (program, package)
    for program, package in dsp_toolchain.PROGRAMS
    if program != "zstd"
)


@pytest.fixture
def release(tmp_path, monkeypatch):
    """Pins the tool to an archive whose clang says what it is given."""
    monkeypatch.setattr(dsp_toolchain, "this_machine", lambda: "Linux x86_64")
    monkeypatch.setattr(
        dsp_toolchain, "PROGRAMS", PROGRAMS_FOR_THE_TESTS_ARCHIVE
    )

    def pin(says):
        made = tmp_path / f"release-{says}"
        clang = made / "inside" / dsp_toolchain.INSIDE / "bin" / "clang"
        clang.parent.mkdir(parents=True)
        clang.write_text(says)
        archive = made / "toolchain.tar.gz"
        with tarfile.open(archive, "w:gz") as packed:
            packed.add(made / "inside", arcname=".")
        monkeypatch.setattr(dsp_toolchain, "URL", archive.as_uri())
        monkeypatch.setattr(
            dsp_toolchain,
            "SHA256",
            hashlib.sha256(archive.read_bytes()).hexdigest(),
        )
        return archive

    return pin


def test_a_first_run_unpacks_the_archive_with_clang_in_the_roots_bin(
    release, tmp_path
):
    release("spam")
    root = tmp_path / "build" / "dsp-toolchain"

    dsp_toolchain.fetch(root)

    assert (root / "bin" / "clang").read_text() == "spam"


def test_a_second_run_fetches_nothing(release, tmp_path):
    archive = release("spam")
    root = tmp_path / "dsp-toolchain"
    dsp_toolchain.fetch(root)
    archive.unlink()

    dsp_toolchain.fetch(root)

    assert (root / "bin" / "clang").read_text() == "spam"


def test_an_archive_that_is_not_the_pinned_one_is_refused_and_not_unpacked(
    release, tmp_path, monkeypatch
):
    release("spam")
    monkeypatch.setattr(dsp_toolchain, "SHA256", "0" * 64)
    root = tmp_path / "dsp-toolchain"

    with pytest.raises(dsp_toolchain.Failed, match="SHA-256"):
        dsp_toolchain.fetch(root)

    assert not root.exists()


def test_the_toolchain_of_another_pin_is_replaced(release, tmp_path):
    root = tmp_path / "dsp-toolchain"
    release("spam")
    dsp_toolchain.fetch(root)
    release("eggs")

    dsp_toolchain.fetch(root)

    assert (root / "bin" / "clang").read_text() == "eggs"


@pytest.mark.parametrize("machine", ["Darwin arm64", "Linux aarch64"])
def test_a_machine_the_archive_is_not_for_is_told_so_before_any_fetch(
    release, tmp_path, monkeypatch, machine
):
    release("spam")
    monkeypatch.setattr(dsp_toolchain, "this_machine", lambda: machine)
    root = tmp_path / "dsp-toolchain"

    with pytest.raises(dsp_toolchain.Failed, match=machine):
        dsp_toolchain.fetch(root)

    assert not root.exists()


def test_a_machine_without_zstd_is_told_its_package(
    release, tmp_path, monkeypatch
):
    release("spam")
    monkeypatch.setattr(
        dsp_toolchain, "PROGRAMS", PROGRAMS_FOR_THE_PINNED_ARCHIVE
    )
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(dsp_toolchain.Failed, match=r"apt install .*zstd"):
        dsp_toolchain.fetch(tmp_path / "dsp-toolchain")
