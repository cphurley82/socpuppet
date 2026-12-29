"""🐧 socpuppet.accel speaks the card's driver's user API, as its header has it.

The driver's user API is a C header, drivers/accel/socpuppet's
uapi/drm/socpuppet_accel.h, and socpuppet.accel says the same ioctls again
in Python, and what the flags of a card's state mean, since Python cannot
include a header. So a program compiled here from the header prints each
number, and the test holds the Python's to it. It runs where a C compiler and Linux's DRM headers
(/usr/include/drm, from the C library's development package) are.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import socpuppet as sp
from socpuppet import accel

REPO = Path(__file__).resolve().parents[2]
UAPI = REPO / "drivers" / "accel" / "socpuppet" / "uapi"
#: The ioctls, and the flags of a card's state, by their names in the header
#: and in socpuppet.accel.
NUMBERS = [
    "DRM_IOCTL_GEM_CLOSE",
    "DRM_IOCTL_SOCPUPPET_CREATE_BO",
    "DRM_IOCTL_SOCPUPPET_ENABLE",
    "DRM_IOCTL_SOCPUPPET_STATE",
    "DRM_IOCTL_SOCPUPPET_SEND",
    "DRM_IOCTL_SOCPUPPET_RECEIVE",
    "DRM_IOCTL_SOCPUPPET_ABORT",
    "DRM_IOCTL_SOCPUPPET_RESET",
    "DRM_SOCPUPPET_STATE_ENABLED",
    "DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST",
]

pytestmark = pytest.mark.skipif(
    shutil.which("cc") is None or not Path("/usr/include/drm/drm.h").exists(),
    reason="🐧 no C compiler, or no Linux DRM headers in /usr/include/drm",
)


def test_its_ioctls_and_flags_are_the_ones_the_drivers_header_says(tmp_path):
    if not UAPI.is_dir():
        pytest.skip(f"There is no {UAPI} here: it is not in the package.")
    source = tmp_path / "numbers.c"
    source.write_text(
        "#include <stdio.h>\n"
        "#include <drm/socpuppet_accel.h>\n"
        "int main(void) {\n"
        + "".join(
            f'  printf("%lu\\n", (unsigned long){name});\n' for name in NUMBERS
        )
        + "  return 0;\n}\n"
    )
    program = tmp_path / "numbers"
    subprocess.run(
        ["cc", f"-I{UAPI}", "-o", str(program), str(source)], check=True
    )

    said = subprocess.run(
        [str(program)], check=True, capture_output=True, text=True
    ).stdout.split()

    assert [int(number) for number in said] == [
        getattr(accel, name) for name in NUMBERS
    ]


class TestWhenTheRuntimeWaitsForTheCardsInterrupt:
    def test_it_waits_on_the_cards_device_no_longer_than_it_is_told(
        self, tmp_path, monkeypatch
    ):
        os.mkfifo(tmp_path / "accel0")
        driver = accel.AccelCardDriver(tmp_path / "accel0")
        waits = []
        monkeypatch.setattr(
            accel.select,
            "select",
            lambda read, write, error, seconds: waits.append(seconds),
        )

        list(driver.interrupted(timeout=sp.ms(10)))

        assert waits == [0.01]


class TestWhenAUserAsksForAChannelThroughTheKernelsDriver:
    def test_it_is_told_that_there_are_none_yet(self, tmp_path):
        os.mkfifo(tmp_path / "accel0")
        driver = accel.AccelCardDriver(tmp_path / "accel0")

        with pytest.raises(sp.NoChannel, match="Linux driver"):
            list(driver.open_channel())


class TestWhenAUserAsksTheKernelsDriverForItsCardsErrors:
    def test_it_is_told_that_nobody_reads_them_yet(self, tmp_path):
        os.mkfifo(tmp_path / "accel0")
        card = sp.Card(accel.AccelCardDriver(tmp_path / "accel0"))

        with pytest.raises(sp.NoErrorReports, match="Linux driver"):
            list(card.errors())


class TestWhenAProgramClosesACardsFileTwice:
    def test_what_was_opened_since_stays_open(self, tmp_path):
        (tmp_path / "accel0").touch()
        driver = accel.AccelCardDriver(tmp_path / "accel0")
        list(driver.close())

        # Linux gives the lowest number that is free: the closed file's.
        with open(tmp_path / "accel0") as opened_since:
            list(driver.close())

            assert os.fstat(opened_since.fileno())
