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
"""

from __future__ import annotations

from collections.abc import Callable

from socpuppet import command_device
from socpuppet.accelerator_messages import word
from socpuppet.ops import Steps, read, read32, read64, wait_irq, write, write32
from socpuppet.regs import accelerator_frontend as frontend
from socpuppet.regs import boot_image_header as header
from socpuppet.regs import dma_engine

#: How a program gets a piece of its next image: steps that bring `length`
#: bytes from `offset` of it `to` an address of the card's, and return why
#: they could not, or `_HERE`.
type _Fetch = Callable[[int, int, int], Steps[int]]

#: What a fetch says of a piece that is in the card's memory: nothing yet.
_HERE = frontend.IMAGE_RESULT_NONE


#: Why a piece of an image is not here, in words for the boot log.
_WHY_NOT_HERE = {
    frontend.IMAGE_RESULT_CUT_SHORT: "cut short",
    frontend.IMAGE_RESULT_MISSING: "the host has no such image",
    frontend.IMAGE_RESULT_HOST_MEMORY: (
        "the host's memory could not be read where it said the image is"
    ),
}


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
            result, said = yield from self._take_an_image(
                self._piece_of_the_offer
            )
            # Before the result, so that a host that reads a refusal has
            # the line that explains it.
            yield from self._say(f"rom: loader: {said}\n")
            yield from self._set(frontend.LOADER_RESULT, result)

    def _loader(self) -> Steps[bool]:
        """What the loader does: ask the host for the firmware.

        Returns whether it is here, and whole.
        """
        yield from self._set(frontend.BOOT_STAGE, frontend.BOOT_STAGE_LOADER)
        yield from self._set(
            frontend.IMAGE_NUMBER, frontend.IMAGE_NUMBER_FIRMWARE
        )
        result, said = yield from self._take_an_image(self._piece_from_the_host)
        yield from self._say(f"loader: firmware: {said}\n")
        yield from self._set(frontend.IMAGE_RESULT, result)
        yield from self._ask(frontend.IMAGE_ASK_END)
        yield from self._ask(frontend.IMAGE_ASK_DONE)
        return result == frontend.IMAGE_RESULT_ACCEPTED

    def _take_an_image(self, fetch: _Fetch) -> Steps[tuple[int, str]]:
        """Bring an image in, header first, and check it.

        Returns what became of it, and that in words for the boot log. It
        is checked as the boot ROM in firmware/rom checks one, and the sum
        is of what is now in the card's memory. A result is out of one list
        of numbers, whichever of the two registers it goes in, so the ROM
        and the loader share these steps.
        """
        refused = yield from fetch(0, header.SIZE, self._scratch)
        if refused:
            return refused, _WHY_NOT_HERE[refused]
        head = yield read(self._scratch, header.SIZE)
        if word(head, header.MAGIC) != header.MAGIC_NUMBER:
            return frontend.IMAGE_RESULT_NOT_AN_IMAGE, "not a boot image"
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
        refused = yield from fetch(header.SIZE, length, to)
        if refused:
            return refused, f"{name}: {_WHY_NOT_HERE[refused]}"
        expected = word(head, header.CRC)
        found = _crc32((yield read(to, length)))
        if found != expected:
            return frontend.IMAGE_RESULT_BAD_CRC, (
                f"{name}: bad CRC: its header says {expected:#010x}, and its "
                f"bytes come to {found:#010x}"
            )
        return frontend.IMAGE_RESULT_ACCEPTED, (
            f"{name}: {length} bytes to {to:#x}"
        )

    def _piece_of_the_offer(
        self, offset: int, length: int, to: int
    ) -> Steps[int]:
        """The ROM's fetch: from where the host said the loader is."""
        if offset + length > (yield from self._get(frontend.LOADER_LENGTH)):
            return frontend.LOADER_RESULT_CUT_SHORT
        at = yield from read64(self._frontend + frontend.LOADER_ADDRESS_LOW)
        return (yield from self._copy_in(at + offset, length, to))

    def _piece_from_the_host(
        self, offset: int, length: int, to: int
    ) -> Steps[int]:
        """The loader's fetch: the host says where each piece is."""
        yield from self._set(frontend.IMAGE_OFFSET, offset)
        yield from self._set(frontend.IMAGE_LENGTH, length)
        answer = yield from self._ask(frontend.IMAGE_ASK_READ)
        if answer == frontend.IMAGE_ANSWER_NO_SUCH_IMAGE:
            return frontend.IMAGE_RESULT_MISSING
        if answer == frontend.IMAGE_ANSWER_NOT_IN_IMAGE:
            return frontend.IMAGE_RESULT_CUT_SHORT
        at = yield from read64(self._frontend + frontend.IMAGE_ADDRESS_LOW)
        return (yield from self._copy_in(at, length, to))

    def _ask(self, what: int) -> Steps[int]:
        """Ask the host for something, and return its answer."""
        yield from self._set(frontend.IMAGE_ASK, what)
        yield from self._wait_for(frontend.STATUS_IMAGE_ANSWERED)
        return (yield from self._get(frontend.IMAGE_ANSWER))

    def _copy_in(self, host_address: int, length: int, to: int) -> Steps[int]:
        """Copy from the host's memory: `_HERE`, or that it could not."""
        copied = yield from command_device.copy(
            self._dma,
            dma_engine.COMMAND_FROM_HOST,
            host_address=host_address,
            local_address=to,
            length=length,
        )
        return _HERE if copied else frontend.IMAGE_RESULT_HOST_MEMORY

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
