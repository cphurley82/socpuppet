"""The accelerator card's host interface: what a host can count on.

    host ══ root port ══ endpoint ─▶ frontend ◀─ cpu ─▶ dma, tensor engine
                                                         │       │
                                                         ▼       ▼
                                                      the card's memory

A host puts requests in a ring in its own memory and rings the doorbell;
the card's firmware reads them, does what they ask, and puts a response
for each in a second ring, with the request's ID and how it went
(docs/models/accelerator-card.md). The runtime's `Card` matches each
response to its request by that ID, so every test here that gets an
answer has checked the ID too.

Every test runs three times: with 🎭 the Python stand-in for the card's
firmware, on a card that boots itself and then on one with no flash, which
its host boots; and with the real thing, the Zephyr application in
firmware/accelerator on the card's own CPU. What a host sees has to be
the same.
"""

import struct

import numpy as np
import pytest

import socpuppet as sp
from accelerator_mlp import (
    FLOAT,
    OUTPUT_LENGTH,
    a_small_mlp,
    an_input,
    from_floats,
)
from card_programs import exporting, waiting_for_nobody
from card_with_a_cpu import ROM as ROM_OF_A_CARD
from cast import ROM_FOR_A_32_BIT_CPU
from fake_card import AReadyFabric
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import HostBuffer, Request
from socpuppet.accelerator_program import Program
from socpuppet.boards import boot, scripted_host
from socpuppet.boards.accelerator import (
    MEMORY_SIZE,
    accelerator,
    bring_up_the_card,
    card_registers,
    real_images,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.errors import AcceleratorError
from socpuppet.regs import (
    accelerator_entry,
    accelerator_identity,
    accelerator_program,
    accelerator_request,
    accelerator_response,
    accelerator_rings,
    tensor_descriptor,
)

#: The card's firmware, built for its board.
IMAGE = "accelerator_socpuppet_accelerator.elf"


#: The fixture's names for a card, by what firmware it has and how it gets
#: it: the last two have no flash, and are booted by their host.
STAND_IN = "the stand-in"
ZEPHYR = "Zephyr"
STAND_IN_FROM_HOST = "the stand-in, booted by its host"
ZEPHYR_FROM_HOST = "Zephyr, booted by its host"


@pytest.fixture(params=[STAND_IN, STAND_IN_FROM_HOST, ZEPHYR, ZEPHYR_FROM_HOST])
def a_card_runs(request, firmware):
    """Runs `steps(card)` as the host, with the card open.

    Every test that asks for this runs four times: with 🎭 the stand-in for
    the card's firmware and with the Zephyr application, each on a card that
    boots itself and on one that its host boots. With `trace`,
    everything the card sends up to the host is recorded. Returns what
    the steps return, and the platform. Its `firmware_name` is what that
    firmware says it is, its `interface_version` the version of the host
    interface that it speaks, and its `traced_before` how many records there
    were before the steps: a boot from the host has some of its own.

    With `from_rom`, Zephyr's card starts in its boot ROM, which copies the
    firmware from its flash each time the card starts, as silicon's does.
    ⚠️ A test that resets the card needs it: Zephyr loaded the quick way,
    into RAM, sets its variables only once, when it is loaded, so after a
    reset it starts with what it had.
    """
    is_scripted = request.param in (STAND_IN, STAND_IN_FROM_HOST)
    is_booted_by_its_host = request.param in (
        STAND_IN_FROM_HOST,
        ZEPHYR_FROM_HOST,
    )
    images = None
    if is_booted_by_its_host:
        images = (
            scripted_images() if is_scripted else real_images(find=firmware)
        )

    def way_to_boot(*, from_rom):
        if is_booted_by_its_host:
            return boot.from_host
        return boot.from_rom if from_rom and not is_scripted else None

    def load(card, platform, *, from_rom):
        if is_booted_by_its_host:
            platform.load_elf(firmware(ROM_OF_A_CARD), via=card.cpu.socket)
        else:
            load_firmware(
                platform,
                firmware(IMAGE),
                via=card.cpu.socket,
                rom=firmware(ROM_FOR_A_32_BIT_CPU) if from_rom else None,
            )

    def run(steps, *, trace=False, memory_size=MEMORY_SIZE, from_rom=False):
        returned = []

        def host():
            card = yield from bring_up_the_card(images=images)
            run.traced_before = len(board.platform.trace)
            returned.append((yield from steps(card)))

        board = accelerator(
            host=host,
            firmware=scripted_firmware().script if is_scripted else None,
            trace=trace,
            memory_size=memory_size,
            boot=way_to_boot(from_rom=from_rom),
        )
        board.platform.build()
        if not is_scripted:
            load(board.card, board.platform, from_rom=from_rom)
        # A script takes no simulated time, and the firmware a few
        # milliseconds to boot, or 50 from its host, and less for a request. A second is far
        # more than either, and still ends a run that would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value, board.platform

    run.firmware_name = FIRMWARE_NAMES[request.param]
    run.interface_version = INTERFACE_VERSIONS[run.firmware_name]
    return run


@pytest.fixture
def what_the_host_gets(a_card_runs):
    """Runs `steps(card)` as the host, with the card open. Returns what
    they return."""

    def run(steps, *, from_rom=False):
        value, _ = a_card_runs(steps, from_rom=from_rom)
        return value

    return run


#: What each firmware says it is, by the fixture's name for it.
FIRMWARE_NAMES = {
    STAND_IN: "socpuppet script",
    STAND_IN_FROM_HOST: "socpuppet script",
    ZEPHYR: "socpuppet zephyr",
    ZEPHYR_FROM_HOST: "socpuppet zephyr",
}
#: Which version of the host interface each firmware speaks, by its name.
#: 🚧 The fifth has data channels, and Zephyr's does not answer on them yet.
INTERFACE_VERSIONS = {
    "socpuppet script": accelerator_identity.INTERFACE_VERSION_FIFTH,
    "socpuppet zephyr": accelerator_identity.INTERFACE_VERSION_FOURTH,
}
#: Which step of waiting_for_nobody() waits.
WAITING_STEP = 0
#: Sixteen bytes that are not zeros.
ONES = b"\x01" * 16
#: How much a program of a grid's chip exports, more or less.
A_MEGABYTE = 1024 * 1024
#: The entries of `doubling_or_adding` and of `keeping_or_telling`.
DOUBLING, ADDING = 0, 1
KEEPING, TELLING = 0, 1
#: The most entries of a program a card keeps.
MOST_ENTRIES = accelerator_program.ENTRIES_MOST
#: The second entry of `failing_at_its_second_entrys_second_step`.
FAILING = 1
#: A handle on a fresh card, which has given none out.
A_HANDLE_NEVER_GIVEN = 7
#: An operation the engine's standard table has not.
NO_SUCH_OPERATION = max(tensor_operations.OPERATIONS) + 1
#: A request that needs no buffer, and that the card answers at once:
#: there is nothing on a fresh card to unload.
UNLOAD_NOTHING = Request(
    opcode=accelerator_request.OPCODE_UNLOAD, handle=A_HANDLE_NEVER_GIVEN
)


@pytest.mark.platform
class TestWhenTheHostAsksAFreshCardWhatItHas:
    def test_all_its_memory_is_free_and_it_holds_no_programs(
        self, what_the_host_gets
    ):
        identity = what_the_host_gets(lambda card: card.identify())

        assert identity.memory_free == identity.memory_size > 0
        assert identity.programs == 0

    def test_it_says_which_interface_it_speaks_and_which_firmware_it_runs(
        self, a_card_runs
    ):
        identity, _ = a_card_runs(lambda card: card.identify())

        assert identity.interface_version == a_card_runs.interface_version
        assert identity.firmware_name == a_card_runs.firmware_name
        assert identity.firmware_version > 0

    def test_a_card_made_with_more_memory_has_more_for_programs(
        self, a_card_runs
    ):
        bigger, _ = a_card_runs(
            lambda card: card.identify(), memory_size=4 * MEMORY_SIZE
        )

        # More than a card of the usual size has at all: the firmware keeps
        # a little for itself.
        assert MEMORY_SIZE < bigger.memory_size <= 4 * MEMORY_SIZE

    def test_its_serial_number_is_its_device_number(self, what_the_host_gets):
        identity = what_the_host_gets(lambda card: card.identify())

        # 🎭 The board's one card is device 0, beneath the first port.
        assert identity.serial_number == 0

    def test_a_buffer_too_small_for_the_answer_is_refused(
        self, what_the_host_gets
    ):
        too_small = HostBuffer(
            scripted_host.RAM_BASE, accelerator_identity.SIZE - 1
        )

        response = what_the_host_gets(
            lambda card: card.ask(
                Request(
                    opcode=accelerator_request.OPCODE_IDENTIFY,
                    to_host=too_small,
                )
            )
        )

        assert response.status == accelerator_response.STATUS_BAD_LENGTH


@pytest.mark.platform
class TestWhenTheHostLoadsAProgram:
    def test_the_card_answers_with_a_handle_that_is_not_0(
        self, what_the_host_gets
    ):
        handle = what_the_host_gets(
            lambda card: card.load(a_small_mlp().program.image())
        )

        assert handle != 0

    def test_the_card_counts_it_among_its_programs(self, what_the_host_gets):
        image = a_small_mlp().program.image()

        def steps(card):
            yield from card.load(image)
            return (yield from card.identify())

        identity = what_the_host_gets(steps)

        assert identity.programs == 1

    def test_the_card_holds_it_in_as_much_memory_as_it_asks_for(
        self, what_the_host_gets
    ):
        program = a_small_mlp().program

        def steps(card):
            before = yield from card.identify()
            yield from card.load(program.image())
            after = yield from card.identify()
            return before, after

        before, after = what_the_host_gets(steps)

        assert before.memory_free - after.memory_free >= program.memory


@pytest.mark.platform
class TestWhenTheHostExecutesAProgram:
    def test_the_output_is_what_numpy_works_out(self, what_the_host_gets):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        (output,) = what_the_host_gets(executing(mlp, [x]))

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_runs_started_together_each_give_the_output_for_their_input(
        self, what_the_host_gets
    ):
        mlp = a_small_mlp()
        inputs = [an_input(seed=2), an_input(seed=3)]

        def steps(card):
            handle = yield from card.load(mlp.program.image())
            jobs = []
            for x in inputs:
                jobs.append((yield from card.execute(handle, x, OUTPUT_LENGTH)))
            outputs = []
            for job in jobs:
                outputs.append((yield from card.wait(job)))
            return outputs

        outputs = what_the_host_gets(steps)

        for x, output in zip(inputs, outputs, strict=True):
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


@pytest.mark.platform
class TestWhenARequestHasAnOpcodeTheCardDoesNotKnow:
    def test_the_response_says_the_opcode_is_unknown(self, what_the_host_gets):
        response = what_the_host_gets(
            lambda card: card.ask(Request(opcode=0x5A))
        )

        assert response.status == accelerator_response.STATUS_UNKNOWN_OPCODE


@pytest.mark.platform
class TestWhenTheHostExecutesAHandleTheCardDoesNotHold:
    def test_the_card_says_it_has_no_such_program(self, what_the_host_gets):
        def steps(card):
            return (
                yield from failure_of(
                    card.run(
                        A_HANDLE_NEVER_GIVEN, an_input(seed=1), OUTPUT_LENGTH
                    )
                )
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_HANDLE


@pytest.mark.platform
class TestWhenTheHostUnloadsAProgram:
    def test_executing_it_after_is_refused(self, what_the_host_gets):
        image = a_small_mlp().program.image()

        def steps(card):
            handle = yield from card.load(image)
            yield from card.unload(handle)
            return (
                yield from failure_of(
                    card.run(handle, an_input(seed=1), OUTPUT_LENGTH)
                )
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_HANDLE

    def test_the_card_is_as_it_was_before_the_load(self, what_the_host_gets):
        image = a_small_mlp().program.image()

        def steps(card):
            before = yield from card.identify()
            yield from card.unload((yield from card.load(image)))
            return before, (yield from card.identify())

        before, after = what_the_host_gets(steps)

        assert after == before


#: Ways for an image's header not to be a program's: each gives the
#: header words to change, and what to, from the image's header.
NOT_A_PROGRAM = {
    "the magic is not": lambda header: {
        accelerator_program.MAGIC: int.from_bytes(b"spam", "little")
    },
    "the version is not one the card knows": lambda header: {
        accelerator_program.VERSION: accelerator_program.VERSION_SECOND + 1
    },
    "it has no steps": lambda header: {accelerator_program.STEPS: 0},
    "its memory is smaller than its image": lambda header: {
        accelerator_program.MEMORY: (
            header[accelerator_program.IMAGE_LENGTH] - 1
        )
    },
    "its steps run past its image": lambda header: {
        accelerator_program.STEPS_OFFSET: (
            header[accelerator_program.IMAGE_LENGTH]
        )
    },
    "its output is outside its memory": lambda header: {
        accelerator_program.OUTPUT_OFFSET: header[accelerator_program.MEMORY]
    },
    "it exports memory outside its own": lambda header: {
        accelerator_program.VERSION: accelerator_program.VERSION_SECOND,
        accelerator_program.EXPORT_LENGTH: (
            header[accelerator_program.MEMORY] + 1
        ),
    },
}


@pytest.mark.platform
class TestWhenTheHostLoadsSomethingThatIsNotAProgram:
    @pytest.mark.parametrize("how", NOT_A_PROGRAM)
    def test_the_card_says_it_is_not_one(self, what_the_host_gets, how):
        image = with_header_words(
            a_small_mlp().program.image(), NOT_A_PROGRAM[how]
        )

        failure = what_the_host_gets(lambda card: failure_of(card.load(image)))

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM


@pytest.mark.platform
class TestWhenAProgramsStepNamesMemoryOutsideItsOwn:
    def test_the_card_will_not_load_it(self, what_the_host_gets):
        image = with_its_first_result_past_its_memory(a_one_step_program())

        failure = what_the_host_gets(lambda card: failure_of(card.load(image)))

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM


@pytest.mark.platform
class TestWhenAProgramsStepSaysItHasMoreOperandsThanAStepCan:
    def test_the_card_will_not_load_it(self, what_the_host_gets):
        image = with_its_first_step_saying_it_has_one_operand_too_many(
            a_one_step_program()
        )

        failure = what_the_host_gets(lambda card: failure_of(card.load(image)))

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM


@pytest.mark.platform
class TestWhenALoadsBufferIsNotTheLengthOfItsImage:
    def test_the_card_says_so(self, what_the_host_gets):
        image = a_small_mlp().program.image() + b"eggs"

        failure = what_the_host_gets(lambda card: failure_of(card.load(image)))

        assert failure.status == accelerator_response.STATUS_BAD_LENGTH


@pytest.mark.platform
class TestWhenAProgramIsBiggerThanTheCardsMemory:
    def test_the_card_says_it_has_no_room(self, what_the_host_gets):
        def steps(card):
            identity = yield from card.identify()
            program = Program()
            x = program.input(FLOAT)
            program.step(tensor_operations.RELU, [x], x)
            program.output(x)
            program.scratch(identity.memory_size)
            return (yield from failure_of(card.load(program.image())))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_NO_ROOM


@pytest.mark.platform
class TestWhenTheCardHoldsAsManyProgramsAsItCan:
    def test_it_has_no_room_for_another(self, what_the_host_gets):
        image = a_one_step_program()

        def steps(card):
            identity = yield from card.identify()
            for _ in range(identity.most_programs):
                yield from card.load(image)
            return (yield from failure_of(card.load(image)))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_NO_ROOM

    def test_a_program_that_is_wrong_is_still_refused_as_one(
        self, what_the_host_gets
    ):
        image = a_one_step_program()
        wrong = with_header_words(
            image,
            lambda header: {
                accelerator_program.INPUT_OFFSET: header[
                    accelerator_program.MEMORY
                ]
            },
        )

        def steps(card):
            identity = yield from card.identify()
            for _ in range(identity.most_programs):
                yield from card.load(image)
            return (yield from failure_of(card.load(wrong)))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM


@pytest.mark.platform
class TestWhenAnInputIsNotTheLengthItsProgramSays:
    def test_the_card_says_so(self, what_the_host_gets):
        image = a_small_mlp().program.image()

        def steps(card):
            handle = yield from card.load(image)
            short = an_input(seed=1)[:-FLOAT]
            return (
                yield from failure_of(card.run(handle, short, OUTPUT_LENGTH))
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_LENGTH


@pytest.mark.platform
class TestWhenAStepNamesAnOperationTheEngineHasNot:
    def test_the_card_says_which_step_could_not_be_carried_out(
        self, what_the_host_gets
    ):
        program = Program()
        x = program.input(16)
        y = program.scratch(16)
        program.step(tensor_operations.RELU, [x], y)
        program.step(NO_SUCH_OPERATION, [y], x)
        program.output(x)

        def steps(card):
            handle = yield from card.load(program.image())
            return (yield from failure_of(card.run(handle, bytes(16), 16)))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_ENGINE_FAULT
        assert failure.detail == 1


@pytest.mark.platform
class TestTheScaleUpLinkOfACardWithNoSwitch:
    # 🎓 The board here has one card and no switch: its link never comes
    # up, and nothing routes to it. tests/python/test_scale_up_link.py has
    # two cards and a switch.
    def test_a_fresh_card_has_no_id_and_its_link_is_down(
        self, what_the_host_gets
    ):
        identity = what_the_host_gets(lambda card: card.identify())

        assert identity.accelerator_id is None
        assert not identity.link_up

    def test_an_id_the_host_gives_is_the_one_the_card_says_it_has(
        self, what_the_host_gets
    ):
        def steps(card):
            yield from card.assign_id(0x2A5)
            return (yield from card.identify())

        assert what_the_host_gets(steps).accelerator_id == 0x2A5

    def test_an_id_of_more_than_ten_bits_is_refused(self, what_the_host_gets):
        failure = what_the_host_gets(
            lambda card: failure_of(card.assign_id(1 << 10))
        )

        assert failure.status == accelerator_response.STATUS_BAD_ID

    def test_a_second_program_that_exports_is_refused_with_no_room(
        self, what_the_host_gets
    ):
        def steps(card):
            yield from card.load(exporting().image())
            return (yield from failure_of(card.load(exporting().image())))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_NO_ROOM

    def test_once_the_exporting_program_is_unloaded_another_may_export(
        self, what_the_host_gets
    ):
        def steps(card):
            yield from card.unload((yield from card.load(exporting().image())))
            return (yield from card.load(exporting().image()))

        assert what_the_host_gets(steps) > 0

    def test_a_step_for_another_card_is_refused_with_no_route_and_its_step(
        self, what_the_host_gets
    ):
        # The other card's address is far past this program's memory: the
        # firmware leaves a remote address alone, and checks nothing it
        # cannot know.
        program = Program()
        x = program.input(16)
        y = program.scratch(16)
        program.step(tensor_operations.RELU, [x], y)
        program.step(
            tensor_operations.RELU, [program.peer(7, 0x7FFF_0000, 16)], y
        )
        program.output(y)

        def steps(card):
            card.fabric = AReadyFabric()
            handle = yield from card.load(program.image())
            return (yield from failure_of(card.run(handle, bytes(16), 16)))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_NO_ROUTE
        assert failure.detail == 1


@pytest.mark.platform
class TestWhenARequestNamesHostMemoryTheCardCannotReach:
    def test_the_card_says_so(self, what_the_host_gets):
        # Nothing on the scripted host answers just past its RAM.
        nowhere = HostBuffer(
            scripted_host.RAM_BASE + scripted_host.RAM_SIZE,
            accelerator_program.SIZE,
        )

        response = what_the_host_gets(
            lambda card: card.ask(
                Request(
                    opcode=accelerator_request.OPCODE_LOAD, from_host=nowhere
                )
            )
        )

        assert response.status == accelerator_response.STATUS_HOST_MEMORY


@pytest.mark.platform
class TestWhenTheCardAnswersTwoRequestsBeforeTheHostLooks:
    def test_the_host_is_interrupted_once(self, a_card_runs):
        def steps(card):
            first = yield from card.send(UNLOAD_NOTHING)
            second = yield from card.send(UNLOAD_NOTHING)
            # The Zephyr firmware answers one of these in about a tenth of
            # a millisecond of simulated time, and the stand-in in none.
            yield sp.wait(sp.ms(5))
            yield from card.response_to(first)
            yield from card.response_to(second)

        _, platform = a_card_runs(steps, trace=True)

        meanwhile = platform.trace[a_card_runs.traced_before :]
        assert len(messages_to_the_host(meanwhile)) == 1


@pytest.mark.platform
class TestWhenTheHostSendsMoreRequestsThanTheResponseRingHolds:
    def test_every_one_is_answered(self, what_the_host_gets):
        # The driver's rings have eight slots, of which seven can be full.
        requests = 8

        def steps(card):
            ids = []
            for _ in range(requests):
                ids.append((yield from card.send(UNLOAD_NOTHING)))
            responses = []
            for id_ in ids:
                responses.append((yield from card.response_to(id_)))
            return responses

        responses = what_the_host_gets(steps)

        assert [response.status for response in responses] == [
            accelerator_response.STATUS_BAD_HANDLE
        ] * requests


@pytest.mark.platform
class TestWhenTheHostClosesTheCardAndOpensItAgain:
    def test_the_card_holds_no_programs(self, what_the_host_gets):
        image = a_small_mlp().program.image()

        def steps(card):
            yield from card.load(image)
            yield from card.close()
            card = yield from bring_up_the_card()
            return (yield from card.identify())

        identity = what_the_host_gets(steps)

        assert identity.programs == 0

    def test_a_request_it_was_answering_does_not_stop_it_answering_again(
        self, what_the_host_gets
    ):
        image = a_small_mlp().program.image()

        def steps(card):
            # Closed without waiting for the answer.
            yield from card.send(UNLOAD_NOTHING)
            yield from card.close()
            card = yield from bring_up_the_card()
            yield from card.load(image)
            return (yield from card.identify())

        identity = what_the_host_gets(steps)

        assert identity.programs == 1

    def test_a_run_that_would_never_end_does_not_stop_it_answering_again(
        self, what_the_host_gets
    ):
        image = a_small_mlp().program.image()

        def steps(card):
            handle = yield from card.load(waiting_for_nobody())
            yield from card.execute(handle, bytes(16), 16)
            # Longer than any firmware takes to start a run.
            yield sp.wait(sp.ms(1))
            yield from card.close()
            card = yield from bring_up_the_card()
            yield from card.load(image)
            return (yield from card.identify())

        identity = what_the_host_gets(steps)

        assert identity.programs == 1


@pytest.mark.platform
class TestWhenTheHostAbortsARun:
    def test_a_run_that_waits_ends_aborted_and_says_at_which_step(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(waiting_for_nobody())
            job = yield from card.execute(handle, bytes(16), 16)
            yield from card.abort(job)
            return (yield from failure_of(card.wait(job)))

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_ABORTED
        assert failure.detail == WAITING_STEP

    def test_the_card_answers_what_it_is_asked_next(self, what_the_host_gets):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps(card):
            handle = yield from card.load(waiting_for_nobody())
            job = yield from card.execute(handle, bytes(16), 16)
            yield from card.abort(job)
            yield from failure_of(card.wait(job))
            return (yield from executing(mlp, [x])(card))

        (output,) = what_the_host_gets(steps)

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_the_runs_sent_before_it_are_aborted_too(self, what_the_host_gets):
        def steps(card):
            handle = yield from card.load(waiting_for_nobody())
            first = yield from card.execute(handle, bytes(16), 16)
            second = yield from card.execute(handle, bytes(16), 16)
            yield from card.abort(second)
            return (
                (yield from failure_of(card.wait(first))),
                (yield from failure_of(card.wait(second))),
            )

        first, second = what_the_host_gets(steps)

        assert first.status == accelerator_response.STATUS_ABORTED
        assert second.status == accelerator_response.STATUS_ABORTED


@pytest.mark.platform
class TestWhatAProgramExports:
    def test_starts_as_zeros_whatever_was_in_that_memory_before(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(exporting_its_input())
            yield from card.run(handle, ONES, len(ONES))
            yield from card.unload(handle)
            handle = yield from card.load(exporting_what_it_has())
            return (yield from card.run(handle, ONES, len(ONES)))

        output = what_the_host_gets(steps)

        assert output == bytes(len(ONES))


@pytest.mark.platform
class TestWhenTheHostLoadsAProgramThatExportsAMegabyte:
    def test_the_card_has_it_within_a_tenth_of_a_second_of_its_clock(
        self, a_card_runs
    ):
        # 🎓 The card clears what a program exports before anyone may read
        # it. A byte at a time, that is four million instructions of the
        # card's CPU and 0.4 s of its clock, and every one is simulated,
        # for each card of a grid; a word at a time is a tenth of it. The
        # boot's few milliseconds are in the time too.
        def steps(card):
            return (yield from card.load(exporting(A_MEGABYTE).image()))

        _, platform = a_card_runs(steps)

        assert platform.time <= sp.ms(100)


@pytest.mark.platform
class TestWhatAProgramKeepsInItsMemory:
    def test_is_there_for_its_next_run(self, what_the_host_gets):
        def steps(card):
            handle = yield from card.load(answering_with_its_last_input())
            yield from card.run(handle, ONES, len(ONES))
            return (yield from card.run(handle, bytes(len(ONES)), len(ONES)))

        output = what_the_host_gets(steps)

        assert output == ONES


@pytest.mark.platform
class TestWhenAProgramHasTwoEntries:
    def test_an_execute_runs_the_entry_it_names_on_that_entrys_input(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(doubling_or_adding().image())
            added = yield from card.run(
                handle, floats(1.5, 2.0, -3.0, 4.0), 2 * FLOAT, entry=ADDING
            )
            doubled = yield from card.run(
                handle, floats(-1.0, 2.5), 2 * FLOAT, entry=DOUBLING
            )
            return added, doubled

        added, doubled = what_the_host_gets(steps)

        assert as_floats(added).tolist() == [-1.5, 6.0]
        assert as_floats(doubled).tolist() == [-2.0, 5.0]

    def test_an_execute_that_names_no_entry_runs_the_first(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(doubling_or_adding().image())
            return (yield from card.run(handle, floats(-1.0, 2.5), 2 * FLOAT))

        output = what_the_host_gets(steps)

        assert as_floats(output).tolist() == [-2.0, 5.0]

    def test_what_one_entrys_run_keeps_is_there_for_anothers(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(keeping_or_telling().image())
            yield from card.run(handle, ONES, len(ONES), entry=KEEPING)
            return (
                yield from card.run(
                    handle, bytes(FLOAT), len(ONES), entry=TELLING
                )
            )

        told = what_the_host_gets(steps)

        assert told == ONES

    def test_an_input_of_another_entrys_length_is_refused(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(doubling_or_adding().image())
            for_doubling = floats(-1.0, 2.5)
            return (
                yield from failure_of(
                    card.run(handle, for_doubling, 2 * FLOAT, entry=ADDING)
                )
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_LENGTH

    def test_a_step_that_fails_is_counted_from_its_entrys_first(
        self, what_the_host_gets
    ):
        image = failing_at_its_second_entrys_second_step().image()

        def steps(card):
            handle = yield from card.load(image)
            return (
                yield from failure_of(
                    card.run(handle, bytes(16), 16, entry=FAILING)
                )
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_ENGINE_FAULT
        assert failure.detail == 1


@pytest.mark.platform
class TestWhenAProgramIsInALayoutFromBeforeEntries:
    @pytest.mark.parametrize(
        ("layout", "image"),
        [
            (accelerator_program.VERSION_FIRST, "telling_its_input"),
            (accelerator_program.VERSION_SECOND, "exporting_its_input"),
        ],
        ids=["the first", "the second"],
    )
    def test_an_execute_that_names_no_entry_runs_it(
        self, what_the_host_gets, layout, image
    ):
        image = EARLIER[image]()

        def steps(card):
            handle = yield from card.load(image)
            return (yield from card.run(handle, ONES, len(ONES)))

        assert word_of(image, accelerator_program.VERSION) == layout
        assert what_the_host_gets(steps) == ONES


@pytest.mark.platform
class TestWhenAnExecuteNamesAnEntryItsProgramHasNot:
    def test_a_program_of_two_entries_has_no_third(self, what_the_host_gets):
        def steps(card):
            handle = yield from card.load(doubling_or_adding().image())
            return (
                yield from failure_of(
                    card.run(handle, floats(-1.0, 2.5), 2 * FLOAT, entry=2)
                )
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_ENTRY

    def test_a_program_with_no_table_of_entries_has_only_the_first(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(a_one_step_program())
            return (
                yield from failure_of(card.run(handle, bytes(16), 16, entry=1))
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_ENTRY

    def test_the_card_answers_what_it_is_asked_next(self, what_the_host_gets):
        def steps(card):
            handle = yield from card.load(doubling_or_adding().image())
            yield from failure_of(
                card.run(handle, floats(-1.0, 2.5), 2 * FLOAT, entry=2)
            )
            return (yield from card.run(handle, floats(-1.0, 2.5), 2 * FLOAT))

        output = what_the_host_gets(steps)

        assert as_floats(output).tolist() == [-2.0, 5.0]


@pytest.mark.platform
class TestWhenAProgramHasAsManyEntriesAsACardKeeps:
    def test_its_last_can_be_run(self, what_the_host_gets):
        program = of_entries(MOST_ENTRIES)

        def steps(card):
            handle = yield from card.load(program.image())
            return (
                yield from card.run(
                    handle, ONES, len(ONES), entry=MOST_ENTRIES - 1
                )
            )

        assert what_the_host_gets(steps) == ONES

    def test_one_more_and_the_card_will_not_load_it(self, what_the_host_gets):
        image = with_header_words(
            of_entries(MOST_ENTRIES).image(),
            lambda header: {accelerator_program.ENTRIES: MOST_ENTRIES + 1},
        )

        failure = what_the_host_gets(lambda card: failure_of(card.load(image)))

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM


@pytest.mark.platform
class TestWhenAProgramsTableOfEntriesIsWrong:
    @pytest.mark.parametrize(
        "how",
        [
            "a step of its second entry names memory outside the program",
            "its table is past the end of the image",
            "its second entry has a step more than the program has",
            "its second entry has no steps",
            "its second entry's input is past the program's memory",
            "its second entry's output is past the program's memory",
            "it has no entries",
        ],
    )
    def test_the_card_will_not_load_it(self, what_the_host_gets, how):
        image = WRONG[how](doubling_or_adding().image())

        failure = what_the_host_gets(lambda card: failure_of(card.load(image)))

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM

    def test_a_table_that_ends_past_the_image_is_refused_whatever_is_there(
        self, what_the_host_gets
    ):
        whole = with_its_table_last(doubling_or_adding())

        def steps(card):
            # What the card had there last is the table's second entry.
            handle = yield from card.load(whole)
            yield from card.unload(handle)
            return (
                yield from failure_of(card.load(without_its_last_entry(whole)))
            )

        failure = what_the_host_gets(steps)

        assert failure.status == accelerator_response.STATUS_BAD_PROGRAM


@pytest.mark.platform
class TestWhenTheHostResetsTheCard:
    def test_it_forgets_its_programs_and_its_id(self, what_the_host_gets):
        image = a_small_mlp().program.image()

        def steps(card):
            yield from card.load(image)
            yield from card.assign_id(0x2B)
            yield from card.reset()
            return (yield from card.identify())

        identity = what_the_host_gets(steps, from_rom=True)

        assert identity.programs == 0
        assert identity.accelerator_id is None

    def test_a_program_loaded_again_gives_numpys_output(
        self, what_the_host_gets
    ):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps(card):
            yield from card.load(mlp.program.image())
            yield from card.reset()
            return (yield from executing(mlp, [x])(card))

        (output,) = what_the_host_gets(steps, from_rom=True)

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_a_handle_from_before_is_refused_by_the_runtime_as_stale(
        self, what_the_host_gets
    ):
        mlp = a_small_mlp()

        def steps(card):
            before = yield from card.load(mlp.program.image())
            yield from card.reset()
            # The card gives handles from 1 again, so the same number may
            # now be another program's.
            yield from card.load(a_one_step_program())
            return (
                yield from failure_of(
                    card.execute(before, an_input(seed=1), OUTPUT_LENGTH),
                    sp.StaleHandle,
                )
            )

        error = what_the_host_gets(steps, from_rom=True)

        assert isinstance(error, sp.StaleHandle)


@pytest.mark.platform
class TestWhenTheCardIsResetBehindTheRuntimesBack:
    def test_a_check_refuses_its_handle_and_leaves_the_card_disabled(
        self, what_the_host_gets
    ):
        def steps(card):
            handle = yield from card.load(a_small_mlp().program.image())
            yield from resetting_the_card_behind_its_back()
            error = yield from failure_of(card.check(handle), sp.StaleHandle)
            control = yield sp.read32(
                card_registers(0) + accelerator_rings.CONTROL
            )
            return error, control

        error, control = what_the_host_gets(steps, from_rom=True)

        assert isinstance(error, sp.StaleHandle)
        assert not control & accelerator_rings.CONTROL_ENABLE

    def test_recovered_it_runs_a_program_loaded_again_as_numpy_does(
        self, what_the_host_gets
    ):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps(card):
            yield from card.load(mlp.program.image())
            yield from resetting_the_card_behind_its_back()
            yield from card.recover()
            return (yield from executing(mlp, [x])(card))

        (output,) = what_the_host_gets(steps, from_rom=True)

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


@pytest.mark.platform
class TestWhenTheCardIsResetInTheMiddleOfARun:
    def test_the_run_is_lost_and_its_wait_says_so(self, what_the_host_gets):
        def steps(card):
            handle = yield from card.load(waiting_for_nobody())
            job = yield from card.execute(handle, bytes(16), 16)
            yield from resetting_the_card_behind_its_back()
            return (yield from failure_of(card.wait(job), sp.CardWasReset))

        error = what_the_host_gets(steps, from_rom=True)

        assert isinstance(error, sp.CardWasReset)


def resetting_the_card_behind_its_back():
    """Steps that reset the card through its register, as someone other
    than its runtime would."""
    yield sp.write32(
        card_registers(0) + accelerator_rings.RESET,
        accelerator_rings.RESET_CARD,
    )


def exporting_its_input():
    """The image of a program that copies its input into what it exports,
    and outputs that."""
    program = Program()
    x = program.input(len(ONES))
    exported = program.export(len(ONES))
    program.step(tensor_operations.COPY, [x], exported)
    program.output(exported)
    return program.image()


def exporting_what_it_has():
    """The image of a program laid out as exporting_its_input()'s, which
    outputs what it exports and leaves it as it is."""
    program = Program()
    program.input(len(ONES))
    exported = program.export(len(ONES))
    program.step(tensor_operations.COPY, [exported], exported)
    program.output(exported)
    return program.image()


def answering_with_its_last_input():
    """The image of a program that outputs the input of its run before,
    which it kept in a tensor of its own."""
    program = Program()
    x = program.input(len(ONES))
    kept = program.scratch(len(ONES))
    last = program.scratch(len(ONES))
    program.step(tensor_operations.COPY, [kept], last)
    program.step(tensor_operations.COPY, [x], kept)
    program.output(last)
    return program.image()


def doubling_or_adding():
    """A program of two entries. `DOUBLING` answers with twice its input,
    two floats; `ADDING` with the sum of its input's two halves, each two
    floats."""
    program = Program()
    x = program.input(2 * FLOAT)
    twice = program.scratch(2 * FLOAT)
    program.step(tensor_operations.ADD, [x, x], twice, parameters=(1, 2))
    program.output(twice)
    program.entry()
    pair = program.input(4 * FLOAT)
    total = program.scratch(2 * FLOAT)
    program.step(
        tensor_operations.ADD,
        [
            program.part(pair, 0, 2 * FLOAT),
            program.part(pair, 2 * FLOAT, 2 * FLOAT),
        ],
        total,
        parameters=(1, 2),
    )
    program.output(total)
    return program


def failing_at_its_second_entrys_second_step():
    """A program of two entries: the first is one step, and the second,
    `FAILING`, two, the last of which the engine cannot carry out."""
    program = Program()
    x = program.input(16)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    program.entry()
    y = program.input(16)
    program.step(tensor_operations.RELU, [y], y)
    program.step(NO_SUCH_OPERATION, [y], y)
    program.output(y)
    return program


def keeping_or_telling():
    """A program of two entries that share a tensor. `KEEPING` copies its
    input into it; `TELLING` answers with what is there."""
    program = Program()
    kept = program.scratch(len(ONES))
    x = program.input(len(ONES))
    program.step(tensor_operations.COPY, [x], kept)
    program.output(x)
    program.entry()
    program.input(FLOAT)
    told = program.scratch(len(ONES))
    program.step(tensor_operations.COPY, [kept], told)
    program.output(told)
    return program


def telling_its_input():
    """The image of a program that outputs its input."""
    return of_entries(1).image()


def of_entries(count):
    """A program of `count` entries, each of which answers with its input."""
    program = Program()
    for number in range(count):
        if number:
            program.entry()
        x = program.input(len(ONES))
        told = program.scratch(len(ONES))
        program.step(tensor_operations.COPY, [x], told)
        program.output(told)
    return program


def floats(*numbers):
    """`numbers` as the card takes them: 32-bit floats."""
    return np.array(numbers, dtype=np.float32).tobytes()


def as_floats(output):
    """A run's output as the 32-bit floats it is."""
    return np.frombuffer(output, dtype=np.float32)


def a_one_step_program():
    """The image of a program of one step, a ReLU of its input in place."""
    program = Program()
    x = program.input(16)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    return program.image()


def executing(mlp, inputs):
    """Steps that load the MLP, run it on each input, and return the
    outputs."""

    def steps(card):
        handle = yield from card.load(mlp.program.image())
        outputs = []
        for x in inputs:
            outputs.append((yield from card.run(handle, x, OUTPUT_LENGTH)))
        return outputs

    return steps


def failure_of(steps, kind=AcceleratorError):
    """Steps that carry out `steps` and return the error of `kind` they
    raise, an AcceleratorError unless it says, or fail if they raise
    none."""
    try:
        yield from steps
    except kind as error:
        return error
    raise AssertionError("The card did what it was asked, and should not.")


def messages_to_the_host(trace):
    """The interrupt messages the card sent: its writes to the host's MSI
    receiver."""
    return [
        record
        for record in trace
        if record.command == "write"
        and record.address == scripted_host.MSI_BASE
    ]


def with_header_words(image, change):
    """`image` with the header words `change(header)` gives, where
    `header` is the image's header, word by offset."""
    header = {
        offset: word_of(image, offset)
        for offset in range(0, accelerator_program.SIZE, FLOAT)
    }
    changed = bytearray(image)
    for offset, value in change(header).items():
        struct.pack_into("<I", changed, offset, value)
    return bytes(changed)


def with_its_first_result_past_its_memory(image):
    """`image`, with its first step's result moved to just past the
    program's memory."""
    step = word_of(image, accelerator_program.STEPS_OFFSET)
    changed = bytearray(image)
    struct.pack_into(
        "<I",
        changed,
        step + tensor_descriptor.RESULT_ADDRESS,
        word_of(image, accelerator_program.MEMORY),
    )
    return bytes(changed)


def with_its_first_step_saying_it_has_one_operand_too_many(image):
    """`image`, with its first step saying it has one operand more than a
    descriptor has room for."""
    step = word_of(image, accelerator_program.STEPS_OFFSET)
    most = tensor_descriptor.OPERAND_ADDRESS_SIZE // FLOAT
    changed = bytearray(image)
    struct.pack_into("<I", changed, step + tensor_descriptor.OPERANDS, most + 1)
    return bytes(changed)


def with_entry_words(image, entry, change):
    """`image` with the words `change` gives, by offset, in entry number
    `entry` of its table."""
    at = (
        word_of(image, accelerator_program.ENTRIES_OFFSET)
        + entry * accelerator_entry.SIZE
    )
    changed = bytearray(image)
    for offset, value in change.items():
        struct.pack_into("<I", changed, at + offset, value)
    return bytes(changed)


def with_its_table_last(program):
    """The image of `program`, with its table of entries where the image
    ends."""
    entries = word_of(program.image(), accelerator_program.ENTRIES)
    table = bytes(entries * accelerator_entry.SIZE)
    program.constant(table)
    image = bytearray(program.image())
    at = word_of(image, accelerator_program.ENTRIES_OFFSET)
    image[-len(table) :] = image[at : at + len(table)]
    return with_header_words(
        image,
        lambda header: {
            accelerator_program.ENTRIES_OFFSET: len(image) - len(table)
        },
    )


def without_its_last_entry(image):
    """`image`, whose table is last, cut short by the table's last entry,
    which the header still counts."""
    cut = image[: -accelerator_entry.SIZE]
    return with_header_words(
        cut, lambda header: {accelerator_program.IMAGE_LENGTH: len(cut)}
    )


def with_its_last_steps_result_past_its_memory(image):
    """`image`, with its last step's result moved to just past the
    program's memory."""
    last = word_of(image, accelerator_program.STEPS) - 1
    step = (
        word_of(image, accelerator_program.STEPS_OFFSET)
        + last * tensor_descriptor.SIZE
    )
    changed = bytearray(image)
    struct.pack_into(
        "<I",
        changed,
        step + tensor_descriptor.RESULT_ADDRESS,
        word_of(image, accelerator_program.MEMORY),
    )
    return bytes(changed)


#: Programs in the layouts from before a program had entries, each of
#: which outputs its input.
EARLIER = {
    "telling_its_input": telling_its_input,
    "exporting_its_input": exporting_its_input,
}
#: Ways to spoil the table of entries of `doubling_or_adding`'s image, or
#: what its second entry runs.
WRONG = {
    "a step of its second entry names memory outside the program": (
        with_its_last_steps_result_past_its_memory
    ),
    "its table is past the end of the image": lambda image: with_header_words(
        image,
        lambda header: {
            accelerator_program.ENTRIES_OFFSET: header[
                accelerator_program.IMAGE_LENGTH
            ]
            - accelerator_entry.SIZE
        },
    ),
    "its second entry has a step more than the program has": (
        lambda image: with_entry_words(image, 1, {accelerator_entry.STEPS: 2})
    ),
    "its second entry has no steps": (
        lambda image: with_entry_words(image, 1, {accelerator_entry.STEPS: 0})
    ),
    "its second entry's input is past the program's memory": (
        lambda image: with_entry_words(
            image,
            1,
            {
                accelerator_entry.INPUT_OFFSET: word_of(
                    image, accelerator_program.MEMORY
                )
            },
        )
    ),
    "its second entry's output is past the program's memory": (
        lambda image: with_entry_words(
            image,
            1,
            {
                accelerator_entry.OUTPUT_OFFSET: word_of(
                    image, accelerator_program.MEMORY
                )
            },
        )
    ),
    "it has no entries": lambda image: with_header_words(
        image, lambda header: {accelerator_program.ENTRIES: 0}
    ),
}


def word_of(image, offset):
    """The 32-bit word at `offset` of an image."""
    (value,) = struct.unpack_from("<I", image, offset)
    return value
