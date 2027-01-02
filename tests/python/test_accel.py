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
from scripts import nothing_on_the_bus, play
from socpuppet import accel
from socpuppet.accelerator_messages import Request
from socpuppet.regs import (
    accelerator_request,
    accelerator_response,
    accelerator_rings,
)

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
    @pytest.fixture
    def card(self, tmp_path, monkeypatch):
        """A card, a FIFO whose number is 0:0, in a sysfs of the test's own."""
        os.mkfifo(tmp_path / "accel0")
        (tmp_path / "0:0" / "device").mkdir(parents=True)
        monkeypatch.setattr(accel, "_CHARACTER_DEVICES", tmp_path)
        return sp.Card(accel.AccelCardDriver(tmp_path / "accel0"))

    def test_it_is_told_the_counts_that_the_driver_has_in_sysfs(
        self, card, tmp_path
    ):
        function = tmp_path / "0:0" / "device"
        put_counts(function / "errors", memory_corrected=2, without_record=1)
        put_counts(
            function / "errors_total", memory_corrected=5, engine_contained=7
        )

        errors = play(card.errors(), nothing_on_the_bus)

        assert errors == sp.CardErrors(
            counts=sp.ErrorCounts(memory=sp.SourceCounts(corrected=2)),
            totals=sp.ErrorCounts(
                memory=sp.SourceCounts(corrected=5),
                engine=sp.SourceCounts(contained=7),
            ),
            events_lost=1,
            records=(),
        )

    def test_it_is_told_the_other_counts_of_a_card_with_no_sensors(
        self, card, tmp_path
    ):
        function = tmp_path / "0:0" / "device"
        for folder in ("errors", "errors_total"):
            put_counts(function / folder, link_contained=3, without_record=0)
            for severity in sp.SourceCounts._fields:
                (function / folder / f"sensor_{severity}").unlink()

        errors = play(card.errors(), nothing_on_the_bus)

        assert errors.counts == sp.ErrorCounts(
            link=sp.SourceCounts(contained=3)
        )

    def test_it_is_told_so_if_the_card_does_not_report_any(self, card):
        with pytest.raises(sp.NoErrorReports, match="errors=True"):
            play(card.errors(), nothing_on_the_bus)


class TestWhenAUserAsksTheKernelsDriverHowHotItsCardIs:
    def test_it_is_told_where_the_kernel_has_it(self, driver_over):
        card = sp.Card(driver_over())

        with pytest.raises(sp.NoTelemetry, match="hwmon"):
            play(card.telemetry(), nothing_on_the_bus)

    def test_nor_can_it_set_a_limit_yet(self, driver_over):
        card = sp.Card(driver_over())

        with pytest.raises(sp.NoTelemetry, match="hwmon"):
            play(card.set_warning("engines", 80.0), nothing_on_the_bus)


#: What the kernel's driver says of a file whose card died: of its firmware,
#: for the firmware's reason 3.
DIED = {"fatal": accelerator_rings.FATAL_FIRMWARE, "fatal_where": 3}
ITS_DEATH = sp.CardDeath(accelerator_rings.FATAL_FIRMWARE, 3)


class TestWhenTheCardDiedUnderTheKernelsDriver:
    def test_its_user_can_ask_what_of(self, driver_over):
        assert driver_over(**DIED).death == ITS_DEATH

    def test_there_is_nothing_to_tell_of_one_that_did_not(self, driver_over):
        assert driver_over().death is None

    def test_as_it_was_enabled_it_is_enabled_again_until_it_is_up(
        self, driver_over
    ):
        driver = driver_over(deaths=2, **DIED)

        play(driver.enable(), nothing_on_the_bus)

        assert play(driver.enabled(), nothing_on_the_bus)

    def test_too_often_whoever_enables_it_is_told_and_what_of(
        self, driver_over
    ):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_ENABLE: errno.ENOTRECOVERABLE},
            **DIED,
        )

        with pytest.raises(sp.CardKeepsDying, match="reset") as refusal:
            play(driver.enable(), nothing_on_the_bus)

        assert refusal.value.death == ITS_DEATH

    def test_too_often_whoever_asks_for_a_channel_is_told_so_too(
        self, driver_over
    ):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_ENABLE: errno.ENOTRECOVERABLE},
            channels=2,
            **DIED,
        )
        channel = play(driver.open_channel(), nothing_on_the_bus)

        with pytest.raises(sp.CardKeepsDying):
            play(channel.enable(), nothing_on_the_bus)

        assert channel.is_closed


def put_counts(folder, **counts):
    """Have `folder` the files the driver has of its counts: each is 0, but
    for `counts`."""
    folder.mkdir()
    names = [
        f"{source}_{severity}"
        for source in sp.ErrorCounts._fields
        for severity in sp.SourceCounts._fields
    ]
    for name, count in (dict.fromkeys(names, 0) | counts).items():
        (folder / name).write_text(f"{count}\n")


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
    it is given, and refuses each ioctl of `refused` with its errno. Its card
    never answers, and dies `deaths` times as it is enabled."""

    def __init__(self, *, refused=None, deaths=0, **state):
        self._refused = refused or {}
        self._deaths = deaths
        self._state = accel.CardState(**state)

    def ioctl(self, device, request, passed=None):
        if request in self._refused:
            error = self._refused[request]
            raise OSError(error, os.strerror(error))
        if request == accel.DRM_IOCTL_SOCPUPPET_ENABLE:
            if self._deaths:
                self._deaths -= 1
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            self._state = self._state._replace(
                flags=accel.DRM_SOCPUPPET_STATE_ENABLED, fatal=0, fatal_where=0
            )
        if request == accel.DRM_IOCTL_SOCPUPPET_STATE:
            passed[:] = b"".join(
                field.to_bytes(4, "little") for field in self._state
            )
        if request == accel.DRM_IOCTL_SOCPUPPET_RECEIVE:
            raise OSError(errno.ETIMEDOUT, os.strerror(errno.ETIMEDOUT))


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


def busy(path, flags):
    """What the kernel says to one who opens a card that is full."""
    raise OSError(errno.EBUSY, os.strerror(errno.EBUSY))


class TestWhenThereIsNoChannelForAUserOfTheKernelsDriver:
    def test_it_is_told_that_the_card_was_made_with_none(self, driver_over):
        with pytest.raises(sp.NoChannel, match="made with no data channels"):
            list(driver_over(channels=0).open_channel())

    def test_it_is_told_to_close_one_when_each_is_in_use(
        self, driver_over, monkeypatch
    ):
        driver = driver_over(channels=2)
        monkeypatch.setattr(accel.os, "open", busy)

        with pytest.raises(sp.NoChannel, match="Close one"):
            list(driver.open_channel())

    def test_a_program_that_opens_the_card_is_told_so_too(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(accel.os, "open", busy)

        with pytest.raises(sp.NoChannel, match=r"accel0 is in use.*Close one"):
            accel.open_card(tmp_path / "accel0")


class TestWhenAProgramOpensACardThatIsNotThere:
    def test_it_is_told_so_and_not_that_the_card_is_full(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            accel.open_card(tmp_path / "accel0")


class TestWhenTheCardIsTooBusyToEnableAUsersChannel:
    @pytest.fixture
    def driver(self, driver_over):
        return driver_over(
            channels=2,
            refused={accel.DRM_IOCTL_SOCPUPPET_ENABLE: errno.ETIMEDOUT},
        )

    def test_the_user_is_told_what_holds_it_up(self, driver):
        channel = play(driver.open_channel(), nothing_on_the_bus)

        with pytest.raises(TimeoutError, match="Wait and ask again"):
            list(channel.enable())


class TestWhenAUsersChannelCannotBeEnabled:
    @pytest.mark.parametrize(
        ("error", "said"),
        [
            pytest.param(errno.ETIMEDOUT, "in time", id="the card is busy"),
            pytest.param(errno.EIO, os.strerror(errno.EIO), id="it was reset"),
        ],
    )
    def test_its_file_is_not_left_open(self, driver_over, error, said):
        driver = driver_over(
            channels=2, refused={accel.DRM_IOCTL_SOCPUPPET_ENABLE: error}
        )
        open_before = open_files()

        channel = play(driver.open_channel(), nothing_on_the_bus)
        with pytest.raises(OSError, match=said):
            list(channel.enable())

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

    @pytest.mark.parametrize(
        ("opcode", "what_to_use"),
        [
            (accelerator_request.OPCODE_UNLOAD, "what load() gave"),
            (accelerator_request.OPCODE_EXECUTE, "what load() or activate()"),
            (accelerator_request.OPCODE_ACTIVATE, "what load() gave"),
            (accelerator_request.OPCODE_DEACTIVATE, "what activate() gave"),
        ],
    )
    def test_one_that_names_no_handle_of_the_programs_is_as_the_card_refuses_it(
        self, driver_over, opcode, what_to_use
    ):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_SEND: errno.ENOENT}
        )
        request = Request(opcode=opcode, id=9, handle=3)

        with pytest.raises(sp.AcceleratorError, match="request 9") as refused:
            list(driver.send(request.to_bytes()))

        assert refused.value.status == accelerator_response.STATUS_BAD_HANDLE
        assert f"Use {what_to_use}" in str(refused.value)

    def test_an_activate_that_it_does_not_know_is_as_firmware_that_has_none(
        self, driver_over
    ):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_SEND: errno.EINVAL}
        )
        request = Request(opcode=accelerator_request.OPCODE_ACTIVATE, id=9)

        with pytest.raises(
            sp.AcceleratorError, match="can still name the program"
        ) as refused:
            list(driver.send(request.to_bytes()))

        assert (
            refused.value.status == accelerator_response.STATUS_UNKNOWN_OPCODE
        )

    @pytest.mark.parametrize(
        "opcode",
        [
            accelerator_request.OPCODE_ACTIVATE,
            accelerator_request.OPCODE_DEACTIVATE,
        ],
    )
    def test_one_that_the_card_would_not_say_if_it_knows_can_be_asked_again(
        self, driver_over, opcode
    ):
        driver = driver_over(
            refused={accel.DRM_IOCTL_SOCPUPPET_SEND: errno.EREMOTEIO}
        )

        with pytest.raises(OSError, match="Ask for it again") as refused:
            list(driver.send(Request(opcode=opcode, id=9).to_bytes()))

        assert refused.value.errno == errno.EREMOTEIO

    @pytest.mark.parametrize(
        ("opcode", "error"),
        [
            pytest.param(0, errno.EINVAL, id="an opcode of nobody's"),
            pytest.param(
                accelerator_request.OPCODE_ACTIVATE,
                errno.EIO,
                id="an activate on a channel that was lost",
            ),
        ],
    )
    def test_what_else_it_refuses_is_the_kernels_own_error(
        self, driver_over, opcode, error
    ):
        driver = driver_over(refused={accel.DRM_IOCTL_SOCPUPPET_SEND: error})

        with pytest.raises(OSError, match=os.strerror(error)):
            list(driver.send(Request(opcode=opcode, id=9).to_bytes()))


@pytest.fixture
def a_file_for_the_id(tmp_path, monkeypatch):
    """The file that the kernel's driver has for a card's ID, in a sysfs of
    the test's own. The card of `driver_over` is there: a FIFO, whose number
    is 0:0."""
    monkeypatch.setattr(accel, "_CHARACTER_DEVICES", tmp_path)
    file = tmp_path / "0:0" / "device" / "accelerator_id"
    file.parent.mkdir(parents=True)
    file.touch()
    return file


def fails_with(monkeypatch, error):
    """Have the kernel's driver refuse whatever ID is written, with `error`."""
    write_a_file = os.write

    def write(file, data):
        # ⚠️ pytest writes with this too.
        if not os.readlink(f"/proc/self/fd/{file}").endswith("accelerator_id"):
            return write_a_file(file, data)
        raise OSError(error, os.strerror(error))

    monkeypatch.setattr(accel.os, "write", write)


class TestWhenARuntimesCardWithDataChannelsIsGivenItsId:
    def test_the_kernels_driver_is_given_it_through_its_file(
        self, driver_over, a_file_for_the_id
    ):
        card = sp.Card(
            driver_over(channels=2, flags=accel.DRM_SOCPUPPET_STATE_ENABLED)
        )

        list(card.assign_id(0x3C))

        assert int(a_file_for_the_id.read_text(), 0) == 0x3C

    def test_one_that_is_no_id_is_refused_as_the_card_refuses_it(
        self, driver_over, a_file_for_the_id, monkeypatch
    ):
        card = sp.Card(
            driver_over(channels=2, flags=accel.DRM_SOCPUPPET_STATE_ENABLED)
        )
        fails_with(monkeypatch, errno.EINVAL)

        with pytest.raises(
            sp.AcceleratorError, match="refused 0x400"
        ) as refused:
            list(card.assign_id(0x400))

        assert refused.value.status == accelerator_response.STATUS_BAD_ID


class TestWhenTheKernelsDriverDoesNotGiveACardItsId:
    def test_a_program_that_may_not_is_told_what_to_do(
        self, driver_over, a_file_for_the_id, monkeypatch
    ):
        driver = driver_over(channels=2)

        def refuse(path, flags):
            raise OSError(errno.EACCES, os.strerror(errno.EACCES))

        monkeypatch.setattr(accel.os, "open", refuse)

        with pytest.raises(PermissionError, match="as root"):
            list(driver.assign_id(7))

    @pytest.mark.parametrize(
        ("error", "raised", "told"),
        [
            (errno.ETIMEDOUT, TimeoutError, "give it again"),
            (errno.EIO, sp.CardWasReset, "give it its ID again"),
            (errno.ENODEV, OSError, "No such device"),
        ],
    )
    def test_the_program_is_told_why(
        self, driver_over, a_file_for_the_id, monkeypatch, error, raised, told
    ):
        driver = driver_over(channels=2)
        fails_with(monkeypatch, error)

        with pytest.raises(raised, match=told):
            list(driver.assign_id(7))

    def test_a_failed_boot_is_not_taken_for_a_card_with_no_data_channels(
        self, driver_over, a_file_for_the_id, monkeypatch
    ):
        driver = driver_over(channels=2)
        # A file of the card's images is missing.
        fails_with(monkeypatch, errno.ENOENT)

        with pytest.raises(FileNotFoundError) as raised:
            list(driver.assign_id(7))

        assert "no data channels" not in str(raised.value)

    def test_the_file_for_the_id_is_not_left_open(
        self, driver_over, a_file_for_the_id, monkeypatch
    ):
        driver = driver_over(channels=2)
        fails_with(monkeypatch, errno.EIO)
        open_before = open_files()

        with pytest.raises(sp.CardWasReset):
            list(driver.assign_id(7))

        assert open_files() == open_before


class TestWhenACardThatHasNoDataChannelsIsToBeGivenItsIdByItsFileInSysfs:
    def test_the_program_is_told_which_way_there_is(self, tmp_path):
        (tmp_path / "accel0").touch()

        with pytest.raises(FileNotFoundError, match="no data channels"):
            accel.assign_id(tmp_path / "accel0", 7)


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
