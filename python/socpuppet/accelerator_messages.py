"""The accelerator card's messages, as both ends of the conversation see them.

The host's runtime (`socpuppet.accelerator_host`) writes requests and reads
responses, and 🎭 the stand-in for the card's firmware
(`socpuppet.accelerator_firmware`) reads requests and writes responses.
A card that reports its errors writes a record of each as well. Each is
written once, here, from the register maps the Zephyr firmware is built
from too: regs/accelerator_request.rdl, regs/accelerator_response.rdl,
regs/accelerator_identity.rdl and regs/accelerator_event.rdl.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from typing import NamedTuple

from socpuppet.regs import (
    accelerator_event,
    accelerator_identity,
    accelerator_request,
    accelerator_response,
)

#: Each word of a message is 32 bits wide, little-endian.
WORD = struct.Struct("<I")


def word(data: bytes | bytearray, offset: int) -> int:
    """The 32-bit word at `offset` of `data`."""
    (value,) = WORD.unpack_from(data, offset)
    return int(value)


def words(size: int, values: Mapping[int, int]) -> bytes:
    """`size` bytes: each word of `values` at its offset, and zeros."""
    data = bytearray(size)
    for offset, value in values.items():
        WORD.pack_into(data, offset, value)
    return bytes(data)


class HostBuffer(NamedTuple):
    """A buffer in the host's memory: where, and how many bytes."""

    address: int = 0
    length: int = 0


class Request(NamedTuple):
    """A request from the host (regs/accelerator_request.rdl)."""

    opcode: int
    #: The host's own number for it. The runtime's `Card` gives it one.
    id: int = 0
    handle: int = 0
    #: The buffer the card reads, and the one it writes.
    from_host: HostBuffer = HostBuffer()
    to_host: HostBuffer = HostBuffer()
    #: An `ASSIGN_ID`'s accelerator ID.
    accelerator_id: int = 0
    #: Which of its program's entries an `EXECUTE` runs.
    entry: int = 0

    def to_bytes(self) -> bytes:
        """The request as it goes in a slot of the ring."""
        return words(
            accelerator_request.SIZE,
            {
                accelerator_request.OPCODE: self.opcode,
                accelerator_request.ID: self.id,
                accelerator_request.HANDLE: self.handle,
                accelerator_request.ACCELERATOR_ID: self.accelerator_id,
                accelerator_request.FROM_HOST_LOW: (
                    self.from_host.address & 0xFFFF_FFFF
                ),
                accelerator_request.FROM_HOST_HIGH: self.from_host.address
                >> 32,
                accelerator_request.FROM_HOST_LENGTH: self.from_host.length,
                accelerator_request.ENTRY: self.entry,
                accelerator_request.TO_HOST_LOW: (
                    self.to_host.address & 0xFFFF_FFFF
                ),
                accelerator_request.TO_HOST_HIGH: self.to_host.address >> 32,
                accelerator_request.TO_HOST_LENGTH: self.to_host.length,
            },
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> Request:
        """A request from the bytes of its slot."""
        return cls(
            opcode=word(data, accelerator_request.OPCODE),
            id=word(data, accelerator_request.ID),
            handle=word(data, accelerator_request.HANDLE),
            accelerator_id=word(data, accelerator_request.ACCELERATOR_ID),
            entry=word(data, accelerator_request.ENTRY),
            from_host=HostBuffer(
                word(data, accelerator_request.FROM_HOST_LOW)
                | word(data, accelerator_request.FROM_HOST_HIGH) << 32,
                word(data, accelerator_request.FROM_HOST_LENGTH),
            ),
            to_host=HostBuffer(
                word(data, accelerator_request.TO_HOST_LOW)
                | word(data, accelerator_request.TO_HOST_HIGH) << 32,
                word(data, accelerator_request.TO_HOST_LENGTH),
            ),
        )


class Response(NamedTuple):
    """A response from the card (regs/accelerator_response.rdl)."""

    #: The ID of the request it answers.
    id: int
    #: How the request went: one of `accelerator_response.STATUS_*`.
    status: int
    #: A `LOAD`'s answer, or an `ACTIVATE`'s.
    handle: int = 0
    #: More about a failure.
    detail: int = 0
    #: Which engines an `ACTIVATE` set aside, a bit for each.
    engines: int = 0

    def to_bytes(self) -> bytes:
        """The response as it goes in a slot of the ring."""
        return words(
            accelerator_response.SIZE,
            {
                accelerator_response.ID: self.id,
                accelerator_response.STATUS: self.status,
                accelerator_response.HANDLE: self.handle,
                accelerator_response.DETAIL: self.detail,
                accelerator_response.ENGINES: self.engines,
            },
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> Response:
        """A response from the bytes of its slot."""
        return cls(
            id=word(data, accelerator_response.ID),
            status=word(data, accelerator_response.STATUS),
            handle=word(data, accelerator_response.HANDLE),
            detail=word(data, accelerator_response.DETAIL),
            engines=word(data, accelerator_response.ENGINES),
        )


class Event(NamedTuple):
    """A record of an error the card had (regs/accelerator_event.rdl)."""

    #: The error's number, counted from 1 since the card was powered on or
    #: reset. A gap between two records is errors with none.
    sequence: int
    #: Where it arose, and how bad it is: `accelerator_event.SOURCE_*` and
    #: `accelerator_event.SEVERITY_*`.
    source: int
    severity: int
    #: Where exactly, in the source's own terms.
    where: int = 0
    #: The channel whose work it hit, or None if it was nobody's, and the ID
    #: of the request there that failed by it, or 0.
    channel: int | None = None
    request: int = 0
    #: The number of the engine that the error arose in, or that the request
    #: was on, or None if it was neither.
    engine: int | None = None
    #: Of an engine's error, whether and how it crashed: one of
    #: `accelerator_event.ENGINE_CRASH_*`. And how many bytes of crash dump
    #: the card wrote for it, or 0.
    crash: int = accelerator_event.ENGINE_CRASH_NONE
    dump: int = 0
    #: Of a sensor's error, what it said, in thousandths of its unit, or None
    #: if it said nothing.
    reading: int | None = None

    def to_bytes(self) -> bytes:
        """The record as it goes in a slot of the event ring."""
        return words(
            accelerator_event.SIZE,
            {
                accelerator_event.SEQUENCE: self.sequence,
                accelerator_event.SOURCE: self.source,
                accelerator_event.SEVERITY: self.severity,
                accelerator_event.WHERE: self.where,
                accelerator_event.CHANNEL: (
                    0
                    if self.channel is None
                    else self.channel | accelerator_event.CHANNEL_HIT
                ),
                accelerator_event.REQUEST: self.request,
                accelerator_event.ENGINE: (
                    (self.engine or 0)
                    | self.crash << accelerator_event.ENGINE_CRASH_SHIFT
                ),
                **self._last_word(),
            },
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> Event:
        """A record from the bytes of its slot."""
        channel = word(data, accelerator_event.CHANNEL)
        source = word(data, accelerator_event.SOURCE)
        request = word(data, accelerator_event.REQUEST)
        engine = word(data, accelerator_event.ENGINE)
        is_an_engines = source == accelerator_event.SOURCE_ENGINE
        return cls(
            sequence=word(data, accelerator_event.SEQUENCE),
            source=source,
            severity=word(data, accelerator_event.SEVERITY),
            where=word(data, accelerator_event.WHERE),
            channel=(
                channel & accelerator_event.CHANNEL_NUMBER_MASK
                if channel & accelerator_event.CHANNEL_HIT
                else None
            ),
            request=request,
            engine=(
                engine & accelerator_event.ENGINE_NUMBER_MASK
                if is_an_engines or request
                else None
            ),
            crash=(
                (engine & accelerator_event.ENGINE_CRASH_MASK)
                >> accelerator_event.ENGINE_CRASH_SHIFT
                if is_an_engines
                else accelerator_event.ENGINE_CRASH_NONE
            ),
            dump=word(data, accelerator_event.DUMP) if is_an_engines else 0,
            reading=(
                _reading_of(word(data, accelerator_event.READING))
                if source == accelerator_event.SOURCE_SENSOR
                else None
            ),
        )

    def _last_word(self) -> dict[int, int]:
        """The last word: a sensor's reading, or else a dump's length."""
        if self.source != accelerator_event.SOURCE_SENSOR:
            return {accelerator_event.DUMP: self.dump}
        if self.reading is None:
            return {accelerator_event.READING: accelerator_event.READING_NONE}
        return {accelerator_event.READING: self.reading & 0xFFFF_FFFF}


def _reading_of(written: int) -> int | None:
    """A reading from its word in a record, which has a sign."""
    if written == accelerator_event.READING_NONE:
        return None
    return written - (1 << 32) if written >> 31 else written


class Identity(NamedTuple):
    """What the card says it is and has (regs/accelerator_identity.rdl)."""

    #: How many bytes of memory it has for programs, and how many are free.
    memory_size: int
    memory_free: int
    #: How many programs it holds, and the most it can.
    programs: int
    most_programs: int
    #: Which card it is: no other card on the host says the same.
    serial_number: int
    #: Which version of the host interface it speaks.
    interface_version: int
    #: Which firmware it runs, in 16 ASCII characters or fewer, and which
    #: version of it.
    firmware_name: str
    firmware_version: int
    #: Its accelerator ID on the scale-up link, once the host has given it
    #: one.
    accelerator_id: int | None = None
    #: Whether its scale-up link is up, and which of the switch's ports it
    #: is on while it is.
    link_up: bool = False
    switch_port: int = 0
    #: How many engines it has, and how many of them were idle when it
    #: looked. Both are 0 if its firmware is from before activations.
    engines: int = 0
    idle_engines: int = 0
    #: How many of them are not used any more, after a crash.
    retired_engines: int = 0

    def to_bytes(self) -> bytes:
        """The identity as the card writes it in the host's buffer."""
        identity = bytearray(
            words(
                accelerator_identity.SIZE,
                {
                    accelerator_identity.MEMORY_SIZE: self.memory_size,
                    accelerator_identity.MEMORY_FREE: self.memory_free,
                    accelerator_identity.PROGRAMS: self.programs,
                    accelerator_identity.MOST_PROGRAMS: self.most_programs,
                    accelerator_identity.SERIAL_NUMBER: self.serial_number,
                    accelerator_identity.INTERFACE_VERSION: (
                        self.interface_version
                    ),
                    accelerator_identity.FIRMWARE_VERSION: (
                        self.firmware_version
                    ),
                    accelerator_identity.ACCELERATOR_ID: (
                        0
                        if self.accelerator_id is None
                        else self.accelerator_id
                        | accelerator_identity.ACCELERATOR_ID_ASSIGNED
                    ),
                    accelerator_identity.LINK: (
                        accelerator_identity.LINK_UP if self.link_up else 0
                    ),
                    accelerator_identity.SWITCH_PORT: self.switch_port,
                    accelerator_identity.ENGINES: (
                        self.engines << accelerator_identity.ENGINES_COUNT_SHIFT
                        | self.idle_engines
                        << accelerator_identity.ENGINES_IDLE_SHIFT
                        | self.retired_engines
                        << accelerator_identity.ENGINES_RETIRED_SHIFT
                    ),
                },
            )
        )
        name = self.firmware_name.encode("ascii")
        at = accelerator_identity.FIRMWARE_NAME
        identity[at : at + len(name)] = name
        return bytes(identity)

    @classmethod
    def from_bytes(cls, data: bytes) -> Identity:
        """The identity from the bytes the card wrote."""
        at = accelerator_identity.FIRMWARE_NAME
        name = data[at : at + accelerator_identity.FIRMWARE_NAME_SIZE]
        accelerator_id = word(data, accelerator_identity.ACCELERATOR_ID)
        engines = word(data, accelerator_identity.ENGINES)
        return cls(
            memory_size=word(data, accelerator_identity.MEMORY_SIZE),
            memory_free=word(data, accelerator_identity.MEMORY_FREE),
            programs=word(data, accelerator_identity.PROGRAMS),
            most_programs=word(data, accelerator_identity.MOST_PROGRAMS),
            serial_number=word(data, accelerator_identity.SERIAL_NUMBER),
            interface_version=word(
                data, accelerator_identity.INTERFACE_VERSION
            ),
            firmware_name=name.rstrip(b"\0").decode("ascii"),
            firmware_version=word(data, accelerator_identity.FIRMWARE_VERSION),
            accelerator_id=(
                accelerator_id & accelerator_identity.ACCELERATOR_ID_ID_MASK
                if accelerator_id & accelerator_identity.ACCELERATOR_ID_ASSIGNED
                else None
            ),
            link_up=bool(
                word(data, accelerator_identity.LINK)
                & accelerator_identity.LINK_UP
            ),
            switch_port=word(data, accelerator_identity.SWITCH_PORT),
            engines=(engines & accelerator_identity.ENGINES_COUNT_MASK)
            >> accelerator_identity.ENGINES_COUNT_SHIFT,
            idle_engines=(engines & accelerator_identity.ENGINES_IDLE_MASK)
            >> accelerator_identity.ENGINES_IDLE_SHIFT,
            retired_engines=(
                engines & accelerator_identity.ENGINES_RETIRED_MASK
            )
            >> accelerator_identity.ENGINES_RETIRED_SHIFT,
        )
