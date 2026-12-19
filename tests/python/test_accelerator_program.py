"""🧵 What `sp.Program` refuses to make, and what it says of an image.

A program's steps run on the card, and tests/python/test_accelerator_contract.py
holds the card to them. These are the program's own rules, which need no
card: the ones the image's format sets.
"""

import pytest

from socpuppet import tensor_operations
from socpuppet.accelerator_program import Program, uses_the_link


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


class TestAProgramsOutput:
    def test_is_as_long_as_the_tensor_it_was_said_to_be(self):
        program = Program()
        program.input(16)
        program.output(program.scratch(24))

        assert program.output_length == 24


def reading_from(tensor):
    """A program of one step that reads `tensor`, or its input if None."""
    program = Program()
    x = program.input(16)
    program.step(tensor_operations.RELU, [tensor or x], x)
    program.output(x)
    return program
