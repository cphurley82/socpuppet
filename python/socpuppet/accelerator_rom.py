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

from socpuppet import command_device
from socpuppet.accelerator_messages import word
from socpuppet.ops import Steps, read, read32, read64, wait_irq, write32
from socpuppet.regs import accelerator_frontend as frontend
from socpuppet.regs import boot_image_header as header
from socpuppet.regs import dma_engine


class RomAndLoader:
    """🎭 Stand-in for what a flashless card runs before its firmware.

    `frontend_at` and `dma_at` are where the two devices' register blocks
    are on the card's bus, and `scratch` where in the card's memory there
    is room for an image's header on its way through.
    """

    def __init__(self, *, frontend_at: int, dma_at: int, scratch: int) -> None:
        self._frontend = frontend_at
        self._dma = dma_at
        self._scratch = scratch

    def boot(self) -> Steps[None]:
        """Boot the card, up to where its firmware starts."""
        yield from self._set(
            frontend.INTERRUPT_ENABLE,
            frontend.INTERRUPT_ENABLE_LOADER_OFFERED
            | frontend.INTERRUPT_ENABLE_IMAGE_ANSWERED,
        )
        yield from self._rom()
        yield from self._loader()

    def _rom(self) -> Steps[None]:
        """What the ROM does: take the loader the host offers."""
        yield from self._set(frontend.BOOT_STAGE, frontend.BOOT_STAGE_ROM)
        yield from self._wait_for(frontend.STATUS_LOADER_OFFERED)
        at = yield from read64(self._frontend + frontend.LOADER_ADDRESS_LOW)
        yield from self._copy_in(at, header.SIZE, self._scratch)
        head = yield read(self._scratch, header.SIZE)
        yield from self._copy_in(
            at + header.SIZE,
            word(head, header.LENGTH),
            word(head, header.LOAD_ADDRESS_LOW),
        )
        yield from self._set(
            frontend.LOADER_RESULT, frontend.LOADER_RESULT_ACCEPTED
        )

    def _loader(self) -> Steps[None]:
        """What the loader does: ask the host for the firmware."""
        yield from self._set(frontend.BOOT_STAGE, frontend.BOOT_STAGE_LOADER)
        yield from self._set(
            frontend.IMAGE_NUMBER, frontend.IMAGE_NUMBER_FIRMWARE
        )
        yield from self._fetch(0, header.SIZE, self._scratch)
        head = yield read(self._scratch, header.SIZE)
        yield from self._fetch(
            header.SIZE,
            word(head, header.LENGTH),
            word(head, header.LOAD_ADDRESS_LOW),
        )
        yield from self._set(
            frontend.IMAGE_RESULT, frontend.IMAGE_RESULT_ACCEPTED
        )
        yield from self._ask(frontend.IMAGE_ASK_END)
        yield from self._ask(frontend.IMAGE_ASK_DONE)

    def _fetch(self, offset: int, length: int, to: int) -> Steps[None]:
        """Ask the host for a piece of the image, and copy it to `to`."""
        yield from self._set(frontend.IMAGE_OFFSET, offset)
        yield from self._set(frontend.IMAGE_LENGTH, length)
        yield from self._ask(frontend.IMAGE_ASK_READ)
        at = yield from read64(self._frontend + frontend.IMAGE_ADDRESS_LOW)
        yield from self._copy_in(at, length, to)

    def _ask(self, what: int) -> Steps[None]:
        """Ask the host for something, and wait for its answer."""
        yield from self._set(frontend.IMAGE_ASK, what)
        yield from self._wait_for(frontend.STATUS_IMAGE_ANSWERED)

    def _copy_in(self, host_address: int, length: int, to: int) -> Steps[None]:
        """Copy from the host's memory to `to` in the card's."""
        yield from command_device.copy(
            self._dma,
            dma_engine.COMMAND_FROM_HOST,
            host_address=host_address,
            local_address=to,
            length=length,
        )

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
