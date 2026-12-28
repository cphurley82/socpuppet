"""🐧 The archives a QEMU guest's root is made of, as cpio has them."""

import shutil
import subprocess

import pytest

from socpuppet.initramfs import archive, what_the_init_runs


@pytest.fixture
def unpacked(tmp_path):
    """Unpacks an archive with this machine's cpio, and gives the folder."""
    if shutil.which("cpio") is None:
        pytest.skip("there is no cpio here to unpack the archive with")

    def unpack(archived):
        subprocess.run(
            ["cpio", "--extract", "--quiet"],
            cwd=tmp_path,
            input=archived,
            check=True,
        )
        return tmp_path

    return unpack


class TestAnArchiveOfFiles:
    def test_unpacks_to_each_of_them_in_its_folder(self, unpacked):
        root = unpacked(archive({"spam/eggs/one": b"1", "spam/four": b"4444"}))

        assert (root / "spam/eggs/one").read_bytes() == b"1"
        assert (root / "spam/four").read_bytes() == b"4444"


class TestWhatTheGuestsInitRuns:
    @pytest.fixture
    def files(self, tmp_path):
        """What it is given to run `spam.py`, which has `eggs.py` beside it."""
        for name in ("spam", "eggs"):
            (tmp_path / f"{name}.py").write_text(name)
        return what_the_init_runs(tmp_path / "spam.py")

    def test_is_the_program_as_the_main_one(self, files):
        assert files["program/__main__.py"] == b"spam"

    def test_has_the_programs_beside_it_to_import(self, files):
        assert files["program/eggs.py"] == b"eggs"

    def test_has_the_packages_python_to_import(self, files):
        assert "program/socpuppet/__init__.py" in files
        assert "program/socpuppet/boards/__init__.py" in files
