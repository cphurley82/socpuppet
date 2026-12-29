"""🧵 What `sp.Program` refuses to make, and what it says of an image.

A program's steps run on the card, and tests/python/test_accelerator_contract.py
holds the card to them. These are the program's own rules, which need no
card: the ones the image's format sets.
"""

import pytest

from socpuppet import tensor_operations
from socpuppet.accelerator_messages import WORD, word
from socpuppet.accelerator_program import (
    Program,
    exports_memory,
    uses_the_link,
)
from socpuppet.regs import accelerator_entry, accelerator_program


class TestAProgramThatUsesTheScaleUpLink:
    def test_exports_one_tensor_at_most(self):
        program = Program()
        program.export(16)

        with pytest.raises(ValueError, match="exports a tensor already"):
            program.export(16)

    def test_names_a_peer_by_an_id_of_ten_bits(self):
        with pytest.raises(ValueError, match="ten bits"):
            Program.peer(1 << 10, 0, 16)

    def test_has_no_step_that_names_two_other_cards(self):
        program = Program()
        x = program.input(16)

        with pytest.raises(ValueError, match=r"cards \[1, 2\]"):
            program.step(
                tensor_operations.ADD,
                [program.peer(1, 0, 16), program.peer(2, 0, 16)],
                x,
            )

    def test_has_parts_only_inside_a_tensor(self):
        program = Program()
        exported = program.export(16)

        with pytest.raises(ValueError, match="inside a tensor"):
            program.part(exported, 8, 16)

    def test_is_one_whose_image_says_so(self):
        assert uses_the_link(reading_from(Program.peer(1, 0, 16)).image())

    def test_is_not_one_that_reaches_only_its_own_memory(self):
        assert not uses_the_link(reading_from(None).image())

    def test_is_not_what_an_image_too_short_for_a_header_is(self):
        assert not uses_the_link(b"spam")


class TestAProgramThatExportsMemory:
    @pytest.fixture
    def image(self):
        program = reading_from(None)
        program.export(16)
        return program.image()

    def test_is_one_whose_image_says_so(self, image):
        assert exports_memory(image)

    def test_is_not_one_in_the_first_layout_which_has_no_exports(self, image):
        in_the_first = bytearray(image)
        WORD.pack_into(
            in_the_first,
            accelerator_program.VERSION,
            accelerator_program.VERSION_FIRST,
        )

        assert not exports_memory(bytes(in_the_first))

    def test_is_not_what_an_image_too_short_for_a_header_is(self):
        assert not exports_memory(b"spam")


class TestAProgramsOutput:
    def test_is_as_long_as_the_tensor_it_was_said_to_be(self):
        program = Program()
        program.input(16)
        program.output(program.scratch(24))

        assert program.output_length == 24


class TestAProgramOfOneEntry:
    def test_is_in_the_first_layout_which_every_card_takes(self):
        image = reading_from(None).image()

        assert word(image, accelerator_program.VERSION) == (
            accelerator_program.VERSION_FIRST
        )

    def test_that_exports_is_in_the_second(self):
        program = reading_from(None)
        program.export(16)

        assert word(program.image(), accelerator_program.VERSION) == (
            accelerator_program.VERSION_SECOND
        )


class TestAProgramOfSeveralEntries:
    def test_is_in_the_third_layout_with_a_table_of_them(self):
        image = of_two_entries().image()

        assert word(image, accelerator_program.VERSION) == (
            accelerator_program.VERSION_THIRD
        )
        assert word(image, accelerator_program.ENTRIES) == 2

    def test_numbers_its_entries_from_0_in_the_order_they_begin(self):
        program = reading_from(None)

        assert [program.entry(), program.entry()] == [1, 2]

    def test_says_how_many_entries_it_has_so_far(self):
        program = reading_from(None)
        one = program.entries
        program.entry()

        assert (one, program.entries) == (1, 2)

    def test_gives_each_entry_the_steps_written_since_it_began(self):
        image = of_two_entries().image()

        assert [
            (
                entry_word(image, entry, accelerator_entry.FIRST_STEP),
                entry_word(image, entry, accelerator_entry.STEPS),
            )
            for entry in range(2)
        ] == [(0, 1), (1, 2)]

    def test_has_an_output_as_long_as_its_last_entrys(self):
        assert of_two_entries().output_length == 32

    def test_is_refused_while_an_entry_has_neither_input_nor_output(self):
        program = reading_from(None)
        program.entry()

        with pytest.raises(ValueError, match="each of its entries"):
            program.image()

    def test_has_no_more_entries_than_a_card_keeps(self):
        program = Program()
        for _ in range(accelerator_program.ENTRIES_MOST - 1):
            program.entry()

        with pytest.raises(ValueError, match="a card keeps 16"):
            program.entry()

    def test_is_refused_while_an_entry_has_no_steps(self):
        program = reading_from(None)
        program.entry()
        program.output(program.input(16))

        with pytest.raises(ValueError, match="entry 1 has no steps"):
            program.image()


class TestACopyOfAProgram:
    def test_has_what_the_program_had_when_it_was_made(self):
        program = reading_from(None)

        assert program.copy().image() == program.image()

    def test_is_not_given_what_the_program_is_given_after(self):
        program = reading_from(None)
        before = program.image()
        copy = program.copy()

        program.entry()
        program.output(program.input(32))

        assert copy.image() == before

    def test_gives_the_program_nothing_of_what_it_is_given_after(self):
        program = reading_from(None)
        before = program.image()
        copy = program.copy()

        copy.entry()
        y = copy.input(32)
        copy.step(tensor_operations.RELU, [y], y)
        copy.output(y)

        assert program.image() == before

    def test_knows_the_programs_tensors_as_its_own(self):
        program = Program()
        x = program.input(16)
        copy = program.copy()

        copy.step(tensor_operations.RELU, [x], x)
        copy.output(x)

        assert copy.image() == reading_from(None).image()


def of_two_entries():
    """A program of two entries: one step on 16 bytes, then two on 32."""
    program = reading_from(None)
    program.entry()
    y = program.input(32)
    program.step(tensor_operations.RELU, [y], y)
    program.step(tensor_operations.RELU, [y], y)
    program.output(y)
    return program


def entry_word(image, entry, offset):
    """The word at `offset` of entry number `entry` in an image's table."""
    table = word(image, accelerator_program.ENTRIES_OFFSET)
    return word(image, table + entry * accelerator_entry.SIZE + offset)


def reading_from(tensor):
    """A program of one step that reads `tensor`, or its input if None."""
    program = Program()
    x = program.input(16)
    program.step(tensor_operations.RELU, [tensor or x], x)
    program.output(x)
    return program
