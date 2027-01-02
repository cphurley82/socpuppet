"""🐧 What Linux's hwmon has of a card's sensors, and its limits.

hwmon is the kernel's one interface for temperatures and power. The card's
driver gives it what the card's sensors say, and hwmon makes files of that,
which any user may read (docs/models/card-linux-driver.md#how-hot-the-card-is).
`telemetry_of` makes a `CardTelemetry` of them, and `set_warning_of` writes the
one that is a limit. Each is given where sysfs has the card's PCI function.
"""

from __future__ import annotations

import errno
from pathlib import Path
from typing import NamedTuple

from socpuppet.accelerator_telemetry import (
    CardPower,
    CardTelemetry,
    CardTemperature,
    Sensor,
    refuse_if_no_limit,
)
from socpuppet.errors import NoTelemetry
from socpuppet.regs import accelerator_identity


class _Files(NamedTuple):
    """How hwmon has one of a card's sensors."""

    #: What its files' names begin with.
    prefix: str
    #: What a degree or a watt is in them.
    unit: int


_FILES: dict[Sensor, _Files] = {
    "board": _Files("temp1", 1_000),
    "engines": _Files("temp2", 1_000),
    "memory": _Files("temp3", 1_000),
    "power": _Files("power1", 1_000_000),
}
#: The most that a limit is written as, above 0 or below: a card has its limits
#: in thousandths, in 32 bits with a sign. The driver makes the nearest that
#: makes sense of whatever it is given, but a file takes no infinity.
_MOST = (2**31 - 1) / 1000
#: A file that the driver fails to read for just as long as no firmware has
#: started on the card.
_IF_SOMEBODY_LOOKS = "update_interval"


def telemetry_of(function: Path) -> CardTelemetry:
    """What the card's sensors say. Raises NoTelemetry if none say anything."""
    folder = _folder_of(function)
    try:
        said = CardTelemetry(
            _temperature(folder, "board"),
            _temperature(folder, "engines"),
            _temperature(folder, "memory"),
            _power(folder),
            looks=None,
        )
        # A card that is down has no readings, and one that was reset in the
        # middle of this has lost them.
        _refuse_if_nobody_looks(folder)
    except FileNotFoundError as error:
        raise _no_such_file(error) from error
    return said


def set_warning_of(function: Path, sensor: Sensor, limit: float) -> float:
    """Have the card warn at `limit`, and return what it made of that."""
    refuse_if_no_limit(sensor, limit)
    files = _FILES[sensor]
    file = _folder_of(function) / f"{files.prefix}_max"
    asked = min(max(limit, -_MOST), _MOST)
    try:
        file.write_text(str(round(asked * files.unit)))
        return int(file.read_text()) / files.unit
    except FileNotFoundError as error:
        raise _no_such_file(error) from error
    except PermissionError as error:
        raise PermissionError(
            error.errno,
            "Setting a card's warning limit takes root, as it is the whole "
            "card's. Run this as root, or as root give its user the right to "
            "write this file",
            str(file),
        ) from error
    except TimeoutError as error:
        raise TimeoutError(
            error.errno,
            f"The card did not take the limit for {sensor} in time, so its "
            "firmware may have hung. The driver sets the limit again when the "
            "card is next reset",
        ) from error


def _folder_of(function: Path) -> Path:
    """Where hwmon has the card's files. Raises NoTelemetry if it has none."""
    folder = next((function / "hwmon").glob("hwmon*"), None)
    if folder is not None:
        return folder
    # The driver counts the errors of a card's sensors if it has any.
    if not (function / "errors" / "sensor_corrected").exists():
        raise NoTelemetry(
            "The card's Linux driver knows of no sensors on this card. "
            "Describe it with some, with errors=True and telemetry=True where "
            "its board is made: docs/models/card-telemetry.md says what they "
            "will tell you. If it has some, the driver is from before cards "
            "had any: load a newer one."
        )
    raise NoTelemetry(
        "Linux has no files of this card's sensors yet. They come once the "
        "card's firmware has looked at its sensors, a moment after the card "
        "has started: then ask again. Firmware from before version "
        f"{accelerator_identity.INTERFACE_VERSION_NINTH} of the host "
        "interface never looks: identify() says which it speaks. If it is "
        "neither, the kernel's log may say why: dmesg."
    )


def _refuse_if_nobody_looks(folder: Path) -> None:
    """Raise NoTelemetry unless the card's firmware has started."""
    if _number_in(folder / _IF_SOMEBODY_LOOKS) is None:
        raise NoTelemetry(
            "Nobody is looking at this card's sensors just now. It was reset "
            "or has died, and its firmware has not started again: recover() "
            "waits for that, or says why it cannot be. If it is up, it has "
            "been given firmware from before cards had telemetry."
        )


def _no_such_file(error: FileNotFoundError) -> NoTelemetry:
    return NoTelemetry(
        f"Linux has no file {error.filename} of this card. Its driver makes "
        "one only for a sensor that the card's firmware says it has."
    )


def _temperature(folder: Path, sensor: Sensor) -> CardTemperature:
    prefix, unit = _FILES[sensor]
    temp = folder / prefix
    critical = _limit_in(temp, "crit", unit)
    return CardTemperature(
        celsius=_reading_in(temp, unit),
        warning=_limit_in(temp, "max", unit),
        highest_warning=None,
        critical=critical,
        # Not by the warning limit, which may move between two reads.
        hysteresis=critical - _limit_in(temp, "crit_hyst", unit),
        past_warning=_is_on(temp, "max_alarm"),
        past_critical=_is_on(temp, "crit_alarm"),
        silent=_is_on(temp, "fault"),
    )


def _power(folder: Path) -> CardPower:
    prefix, unit = _FILES["power"]
    power = folder / prefix
    # hwmon has no file for the fault of a power meter. There is an alarm to
    # read if the card has looked, whether or not it then had a reading.
    had_looked = _number_in(_file(power, "max_alarm")) is not None
    watts = _reading_in(power, unit)
    return CardPower(
        watts=watts,
        warning=_limit_in(power, "max", unit),
        highest_warning=None,
        hysteresis=None,
        past_warning=_is_on(power, "max_alarm"),
        silent=had_looked and watts is None,
    )


def _file(sensor: Path, what: str) -> Path:
    return sensor.with_name(f"{sensor.name}_{what}")


def _reading_in(sensor: Path, unit: int) -> float | None:
    said = _number_in(_file(sensor, "input"))
    return None if said is None else said / unit


def _limit_in(sensor: Path, what: str, unit: int) -> float:
    """A limit, which the driver has whether or not the card is up."""
    return int(_file(sensor, what).read_text()) / unit


def _is_on(sensor: Path, what: str) -> bool:
    """Whether an alarm is on: none is before the card's first look."""
    return bool(_number_in(_file(sensor, what)))


def _number_in(file: Path) -> int | None:
    """The number that is all there is in `file`. None: no data just now."""
    try:
        return int(file.read_text())
    except OSError as error:
        if error.errno != errno.ENODATA:
            raise
        return None
