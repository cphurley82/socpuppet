"""🐧 A card in a QEMU guest has errors, and its Linux driver sees to them.

The guest and its board are test_qemu_guest.py's. The card reports its errors
(docs/models/card-errors.md), and its driver (drivers/accel/socpuppet) says
each in the kernel's log and has the counts in sysfs
(docs/models/card-linux-driver.md). The guest runs
tools/guest/read_a_cards_errors.py, which asks the board here for something to
go wrong in the card, a scene at a time, and says what the driver made of it.

They run where test_qemu_guest.py's do.
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections import defaultdict
from functools import partial

import pytest

import socpuppet as sp
from cast import ROM_FOR_A_32_BIT_CPU
from elf_files import symbol_in
from riscv_program import SPIN, machine_code
from scripts import with_a_say
from socpuppet.accelerator_firmware import _EVENT_AT
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    VENDOR_ID,
    add_accelerator_function,
    card_group,
    interrupt_lines,
    scripted_firmware,
)
from socpuppet.boards.boot import from_host, from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.guest_accelerator import (
    GuestAcceleratorBoard,
    guest_accelerator,
)
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    tensor_engine,
)
from socpuppet.tensor_operations import OPERATIONS
from test_qemu_guest import IMAGE, KERNEL_ARGUMENTS, REPO, booted, pytestmark
from test_qemu_guest_boots_cards import built_with_no_flash, the_files

__all__ = ["pytestmark", "the_files"]

pytestmark = [pytestmark, pytest.mark.long]

READS_A_CARDS_ERRORS = REPO / "tools" / "guest" / "read_a_cards_errors.py"
#: What the program says before the name of each scene.
OF_THE_ERRORS = "guest: errors: "
#: How many data channels the card has, and how many engines.
CHANNELS = 3
ENGINES = 2
#: The numbers the program asks for each thing to go wrong by, which are its
#: `Ask`: these bits are what, and the byte above them tells two of the same
#: from each other.
ASKS = 0x9EED_0000
WHAT = 0xFFFF_00FF
A_CORRECTED_ERROR = ASKS + 1
A_BAD_PROGRAM = ASKS + 2
A_STORM = ASKS + 3
A_DEATH = ASKS + 4
A_CRASH = ASKS + 5
A_HANG = ASKS + 6
DEATHS_RUNNING = ASKS + 7
A_DEATH_IN_A_BOOT = ASKS + 8
A_BAD_TAIL = ASKS + 9
A_MENDED_TAIL = ASKS + 10
A_CONTAINED_ERROR = ASKS + 11
SOME_WITH_NO_RECORD = ASKS + 12
A_DEATH_WITH_NO_DRIVER = ASKS + 13
#: How many those are.
HOW_MANY_WITH_NO_RECORD = 4
#: How late a card is with its last record, in seconds of the guest's: far more
#: than its driver takes to come, and less than the second that it waits.
LATE = 0.3
HOW_MANY_IN_A_STORM = 1000
#: An address in the card's memory that no program has.
NOBODYS = 0x80_0000
#: An address in what the card's firmware keeps for itself.
THE_FIRMWARES = 0x10
#: What Zephyr's firmware calls as a user's channel is disabled, and not
#: before.
LETS_GO_OF_A_CHANNEL = "programs_forget"
#: RISC-V keeps this one for an instruction there is not.
CRASH = bytes(4)
HANG = machine_code([SPIN])
#: How many times a card that keeps dying does: as many as its driver puts up
#: with (docs/models/card-linux-driver.md).
DEATHS = 3
#: Not a slot of the event ring that the card's driver makes, which has 32.
NO_SLOT = 40
#: What a card runs, and who starts it.
THE_STAND_IN = "the stand-in"
ZEPHYR = "Zephyr"
ZEPHYR_FROM_HOST = "Zephyr, which the driver boots"


def a_corrected_error(card):
    card.memory_errors.inject(NOBODYS, corrected=True)
    yield from ()


def a_contained_error(card):
    card.memory_errors.inject(NOBODYS + 4, corrected=False)
    yield from ()


def some_with_no_record(card):
    """As firmware has it whose event ring is full, and then is not."""
    for _ in range(HOW_MANY_WITH_NO_RECORD):
        yield from reports(accelerator_frontend.REPORT_SEVERITY_CORRECTED)
    yield from a_corrected_error(card)


def reports(severity):
    """The card's CPU reports an error of its firmware's, for reason 7, and
    that there is no record of it."""
    yield sp.write32(FRONTEND_BASE + accelerator_frontend.ERROR_WHERE, 7)
    yield sp.write32(
        FRONTEND_BASE + accelerator_frontend.REPORT,
        accelerator_frontend.REPORT_SOURCE_FIRMWARE
        << accelerator_frontend.REPORT_SOURCE_SHIFT
        | severity << accelerator_frontend.REPORT_SEVERITY_SHIFT,
    )
    yield sp.write32(FRONTEND_BASE + accelerator_frontend.EVENTS_LOST, 1)


def a_storm(card):
    for _ in range(HOW_MANY_IN_A_STORM):
        card.memory_errors.inject(NOBODYS, corrected=True)
        yield sp.wait(sp.us(1))


def a_bad_program(card):
    """In the program that the card ran last: in its steps."""
    steps = yield sp.read32(ENGINE_BASE + tensor_engine.LIST_ADDRESS)
    card.memory_errors.inject(steps - MEMORY_BASE, corrected=False)


def a_death(card):
    card.memory_errors.inject(THE_FIRMWARES, corrected=False)
    yield from ()


#: Longer than the driver takes to have its questions answered by a card that it
#: has enabled.
THE_DRIVER_ASKS = sp.ms(10)


def deaths_running(card):
    """A death each time that the card's firmware is ready, and has answered
    what the driver asks of it then. That is not a request answered."""
    for _ in range(DEATHS):
        yield from until_the_card_is(ready=True)
        yield sp.wait(THE_DRIVER_ASKS)
        yield from a_death(card)
        yield from until_the_card_is(ready=False)


def a_death_in_a_boot(card):
    """The card's next loader is its death: as from its CPU, a report."""
    while True:
        stage = yield sp.read32(FRONTEND_BASE + accelerator_frontend.BOOT_STAGE)
        if stage == accelerator_frontend.BOOT_STAGE_LOADER:
            break
        yield sp.wait(sp.us(10))
    yield from reports(accelerator_frontend.REPORT_SEVERITY_FATAL)


def a_death_with_no_driver(card):
    """The card's next reset is its driver's last, as it lets the card go."""
    yield from until_the_card_is(ready=False)
    # Time for the reset to be over.
    yield sp.wait(sp.ms(1))
    yield from reports(accelerator_frontend.REPORT_SEVERITY_FATAL)


def a_bad_tail(card):
    """The card's word for where its last record is is wrong, for a while."""
    tail = FRONTEND_BASE + accelerator_frontend.EVENT_TAIL
    was = yield sp.read32(tail)
    yield sp.write32(tail, NO_SLOT)
    while True:
        asked = yield sp.read32(FRONTEND_BASE + accelerator_frontend.ABORT)
        if asked & WHAT == A_MENDED_TAIL:
            break
        yield sp.wait(sp.us(100))
    yield sp.write32(tail, was)


def until_the_card_is(*, ready):
    while True:
        control = yield sp.read32(FRONTEND_BASE + accelerator_frontend.CONTROL)
        if bool(control & accelerator_frontend.CONTROL_READY) == ready:
            return
        yield sp.wait(sp.us(100))


DOES = {
    A_CORRECTED_ERROR: a_corrected_error,
    A_STORM: a_storm,
    A_BAD_PROGRAM: a_bad_program,
    A_DEATH: a_death,
    DEATHS_RUNNING: deaths_running,
    A_DEATH_IN_A_BOOT: a_death_in_a_boot,
    A_BAD_TAIL: a_bad_tail,
    A_CONTAINED_ERROR: a_contained_error,
    SOME_WITH_NO_RECORD: some_with_no_record,
    A_DEATH_WITH_NO_DRIVER: a_death_with_no_driver,
}


def bugs_for(board, firmware):
    """What gives Zephyr's firmware, on the board, each bug it is asked for."""
    at = symbol_in(firmware(IMAGE), LETS_GO_OF_A_CHANNEL)

    def with_the_bug(bug, card):
        board.platform.poke(at, bug, via=card.cpu.socket)
        yield from ()

    return {
        A_CRASH: partial(with_the_bug, CRASH),
        A_HANG: partial(with_the_bug, HANG),
    }


def as_it_is_asked(card, does):
    """Have things go wrong in `card` as its host asks, by its `ABORT`.

    `does` has what to do for each number. A script for a master on the card's
    own bus.
    """
    last = 0
    while True:
        asked = yield sp.read32(FRONTEND_BASE + accelerator_frontend.ABORT)
        if asked != last and asked & WHAT in does:
            last = asked
            yield from does[asked & WHAT](card)
        yield sp.wait(sp.us(100))


def late_with_its_records():
    """🎭 A script for a card's CPU: the stand-in's, that is `LATE` with the
    record of an error that it has reported."""

    def say(operation, answer):
        if operation.kind == "write32" and operation.operands[0] == (
            FRONTEND_BASE + accelerator_frontend.REPORT
        ):
            # By the guest's clock: the simulation's says nothing of how far
            # the driver has got.
            until = time.monotonic() + LATE
            while time.monotonic() < until:
                yield sp.wait(sp.us(100))
        return answer

    return with_a_say(scripted_firmware().script, say)


def with_words_in_its_records(*words, firmware_of=scripted_firmware):
    """🎭 A script for a card's CPU: the stand-in's, whose first record of an
    error has the first of `words` in place of its own, by where they go in it,
    and so on. `firmware_of` makes the stand-in, afresh each time the card
    starts."""

    def script():
        records = iter(words)
        firmware = firmware_of()
        # Where it puts a record together. It writes other things as long.
        a_record = firmware._own + _EVENT_AT
        steps = firmware.script()
        answer = None
        while True:
            operation = steps.send(answer)
            if operation.kind == "write" and operation.operands[0] == a_record:
                at, record = operation.operands
                record = bytearray(record)
                for where, word in next(records).items():
                    record[where : where + 4] = word.to_bytes(4, "little")
                operation = dataclasses.replace(
                    operation, operands=(at, bytes(record))
                )
            answer = yield operation

    return script


def with_no_vector_for_its_errors():
    """A guest's board, built, whose card reports its errors by an interrupt
    that its host has no vector for."""
    platform = sp.Platform()
    group = card_group(platform, 0)
    card = add_accelerator_function(
        platform,
        group=group,
        firmware=scripted_firmware().script,
        channels=CHANNELS,
        errors=True,
    )
    # The last is the errors'.
    lines = interrupt_lines(card)[:-1]
    host = group.add(
        "host",
        sp.VfioUserHost(
            vendor_id=VENDOR_ID,
            device_id=DEVICE_ID,
            class_code=ACCELERATOR_CLASS,
            function_size=card.bar0_size,
            vectors=len(lines),
        ),
    )
    platform.connect(host.bar0, card.bar0)
    platform.connect(card.dma.host, host.dma)
    for vector, line in enumerate(lines):
        platform.connect(line, getattr(host, f"irq{vector}"))
    platform.build()
    return GuestAcceleratorBoard(platform, card, (card,), (host,))


def a_card_that_fails(
    cards_run,
    firmware,
    *,
    errors=True,
    channels=CHANNELS,
    scale_up=False,
    script=None,
    operations=OPERATIONS,
):
    """A guest's board, built, with a card that fails as its host asks.

    It runs `cards_run`, and has data `channels`. With `scale_up`, it is on a
    switch. `script` is the stand-in's, unless it is to be the ordinary one, and
    `operations` are what its engines can do.
    ⚠️ Zephyr's starts from its ROM, as a card that is reset needs.
    """
    board = guest_accelerator(
        firmware=(
            [script or scripted_firmware().script]
            if cards_run == THE_STAND_IN
            else None
        ),
        boot={ZEPHYR: from_rom, ZEPHYR_FROM_HOST: from_host}.get(cards_run),
        operations=operations,
        channels=channels,
        errors=errors,
        engines=ENGINES,
        scale_up=scale_up,
    )
    does = DOES | (
        {} if cards_run == THE_STAND_IN else bugs_for(board, firmware)
    )
    saboteur = board.platform.add(
        "saboteur",
        sp.ScriptedBusMaster(partial(as_it_is_asked, board.card, does)),
    )
    board.platform.connect(saboteur.socket, board.card.bus.add_input())
    return built_to_run(cards_run, board, firmware)


def built_to_run(cards_run, board, firmware):
    """`board`, built, whose card has what it starts from: `cards_run` in its
    flash with its ROM's program, its ROM's alone, or nothing for a script."""
    if cards_run == ZEPHYR_FROM_HOST:
        return built_with_no_flash(board, firmware)
    board.platform.build()
    if cards_run == ZEPHYR:
        load_firmware(
            board.platform,
            firmware(IMAGE),
            via=board.card.cpu.socket,
            rom=firmware(ROM_FOR_A_32_BIT_CPU),
        )
    return board


def the_scenes(
    board, *asked, files, program=READS_A_CARDS_ERRORS, says=OF_THE_ERRORS
):
    """What the program said of each scene that was asked for, by its name: a
    list of lines. It `says` so much before each name."""
    said = booted(
        board,
        program=program,
        kernel_arguments=f'{KERNEL_ARGUMENTS} SCENES="{" ".join(asked)}"',
        files=files,
    )
    if f"{says}the end" not in said:
        pytest.fail(
            "The program did not get to its end. The guest said:\n"
            + "\n".join(said[-300:])
        )
    scenes = defaultdict(list)
    for line in said:
        if line.startswith(says) and ": " in line[len(says) :]:
            name, how = line.removeprefix(says).split(": ", 1)
            scenes[name].append(how)
    return scenes


@pytest.fixture(scope="class", params=[THE_STAND_IN, ZEPHYR, ZEPHYR_FROM_HOST])
def scenes(request, firmware, the_files):
    """The scenes of a card that has errors it can go on from."""
    return the_scenes(
        a_card_that_fails(request.param, firmware),
        "one_corrected",
        "some_with_no_record",
        "a_bad_program",
        "a_bad_step",
        "a_reset",
        "a_reset_beneath",
        "a_bad_tail",
        "a_storm",
        files=the_files,
    )


@pytest.mark.platform(scope="class")
class TestWhenACardOfTheGuestsHasAnErrorItCanGoOnFrom:
    def test_one_that_was_corrected_is_a_line_in_the_kernels_log(self, scenes):
        assert scenes["one corrected"] == [
            "error 1: MEMORY CORRECTED, at 0x800000"
        ]

    def test_it_is_counted_in_sysfs_and_told_to_a_program_that_asks(
        self, scenes
    ):
        assert scenes["one corrected, counted"] == [
            "since the reset memory corrected 1; in all memory corrected 1"
        ]

    def test_nobody_is_the_worse_for_it(self, scenes):
        assert scenes["one corrected, spam's job"] == ["right"]

    def test_those_with_no_record_are_a_number_in_the_log_and_a_gap(
        self, scenes
    ):
        record, lost = sorted(scenes["some with no record"])

        assert re.fullmatch(
            r"error \d+: MEMORY CORRECTED, at 0x800000 "
            r"\(4 before it have no record\)",
            record,
        )
        assert lost == (
            "errors with no record since the card was last reset: 4. They are "
            "counted all the same"
        )
        assert scenes["some with no record, counted"] == ["4"]

    def test_one_in_a_program_is_said_to_have_hit_its_users_channel(
        self, scenes
    ):
        (line,) = scenes["a bad program"]

        assert re.fullmatch(
            r"error \d+: MEMORY CONTAINED, at 0x[0-9a-f]+, hit channel 1", line
        )

    def test_the_programs_user_is_told_and_nobody_else_is_the_worse(
        self, scenes
    ):
        assert scenes["a bad program, run again"] == [
            "spam's CardMemoryError, eggs's right, loaded again right"
        ]

    def test_an_engines_fault_names_the_step_the_request_and_the_engine(
        self, scenes
    ):
        (line,) = scenes["a bad step"]
        (engine,) = scenes["a bad step, its engine"]

        assert re.fullmatch(
            r"error \d+: ENGINE CONTAINED, step 0, hit channel 2, "
            rf"failed request \d+ on engine {engine}",
            line,
        )
        # Another has engine 0, which a line that knew nothing might say.
        assert engine == "1"

    def test_its_user_is_told_and_their_next_job_is_right(self, scenes):
        assert scenes["a bad step, eggs's run"] == [
            "AcceleratorError, then right"
        ]

    def test_a_reset_starts_the_cards_counts_again_and_not_the_drivers(
        self, scenes
    ):
        assert scenes["a reset"] == ["since the reset 0, the totals kept"]

    def test_after_a_reset_the_errors_are_logged_as_before_it(self, scenes):
        assert scenes["after a reset"] == [
            "error 1: MEMORY CORRECTED, at 0x800000"
        ]

    def test_a_reset_that_the_driver_is_not_told_of_is_noticed(self, scenes):
        assert scenes["after a reset beneath"] == [
            "error 1: MEMORY CORRECTED, at 0x800000"
        ]
        assert scenes["after a reset beneath, counted"] == [
            "since the reset 1, in all 1 more"
        ]

    def test_a_record_where_the_ring_has_no_slot_is_said_once_and_not_read(
        self, scenes
    ):
        assert scenes["a bad tail"] == [
            "the card has its event ring's tail at 40, and the ring has 32 "
            "slots: no record is read until the tail is one of them"
        ]
        assert scenes["a bad tail, the driver"] == ["waits"]

    def test_once_the_card_has_mended_that_its_records_are_read_again(
        self, scenes
    ):
        [line] = scenes["a bad tail, mended"]

        assert re.fullmatch(r"error \d+: MEMORY CORRECTED, at 0x800000", line)
        assert scenes["a bad tail, spam's job"] == ["right"]

    def test_a_storm_of_them_is_all_counted_and_does_not_flood_the_log(
        self, scenes
    ):
        assert scenes["a storm"] == [
            "all counted, a few lines, and how many more; spam's job right"
        ]

    def test_one_that_is_worse_is_logged_though_a_storm_is_left_out(
        self, scenes
    ):
        assert scenes["after a storm, one worse"] == ["logged"]


@pytest.mark.platform
class TestWhenTheRecordOfAnErrorHasAWordForTheEngine:
    # As the runtime takes it (`Event.engine`). The bits above the number and
    # the crash are for what they may say one day.
    def test_the_log_says_it_of_an_engines_error_and_of_a_failed_run_alone(
        self, firmware, the_files
    ):
        scenes = the_scenes(
            a_card_that_fails(
                THE_STAND_IN,
                firmware,
                script=with_words_in_its_records(
                    {accelerator_event.ENGINE: 0x10003},
                    {
                        accelerator_event.SOURCE: (
                            accelerator_event.SOURCE_ENGINE
                        ),
                        accelerator_event.WHERE: 2,
                        accelerator_event.ENGINE: 0x10003,
                    },
                    {
                        accelerator_event.REQUEST: 7,
                        accelerator_event.ENGINE: 0x10000,
                    },
                ),
            ),
            "engines_in_records",
            files=the_files,
        )

        assert scenes["engines in records"] == [
            "error 1: MEMORY CORRECTED, at 0x800000",
            "error 2: ENGINE CORRECTED, step 2 on engine 3",
            "error 3: MEMORY CORRECTED, at 0x800000, failed request 7 on "
            "engine 0",
        ]


@pytest.fixture(scope="class", params=[THE_STAND_IN, ZEPHYR, ZEPHYR_FROM_HOST])
def deaths(request, firmware, the_files):
    """The scenes of a card that dies, and dies again."""
    return the_scenes(
        a_card_that_fails(request.param, firmware),
        "a_death",
        "deaths_running",
        files=the_files,
    )


#: What a card died of whose firmware's own memory went bad.
OF_ITS_MEMORY = "MEMORY, at 0x10"


@pytest.mark.platform(scope="class")
class TestWhenACardOfTheGuestsDies:
    def test_a_run_under_way_ends_with_what_the_card_died_of(self, deaths):
        assert deaths["a death, spam's run"] == [
            f"CardWasReset, {OF_ITS_MEMORY}"
        ]

    def test_every_other_user_can_find_that_out(self, deaths):
        assert deaths["a death, eggs is told"] == [OF_ITS_MEMORY]

    def test_the_kernels_log_has_the_error_and_the_death(self, deaths):
        assert "error 1: MEMORY FATAL, at 0x10" in deaths["a death"]
        assert (
            f"the card died: {OF_ITS_MEMORY}. It is reset, and its users' "
            "programs are gone"
        ) in deaths["a death"]

    def test_the_driver_has_mended_it_for_all_who_go_on(self, deaths):
        assert deaths["a death, and then"] == ["right and right"]

    def test_the_drivers_counts_have_the_error_that_the_reset_wiped(
        self, deaths
    ):
        assert deaths["a death, counted"] == [
            "since the reset none; in all memory fatal 1"
        ]

    def test_one_that_dies_time_and_again_is_left_down(self, deaths):
        assert deaths["deaths running"] == [
            f"{DEATHS} deaths",
            f"it has died {DEATHS} times running without answering a request: "
            "it stays down until its RESET is asked for",
        ]
        assert deaths["deaths running, and then"] == [
            f"CardKeepsDying, {OF_ITS_MEMORY}"
        ]
        assert deaths["deaths running, asked again"] == [
            f"CardKeepsDying, {OF_ITS_MEMORY}"
        ]

    def test_a_reset_by_hand_has_it_tried_again(self, deaths):
        assert deaths["deaths running, after a reset"] == ["right"]


@pytest.fixture(scope="class", params=[ZEPHYR, ZEPHYR_FROM_HOST])
def bugs(request, firmware, the_files):
    """The scenes of a card whose real firmware has a bug, until a reset."""
    return the_scenes(
        a_card_that_fails(request.param, firmware),
        "a_crash",
        "a_hang",
        files=the_files,
    )


@pytest.mark.platform(scope="class")
class TestWhenTheFirmwareOfACardOfTheGuestsFails:
    def test_by_a_crash_its_users_are_told_and_can_go_on(self, bugs):
        assert bugs["a crash, spam is told"] == ["FIRMWARE, its reason 1"]
        assert bugs["a crash, and then"] == ["right"]

    def test_by_a_hang_its_users_are_told_and_can_go_on(self, bugs):
        assert bugs["a hang, spam is told"] == [
            "FIRMWARE, which hung, and its watchdog bit"
        ]
        assert bugs["a hang, and then"] == ["right"]

    def test_a_hang_leaves_no_record_and_the_log_says_that(self, bugs):
        assert (
            "errors with no record since the card was last reset: 1. They are "
            "counted all the same"
        ) in bugs["a hang"]


@pytest.mark.platform
class TestWhenACardOfTheGuestsDiesInTheMiddleOfABoot:
    def test_its_driver_boots_it_again_at_once(self, firmware, the_files):
        scenes = the_scenes(
            a_card_that_fails(ZEPHYR_FROM_HOST, firmware),
            "a_death_in_a_boot",
            files=the_files,
        )

        assert scenes["a death in a boot"] == [
            "1 death, booted again at once, spam's job right"
        ]


@pytest.mark.platform
class TestWhenACardOfTheGuestsIsLateWithTheRecordOfItsDeath:
    def test_its_driver_waits_for_it_before_the_reset(
        self, firmware, the_files
    ):
        scenes = the_scenes(
            a_card_that_fails(
                THE_STAND_IN, firmware, script=late_with_its_records()
            ),
            "a_late_record",
            files=the_files,
        )

        assert "error 1: MEMORY FATAL, at 0x10" in scenes["a late record"]


@pytest.mark.platform
class TestWhenACardOfTheGuestsDiedBeforeItsDriverCame:
    @pytest.mark.parametrize("cards_run", [THE_STAND_IN, ZEPHYR])
    def test_the_driver_mends_it_before_anybody_opens_it(
        self, cards_run, firmware, the_files
    ):
        scenes = the_scenes(
            a_card_that_fails(cards_run, firmware),
            "dead_when_found",
            files=the_files,
        )

        assert (
            "the card died: FIRMWARE, its reason 7. It is reset, and its "
            "users' programs are gone"
        ) in scenes["dead when found"]
        assert scenes["dead when found, and then"] == ["right"]


@pytest.mark.platform
class TestWhenACardOfTheGuestsWithOneUserDies:
    def test_that_user_is_told_and_can_go_on(self, firmware, the_files):
        scenes = the_scenes(
            a_card_that_fails(THE_STAND_IN, firmware, channels=0),
            "a_death_alone",
            files=the_files,
        )

        assert scenes["a death alone, asleep"] == ["EIO"]
        assert scenes["a death alone"] == [f"CardWasReset, {OF_ITS_MEMORY}"]
        assert scenes["a death alone, and then"] == ["right"]


@pytest.mark.platform
class TestWhenTheLinkOfACardOfTheGuestsGoesDown:
    @pytest.mark.parametrize("cards_run", [THE_STAND_IN, ZEPHYR])
    def test_it_is_logged_with_the_switchs_port_and_counted(
        self, cards_run, firmware, the_files
    ):
        scenes = the_scenes(
            a_card_that_fails(cards_run, firmware, scale_up=True),
            "a_link_down",
            files=the_files,
        )

        assert scenes["a link down"] == [
            "error 1: LINK CONTAINED, the switch's port 0"
        ]
        assert scenes["a link down, counted"] == [
            "since the reset link contained 1; in all link contained 1"
        ]


@pytest.fixture(scope="class", params=[THE_STAND_IN, ZEPHYR])
def through_vfio(request, firmware, the_files):
    """The scene of a card that the runtime works by itself, from user space."""
    return the_scenes(
        a_card_that_fails(request.param, firmware),
        "through_vfio",
        files=the_files,
    )


@pytest.mark.platform(scope="class")
class TestWhenAProgramInTheGuestHasACardThroughVfio:
    def test_the_runtime_has_the_record_of_an_error(self, through_vfio):
        assert through_vfio["through VFIO"] == [
            "error 1: MEMORY CORRECTED, at 0x800000"
        ]

    def test_its_totals_have_what_the_card_died_of(self, through_vfio):
        assert through_vfio["through VFIO, counted"] == [
            "since the reset none; in all memory corrected 1, memory fatal 1"
        ]

    def test_a_card_that_died_is_mended_and_answers(self, through_vfio):
        assert through_vfio["through VFIO, and then"] == ["right"]


@pytest.mark.platform
class TestWhenACardOfTheGuestsDoesNotReportItsErrors:
    def test_it_has_no_counts_and_works_as_it_did(self, firmware, the_files):
        scenes = the_scenes(
            a_card_that_fails(THE_STAND_IN, firmware, errors=False),
            "unreported",
            files=the_files,
        )

        assert scenes["unreported"] == [
            "NoErrorReports, files []; spam's job right"
        ]


@pytest.mark.platform
class TestWhenTheHostOfACardOfTheGuestsHasNoVectorForItsErrors:
    def test_the_log_says_so_and_the_card_works_without(self, the_files):
        scenes = the_scenes(
            with_no_vector_for_its_errors(), "no_vector", files=the_files
        )

        assert scenes["no vector"] == [
            "there is no interrupt for the card's errors: they are not looked "
            "at"
        ]
        assert scenes["unreported"] == [
            "NoErrorReports, files []; spam's job right"
        ]
