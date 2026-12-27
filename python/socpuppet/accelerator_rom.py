"""🎭 A stand-in for a flashless card's ROM and loader, played by a script.

A card with no flash (memory that keeps its contents with the power off)
starts in its ROM, a small program fixed when the chip was made. Its host
hands the ROM a loader, and the loader asks the host for the card's
firmware (docs/models/accelerator-frontend.md, "A boot from the host").
`RomAndLoader` is those two programs as a Python script, which 🎭 the
firmware's stand-in (`socpuppet.accelerator_firmware`) plays before its
own part.

⚠️ A script runs no instructions, so it runs neither image. It copies each
in and checks it as a ROM does, and then plays the program itself.

What a host sees of the two is what it sees of the real ones, which are in
firmware/accelerator_boot: the same results and the same sentences for them,
and the same pieces asked for (tests/python/bad_images.py).
"""

from __future__ import annotations

from collections.abc import Callable

from socpuppet import command_device
from socpuppet.accelerator_messages import word
from socpuppet.ops import Steps, read, read32, read64, wait_irq, write, write32
from socpuppet.regs import accelerator_frontend as frontend
from socpuppet.regs import boot_image_header as header
from socpuppet.regs import dma_engine

#: What became of an image, or of a piece of one: one of the results the
#: host is told, and the sentence for the boot log.
type _Outcome = tuple[int, str]

#: How a program gets some of its next image: steps that bring `length`
#: bytes from `offset` of it `to` an address of the card's, and return why
#: they could not, or `_HERE`.
type _Fetch = Callable[[int, int, int], Steps[_Outcome]]

#: What a fetch says of bytes that are in the card's memory: nothing yet.
_HERE: _Outcome = (frontend.IMAGE_RESULT_NONE, "")
_CUT_SHORT: _Outcome = (
    frontend.IMAGE_RESULT_CUT_SHORT,
    "the host has less of the image than there is",
)
#: The most the loader asks for at once, and where in the image each piece
#: ends, as firmware/accelerator_boot's does: a page, since the pages of a
#: host's file may be anywhere in its memory.
_PIECE = 4096


class RomAndLoader:
    """🎭 Stand-in for what a flashless card runs before its firmware.

    `frontend_at` and `dma_at` are where the two devices' register blocks
    are on the card's bus, and `memory` where the card's memory starts: how
    big it is, the frontend's straps say. `scratch` is where in it there is
    room for an image's header, or a line of the boot log, on its way
    through, and `images_from` where what an image may be loaded into
    starts.
    """

    def __init__(
        self,
        *,
        frontend_at: int,
        dma_at: int,
        memory: int,
        scratch: int,
        images_from: int,
    ) -> None:
        self._frontend = frontend_at
        self._dma = dma_at
        self._memory = memory
        self._scratch = scratch
        self._images_from = images_from

    def boot(self) -> Steps[bool]:
        """Boot the card, up to where its firmware starts.

        Returns whether there is a firmware to start: if the loader could
        not have it, the card does no more until it is reset.
        """
        yield from self._set(
            frontend.INTERRUPT_ENABLE,
            frontend.INTERRUPT_ENABLE_LOADER_OFFERED
            | frontend.INTERRUPT_ENABLE_IMAGE_ANSWERED,
        )
        yield from self._rom()
        return (yield from self._loader())

    def _rom(self) -> Steps[None]:
        """What the ROM does: take the loader the host offers.

        After a refusal it waits for another.
        """
        yield from self._set(frontend.BOOT_STAGE, frontend.BOOT_STAGE_ROM)
        result = frontend.LOADER_RESULT_NONE
        while result != frontend.LOADER_RESULT_ACCEPTED:
            yield from self._wait_for(frontend.STATUS_LOADER_OFFERED)
            result, said = yield from self._take_an_image(self._from_the_offer)
            # Before the result, so that a host that reads a refusal has
            # the line that explains it.
            yield from self._say(f"rom: {said}\n")
            yield from self._set(frontend.LOADER_RESULT, result)

    def _loader(self) -> Steps[bool]:
        """What the loader does: ask the host for the firmware.

        Returns whether it is here, and whole.
        """
        yield from self._set(frontend.BOOT_STAGE, frontend.BOOT_STAGE_LOADER)
        yield from self._set(
            frontend.IMAGE_NUMBER, frontend.IMAGE_NUMBER_FIRMWARE
        )
        result, said = yield from self._take_an_image(self._from_the_host)
        yield from self._say(f"loader: {said}\n")
        yield from self._set(frontend.IMAGE_RESULT, result)
        yield from self._ask(frontend.IMAGE_ASK_END)
        yield from self._ask(frontend.IMAGE_ASK_DONE)
        return result == frontend.IMAGE_RESULT_ACCEPTED

    def _take_an_image(self, fetch: _Fetch) -> Steps[_Outcome]:
        """Bring an image in, header first, and check it.

        Returns what became of it, and that in words for the boot log. It
        is checked as the real ROM and loader check one, and the sum is of
        what is now in the card's memory. A result is out of one list
        of numbers, whichever of the two registers it goes in, so the ROM
        and the loader share these steps.
        """
        fetched = yield from fetch(0, header.SIZE, self._scratch)
        if fetched != _HERE:
            return fetched
        head = yield read(self._scratch, header.SIZE)
        if word(head, header.MAGIC) != header.MAGIC_NUMBER:
            return frontend.IMAGE_RESULT_NOT_AN_IMAGE, (
                "what the host has is not an image"
            )
        name = _name_in(head)
        # The card's CPU, which the script stands in for, is a 32-bit one.
        xlen = word(head, header.XLEN)
        if xlen != header.XLEN_RV32:
            return frontend.IMAGE_RESULT_WRONG_WIDTH, (
                f"{name} is a {xlen}-bit image, and this is a 32-bit CPU"
            )
        length = word(head, header.LENGTH)
        to = word(head, header.LOAD_ADDRESS_LOW)
        end = self._memory + (yield from self._get(frontend.MEMORY_SIZE))
        if to < self._images_from or to + length > end:
            return frontend.IMAGE_RESULT_TOO_BIG, (
                f"{name}: no room for {length} bytes at {to:#x}"
            )
        fetched = yield from fetch(header.SIZE, length, to)
        if fetched != _HERE:
            return fetched
        expected = word(head, header.CRC)
        found = _crc32((yield read(to, length)))
        if found != expected:
            return frontend.IMAGE_RESULT_BAD_CRC, (
                f"{name}: bad CRC: its header says {expected:#010x}, and its "
                f"bytes come to {found:#010x}"
            )
        return frontend.IMAGE_RESULT_ACCEPTED, (
            f"{name}: {length} bytes to {to:#x}, jumping to "
            f"{word(head, header.ENTRY_LOW):#x}"
        )

    def _from_the_offer(
        self, offset: int, length: int, to: int
    ) -> Steps[_Outcome]:
        """The ROM's fetch: from where the host said the loader is."""
        if offset + length > (yield from self._get(frontend.LOADER_LENGTH)):
            return _CUT_SHORT
        at = yield from read64(self._frontend + frontend.LOADER_ADDRESS_LOW)
        return (yield from self._copy_in(at + offset, length, to))

    def _from_the_host(
        self, offset: int, length: int, to: int
    ) -> Steps[_Outcome]:
        """The loader's fetch: a piece at a time, each asked for."""
        end = offset + length
        while offset < end:
            piece = min(end - offset, _PIECE - offset % _PIECE)
            fetched = yield from self._piece_from_the_host(offset, piece, to)
            if fetched != _HERE:
                return fetched
            offset += piece
            to += piece
        return _HERE

    def _piece_from_the_host(
        self, offset: int, length: int, to: int
    ) -> Steps[_Outcome]:
        """Ask the host for one piece, which it says the place of."""
        yield from self._set(frontend.IMAGE_OFFSET, offset)
        yield from self._set(frontend.IMAGE_LENGTH, length)
        answer = yield from self._ask(frontend.IMAGE_ASK_READ)
        if answer == frontend.IMAGE_ANSWER_NO_SUCH_IMAGE:
            number = yield from self._get(frontend.IMAGE_NUMBER)
            return (
                frontend.IMAGE_RESULT_MISSING,
                f"the host has no image {number}",
            )
        if answer == frontend.IMAGE_ANSWER_NOT_IN_IMAGE:
            return _CUT_SHORT
        at = yield from read64(self._frontend + frontend.IMAGE_ADDRESS_LOW)
        return (yield from self._copy_in(at, length, to))

    def _ask(self, what: int) -> Steps[int]:
        """Ask the host for something, and return its answer."""
        yield from self._set(frontend.IMAGE_ASK, what)
        yield from self._wait_for(frontend.STATUS_IMAGE_ANSWERED)
        return (yield from self._get(frontend.IMAGE_ANSWER))

    def _copy_in(
        self, host_address: int, length: int, to: int
    ) -> Steps[_Outcome]:
        """Copy from the host's memory: `_HERE`, or that it could not."""
        copied = yield from command_device.copy(
            self._dma,
            dma_engine.COMMAND_FROM_HOST,
            host_address=host_address,
            local_address=to,
            length=length,
        )
        if copied:
            return _HERE
        # In two halves, as the card's 32-bit CPU says an address of the
        # host's, which has 64 bits.
        high, low = host_address >> 32, host_address & 0xFFFF_FFFF
        return frontend.IMAGE_RESULT_HOST_MEMORY, (
            f"the host's memory could not be read at {high:#x}_{low:08x}"
        )

    def _say(self, text: str) -> Steps[None]:
        """Put `text` at the end of the boot log, as much as has room."""
        length = yield from self._get(frontend.BOOT_LOG_LENGTH)
        room = (yield from self._get(frontend.BOOT_LOG_SIZE)) - length
        said = text.encode()[: max(room, 0)]
        if not said:
            return
        yield write(self._scratch, said)
        at = yield from read64(self._frontend + frontend.BOOT_LOG_ADDRESS_LOW)
        yield from command_device.copy(
            self._dma,
            dma_engine.COMMAND_TO_HOST,
            host_address=at + length,
            local_address=self._scratch,
            length=len(said),
        )
        yield from self._set(frontend.BOOT_LOG_LENGTH, length + len(said))

    def _wait_for(self, bit: int) -> Steps[None]:
        """Wait for the host to do what `bit` of STATUS says it has."""
        while not (yield from self._get(frontend.STATUS)) & bit:
            yield wait_irq()
        yield from self._set(frontend.STATUS, bit)

    def _get(self, register: int) -> Steps[int]:
        value: int = yield read32(self._frontend + register)
        return value

    def _set(self, register: int, value: int) -> Steps[None]:
        yield write32(self._frontend + register, value)


def _name_in(head: bytes) -> str:
    """What an image's header says the image is called."""
    name = head[header.NAME : header.NAME + header.NAME_SIZE]
    return name.rstrip(b"\0").decode(errors="replace")


def _crc32(data: bytes) -> int:
    """The sum of `data` that an image's header has."""
    # ⚠️ Imported here: a QEMU guest's Python imports the cards' boards, and
    # this module with them, for the cards' IDs, and has no zlib.
    import zlib

    return zlib.crc32(data)
