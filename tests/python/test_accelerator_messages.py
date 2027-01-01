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
    engine=3,
)
A_CRASH = A_FAILED_RUN._replace(
    crash=accelerator_event.ENGINE_CRASH_TRAPPED, dump=14528
)
A_RETIREMENT = Event(
    sequence=9,
    source=accelerator_event.SOURCE_ENGINE,
    severity=accelerator_event.SEVERITY_CONTAINED,
    where=accelerator_event.WHERE_UNKNOWN,
    engine=3,
    crash=accelerator_event.ENGINE_CRASH_RETIRED,
)
NOBODYS = Event(
    sequence=8,
    source=accelerator_event.SOURCE_MEMORY,
    severity=accelerator_event.SEVERITY_CORRECTED,
    where=0x1234,
)
TOO_COLD = Event(
    sequence=10,
    source=accelerator_event.SOURCE_SENSOR,
    severity=accelerator_event.SEVERITY_CORRECTED,
    where=2,
    reading=-5000,
)
SILENT = TOO_COLD._replace(reading=None)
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
    retired_engines=2,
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
            3,
            0,
        )

    @pytest.mark.parametrize(
        "record",
        [
            A_FAILED_RUN,
            A_CRASH,
            A_RETIREMENT,
            NOBODYS,
            TOO_COLD,
            SILENT,
            ON_THE_CONTROL_CHANNEL,
        ],
    )
    def test_is_read_as_it_was_written(self, record):
        assert Event.from_bytes(record.to_bytes()) == record


class TestTheEngineOfARecord:
    def test_is_read_without_the_bits_above_it(self):
        meant = (
            accelerator_event.ENGINE_NUMBER_MASK
            | accelerator_event.ENGINE_CRASH_MASK
        )
        data = bytearray(A_FAILED_RUN.to_bytes())
        (engine,) = struct.unpack_from("<I", data, accelerator_event.ENGINE)
        struct.pack_into(
            "<I",
            data,
            accelerator_event.ENGINE,
            engine | 0xFFFF_FFFF & ~meant,
        )

        assert Event.from_bytes(bytes(data)) == A_FAILED_RUN

    def test_is_none_if_the_error_hit_no_run(self):
        assert Event.from_bytes(NOBODYS.to_bytes()).engine is None

    def test_is_the_one_the_error_arose_in_though_it_hit_no_run(self):
        record = A_FAILED_RUN._replace(channel=None, request=0)

        assert Event.from_bytes(record.to_bytes()).engine == 3


class TestTheRecordOfACrash:
    def test_has_the_reason_beside_the_engine_and_then_the_dumps_length(self):
        words = struct.unpack("<8I", A_CRASH.to_bytes())

        assert words[6:] == (
            3
            | accelerator_event.ENGINE_CRASH_TRAPPED
            << accelerator_event.ENGINE_CRASH_SHIFT,
            14528,
        )

    def test_has_no_crash_and_no_dump_if_its_source_is_not_an_engine(self):
        # A run that failed by the memory was on an engine too. Another
        # source may say something of its own in the words a crash uses.
        record = A_CRASH._replace(source=accelerator_event.SOURCE_MEMORY)

        read = Event.from_bytes(record.to_bytes())

        assert read == record._replace(
            crash=accelerator_event.ENGINE_CRASH_NONE, dump=0
        )

    def test_has_no_reading(self):
        # The word is a dump's length here.
        record = A_CRASH._replace(reading=91_500)

        assert Event.from_bytes(record.to_bytes()) == A_CRASH


class TestTheRecordOfASensor:
    def test_has_its_number_and_last_what_it_said(self):
        words = struct.unpack("<7Ii", TOO_COLD.to_bytes())

        assert words == (
            10,
            accelerator_event.SOURCE_SENSOR,
            accelerator_event.SEVERITY_CORRECTED,
            2,
            0,
            0,
            0,
            -5000,
        )

    def test_says_so_if_the_sensor_said_nothing(self):
        *_, last = struct.unpack("<8I", SILENT.to_bytes())

        assert last == accelerator_event.READING_NONE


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
    def test_says_in_its_last_word_how_many_are_there_and_idle_and_retired(
        self,
    ):
        words = struct.unpack("<16I", WITH_SIXTEEN_ENGINES.to_bytes())

        assert words[-1] == (
            16
            | 5 << accelerator_identity.ENGINES_IDLE_SHIFT
            | 2 << accelerator_identity.ENGINES_RETIRED_SHIFT
        )

    def test_is_read_as_it_was_written(self):
        read = Identity.from_bytes(WITH_SIXTEEN_ENGINES.to_bytes())

        assert read == WITH_SIXTEEN_ENGINES
