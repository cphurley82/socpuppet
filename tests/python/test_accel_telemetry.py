"""🐧 How hot a card is, and its limits, through Linux's hwmon.

The card's driver (drivers/accel/socpuppet) gives hwmon, the kernel's one
interface for temperatures and power, what the card's sensors say, and hwmon
has it in files (docs/models/card-linux-driver.md#how-hot-the-card-is). Here a
folder of the test's own has such files, and socpuppet.accel reads them. The
kernel's own are in test_qemu_guest_watches_a_cards_heat.py.
"""

import errno
import math
import os
from pathlib import Path

import pytest

import socpuppet as sp
from scripts import nothing_on_the_bus, play
from socpuppet import accel
from socpuppet.regs import accelerator_identity

NINTH = accelerator_identity.INTERFACE_VERSION_NINTH
#: What a file says whose reading fails so: there is no data just now.
NO_DATA = "ENODATA"


def temperature(number, label, *, celsius, warning, critical):
    """hwmon's files for a sensor that is well."""
    temp = f"temp{number}"
    return {
        f"{temp}_label": label,
        f"{temp}_input": celsius,
        f"{temp}_max": warning,
        f"{temp}_max_hyst": warning - 5_000,
        f"{temp}_crit": critical,
        f"{temp}_crit_hyst": critical - 5_000,
        f"{temp}_max_alarm": 0,
        f"{temp}_crit_alarm": 0,
        f"{temp}_fault": 0,
    }


#: All of hwmon's files for a card that is well.
WELL = {
    "name": "socpuppet_accel",
    "update_interval": 100,
    **temperature(1, "board", celsius=-5_500, warning=70_000, critical=85_000),
    **temperature(
        2, "engines", celsius=45_500, warning=90_000, critical=100_000
    ),
    **temperature(3, "memory", celsius=42_125, warning=85_000, critical=95_000),
    "power1_label": "card",
    "power1_input": 60_000_000,
    "power1_max": 75_000_000,
    "power1_max_alarm": 0,
}
#: What those of a card say whose firmware has yet to start: its limits alone.
DOWN = {
    name: NO_DATA
    for name in WELL
    if name.endswith(("interval", "input", "alarm", "fault"))
}
#: What they say between that start and the first look at the sensors.
NOT_LOOKED_YET = DOWN | {"update_interval": 100}


class SomeFiles:
    """🎭 The files of a card that hwmon has, which fail as the kernel's do.

    A file of a folder's own cannot fail to be read for want of data.
    """

    def __init__(self, function):
        self.folder = function / "hwmon" / "hwmon3"
        #: What happens just before a file is read, by the file's name.
        self.before_reading = {}
        #: What the kernel makes of a number that is written.
        self.takes = lambda value: value
        self._read, self._write = Path.read_text, Path.write_text

    def say(self, files):
        self.folder.mkdir(parents=True, exist_ok=True)
        for name, value in files.items():
            self._write(self.folder / name, f"{value}\n")

    def read(self, path):
        if path.parent == self.folder:
            self.before_reading.pop(path.name, lambda: None)()
        said = self._read(path)
        if said.strip() == NO_DATA:
            raise OSError(errno.ENODATA, os.strerror(errno.ENODATA))
        return said

    def write(self, path, text):
        # sysfs makes no file for whoever writes.
        self._read(path)
        self._write(path, f"{self.takes(int(text))}\n")


@pytest.fixture
def function(tmp_path):
    """Where sysfs has the PCI function of the card, which has sensors."""
    function = tmp_path / "0:0" / "device"
    (function / "errors").mkdir(parents=True)
    (function / "errors" / "sensor_corrected").write_text("0\n")
    return function


@pytest.fixture
def driver(tmp_path, function, monkeypatch):
    """The driver of a card, a FIFO whose number is 0:0, in a sysfs of the
    test's own, where hwmon has no folder for the card yet."""
    os.mkfifo(tmp_path / "accel0")
    monkeypatch.setattr(accel, "_CHARACTER_DEVICES", tmp_path)
    return accel.AccelCardDriver(tmp_path / "accel0")


@pytest.fixture
def hwmon(function, monkeypatch):
    """hwmon's files for the card, which is well."""
    files = SomeFiles(function)
    files.say(WELL)
    monkeypatch.setattr(Path, "read_text", lambda path: files.read(path))
    monkeypatch.setattr(
        Path, "write_text", lambda path, text: files.write(path, text)
    )
    return files


def telemetry_of(driver):
    return play(driver.telemetry(), nothing_on_the_bus)


def set_warning(driver, sensor, limit):
    return play(driver.set_warning(sensor, limit), nothing_on_the_bus)


class TestWhenAUserAsksTheKernelHowHotItsCardIs:
    def test_it_is_told_in_degrees_and_watts_with_the_limits(
        self, driver, hwmon
    ):
        def well(celsius, warning, critical):
            return sp.CardTemperature(
                celsius=celsius,
                warning=warning,
                highest_warning=None,
                critical=critical,
                hysteresis=5.0,
                past_warning=False,
                past_critical=False,
                silent=False,
            )

        assert telemetry_of(driver) == sp.CardTelemetry(
            board=well(-5.5, 70.0, 85.0),
            engines=well(45.5, 90.0, 100.0),
            memory=well(42.125, 85.0, 95.0),
            power=sp.CardPower(
                watts=60.0,
                warning=75.0,
                highest_warning=None,
                hysteresis=None,
                past_warning=False,
                silent=False,
            ),
            looks=None,
        )

    def test_it_is_told_which_limits_the_card_says_are_passed(
        self, driver, hwmon
    ):
        hwmon.say(
            {"temp2_max_alarm": 1, "temp2_crit_alarm": 1, "temp3_max_alarm": 1}
        )

        now = telemetry_of(driver)

        assert (now.engines.past_warning, now.engines.past_critical) == (
            True,
            True,
        )
        assert (now.memory.past_warning, now.memory.past_critical) == (
            True,
            False,
        )
        assert not now.power.past_warning

    def test_it_is_told_so_if_the_card_draws_too_much(self, driver, hwmon):
        hwmon.say({"power1_max_alarm": 1})

        assert telemetry_of(driver).power.past_warning

    def test_a_sensor_that_is_silent_has_no_reading(self, driver, hwmon):
        hwmon.say({"temp3_input": NO_DATA, "temp3_fault": 1})

        now = telemetry_of(driver)

        assert (now.memory.celsius, now.memory.silent) == (None, True)
        assert (now.engines.celsius, now.engines.silent) == (45.5, False)

    def test_a_power_meter_is_silent_if_it_alone_has_no_reading(
        self, driver, hwmon
    ):
        # hwmon has no file that says so of a power.
        hwmon.say({"power1_input": NO_DATA})

        now = telemetry_of(driver)

        assert (now.power.watts, now.power.silent) == (None, True)

    def test_nothing_is_silent_before_the_cards_first_look(self, driver, hwmon):
        hwmon.say(NOT_LOOKED_YET)

        now = telemetry_of(driver)

        assert (now.engines.celsius, now.engines.silent) == (None, False)
        assert (now.power.watts, now.power.silent) == (None, False)

    @pytest.mark.parametrize(
        "file", ["power1_max_alarm", "power1_input", "power1_max"]
    )
    def test_nothing_is_silent_if_that_look_comes_just_before_a_file_is_read(
        self, driver, hwmon, file
    ):
        hwmon.say(NOT_LOOKED_YET)
        hwmon.before_reading[file] = lambda: hwmon.say(WELL)

        assert not telemetry_of(driver).power.silent


class TestWhenTheKernelHasNotHowHotACardIs:
    def test_one_that_is_down_has_to_be_brought_up(self, driver, hwmon):
        hwmon.say(DOWN)

        with pytest.raises(sp.NoTelemetry, match=r"recover\(\)"):
            telemetry_of(driver)

    @pytest.mark.parametrize(
        "file", ["temp1_input", "temp3_input", "power1_max_alarm"]
    )
    def test_one_that_is_reset_as_it_is_read_has_to_be_too(
        self, driver, hwmon, file
    ):
        hwmon.before_reading[file] = lambda: hwmon.say(DOWN)

        with pytest.raises(sp.NoTelemetry, match=r"recover\(\)"):
            telemetry_of(driver)

    def test_one_with_no_sensors_has_to_be_described_with_some(
        self, driver, function
    ):
        (function / "errors" / "sensor_corrected").unlink()

        with pytest.raises(sp.NoTelemetry, match="telemetry=True"):
            telemetry_of(driver)

    def test_one_with_no_files_yet_may_have_firmware_from_before(self, driver):
        with pytest.raises(sp.NoTelemetry, match=f"version {NINTH}"):
            telemetry_of(driver)

    def test_one_with_no_memory_sensor_is_told_which_file_it_lacks(
        self, driver, hwmon
    ):
        for file in hwmon.folder.glob("temp3_*"):
            file.unlink()

        with pytest.raises(sp.NoTelemetry, match="temp3_"):
            telemetry_of(driver)


class TestAWarningLimitSetThroughTheKernel:
    @pytest.mark.parametrize(
        ("sensor", "file", "limit", "written"),
        [
            ("board", "temp1_max", 60.0, 60_000),
            # A float just short of it, and a limit is not to be cut short.
            ("engines", "temp2_max", 64.1, 64_100),
            ("memory", "temp3_max", 70.25, 70_250),
            ("power", "power1_max", 60.5, 60_500_000),
        ],
    )
    def test_is_written_to_the_sensors_file(
        self, driver, hwmon, sensor, file, limit, written
    ):
        assert set_warning(driver, sensor, limit) == limit

        assert (hwmon.folder / file).read_text() == f"{written}\n"

    def test_is_what_the_card_makes_of_it(self, driver, hwmon):
        hwmon.takes = lambda asked: min(asked, 95_000)

        assert set_warning(driver, "engines", 200.0) == 95.0

    @pytest.mark.parametrize(
        ("limit", "written"),
        [(math.inf, 2**31 - 1), (-math.inf, 1 - 2**31)],
    )
    def test_that_is_infinite_is_written_as_the_most_that_a_card_can_hold(
        self, driver, hwmon, limit, written
    ):
        asked = []
        hwmon.takes = lambda value: asked.append(value) or 50_000

        set_warning(driver, "engines", limit)

        assert asked == [written]

    def test_takes_root(self, driver, hwmon):
        def refuse(value):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

        hwmon.takes = refuse

        with pytest.raises(PermissionError, match="root"):
            set_warning(driver, "engines", 80.0)

    def test_that_the_card_does_not_take_in_time_is_said_so(
        self, driver, hwmon
    ):
        def give_up(value):
            raise OSError(errno.ETIMEDOUT, os.strerror(errno.ETIMEDOUT))

        hwmon.takes = give_up

        with pytest.raises(TimeoutError, match="engines"):
            set_warning(driver, "engines", 80.0)

    def test_of_a_sensor_that_no_card_has_is_refused(self, driver, hwmon):
        with pytest.raises(ValueError, match="fan"):
            set_warning(driver, "fan", 80.0)

    def test_that_is_not_a_number_is_refused(self, driver, hwmon):
        with pytest.raises(ValueError, match="engines"):
            set_warning(driver, "engines", math.nan)

    def test_of_a_card_with_no_files_is_no_telemetry(self, driver):
        with pytest.raises(sp.NoTelemetry, match=f"version {NINTH}"):
            set_warning(driver, "engines", 80.0)

    def test_of_a_sensor_with_no_file_is_no_telemetry(self, driver, hwmon):
        (hwmon.folder / "temp3_max").unlink()

        with pytest.raises(sp.NoTelemetry, match="temp3_max"):
            set_warning(driver, "memory", 80.0)
