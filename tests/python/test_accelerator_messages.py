"""The record of a card's error, as the words both ends of the ring share."""

import struct

import pytest

from socpuppet.accelerator_messages import Event
from socpuppet.regs import accelerator_event

A_FAILED_RUN = Event(
    sequence=7,
    source=accelerator_event.SOURCE_ENGINE,
    severity=accelerator_event.SEVERITY_CONTAINED,
    where=5,
    channel=2,
    request=41,
)
NOBODYS = Event(
    sequence=8,
    source=accelerator_event.SOURCE_MEMORY,
    severity=accelerator_event.SEVERITY_CORRECTED,
    where=0x1234,
)
ON_THE_CONTROL_CHANNEL = A_FAILED_RUN._replace(channel=0)


class TestARecordOfAnError:
    def test_is_eight_words_in_the_order_of_its_register_map(self):
        assert struct.unpack("<8I", A_FAILED_RUN.to_bytes()) == (
            7,
            accelerator_event.SOURCE_ENGINE,
            accelerator_event.SEVERITY_CONTAINED,
            5,
            accelerator_event.CHANNEL_HIT | 2,
            41,
            0,
            0,
        )

    @pytest.mark.parametrize(
        "record", [A_FAILED_RUN, NOBODYS, ON_THE_CONTROL_CHANNEL]
    )
    def test_is_read_as_it_was_written(self, record):
        assert Event.from_bytes(record.to_bytes()) == record
