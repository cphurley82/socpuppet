"""The card boot lab's example prints what the lab says to look at.

docs/labs/card-boot.md is a session with examples/card_boot.py, a card with
no flash that its host boots, well and badly. With no arguments it is also
a test of its own, as every example is (tests/python/CMakeLists.txt).
"""

import pathlib
import subprocess
import sys

import pytest

from processes import environment

# ctest's code for "could not be run here", which is not a failure.
COULD_NOT_RUN = 77

AN_ANSWER = "The card answers: [12. 15. 18. 21.]\n"


@pytest.fixture
def example(pytestconfig):
    """The example, as a path."""
    example = pathlib.Path(pytestconfig.rootpath) / "examples/card_boot.py"
    if not example.exists():
        pytest.skip(
            "The examples are not here: these tests are being run away "
            "from the source tree, against an installed socpuppet."
        )
    return example


@pytest.fixture
def show(example):
    """Runs the example with `arguments`, and returns what it printed."""

    def run(*arguments):
        result = run_with(example, *arguments)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return run


@pytest.fixture
def the_labs_boot(pytestconfig):
    """What step 2 of the lab says the example prints."""
    lab = pathlib.Path(pytestconfig.rootpath) / "docs/labs/card-boot.md"
    step = lab.read_text().partition("\n## 2. ")[2]
    return step.partition("```text\n")[2].partition("```")[0]


@pytest.fixture
def the_stand_ins_log(the_labs_boot):
    """The two lines of the boot log in it: the ROM's, and the loader's."""
    return the_labs_boot.partition("boot log:\n")[2].partition(AN_ANSWER)[0]


@pytest.fixture
def show_the_real(show, firmware):
    """The same with the real programs, skipped where they are not built."""
    for name in (
        "rom_accelerator.elf",
        "loader_accelerator.elf",
        "accelerator_socpuppet_accelerator.elf",
    ):
        firmware(name)
    return lambda *arguments: show("--real", *arguments)


class TestWhenTheCardIsBooted:
    def test_it_prints_what_the_lab_shows(self, show, the_labs_boot):
        assert show() == the_labs_boot


class TestWhenTheFirmwareIsDamaged:
    def test_the_refusal_is_shown_and_then_a_boot_with_it_mended(
        self, show, the_stand_ins_log
    ):
        said = show("--scenario", "damaged firmware")

        refusal, _, mended = said.partition("Mended")
        assert "CardBootRefused: image firmware, reason BAD_CRC" in refusal
        assert "\n  rom: stand-in loader: " in refusal
        assert "\n  loader: stand-in firmware: bad CRC: its header" in refusal
        assert the_stand_ins_log in mended
        assert AN_ANSWER in mended


class TestWhenTheLoaderIsNotAnImage:
    def test_the_refusal_is_the_roms(self, show):
        said = show("--scenario", "not a loader")

        assert "CardBootRefused: image loader, reason NOT_AN_IMAGE" in said
        assert "  rom: what the host has is not an image\n" in said


class TestWhenTheCardSaysNothing:
    def test_the_stage_it_stopped_at_is_shown_and_how_long_it_was_given(
        self, show
    ):
        said = show("--scenario", "silent card")

        assert "CardBootStalled: stage STARTING" in said
        assert "It said nothing." in said
        assert "It took 5000.0 ms of simulated time." in said


class TestWhenTheCardIsReset:
    def test_it_boots_again_refuses_the_old_handle_and_answers(
        self, show, the_stand_ins_log
    ):
        said = show("--scenario", "reset")

        before, _, after = said.partition("Reset.")
        for each in (before, after):
            assert the_stand_ins_log in each
            assert AN_ANSWER in each
        assert "StaleHandle\n  Handle 1 was given before" in after


class TestWhenTheCardRunsTheRealPrograms:
    def test_its_boot_log_names_them_and_it_gives_the_same_answer(
        self, show_the_real
    ):
        said = show_the_real()

        assert "  rom: loader_accelerator: " in said
        assert "  loader: accelerator_socpuppet_accelerato: " in said
        assert AN_ANSWER in said

    def test_the_real_rom_refuses_what_is_not_an_image(self, show_the_real):
        said = show_the_real("--scenario", "not a loader")

        assert "CardBootRefused: image loader, reason NOT_AN_IMAGE" in said
        assert "  rom: what the host has is not an image\n" in said

    def test_the_real_loader_refuses_damaged_firmware(self, show_the_real):
        said = show_the_real("--scenario", "damaged firmware")

        assert "CardBootRefused: image firmware, reason BAD_CRC" in said
        assert "loader: accelerator_socpuppet_accelerato: bad CRC: " in said

    def test_a_silent_one_is_given_up_at_the_same_stage(self, show_the_real):
        said = show_the_real("--scenario", "silent card")

        assert "CardBootStalled: stage STARTING" in said

    def test_reset_it_boots_again_refuses_the_old_handle_and_answers(
        self, show_the_real
    ):
        _, _, after = show_the_real("--scenario", "reset").partition("Reset.")

        assert "  rom: loader_accelerator: " in after
        assert "StaleHandle\n" in after
        assert AN_ANSWER in after


class TestWhenTheRealProgramsAreNotThere:
    def test_it_says_how_to_build_them_and_counts_as_not_run(
        self, example, tmp_path
    ):
        result = run_with(
            example,
            "--real",
            SOCPUPPET_FIRMWARE_DIR=str(tmp_path),
            SOCPUPPET_REQUIRE_FIRMWARE="",
        )

        assert result.returncode == COULD_NOT_RUN
        assert "firmware/build.py" in result.stdout

    def test_the_stand_in_needs_none(self, example, tmp_path):
        result = run_with(example, SOCPUPPET_FIRMWARE_DIR=str(tmp_path))

        assert result.returncode == 0, result.stderr


def run_with(example, *arguments, **extra_environment):
    """Run the example as a program, and return the finished process."""
    return subprocess.run(
        [sys.executable, str(example), *arguments],
        env=environment(**extra_environment),
        capture_output=True,
        text=True,
    )
