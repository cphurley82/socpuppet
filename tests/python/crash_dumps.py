"""A crash dump taken apart, for the tests of the firmware that writes it.

It is no more than the layout says (docs/models/card-crashes.md, "What is in
it"), and it insists on all of that.
"""

from typing import NamedTuple

from socpuppet.accelerator_messages import word
from socpuppet.regs import accelerator_dump, accelerator_dump_section


class Section(NamedTuple):
    """A copy of something in the card: where that was, how much is here, and
    how long the whole of it was."""

    address: int
    data: bytes
    whole: int


class Dump(NamedTuple):
    """What a dump says of itself, and its sections by their kind."""

    header: dict[str, int]
    sections: dict[int, Section]


_HEADER = (
    "LENGTH",
    "REASON",
    "ENGINE",
    "STEP",
    "STEPS",
    "CHANNEL",
    "REQUEST",
    "PROGRAM",
    "ACTIVATION",
    "ERROR",
    "MISSED",
    "TIME_LOW",
    "TIME_HIGH",
)


def take_apart(data):
    """The `Dump` that `data` is, all of it."""
    assert word(data, accelerator_dump.MAGIC) == accelerator_dump.MAGIC_NUMBER
    assert (
        word(data, accelerator_dump.VERSION) == accelerator_dump.VERSION_FIRST
    )
    header = {
        name: word(data, getattr(accelerator_dump, name)) for name in _HEADER
    }
    sections = {}
    at = accelerator_dump.SIZE
    for _ in range(word(data, accelerator_dump.SECTIONS)):
        head = data[at : at + accelerator_dump_section.SIZE]
        at += accelerator_dump_section.SIZE
        length = word(head, accelerator_dump_section.LENGTH)
        sections[word(head, accelerator_dump_section.KIND)] = Section(
            word(head, accelerator_dump_section.ADDRESS),
            data[at : at + length],
            word(head, accelerator_dump_section.WHOLE),
        )
        zeros = -length % 16
        assert data[at + length : at + length + zeros] == bytes(zeros)
        at += length + zeros
    assert at == len(data) == header["LENGTH"]
    return Dump(header, sections)
