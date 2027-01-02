"""🐧 A card in a QEMU guest gets hot, and Linux's hwmon has it in files.

The guest and its board are test_qemu_guest.py's. The card has sensors
(docs/models/card-telemetry.md), and its driver (drivers/accel/socpuppet)
gives hwmon, the kernel's one interface for temperatures and power, what they
say (docs/models/card-linux-driver.md). The guest runs
tools/guest/watch_a_cards_heat.py, which asks the board here to heat the card,
a scene at a time, and says what is in the files and in the kernel's log.

The card runs 🎭 the stand-in for its firmware, and then the Zephyr firmware,
each started from its ROM and booted by its driver. Some scenes are the
stand-in's alone: they have the firmware do what the real one never does, and
🧵 a script can be told to.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

from functools import partial

import pytest

import socpuppet as sp
from old_card import firmware_that_speaks
from scripts import with_a_say
from socpuppet.boards.accelerator_card import (
    FRONTEND_BASE,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host, from_rom
from socpuppet.boards.guest_accelerator import guest_accelerator
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_identity,
    accelerator_telemetry,
)
from test_qemu_guest import REPO, pytestmark
from test_qemu_guest_boots_cards import (
    FIRMWARE_FILE,
    LOADER_FILE,
    the_files,  # noqa: F401 (a fixture)
)
from test_qemu_guest_reads_a_cards_errors import (
    ASKS,
    DOES,
    THE_STAND_IN,
    ZEPHYR,
    ZEPHYR_FROM_HOST,
    as_it_is_asked,
    built_to_run,
    the_scenes,
)

pytestmark = [pytestmark, pytest.mark.long]

WATCHES_A_CARDS_HEAT = REPO / "tools" / "guest" / "watch_a_cards_heat.py"
OF_THE_HEAT = "guest: heat: "
NINTH = accelerator_identity.INTERFACE_VERSION_NINTH
#: What a card runs, besides those of the errors' tests.
THE_STAND_IN_FROM_HOST = "the stand-in, booted by its driver"
STARTS_BY_ITSELF = (THE_STAND_IN, ZEPHYR)
BOOTED_BY_ITS_DRIVER = (THE_STAND_IN_FROM_HOST, ZEPHYR_FROM_HOST)
#: The card's numbers for its engines' sensor and its memory's.
ENGINES, MEMORY = 1, 2
#: Many looks of the card's firmware, and fewer than the driver waits for.
LATE = 10
#: What the program asks for by a number, which are its `Ask`.
ALL_COOL = ASKS + 0x21
ENGINES_AT_82 = ASKS + 0x22
ENGINES_WARM = ASKS + 0x23
ENGINES_TOO_HOT = ASKS + 0x24
THIRSTY = ASKS + 0x25
MEMORY_SILENT = ASKS + 0x26
MEMORY_ANSWERS = ASKS + 0x27
POWER_SILENT = ASKS + 0x28
#: What the two sensors that get hot say at first, and once it has cooled.
COOL = [("engines", "celsius", 45.5), ("power", "watts", 60.0)]
#: What each has the sensors say: which one, and what of it is set to what.
SAYS = {
    ALL_COOL: COOL,
    ENGINES_AT_82: [("engines", "celsius", 82.0)],
    ENGINES_WARM: [("engines", "celsius", 91.5)],
    ENGINES_TOO_HOT: [("engines", "celsius", 100.0)],
    THIRSTY: [("power", "watts", 80.0)],
    MEMORY_SILENT: [("memory", "answers", False)],
    MEMORY_ANSWERS: [("memory", "answers", True)],
    POWER_SILENT: [("power", "answers", False)],
}


def have_its_sensors_say(said, card):
    for sensor, what, value in said:
        setattr(getattr(card.sensors, sensor), what, value)


def steps_that_have_its_sensors_say(said, card):
    have_its_sensors_say(said, card)
    yield from ()


def a_card_that_gets_hot(
    cards_run=THE_STAND_IN,
    firmware=None,
    *,
    script=None,
    channels=2,
    errors=True,
    telemetry=True,
):
    """A guest's board whose card heats up as its host asks.

    It runs `cards_run`. The stand-in is played by `script`, which is the
    ordinary one unless told."""
    is_zephyr = cards_run in (ZEPHYR, ZEPHYR_FROM_HOST)
    board = guest_accelerator(
        firmware=None if is_zephyr else [script or scripted_firmware().script],
        boot=(
            from_host
            if cards_run in BOOTED_BY_ITS_DRIVER
            else {ZEPHYR: from_rom}.get(cards_run)
        ),
        channels=channels,
        errors=errors,
        telemetry=telemetry,
    )
    if telemetry:
        have_its_sensors_say(
            [*COOL, ("board", "celsius", -5.5), ("memory", "celsius", 42.125)],
            board.card,
        )
    does = DOES | {
        asked: partial(steps_that_have_its_sensors_say, said)
        for asked, said in SAYS.items()
    }
    hand = board.platform.add(
        "hand", sp.ScriptedBusMaster(partial(as_it_is_asked, board.card, does))
    )
    board.platform.connect(hand.socket, board.card.bus.add_input())
    return built_to_run(cards_run, board, firmware)


def what_the_guest_says(board, *scenes, files=None):
    return the_scenes(
        board,
        *scenes,
        files=files,
        program=WATCHES_A_CARDS_HEAT,
        says=OF_THE_HEAT,
    )


@pytest.fixture(scope="class")
def scenes_of(request, firmware):
    """The scenes of a card that runs what it is told, and whose driver has the
    files to boot it with."""

    def play(cards_run, *scenes, **card):
        if cards_run in (ZEPHYR, ZEPHYR_FROM_HOST):
            files = request.getfixturevalue("the_files")
        else:
            images = scripted_images()
            files = {LOADER_FILE: images.loader, FIRMWARE_FILE: images.firmware}
        return what_the_guest_says(
            a_card_that_gets_hot(cards_run, firmware, **card),
            *scenes,
            files=files,
        )

    return play


@pytest.fixture(
    scope="class", params=[*STARTS_BY_ITSELF, *BOOTED_BY_ITS_DRIVER]
)
def scenes_of_heat(request, scenes_of):
    """The scenes of a card that gets too hot, and whose sensor falls silent."""
    return scenes_of(
        request.param,
        "the_files",
        "warm",
        "thirsty",
        "too_hot",
        "silent",
        "no_power_meter",
    )


@pytest.fixture(
    scope="class", params=[*STARTS_BY_ITSELF, *BOOTED_BY_ITS_DRIVER]
)
def scenes_from_python(request, scenes_of):
    """The scenes of a card that a program of Python's watches."""
    return scenes_of(request.param, "from_python")


@pytest.fixture(
    scope="class", params=[*STARTS_BY_ITSELF, *BOOTED_BY_ITS_DRIVER]
)
def scenes_of_limits(request, scenes_of):
    """The scenes of a card whose warning limits are set."""
    return scenes_of(
        request.param,
        "a_limit",
        "after_a_death",
        "reset_beneath",
        "another_driver",
    )


@pytest.fixture(scope="class", params=BOOTED_BY_ITS_DRIVER)
def scenes_of_one_left_down(request, scenes_of):
    """The scenes of a card that has died too often to be booted again."""
    return scenes_of(request.param, "down")


def without_their_numbers(lines):
    """What the log has of errors, whose numbers are for how many went
    before."""
    return [
        line.partition(": ")[2] if line.startswith("error ") else line
        for line in lines
    ]


@pytest.mark.platform(scope="class")
class TestACardWithSensorsInTheGuest:
    def test_has_a_file_of_hwmons_for_each_thing_there_is_to_know(
        self, scenes_of_heat
    ):
        assert scenes_of_heat["the files"] == [
            "name 444 socpuppet_accel",
            "power1_input 444 60000000",
            "power1_label 444 card",
            "power1_max 644 75000000",
            "power1_max_alarm 444 0",
            "temp1_crit 444 85000",
            "temp1_crit_alarm 444 0",
            "temp1_crit_hyst 444 80000",
            "temp1_fault 444 0",
            "temp1_input 444 -5500",
            "temp1_label 444 board",
            "temp1_max 644 70000",
            "temp1_max_alarm 444 0",
            "temp1_max_hyst 444 65000",
            "temp2_crit 444 100000",
            "temp2_crit_alarm 444 0",
            "temp2_crit_hyst 444 95000",
            "temp2_fault 444 0",
            "temp2_input 444 45500",
            "temp2_label 444 engines",
            "temp2_max 644 90000",
            "temp2_max_alarm 444 0",
            "temp2_max_hyst 444 85000",
            "temp3_crit 444 95000",
            "temp3_crit_alarm 444 0",
            "temp3_crit_hyst 444 90000",
            "temp3_fault 444 0",
            "temp3_input 444 42125",
            "temp3_label 444 memory",
            "temp3_max 644 85000",
            "temp3_max_alarm 444 0",
            "temp3_max_hyst 444 80000",
            "update_interval 444 100",
        ]

    def test_past_a_warning_limit_wakes_who_waits_for_the_alarm(
        self, scenes_of_heat
    ):
        assert scenes_of_heat["warm, a program that waits hears"] == ["1"]
        assert scenes_of_heat["thirsty, a program that waits hears"] == ["1"]

    def test_past_a_warning_limit_is_a_line_in_the_kernels_log(
        self, scenes_of_heat
    ):
        assert without_their_numbers(scenes_of_heat["warm"]) == [
            "SENSOR CORRECTED, engines at 91.5 C, its warning limit is 90.0 C"
        ]
        assert without_their_numbers(scenes_of_heat["thirsty"]) == [
            "SENSOR CORRECTED, card at 80.0 W, its warning limit is 75.0 W"
        ]

    def test_past_a_warning_limit_has_that_sensors_alarm_on_alone(
        self, scenes_of_heat
    ):
        assert scenes_of_heat["warm, the files"] == [
            "temp2_input 91500",
            "temp2_max_alarm 1",
            "temp2_crit_alarm 0",
            "temp1_max_alarm 0",
            "temp3_max_alarm 0",
            "power1_max_alarm 0",
        ]

    def test_past_a_warning_limit_is_counted_as_a_corrected_error(
        self, scenes_of_heat
    ):
        assert scenes_of_heat["warm, counted"] == [
            "errors/sensor_corrected +1",
            "errors_total/sensor_corrected +1",
        ]

    def test_past_a_critical_limit_wakes_who_waits_for_that_alarm(
        self, scenes_of_heat
    ):
        assert scenes_of_heat["too hot, a program that waits hears"] == ["1"]

    def test_past_a_critical_limit_ends_the_run(self, scenes_of_heat):
        assert scenes_of_heat["too hot, the run"] == ["TOO_HOT"]

    def test_past_a_critical_limit_logs_which_run_that_stopped(
        self, scenes_of_heat
    ):
        warning, critical = without_their_numbers(scenes_of_heat["too hot"])

        assert warning == (
            "SENSOR CORRECTED, engines at 100.0 C, its warning limit is 90.0 C"
        )
        assert critical.startswith(
            "SENSOR CONTAINED, engines at 100.0 C, its critical limit is "
            "100.0 C, hit channel 1, failed request "
        )

    def test_runs_again_once_it_has_cooled(self, scenes_of_heat):
        assert scenes_of_heat["too hot, and then"] == ["right"]

    def test_has_a_fault_and_no_reading_of_a_sensor_that_is_silent(
        self, scenes_of_heat
    ):
        assert scenes_of_heat["silent, a program that waits hears"] == ["1"]
        assert without_their_numbers(scenes_of_heat["silent"]) == [
            "SENSOR CORRECTED, the memory's sensor does not answer"
        ]
        assert scenes_of_heat["silent, the files"] == [
            "temp3_input ENODATA",
            "temp3_fault 1",
            "temp3_max_alarm 0",
            "temp3_crit_alarm 0",
        ]

    def test_logs_a_silent_power_meter_as_that_and_not_as_a_dead_card(
        self, scenes_of_heat
    ):
        assert without_their_numbers(scenes_of_heat["no power meter"]) == [
            "SENSOR CORRECTED, the power meter does not answer"
        ]

    def test_has_a_reading_again_once_the_sensor_answers(self, scenes_of_heat):
        assert scenes_of_heat["silent, and then"] == ["temp3_input 42125"]


def well(celsius, *, warning, critical):
    """What hwmon has of a sensor that is well, for a program of Python's."""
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


@pytest.mark.platform(scope="class")
class TestAProgramOfPythonsInTheGuest:
    def test_is_told_how_hot_its_card_is_without_being_root(
        self, scenes_from_python
    ):
        now = sp.CardTelemetry(
            board=well(-5.5, warning=70.0, critical=85.0),
            engines=well(45.5, warning=90.0, critical=100.0),
            memory=well(42.125, warning=85.0, critical=95.0),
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

        assert scenes_from_python["from Python"] == [str(each) for each in now]

    def test_is_refused_a_limit_if_it_is_not_root(self, scenes_from_python):
        assert scenes_from_python["from Python, a limit by nobody"] == [
            "EACCES"
        ]

    def test_is_told_what_the_card_made_of_its_limit(self, scenes_from_python):
        assert scenes_from_python["from Python, a limit"] == [
            "95.0",
            "74.5",
            "80.0",
        ]

    def test_hears_of_the_limit_that_it_set(self, scenes_from_python):
        assert without_their_numbers(
            scenes_from_python["from Python, past it"]
        ) == [
            "SENSOR CORRECTED, engines at 82.0 C, its warning limit is 80.0 C"
        ]

    def test_is_refused_a_run_by_a_card_that_is_too_hot(
        self, scenes_from_python
    ):
        assert scenes_from_python["from Python, too hot"] == [
            "was_refused True"
        ]

    def test_has_no_reading_of_a_sensor_that_is_silent(
        self, scenes_from_python
    ):
        assert scenes_from_python["from Python, silent"] == ["None"]


@pytest.mark.platform(scope="class")
class TestAWarningLimitWrittenInTheGuest:
    def test_reads_back_as_the_nearest_that_makes_sense(self, scenes_of_limits):
        assert scenes_of_limits["a limit"] == [
            "temp2_max 80000 is 80000",
            "temp2_max 200000 is 95000",
            "temp2_max 0 is 1000",
            "temp2_max -40000 is 1000",
            "power1_max 60500000 is 60500000",
            f"power1_max {2**62} is 100000000",
            "power1_max 1 is 1000000",
            "power1_max 75000000 is 75000000",
            "temp2_max 80000 is 80000",
        ]

    def test_moves_where_it_is_back_and_no_other_sensors(
        self, scenes_of_limits
    ):
        assert scenes_of_limits["a limit, and the rest"] == [
            "temp2_max_hyst 75000",
            "temp1_max 70000",
            "temp3_max 85000",
        ]

    @pytest.mark.parametrize(
        "what",
        [
            pytest.param("a limit, after a reset", id="a users reset"),
            pytest.param("after a death", id="the reset of a dead card"),
            pytest.param("reset beneath", id="somebody elses reset"),
        ],
    )
    def test_is_in_force_again_after(self, scenes_of_limits, what):
        assert without_their_numbers(scenes_of_limits[what]) == [
            "SENSOR CORRECTED, engines at 82.0 C, its warning limit is 80.0 C"
        ]

    def test_goes_with_the_driver(self, scenes_of_limits):
        assert scenes_of_limits["another driver, before it"] == ["None"]
        assert scenes_of_limits["another driver"] == ["temp2_max 90000"]


@pytest.mark.platform(scope="class")
class TestACardWithSensorsInTheGuestThatIsDown:
    def test_has_no_readings_and_no_alarms(self, scenes_of_one_left_down):
        assert scenes_of_one_left_down["down, the readings"] == [
            "temp1_input ENODATA",
            "power1_input ENODATA",
        ]
        assert scenes_of_one_left_down["down, the alarms"] == [
            "temp1_fault ENODATA",
            "temp1_max_alarm ENODATA",
            "temp1_crit_alarm ENODATA",
            "power1_max_alarm ENODATA",
        ]

    def test_says_so_to_a_program_of_pythons(self, scenes_of_one_left_down):
        (why,) = scenes_of_one_left_down["down, from Python"]
        assert "recover()" in why

    def test_has_the_limits_that_it_will_have(self, scenes_of_one_left_down):
        assert scenes_of_one_left_down["down, the limits"] == [
            "temp1_max 50000",
            "temp1_max_hyst 45000",
            "temp1_crit 85000",
            "temp1_crit_hyst 80000",
            "temp2_max 90000",
            "power1_max 75000000",
        ]

    def test_takes_a_limit_all_the_same(self, scenes_of_one_left_down):
        assert scenes_of_one_left_down["down, a limit"] == ["80000"]

    def test_has_them_in_force_once_it_is_up_again(
        self, scenes_of_one_left_down
    ):
        assert without_their_numbers(
            scenes_of_one_left_down["down, and up again"]
        ) == [
            "SENSOR CORRECTED, engines at 82.0 C, its warning limit is 80.0 C"
        ]


@pytest.mark.platform
class TestACardInTheGuestThatIsGivenUpAndHasItsFirmwareInRom:
    @pytest.mark.parametrize("cards_run", STARTS_BY_ITSELF)
    def test_goes_on_saying_how_hot_it_is(self, scenes_of, cards_run):
        # A reset starts its firmware, whoever may use it after that.
        scenes = scenes_of(cards_run, "down")

        assert scenes["down, the readings"] == [
            "temp1_input -5500",
            "power1_input 60000000",
        ]


def hears_of_no_limit():
    """🎭 A script for a card's CPU: the stand-in's, whose frontend does not
    tell it that the host asks for a limit."""

    status = FRONTEND_BASE + accelerator_frontend.STATUS
    asked = accelerator_frontend.STATUS_WARNING_ASKED

    def say(operation, answer):
        if operation != sp.read32(status) or not answer & asked:
            return answer
        # Or it would interrupt the CPU for ever.
        yield sp.write32(status, asked)
        return answer & ~asked

    return with_a_say(scripted_firmware().script, say)


@pytest.mark.platform
class TestWhenTheFirmwareOfACardInTheGuestDoesNotTakeALimit:
    # 🎭 The stand-in alone: the Zephyr firmware takes every one.
    def test_the_write_says_so_after_a_second_and_the_old_one_stays(self):
        scenes = what_the_guest_says(
            a_card_that_gets_hot(script=hears_of_no_limit()),
            "will_not_take_it",
        )

        assert scenes["will not take it"] == ["ETIMEDOUT", "90000"]
        assert scenes["will not take it, after"] == ["a second"]


def has_no_memory_sensor():
    """🎭 A script for a card's CPU: the stand-in's, of whose page the word
    for what the memory's sensor is goes back to none."""
    kind = (
        FRONTEND_BASE
        + accelerator_frontend.SIZE
        + accelerator_telemetry.SENSOR
        + MEMORY * accelerator_telemetry.SENSOR_STRIDE
        + accelerator_telemetry.SENSOR_KIND
    )

    def say(operation, answer):
        if operation == sp.write32(
            kind, accelerator_telemetry.SENSOR_KIND_TEMPERATURE
        ):
            yield sp.write32(kind, accelerator_telemetry.SENSOR_KIND_NONE)
        return answer

    return with_a_say(scripted_firmware().script, say)


@pytest.mark.platform
class TestACardInTheGuestThatHasOnlySomeOfTheSensors:
    # 🎭 The stand-in alone: the Zephyr firmware is built for all four.
    def test_has_the_files_of_those_alone(self):
        scenes = what_the_guest_says(
            a_card_that_gets_hot(script=has_no_memory_sensor()), "the_files"
        )

        files = [line.split()[0] for line in scenes["the files"]]
        sensors = {file.split("_")[0] for file in files}
        assert sensors == {"name", "power1", "temp1", "temp2", "update"}


def says_its_highest_limit_late():
    """🎭 A script for a card's CPU: the stand-in's, in whose page the highest
    that the engines' warning limit can be is 0 until it has looked many times,
    as all of a page is from a reset until the firmware has started."""
    page = FRONTEND_BASE + accelerator_frontend.SIZE
    highest = (
        page
        + accelerator_telemetry.SENSOR
        + ENGINES * accelerator_telemetry.SENSOR_STRIDE
        + accelerator_telemetry.SENSOR_WARNING_HIGHEST
    )

    late = []

    def say(operation, answer):
        if operation.kind == "write32" and operation.operands[0] == highest:
            late.append(operation)
            yield sp.write32(highest, 0)
        if operation == sp.write32(page + accelerator_telemetry.LOOKS, LATE):
            yield late.pop()
        return answer

    return with_a_say(scripted_firmware().script, say)


@pytest.mark.platform
class TestACardInTheGuestThatSaysItsLimitsLate:
    # 🎭 The stand-in alone: the Zephyr firmware says them before its first look.
    def test_takes_a_limit_as_soon_as_hwmon_has_it(self):
        # So does one that somebody else resets as the driver reads them.
        scenes = what_the_guest_says(
            a_card_that_gets_hot(script=says_its_highest_limit_late()),
            "at_once",
        )

        assert scenes["at once"] == ["80000"]


@pytest.mark.platform
class TestACardWithSensorsInTheGuestThatOneProgramHasAtATime:
    @pytest.mark.parametrize("cards_run", STARTS_BY_ITSELF)
    def test_has_its_own_limit_again_once_its_driver_has_gone(
        self, scenes_of, cards_run
    ):
        # With no data channels the driver does not reset it as it goes.
        scenes = scenes_of(cards_run, "another_driver", channels=0)

        assert scenes["another driver, a limit"] == ["80000"]
        assert scenes["another driver, the card before it"] == ["90000"]
        assert scenes["another driver"] == ["temp2_max 90000"]


NO_SENSORS = ["None, counts []; job right"]


@pytest.mark.platform
class TestACardInTheGuestThatHwmonHasNothingOf:
    @pytest.mark.parametrize("cards_run", STARTS_BY_ITSELF)
    def test_is_one_with_no_sensors(self, scenes_of, cards_run):
        scenes = scenes_of(cards_run, "no_sensors", telemetry=False)

        assert scenes["no sensors"] == NO_SENSORS
        (why,) = scenes["no sensors, from Python"]
        assert "telemetry=True" in why

    def test_is_one_whose_firmware_is_from_before_there_were_any(self):
        # 🎭 The stand-in alone: Zephyr's of that age is not built any more.
        from_before = firmware_that_speaks(
            accelerator_identity.INTERFACE_VERSION_EIGHTH
        )

        scenes = what_the_guest_says(
            a_card_that_gets_hot(script=from_before.script), "no_sensors"
        )

        # The card has the page, and so it has the counts.
        assert scenes["no sensors"] == [
            "None, counts ['sensor_contained', 'sensor_corrected', "
            "'sensor_fatal']; job right"
        ]
        (why,) = scenes["no sensors, from Python"]
        assert f"version {NINTH}" in why
