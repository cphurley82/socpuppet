"""The card's messages, as the words both ends of its rings share."""

import struct

import pytest

from socpuppet.accelerator_messages import Event, Identity, Response
from socpuppet.regs import (
    accelerator_event,
    accelerator_identity,
    accelerator_response,
)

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
AN_ACTIVATION = Response(
    id=9, status=accelerator_response.STATUS_OK, handle=3, engines=0b100
)
WITH_SIXTEEN_ENGINES = Identity(
    memory_size=4096,
    memory_free=1024,
    programs=2,
    most_programs=16,
    serial_number=1,
    interface_version=accelerator_identity.INTERFACE_VERSION_SEVENTH,
    firmware_name="spam",
    firmware_version=1,
    engines=16,
    idle_engines=5,
)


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


class TestTheAnswerToAnActivate:
    def test_is_eight_words_in_the_order_of_its_register_map(self):
        assert struct.unpack("<8I", AN_ACTIVATION.to_bytes()) == (
            9,
            accelerator_response.STATUS_OK,
            3,
            0,
            0b100,
            0,
            0,
            0,
        )

    def test_is_read_as_it_was_written(self):
        read = Response.from_bytes(AN_ACTIVATION.to_bytes())

        assert read == AN_ACTIVATION


class TestTheIdentityOfACardWithEngines:
    def test_says_in_its_last_word_how_many_and_how_many_are_idle(self):
        words = struct.unpack("<16I", WITH_SIXTEEN_ENGINES.to_bytes())

        assert words[-1] == 16 | 5 << 8

    def test_is_read_as_it_was_written(self):
        read = Identity.from_bytes(WITH_SIXTEEN_ENGINES.to_bytes())

        assert read == WITH_SIXTEEN_ENGINES
