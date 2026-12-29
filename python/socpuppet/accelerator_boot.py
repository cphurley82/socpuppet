"""🧵 The host's side of a boot: a card with no flash gets its programs.

Such a card starts in its ROM and has nothing else to run. Its host offers
the ROM a **loader**, a small program, and the loader asks the host for the
card's **firmware**, an image by its number, a piece at a time
(docs/models/accelerator-frontend.md, "A boot from the host"). `CardImages`
is what the host has for the card, and `CardBoot` the steps that see the
card through, which the runtime's driver takes before it enables the card
(`socpuppet.accelerator_host.PcieCardDriver`).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from socpuppet.accelerator_messages import HostBuffer
from socpuppet.errors import CardBootError, CardBootRefused, CardBootStalled
from socpuppet.ops import Steps, read, read32, write, write32, write64
from socpuppet.regs import accelerator_rings as rings
from socpuppet.time import ms, s

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from socpuppet.accelerator_host import InterruptWait

#: How long the host waits for the card's interrupt before it looks at the
#: card again, as the runtime does for a run (`LOOK_AGAIN`).
_LOOK_AGAIN = ms(10)
#: How long a card may say nothing before the host gives it up. The longest
#: it is busy for is the sum of an image's bytes, which takes a small CPU a
#: part of a second. ⚠️ For a host outside the simulation it is time on the
#: wall, in which the card's CPU does less.
_PATIENCE = s(5)
#: How much room the host gives a card for its boot log: a line for each
#: image is a hundred bytes or so.
_LOG_SIZE = 4096
#: What interrupts the host during a boot: everything a boot has.
_NEWS = (
    rings.BOOT_INTERRUPT_ENABLE_STAGE
    | rings.BOOT_INTERRUPT_ENABLE_LOADER_RESULT
    | rings.BOOT_INTERRUPT_ENABLE_IMAGE_ASK
    | rings.BOOT_INTERRUPT_ENABLE_LOG
)


#: What a host's files of the images are called (`images_in`).
LOADER_FILE = "accelerator_loader.img"
FIRMWARE_FILE = "accelerator_firmware.img"


class CardImages(NamedTuple):
    """🧵 What a host has for a card that boots from it.

    Each is a boot image, as `socpuppet.boot_image.wrap` makes one of an
    ELF file. 🎓 On a real host they are files, which the card's driver
    reads at every boot.
    """

    #: What the card's ROM is offered.
    loader: bytes
    #: What the loader asks for as image 1. None for a host that has none,
    #: which says so when it is asked.
    firmware: bytes | None

    def numbered(self, number: int) -> bytes | None:
        """The image a loader asks for as `number`, or None if none is."""
        return {rings.IMAGE_NUMBER_FIRMWARE: self.firmware}.get(number)

    def write_to(self, directory: str | os.PathLike[str]) -> None:
        """Write each to its file in `directory`, for `images_in` to read.

        ⚠️ Raises ValueError if there is no firmware, since a file of an
        earlier one's would be read in its place.
        """
        if self.firmware is None:
            raise ValueError(
                "These images have no firmware, and `images_in` reads both "
                "files. Give CardImages a firmware as well as a loader."
            )
        Path(directory, LOADER_FILE).write_bytes(self.loader)
        Path(directory, FIRMWARE_FILE).write_bytes(self.firmware)


def images_in(directory: str | os.PathLike[str]) -> Callable[[], CardImages]:
    """🧵 A host's images as files in `directory`, read at each boot.

    They are called what the card's Linux driver calls its own, and it reads
    them from /lib/firmware/socpuppet. Give the function this returns as a
    card's `images`. ⚠️ It raises FileNotFoundError, naming the file, if one is
    not there, and a card booted then is a boot that failed
    (`sp.CardBootError`).
    """

    def read_them() -> CardImages:
        return CardImages(
            loader=Path(directory, LOADER_FILE).read_bytes(),
            firmware=Path(directory, FIRMWARE_FILE).read_bytes(),
        )

    return read_them


#: What a host gives its card's driver to boot the card with: the images, or
#: a function that has them, which is asked at every boot. 🎓 A real host's
#: are files, so what a card boots from is what is in them by then.
type ImageSource = CardImages | Callable[[], CardImages]


class CardBoot:
    """🧵 One boot of a card, from its host: `run` is the steps.

    `registers` is where the card's BAR0 is. `allocate` and `free` hand out
    the host's memory the card can reach, for the images and the log while
    the card boots, as a `CardDriver`'s do. `interrupt` is steps that wait
    for the card's interrupt.
    """

    def __init__(
        self,
        images: CardImages,
        *,
        registers: int,
        allocate: Callable[[int], HostBuffer],
        free: Callable[[HostBuffer], None],
        interrupt: InterruptWait,
    ) -> None:
        self._images = images
        self._registers = registers
        self._allocate = allocate
        self._free = free
        self._interrupt = interrupt
        #: What the card may be reading, one piece of an image at a time.
        self._lent: HostBuffer | None = None
        #: Where the card is to write its boot log, if there was room.
        self._log_room: HostBuffer | None = None
        self._log = ""
        #: Whether the card's ROM has been offered the loader.
        self._offered = False

    def run(self) -> Steps[str]:
        """Boot the card, from its reset until its firmware runs.

        Returns its boot log: what its ROM and its loader said. Raises
        CardBootRefused if the card refused an image, CardBootStalled if it
        said nothing for too long, and CardBootError if it started again.
        """
        # Whatever a host before this one left the card in the middle of,
        # it starts from its ROM.
        yield from self._reset()
        try:
            yield from self._make_room_for_the_log()
            yield from self._set(rings.BOOT_INTERRUPT_ENABLE, _NEWS)
            yield from self._see_the_card_through()
            # The card is told the log's room is gone before it is: a ROM
            # that started again by itself would write there.
            yield from self._set(rings.BOOT_LOG_SIZE, 0)
        except Exception:
            # 🎓 A driver that gives up on a device stops it before it takes
            # back the memory the device was told of.
            yield from self._reset()
            raise
        finally:
            self._take_everything_back()
        # From here a stage is news only if the card's CPU has started again
        # by itself.
        yield from self._set(
            rings.BOOT_INTERRUPT_ENABLE, rings.BOOT_INTERRUPT_ENABLE_STAGE
        )
        return self._log

    def _reset(self) -> Steps[None]:
        yield from self._set(rings.RESET, rings.RESET_CARD)

    def _see_the_card_through(self) -> Steps[None]:
        """See to each thing the card does, until its firmware runs."""
        stage = rings.BOOT_STAGE_STARTING
        while stage != rings.BOOT_STAGE_FIRMWARE:
            happened = yield from self._news()
            # The log first: a refusal's sentence is in it by now.
            if happened & rings.BOOT_STATUS_LOG:
                yield from self._read_the_log()
            if happened & rings.BOOT_STATUS_LOADER_RESULT:
                self._check(
                    "loader", (yield from self._get(rings.LOADER_RESULT))
                )
            if happened & rings.BOOT_STATUS_IMAGE_ASK:
                yield from self._answer((yield from self._get(rings.IMAGE_ASK)))
            # The stage is looked at only when the card has said it is at
            # another, so that none is left to be acknowledged at the end:
            # it would hold the vector high, and no response would be heard.
            if happened & rings.BOOT_STATUS_STAGE:
                stage = yield from self._get(rings.BOOT_STAGE)
                if stage == rings.BOOT_STAGE_ROM:
                    self._check_it_has_not_started_again()
                    yield from self._offer_the_loader()

    def _check_it_has_not_started_again(self) -> None:
        """Raise CardBootError if the card's ROM has been offered a loader."""
        if self._offered:
            raise CardBootError(
                "The accelerator card started again from its ROM in the "
                "middle of its boot: someone else reset it, or its CPU "
                "started again by itself. Bring the card up again.",
                boot_log=self._log,
            )

    def _check(self, image: str, result: int) -> None:
        """Raise CardBootRefused unless the card accepted `image`.

        A loader's result is out of the same list of numbers as an image's.
        """
        if result == rings.IMAGE_RESULT_ACCEPTED:
            return
        raise CardBootRefused(
            f"The accelerator card refused the {image} its host gave it: "
            f"{name_of(result, 'IMAGE_RESULT_')}. What each reason means is "
            "in docs/models/accelerator-frontend.md. Mend the image, and "
            "bring the card up again.",
            image=image,
            reason=result,
            boot_log=self._log,
        )

    def _make_room_for_the_log(self) -> Steps[None]:
        """Say where the card's boot log is to go.

        🎓 A log is worth having and not worth failing for: with no room for
        it the card is told nothing, and boots without one.
        """
        try:
            self._log_room = self._allocate(_LOG_SIZE)
        except MemoryError:
            return
        yield from write64(
            self._registers + rings.BOOT_LOG_ADDRESS_LOW,
            self._log_room.address,
        )
        yield from self._set(rings.BOOT_LOG_SIZE, _LOG_SIZE)

    def _read_the_log(self) -> Steps[None]:
        # All of it again, from the start: it only grows.
        length = yield from self._get(rings.BOOT_LOG_LENGTH)
        if self._log_room is not None:
            text: bytes = yield read(
                self._log_room.address, min(length, _LOG_SIZE)
            )
            self._log = text.decode(errors="replace")

    def _news(self) -> Steps[int]:
        """Wait until the card has done something, and acknowledge it.

        Raises CardBootStalled if it does nothing for too long.
        """
        silent = 0
        while not (happened := (yield from self._get(rings.BOOT_STATUS))):
            if silent >= _PATIENCE:
                yield from self._give_up()
            # Another device's interrupt may end a wait early: only a whole
            # one is counted.
            if not (yield from self._interrupt(timeout=_LOOK_AGAIN)):
                silent += _LOOK_AGAIN
        # First, and then what it is about: the card goes on meanwhile.
        yield from self._set(rings.BOOT_STATUS, happened)
        return happened

    def _give_up(self) -> Steps[None]:
        """Raise CardBootStalled, naming the stage the card is at."""
        stage = yield from self._get(rings.BOOT_STAGE)
        raise CardBootStalled(
            f"The accelerator card has said nothing for {_PATIENCE // s(1)} s "
            f"in the middle of its boot, at the stage "
            f"{name_of(stage, 'BOOT_STAGE_')}. Is that stage's program "
            "there, and running?",
            stage=stage,
            boot_log=self._log,
        )

    def _offer_the_loader(self) -> Steps[None]:
        self._offered = True
        yield from self._lend(self._images.loader, rings.LOADER_ADDRESS_LOW)
        yield from self._set(rings.LOADER_LENGTH, len(self._images.loader))

    def _answer(self, ask: int) -> Steps[None]:
        """Answer what the card's loader asked."""
        if ask == rings.IMAGE_ASK_READ:
            answer = yield from self._find_the_piece()
            yield from self._set(rings.IMAGE_ANSWER, answer)
            return
        # Read before the answer, after which the loader may ask about
        # another image.
        number = yield from self._get(rings.IMAGE_NUMBER)
        result = yield from self._get(rings.IMAGE_RESULT)
        yield from self._set(rings.IMAGE_ANSWER, rings.IMAGE_ANSWER_OK)
        if ask == rings.IMAGE_ASK_END:
            self._check(name_of(number, "IMAGE_NUMBER_").lower(), result)

    def _find_the_piece(self) -> Steps[int]:
        """Lend the card the piece of an image it asks for.

        Returns the answer: that the piece is there, or why it is not.
        """
        image = self._images.numbered(
            (yield from self._get(rings.IMAGE_NUMBER))
        )
        if image is None:
            return rings.IMAGE_ANSWER_NO_SUCH_IMAGE
        offset = yield from self._get(rings.IMAGE_OFFSET)
        length = yield from self._get(rings.IMAGE_LENGTH)
        if offset + length > len(image):
            return rings.IMAGE_ANSWER_NOT_IN_IMAGE
        yield from self._lend(
            image[offset : offset + length], rings.IMAGE_ADDRESS_LOW
        )
        return rings.IMAGE_ANSWER_OK

    def _lend(self, data: bytes, address_registers: int) -> Steps[None]:
        """Put `data` where the card can read it, and say where that is.

        The card is done with what it was lent before: it asks for one
        thing at a time.
        """
        self._take_back()
        self._lent = self._allocate(len(data))
        yield write(self._lent.address, data)
        yield from write64(
            self._registers + address_registers, self._lent.address
        )

    def _take_back(self) -> None:
        if self._lent is not None:
            self._free(self._lent)
            self._lent = None

    def _take_everything_back(self) -> None:
        self._take_back()
        if self._log_room is not None:
            self._free(self._log_room)
            self._log_room = None

    def _get(self, register: int) -> Steps[int]:
        value: int = yield read32(self._registers + register)
        return value

    def _set(self, register: int, value: int) -> Steps[None]:
        yield write32(self._registers + register, value)


def name_of(value: int, prefix: str, *, among: ModuleType = rings) -> str:
    """What the card's register map calls `value`, among names with `prefix`.

    `name_of(4, "IMAGE_RESULT_")` is "BAD_CRC". `among` is the map's module,
    the host's registers' unless told.
    """
    for name, number in vars(among).items():
        if name.startswith(prefix) and number == value:
            return name.removeprefix(prefix)
    return f"{value}, which the register map has no name for"
