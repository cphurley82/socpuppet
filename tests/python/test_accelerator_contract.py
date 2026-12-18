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

Every test runs twice: once with 🎭 the Python stand-in for the card's
firmware, and once with the real thing, the Zephyr application in
firmware/accelerator on the card's own CPU. What a host sees has to be
the same.
"""

import struct

import numpy as np
import pytest

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import HostBuffer, Request
from socpuppet.accelerator_program import Program
from socpuppet.boards import scripted_host
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)
from socpuppet.errors import AcceleratorError
from socpuppet.regs import (
    accelerator_identity,
    accelerator_program,
    accelerator_request,
    accelerator_response,
    tensor_descriptor,
)

#: The card's firmware, built for its board.
IMAGE = "accelerator_socpuppet_accelerator.elf"


@pytest.fixture(params=["a script for firmware", "Zephyr for firmware"])
def a_card_runs(request, firmware):
    """Runs `steps(card)` as the host, with the card open.

    Every test that asks for this runs twice: with 🎭 the stand-in for the
    card's firmware, and with the Zephyr application. With `trace`,
    everything the card sends up to the host is recorded. Returns what
    the steps return, and the platform.
    """
    image = firmware(IMAGE) if request.param == "Zephyr for firmware" else None

    def run(steps, *, trace=False):
        returned = []

        def host():
            card = yield from bring_up_the_card()
            returned.append((yield from steps(card)))

        board = accelerator(
            host=host,
            firmware=None if image else scripted_firmware().script,
            trace=trace,
        )
        board.platform.build()
        if image:
            board.platform.load_elf(image, via=board.card.cpu.socket)
        # A script takes no simulated time, and the firmware a few
        # milliseconds to boot and less for a request. A second is far
        # more than either, and still ends a run that would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value, board.platform

    return run


@pytest.fixture
def what_the_host_gets(a_card_runs):
    """Runs `steps(card)` as the host, with the card open. Returns what
    they return."""

    def run(steps):
        value, _ = a_card_runs(steps)
        return value

    return run


#: A batch of two inputs of eight numbers each, through a hidden layer of
#: sixteen, to four outputs, each a 32-bit float.
BATCH, INPUTS, HIDDEN, OUTPUTS = 2, 8, 16, 4
FLOAT = 4
INPUT_LENGTH = BATCH * INPUTS * FLOAT
OUTPUT_LENGTH = BATCH * OUTPUTS * FLOAT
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
        accelerator_program.VERSION: accelerator_program.VERSION_FIRST + 1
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

        assert len(messages_to_the_host(platform.trace)) == 1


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


class Mlp:
    """A small multilayer perceptron, as a program for the card, and as
    numpy works it out: two layers, with a ReLU between."""

    def __init__(self, seed):
        rng = np.random.default_rng(seed)
        self.w1 = rng.standard_normal((INPUTS, HIDDEN), dtype=np.float32)
        self.b1 = rng.standard_normal(HIDDEN, dtype=np.float32)
        self.w2 = rng.standard_normal((HIDDEN, OUTPUTS), dtype=np.float32)
        self.b2 = rng.standard_normal(OUTPUTS, dtype=np.float32)
        self.program = self._program()

    def numpy(self, data):
        """What the MLP's output is, worked out by numpy, for the input
        whose bytes are `data`."""
        x = np.frombuffer(data, dtype="<f4").reshape(BATCH, INPUTS)
        hidden = np.maximum(x @ self.w1 + self.b1, 0)
        return hidden @ self.w2 + self.b2

    def _program(self):
        program = Program()
        x = program.input(INPUT_LENGTH)
        w1, b1 = program.constant(self.w1), program.constant(self.b1)
        w2, b2 = program.constant(self.w2), program.constant(self.b2)
        hidden = program.scratch(BATCH * HIDDEN * FLOAT)
        y = program.scratch(OUTPUT_LENGTH)
        program.step(
            tensor_operations.MATMUL,
            [x, w1],
            hidden,
            parameters=(BATCH, INPUTS, HIDDEN),
        )
        program.step(
            tensor_operations.ADD,
            [hidden, b1],
            hidden,
            parameters=(BATCH, HIDDEN),
        )
        program.step(tensor_operations.RELU, [hidden], hidden)
        program.step(
            tensor_operations.MATMUL,
            [hidden, w2],
            y,
            parameters=(BATCH, HIDDEN, OUTPUTS),
        )
        program.step(
            tensor_operations.ADD, [y, b2], y, parameters=(BATCH, OUTPUTS)
        )
        program.output(y)
        return program


def a_small_mlp():
    return Mlp(seed=0)


def a_one_step_program():
    """The image of a program of one step, a ReLU of its input in place."""
    program = Program()
    x = program.input(16)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    return program.image()


def an_input(*, seed):
    """A batch of inputs for the MLP, as the bytes the card takes."""
    rng = np.random.default_rng(seed)
    return rng.standard_normal((BATCH, INPUTS), dtype=np.float32).tobytes()


def from_floats(data):
    """The MLP's output, from the bytes the card gave back."""
    return np.frombuffer(data, dtype="<f4").reshape(BATCH, OUTPUTS)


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


def failure_of(steps):
    """Steps that carry out `steps` and return the AcceleratorError they
    raise, or fail if they raise none."""
    try:
        yield from steps
    except AcceleratorError as error:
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


def word_of(image, offset):
    """The 32-bit word at `offset` of an image."""
    (value,) = struct.unpack_from("<I", image, offset)
    return value
