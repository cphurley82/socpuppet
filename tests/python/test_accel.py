"""🐧 socpuppet.accel speaks the card's driver's user API, as its header has it.

The driver's user API is a C header, drivers/accel/socpuppet's
uapi/drm/socpuppet_accel.h, and socpuppet.accel says the same ioctls again
in Python, and what the flags of a card's state mean, since Python cannot
include a header. So a program compiled here from the header prints each
number, and the test holds the Python's to it. It runs where a C compiler and Linux's DRM headers
(/usr/include/drm, from the C library's development package) are.
"""

import errno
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


class AKernel:
    """🎭 The card's driver in the kernel, to a program: it says the `state`
    it is given, and refuses each ioctl of `refused` with its errno."""

    def __init__(self, *, refused=None, **state):
        self._refused = refused or {}
        self._state = accel.CardState(**state)

    def ioctl(self, device, request, passed=None):
        if request in self._refused:
            error = self._refused[request]
            raise OSError(error, os.strerror(error))
        if request == accel.DRM_IOCTL_SOCPUPPET_STATE:
            passed[:] = b"".join(
                field.to_bytes(4, "little") for field in self._state
            )


@pytest.fixture
def driver_over(tmp_path, monkeypatch):
    """Makes the driver of a card whose kernel is an AKernel(...)."""

    def make(**kernel):
        os.mkfifo(tmp_path / "accel0")
        driver = accel.AccelCardDriver(tmp_path / "accel0")
        monkeypatch.setattr(accel.fcntl, "ioctl", AKernel(**kernel).ioctl)
        return driver

    return make


def open_files():
    """How many files this process has open."""
    return len(os.listdir("/proc/self/fd"))


class TestWhenThereIsNoChannelForAUserOfTheKernelsDriver:
    def test_it_is_told_that_the_card_was_made_with_none(self, driver_over):
        with pytest.raises(sp.NoChannel, match="made with no data channels"):
            list(driver_over(channels=0).open_channel())

    def test_it_is_told_to_close_one_when_each_is_in_use(
        self, driver_over, monkeypatch
    ):
        driver = driver_over(channels=2)

        def busy(path, flags):
            raise OSError(errno.EBUSY, os.strerror(errno.EBUSY))

        monkeypatch.setattr(accel.os, "open", busy)

        with pytest.raises(sp.NoChannel, match="Close one"):
            list(driver.open_channel())

    def test_it_is_told_what_holds_it_up_when_the_card_is_busy(
        self, driver_over
    ):
        driver = driver_over(
            channels=2,
            refused={accel.DRM_IOCTL_SOCPUPPET_ENABLE: errno.ETIMEDOUT},
        )

        open_before = open_files()

        with pytest.raises(TimeoutError, match="another user's run"):
            list(driver.open_channel())

        # Nor does it have a channel, which its file would keep.
        assert open_files() == open_before


class TestWhenTheKernelsDriverRefusesARequest:
    def test_one_for_the_whole_card_is_said_to_be(self, driver_over):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_SEND: errno.EPERM}
        )

        with pytest.raises(PermissionError, match="for the whole card"):
            list(driver.send(b"spam"))

    def test_one_with_another_programs_buffer_is_not(self, driver_over):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_SEND: errno.EACCES}
        )

        with pytest.raises(PermissionError, match="Permission denied"):
            list(driver.send(b"spam"))


class TestWhenAProgramThatMayNotResetACardFindsThatItsBootFailed:
    def test_it_is_told_why_it_did(self, driver_over):
        driver = driver_over(
            channels=2,
            boot_error=errno.ENOENT,
            refused={
                accel.DRM_IOCTL_SOCPUPPET_RESET: errno.EPERM,
                accel.DRM_IOCTL_SOCPUPPET_ENABLE: errno.ENOENT,
            },
        )

        with pytest.raises(sp.CardBootError, match="no loader"):
            list(driver.enable())
