"""A card with no flash and the host that boots it, 🎭 a script on each side.

    host ─▶ host_bus ─┬─▶ ram                 card ─▶ bus ─┬─▶ frontend.cpu
     ▲        ▲       └─▶ frontend.bar0         ▲      ▲   ├─▶ dma.cpu
     │        └── dma.host        frontend.cpu_irq     │   └─▶ memory
     └─────────── frontend.irq0                 dma.local

There is no PCIe between them: the card's registers are on the host's bus.
`HostThatBootsTheCard` stands in for a host's driver, and `FlashlessCard`
for the card's ROM, its loader and the start of its firmware. What passes
between them is the frontend's boot registers, and the bytes the DMA engine
copies, and nothing else (docs/models/accelerator-frontend.md).
"""

import zlib
from typing import NamedTuple

import socpuppet as sp
from socpuppet import command_device
from socpuppet.accelerator_messages import word
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_rings,
    boot_image_header,
    dma_engine,
)

# ---- The host's address map. Its memory is above 4 GiB, so that an
# address is lost if either half of it is.
REGISTERS = 0x1000_0000
RAM_BASE = 0x1_8000_0000
RAM_SIZE = 0x4_0000
LOG_AT = RAM_BASE
LOG_SIZE = 0x1000
LOADER_AT = RAM_BASE + 0x1_0000
FIRMWARE_AT = RAM_BASE + 0x2_0000
#: Where the host has no memory at all.
NOWHERE = RAM_BASE + RAM_SIZE

# ---- The card's.
FRONTEND = 0x1001_0000
DMA = 0x1002_0000
PORT = 0x1004_0000
MEMORY_BASE = 0x4000_0000
MEMORY_SIZE = 0x1_0000
#: Where the ROM and the loader look at a header, and put what they say on
#: its way to the host; and where the images go.
SCRATCH = MEMORY_BASE
LOADER_RUNS_AT = MEMORY_BASE + 0x1000
FIRMWARE_RUNS_AT = MEMORY_BASE + 0x4000

FIRMWARE = accelerator_rings.IMAGE_NUMBER_FIRMWARE


class Offer(NamedTuple):
    """A loader as a host offers it: its bytes, and where it says they are."""

    image: bytes
    said_to_be_at: int = LOADER_AT


class Ask(NamedTuple):
    """What a card's loader asked its host: of no image, if it was done."""

    what: int
    image: int | None = None
    offset: int = 0
    length: int = 0


class HostThatBootsTheCard:
    """🎭 A host's side of a boot, which keeps what the card told it.

    It offers each of `offers` in turn, the next when one is refused, until
    there are no more. It has the `images` a loader may ask for, by number,
    which it says are at `images_said_to_be_at`, and room for `log_size`
    bytes of the card's boot log.
    """

    def __init__(
        self,
        *,
        offers,
        images,
        log_size=LOG_SIZE,
        images_said_to_be_at=FIRMWARE_AT,
    ):
        self._offers = list(offers)
        self._images = images
        self._log_size = log_size
        self._images_said_to_be_at = images_said_to_be_at
        self.stages = []
        self.loader_results = []
        self.asks = []
        #: What the card said became of each image, by number.
        self.image_results = {}
        self.log = ""

    def boot(self):
        """Steps that boot the card: until its firmware runs, or is refused."""
        yield from self.make_ready()
        while not self._loader_is_done() or self._firmware_is_to_run():
            yield from self.see_to(self._answer)

    def see_the_loader_through(self):
        """Steps that boot the card until its loader has no more to ask."""
        yield from self.make_ready()
        while not self._loader_is_done():
            yield from self.see_to(self._answer)

    def make_ready(self):
        """Give the card room for its log, and have it interrupt."""
        self.log = ""
        yield from self._set_pair("BOOT_LOG_ADDRESS", LOG_AT)
        yield from self._set("BOOT_LOG_SIZE", self._log_size)
        yield from self._set(
            "BOOT_INTERRUPT_ENABLE",
            accelerator_rings.BOOT_INTERRUPT_ENABLE_STAGE
            | accelerator_rings.BOOT_INTERRUPT_ENABLE_LOADER_RESULT
            | accelerator_rings.BOOT_INTERRUPT_ENABLE_IMAGE_ASK
            | accelerator_rings.BOOT_INTERRUPT_ENABLE_LOG,
        )

    def see_to(self, answer):
        """Wait for the card, and see to what it has done.

        `answer(ask)` is steps that answer its loader.
        """
        yield sp.wait_irq()
        happened = yield from self.get("BOOT_STATUS")
        # Before anything is answered: the card may do the next thing at
        # once.
        yield from self._set("BOOT_STATUS", happened)
        if happened & accelerator_rings.BOOT_STATUS_LOG:
            yield from self._read_more_of_the_log()
        if happened & accelerator_rings.BOOT_STATUS_LOADER_RESULT:
            result = yield from self.get("LOADER_RESULT")
            self.loader_results.append(result)
            if result != accelerator_rings.LOADER_RESULT_ACCEPTED:
                yield from self._offer_the_next()
        if happened & accelerator_rings.BOOT_STATUS_STAGE:
            stage = yield from self.get("BOOT_STAGE")
            self.stages.append(stage)
            if stage == accelerator_rings.BOOT_STAGE_ROM:
                yield from self._offer_the_next()
        if happened & accelerator_rings.BOOT_STATUS_IMAGE_ASK:
            ask = yield from self._what_is_asked()
            self.asks.append(ask)
            yield from answer(ask)

    def reset_the_card(self):
        """Reset the card, which goes back to its ROM."""
        yield from self._set("RESET", accelerator_rings.RESET_CARD)

    def enable(self):
        """Enable the card, and wait for its firmware to be ready."""
        yield from self._set("CONTROL", accelerator_rings.CONTROL_ENABLE)
        while not (yield from self.get("STATUS")):
            # Any time at all lets the card's script have its turn.
            yield sp.wait(sp.ns(1))

    def get(self, register):
        """The value of one of the host's registers, by its name."""
        return (
            yield sp.read32(REGISTERS + getattr(accelerator_rings, register))
        )

    def _loader_is_done(self):
        return self.asks and self.asks[-1].what == (
            accelerator_rings.IMAGE_ASK_DONE
        )

    def _firmware_is_to_run(self):
        return (
            self.image_results[FIRMWARE]
            == accelerator_rings.IMAGE_RESULT_ACCEPTED
            and self.stages[-1] != accelerator_rings.BOOT_STAGE_FIRMWARE
        )

    def _offer_the_next(self):
        if not self._offers:
            return
        image, said_to_be_at = self._offers.pop(0)
        yield sp.write(LOADER_AT, image)
        yield from self._set_pair("LOADER_ADDRESS", said_to_be_at)
        yield from self._set("LOADER_LENGTH", len(image))

    def _what_is_asked(self):
        what = yield from self.get("IMAGE_ASK")
        if what == accelerator_rings.IMAGE_ASK_DONE:
            return Ask(what)
        number = yield from self.get("IMAGE_NUMBER")
        if what == accelerator_rings.IMAGE_ASK_END:
            return Ask(what, number)
        offset = yield from self.get("IMAGE_OFFSET")
        length = yield from self.get("IMAGE_LENGTH")
        return Ask(what, number, offset, length)

    def _answer(self, ask):
        answer = accelerator_rings.IMAGE_ANSWER_OK
        if ask.what == accelerator_rings.IMAGE_ASK_END:
            self.image_results[ask.image] = yield from self.get("IMAGE_RESULT")
        elif ask.what == accelerator_rings.IMAGE_ASK_READ:
            image = self._images.get(ask.image)
            if image is None:
                answer = accelerator_rings.IMAGE_ANSWER_NO_SUCH_IMAGE
            elif ask.offset + ask.length > len(image):
                answer = accelerator_rings.IMAGE_ANSWER_NOT_IN_IMAGE
            else:
                yield sp.write(FIRMWARE_AT, image)
                yield from self._set_pair(
                    "IMAGE_ADDRESS", self._images_said_to_be_at + ask.offset
                )
        yield from self._set("IMAGE_ANSWER", answer)

    def _read_more_of_the_log(self):
        # All of it again, from the start: it only grows.
        length = yield from self.get("BOOT_LOG_LENGTH")
        self.log = (yield sp.read(LOG_AT, length)).decode()

    def _set(self, register, value):
        yield sp.write32(
            REGISTERS + getattr(accelerator_rings, register), value
        )

    def _set_pair(self, registers, value):
        yield from self._set(f"{registers}_LOW", value & 0xFFFF_FFFF)
        yield from self._set(f"{registers}_HIGH", value >> 32)


class FlashlessCard:
    """🎭 What runs on the card: its ROM, its loader, and then its firmware.

    An image's result is one list of numbers, whichever register it goes
    in, so the ROM and the loader check one with the same steps.
    """

    def __init__(self):
        #: What its ROM and its loader have put in the boot log.
        self.said = ""

    def script(self):
        """What the card's CPU does from power-on, and after each reset."""
        yield from self._rom()
        if (yield from self._loader()):
            yield from self._firmware()

    def _rom(self):
        yield from self._set(
            "INTERRUPT_ENABLE",
            accelerator_frontend.INTERRUPT_ENABLE_LOADER_OFFERED
            | accelerator_frontend.INTERRUPT_ENABLE_IMAGE_ANSWERED
            | accelerator_frontend.INTERRUPT_ENABLE_ENABLED,
        )
        yield from self._set("BOOT_STAGE", accelerator_frontend.BOOT_STAGE_ROM)
        result = accelerator_frontend.LOADER_RESULT_NONE
        while result != accelerator_frontend.LOADER_RESULT_ACCEPTED:
            yield from self._wait_for(
                accelerator_frontend.STATUS_LOADER_OFFERED
            )
            result = yield from self._take_an_image(self._piece_of_the_loader)
            yield from self._say(f"rom: loader: {result}\n")
            yield from self._set("LOADER_RESULT", result)

    def _loader(self):
        """Ask for the firmware, and return whether it is here."""
        yield from self._set(
            "BOOT_STAGE", accelerator_frontend.BOOT_STAGE_LOADER
        )
        yield from self._set("IMAGE_NUMBER", FIRMWARE)
        result = yield from self._take_an_image(self._piece_of_the_firmware)
        yield from self._say(f"loader: image {FIRMWARE}: {result}\n")
        yield from self._set("IMAGE_RESULT", result)
        yield from self._ask(accelerator_frontend.IMAGE_ASK_END)
        yield from self._ask(accelerator_frontend.IMAGE_ASK_DONE)
        return result == accelerator_frontend.IMAGE_RESULT_ACCEPTED

    def _firmware(self):
        yield from self._set(
            "BOOT_STAGE", accelerator_frontend.BOOT_STAGE_FIRMWARE
        )
        yield from self._wait_for(accelerator_frontend.STATUS_ENABLED)
        yield from self._set("CONTROL", accelerator_frontend.CONTROL_READY)

    def _take_an_image(self, fetch):
        """Bring an image in, header first, and return what became of it.

        `fetch(offset, length, to)` is steps that bring a piece of it to
        `to` in the card's memory, and return why they could not.
        """
        refused = yield from fetch(0, boot_image_header.SIZE, SCRATCH)
        if refused:
            return refused
        header = yield sp.read(SCRATCH, boot_image_header.SIZE)
        if word(header, boot_image_header.MAGIC) != (
            boot_image_header.MAGIC_NUMBER
        ):
            return accelerator_frontend.IMAGE_RESULT_NOT_AN_IMAGE
        if word(header, boot_image_header.XLEN) != boot_image_header.XLEN_RV32:
            return accelerator_frontend.IMAGE_RESULT_WRONG_WIDTH
        length = word(header, boot_image_header.LENGTH)
        to = word(header, boot_image_header.LOAD_ADDRESS_LOW)
        if to + length > MEMORY_BASE + MEMORY_SIZE:
            return accelerator_frontend.IMAGE_RESULT_TOO_BIG
        refused = yield from fetch(boot_image_header.SIZE, length, to)
        if refused:
            return refused
        if zlib.crc32((yield sp.read(to, length))) != word(
            header, boot_image_header.CRC
        ):
            return accelerator_frontend.IMAGE_RESULT_BAD_CRC
        return accelerator_frontend.IMAGE_RESULT_ACCEPTED

    def _piece_of_the_loader(self, offset, length, to):
        if offset + length > (yield from self._get("LOADER_LENGTH")):
            return accelerator_frontend.LOADER_RESULT_CUT_SHORT
        at = yield from self._get_pair("LOADER_ADDRESS")
        return (yield from self._copy_in(at + offset, length, to))

    def _piece_of_the_firmware(self, offset, length, to):
        yield from self._set("IMAGE_OFFSET", offset)
        yield from self._set("IMAGE_LENGTH", length)
        answer = yield from self._ask(accelerator_frontend.IMAGE_ASK_READ)
        if answer == accelerator_frontend.IMAGE_ANSWER_NO_SUCH_IMAGE:
            return accelerator_frontend.IMAGE_RESULT_MISSING
        if answer == accelerator_frontend.IMAGE_ANSWER_NOT_IN_IMAGE:
            return accelerator_frontend.IMAGE_RESULT_CUT_SHORT
        at = yield from self._get_pair("IMAGE_ADDRESS")
        return (yield from self._copy_in(at, length, to))

    def _ask(self, what):
        """Ask the host for something, and return its answer."""
        yield from self._set("IMAGE_ASK", what)
        yield from self._wait_for(accelerator_frontend.STATUS_IMAGE_ANSWERED)
        return (yield from self._get("IMAGE_ANSWER"))

    def _say(self, text):
        """Put `text` at the end of the boot log, if there is room for it."""
        said = text.encode()
        length = yield from self._get("BOOT_LOG_LENGTH")
        if length + len(said) > (yield from self._get("BOOT_LOG_SIZE")):
            return
        yield sp.write(SCRATCH, said)
        yield from command_device.copy(
            DMA,
            dma_engine.COMMAND_TO_HOST,
            host_address=(yield from self._get_pair("BOOT_LOG_ADDRESS"))
            + length,
            local_address=SCRATCH,
            length=len(said),
        )
        yield from self._set("BOOT_LOG_LENGTH", length + len(said))
        self.said += text

    def _copy_in(self, host_address, length, to):
        copied = yield from command_device.copy(
            DMA,
            dma_engine.COMMAND_FROM_HOST,
            host_address=host_address,
            local_address=to,
            length=length,
        )
        return (
            accelerator_frontend.IMAGE_RESULT_NONE
            if copied
            else accelerator_frontend.IMAGE_RESULT_HOST_MEMORY
        )

    def _wait_for(self, bit):
        """Wait for the host to do something, and acknowledge it."""
        while not (yield from self._get("STATUS")) & bit:
            yield sp.wait_irq()
        yield from self._set("STATUS", bit)

    def _get(self, register):
        return (
            yield sp.read32(FRONTEND + getattr(accelerator_frontend, register))
        )

    def _get_pair(self, registers):
        low = yield from self._get(f"{registers}_LOW")
        high = yield from self._get(f"{registers}_HIGH")
        return high << 32 | low

    def _set(self, register, value):
        yield sp.write32(
            FRONTEND + getattr(accelerator_frontend, register), value
        )


def a_card_and_its_host(host_script, card_script, *, boots_from_host=True):
    """The host, the card and what is between them, built.

    Each script plays one side's CPU. Returns the platform and the card's CPU, to look at its memory with.
    """
    platform = sp.Platform()
    host = platform.add("host", sp.ScriptedBusMaster(host_script))
    host_bus = platform.add("host_bus", sp.Router())
    ram = platform.add("ram", sp.Memory(size=RAM_SIZE))
    card = platform.group("card")
    cpu = card.add("cpu", sp.ScriptedBusMaster(card_script))
    bus = card.add("bus", sp.Router())
    frontend = card.add(
        "frontend",
        sp.AcceleratorFrontend(
            boots_from_host=boots_from_host, memory_size=MEMORY_SIZE
        ),
    )
    dma = card.add("dma", sp.DmaEngine())
    port = card.add("port", sp.ScaleUpPort())
    memory = card.add("memory", sp.Memory(size=MEMORY_SIZE))
    platform.connect(host.socket, host_bus.target)
    host_bus.map(ram.socket, base=RAM_BASE)
    host_bus.map(frontend.bar0, base=REGISTERS)
    platform.connect(frontend.irq0, host.irq)
    platform.connect(cpu.socket, bus.target)
    bus.map(frontend.cpu, base=FRONTEND)
    bus.map(dma.cpu, base=DMA)
    bus.map(port.cpu, base=PORT)
    bus.map(memory.socket, base=MEMORY_BASE)
    platform.connect(dma.local, bus.add_input())
    platform.connect(port.local, bus.add_input())
    platform.connect(dma.host, host_bus.add_input())
    platform.connect(frontend.cpu_irq, cpu.irq)
    platform.connect(frontend.card_reset, cpu.reset)
    platform.connect(frontend.card_reset, port.reset)
    platform.build()
    return platform, cpu
