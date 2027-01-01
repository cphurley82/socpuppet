"""🧵 `sp.CrashDump`, which takes a card's crash dump apart.

A dump is bytes that a card's firmware laid out (docs/models/card-crashes.md,
"What is in it"), so here each test writes one by hand, with no simulator. What
a dump of a real crash has in it is the firmware's contract
(test_accelerator_crash_dumps_contract.py), and that the runtime hands one over
whole is in test_accelerator_host_crashes.py.
"""

import struct

import pytest

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.accelerator_messages import words
from socpuppet.regs import (
    accelerator_dump,
    accelerator_dump_section,
    tensor_descriptor,
    tensor_engine,
)

#: Where the list of steps is, in the card's memory.
LIST = 0x2000_0400
#: Where the engine's registers are.
ENGINE = 0x1003_0000
OTHER_CARD = 0x2B
#: The kind of a section, or a layout, from after this was written.
OF_TOMORROW = 99


class TestACrashDump:
    def test_says_what_crashed_and_whose_it_was(self):
        dump = sp.CrashDump.from_bytes(a_dump())

        assert (dump.reason, dump.engine) == (accelerator_dump.REASON_HUNG, 1)
        assert (dump.step, dump.steps) == (2, 5)
        assert (dump.channel, dump.request) == (3, 9)
        assert (dump.program, dump.activation) == (4, 7)
        assert (dump.error, dump.missed) == (6, 0)
        assert dump.time == sp.us((1 << 32) + 5)

    def test_has_no_step_if_the_engine_could_not_say(self):
        data = a_dump(STEP=accelerator_dump.STEP_UNKNOWN)

        assert sp.CrashDump.from_bytes(data).step is None

    def test_has_no_activation_if_the_engine_was_borrowed(self):
        assert sp.CrashDump.from_bytes(a_dump(ACTIVATION=0)).activation is None

    def test_has_the_steps_around_it_by_their_numbers(self):
        steps = [a_step(tensor_operations.RELU), a_step(tensor_operations.ADD)]
        data = a_dump(registers(), descriptors(steps, first=1))

        first, second = sp.CrashDump.from_bytes(data).descriptors

        assert (first.number, first.operation) == (1, tensor_operations.RELU)
        assert (second.number, second.operation) == (2, tensor_operations.ADD)

    def test_says_where_each_tensor_of_a_step_is_and_on_which_card(self):
        step = a_step(
            tensor_operations.ADD,
            operands=[(0x2000_0000, 8), (0x40, 8)],
            result=(0x2000_0010, 8),
            remote=OTHER_CARD
            | 1 << (tensor_descriptor.REMOTE_OPERANDS_SHIFT + 1),
            parameters=(1, 2, 0, 0),
        )

        [read] = sp.CrashDump.from_bytes(
            a_dump(registers(), descriptors([step]))
        ).descriptors

        assert read.operands == (
            (0x2000_0000, 8, None),
            (0x40, 8, OTHER_CARD),
        )
        assert read.result == (0x2000_0010, 8, None)
        assert read.parameters == (1, 2, 0, 0)

    @pytest.mark.parametrize(
        "sections",
        [
            pytest.param([], id="there are no registers"),
            pytest.param(
                [b"\xff" * (tensor_engine.RESET + 4)],
                id="they say what cannot be",
            ),
            pytest.param([bytes(8)], id="they are fewer than they were"),
        ],
    )
    def test_does_not_guess_the_number_of_a_step(self, sections):
        """The engine's registers say where its list began."""
        data = a_dump(
            *(
                a_section(accelerator_dump_section.KIND_REGISTERS, ENGINE, each)
                for each in sections
            ),
            descriptors([a_step(tensor_operations.RELU)]),
        )

        [read] = sp.CrashDump.from_bytes(data).descriptors

        assert read.number is None

    def test_has_each_operand_that_was_saved_by_its_number(self):
        """One on another card is left out, and the next keeps its number."""
        data = a_dump(
            a_section(
                accelerator_dump_section.KIND_OPERAND_1,
                0x2000_0000,
                b"spam!",
                whole=8000,
            ),
            a_section(
                accelerator_dump_section.KIND_RESULT, 0x2000_2000, b"eggs"
            ),
        )

        dump = sp.CrashDump.from_bytes(data)

        assert dump.operands == {1: (0x2000_0000, b"spam!", 8000)}
        assert dump.result == (0x2000_2000, b"eggs", 4)

    def test_passes_over_a_section_it_does_not_know(self):
        data = a_dump(
            a_section(OF_TOMORROW, 0, b"what is this"),
            a_section(
                accelerator_dump_section.KIND_OPERAND_0, 0x2000_0000, b"spam"
            ),
        )

        assert sp.CrashDump.from_bytes(data).operands[0].data == b"spam"


class TestWhatIsNoCrashDump:
    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(b"", id="nothing"),
            pytest.param(b"SOCK", id="how one begins, and no more"),
            pytest.param(bytes(accelerator_dump.SIZE), id="zeros"),
        ],
    )
    def test_is_refused(self, data):
        with pytest.raises(ValueError, match="no crash dump"):
            sp.CrashDump.from_bytes(data)

    def test_is_refused_if_it_is_laid_out_in_a_way_from_after_this(self):
        with pytest.raises(ValueError, match=f"version {OF_TOMORROW}"):
            sp.CrashDump.from_bytes(a_dump(VERSION=OF_TOMORROW))

    def test_is_refused_if_some_of_it_is_missing(self):
        data = a_dump(
            a_section(
                accelerator_dump_section.KIND_OPERAND_0, 0x2000_0000, bytes(16)
            )
        )

        with pytest.raises(ValueError, match="cut short"):
            sp.CrashDump.from_bytes(data[:-1])

    @pytest.mark.parametrize(
        ("sections", "length"),
        [
            pytest.param(2, 16, id="there is no such section"),
            pytest.param(1, 17, id="the section is longer than the dump"),
        ],
    )
    def test_is_refused_if_its_sections_do_not_add_up(self, sections, length):
        head = {
            accelerator_dump_section.KIND: OF_TOMORROW,
            accelerator_dump_section.LENGTH: length,
        }
        section = words(accelerator_dump_section.SIZE, head) + bytes(16)

        with pytest.raises(ValueError, match="wrote it wrong"):
            sp.CrashDump.from_bytes(a_dump(section, SECTIONS=sections))


class TestACrashDumpPrinted:
    def test_is_a_page_for_a_person(self):
        steps = [
            a_step(
                tensor_operations.RELU,
                operands=[(0x2000_0000, 4)],
                result=(0x2000_0010, 4),
            ),
            a_step(
                0x100, operands=[(0x2000_0010, 80)], result=(0x2000_0010, 80)
            ),
        ]
        data = a_dump(
            registers(),
            descriptors(steps, first=1),
            a_section(
                accelerator_dump_section.KIND_OPERAND_0,
                0x2000_0010,
                struct.pack("<20f", *[1.0] * 20),
            ),
            a_section(
                accelerator_dump_section.KIND_RESULT, 0x2000_0010, b"eggs"
            ),
            MISSED=2,
            TIME_LOW=12_345,
            TIME_HIGH=0,
        )

        assert str(sp.CrashDump.from_bytes(data)) == PAGE

    def test_says_so_if_it_does_not_know_the_step_or_the_reason(self):
        data = a_dump(
            STEP=accelerator_dump.STEP_UNKNOWN, REASON=77, ACTIVATION=0
        )

        page = str(sp.CrashDump.from_bytes(data))

        assert "crashed (reason 77) at a step it could not say" in page
        assert "an engine it had borrowed" in page

    def test_has_the_registers_that_are_there(self):
        data = a_dump(
            a_section(accelerator_dump_section.KIND_REGISTERS, ENGINE, bytes(8))
        )

        page = str(sp.CrashDump.from_bytes(data))

        assert "STATUS" in page
        assert "FAULT" not in page


PAGE = """\
Crash dump: engine 1 hung at step 2, of 5 steps
  run      request 9 of channel 3, program 4, activation 7
  error    6, and 2 since the last dump have none
  time     12.345 ms after the card's CPU started
The engine's registers:
  STATUS        0x00000004
  LIST_ADDRESS  0x20000400
  LIST_LENGTH   0x00000005
  FAILED_AT     0x00000000
  FAULT         0x00000000
  PROGRESS      0x07000002
Its steps, and > where it crashed:
        1  relu: 0x20000000 (4 bytes) -> 0x20000010 (4 bytes)
  >     2  operation 0x100: 0x20000010 (80 bytes) -> 0x20000010 (80 bytes)
Operand 0, the first 64 of 80 bytes:
  0x20000010  00 00 80 3f 00 00 80 3f 00 00 80 3f 00 00 80 3f
  0x20000020  00 00 80 3f 00 00 80 3f 00 00 80 3f 00 00 80 3f
  0x20000030  00 00 80 3f 00 00 80 3f 00 00 80 3f 00 00 80 3f
  0x20000040  00 00 80 3f 00 00 80 3f 00 00 80 3f 00 00 80 3f
Where its result goes, 4 bytes:
  0x20000010  65 67 67 73"""


def a_dump(*sections, **fields):
    """The bytes of a dump with these `sections`, and a header that says what
    `fields` do, by the register map's names, and what is here if they do
    not."""
    body = b"".join(sections)
    header = {
        "MAGIC": accelerator_dump.MAGIC_NUMBER,
        "VERSION": accelerator_dump.VERSION_FIRST,
        "LENGTH": accelerator_dump.SIZE + len(body),
        "SECTIONS": len(sections),
        "REASON": accelerator_dump.REASON_HUNG,
        "ENGINE": 1,
        "STEP": 2,
        "STEPS": 5,
        "CHANNEL": 3,
        "REQUEST": 9,
        "PROGRAM": 4,
        "ACTIVATION": 7,
        "ERROR": 6,
        "MISSED": 0,
        "TIME_LOW": 5,
        "TIME_HIGH": 1,
        **fields,
    }
    return (
        words(
            accelerator_dump.SIZE,
            {
                getattr(accelerator_dump, name): value
                for name, value in header.items()
            },
        )
        + body
    )


def a_section(kind, address, data, *, whole=None):
    """The bytes of a section: what it says of itself, and `data`, made up
    with zeros."""
    return (
        words(
            accelerator_dump_section.SIZE,
            {
                accelerator_dump_section.KIND: kind,
                accelerator_dump_section.LENGTH: len(data),
                accelerator_dump_section.ADDRESS: address,
                accelerator_dump_section.WHOLE: whole or len(data),
            },
        )
        + data
        + bytes(-len(data) % 16)
    )


def registers():
    """The section of the registers of an engine that hangs at step 2."""
    return a_section(
        accelerator_dump_section.KIND_REGISTERS,
        ENGINE,
        words(
            tensor_engine.RESET + 4,
            {
                tensor_engine.STATUS: tensor_engine.STATUS_BUSY,
                tensor_engine.LIST_ADDRESS: LIST,
                tensor_engine.LIST_LENGTH: 5,
                tensor_engine.PROGRESS: 2
                | 7 << tensor_engine.PROGRESS_BEAT_SHIFT,
            },
        ),
    )


def descriptors(steps, *, first=0):
    """The section of `steps`, the first of which is number `first`."""
    return a_section(
        accelerator_dump_section.KIND_DESCRIPTORS,
        LIST + first * tensor_descriptor.SIZE,
        b"".join(steps),
        whole=5 * tensor_descriptor.SIZE,
    )


def a_step(
    operation,
    *,
    operands=((0x2000_0000, 4),),
    result=(0x2000_0000, 4),
    remote=0,
    parameters=(),
):
    """The bytes of a step: its tensor descriptor."""
    fields = {
        tensor_descriptor.OPERATION: operation,
        tensor_descriptor.OPERANDS: len(operands),
        tensor_descriptor.RESULT_ADDRESS: result[0],
        tensor_descriptor.RESULT_LENGTH: result[1],
        tensor_descriptor.REMOTE: remote,
    }
    for number, (address, length) in enumerate(operands):
        fields[tensor_descriptor.OPERAND_ADDRESS + 4 * number] = address
        fields[tensor_descriptor.OPERAND_LENGTH + 4 * number] = length
    for number, parameter in enumerate(parameters):
        fields[tensor_descriptor.PARAMETER + 4 * number] = parameter
    return words(tensor_descriptor.SIZE, fields)
