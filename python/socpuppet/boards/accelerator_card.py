"""An accelerator card, to put on a host's PCIe link.

    link ══ endpoint ─▶ frontend ◀─ registers ─ cpu ─ registers ─▶ dma, engine
               ▲                                                   │     │
               └──────────────────────────────────── dma ◀─────────┘     │
                                  dma, engine, port ─▶ bus ─▶ memory ◀───┘
                                     engine ─▶ port ══ the scale-up link

The card as a device, without a host: its parts, where each is on its own
CPU's bus, and the PCIe function a host finds. `socpuppet.boards.accelerator`
puts cards beneath a 🎭 scripted host, and `socpuppet.boards.host` in the
host board's slots (docs/models/accelerator-card.md).
"""

from __future__ import annotations

import os
import pathlib
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

from socpuppet.accelerator_boot import CardImages
from socpuppet.accelerator_firmware import AcceleratorFirmware
from socpuppet.accelerator_sensors import SensorsAt
from socpuppet.boards.boot import Boot, from_host, from_rom
from socpuppet.boards.cpu_kit import (
    CpuKit,
    add_boot_flash,
    add_cpu_kit,
    load_firmware,
)
from socpuppet.boards.drive import connect_the_link
from socpuppet.components import (
    AcceleratorFrontend,
    BusIsolator,
    DmaEngine,
    DspEngine,
    I2cController,
    Memory,
    MemoryErrorLog,
    PcieEndpoint,
    Router,
    ScaleUpForwarder,
    ScaleUpPort,
    Script,
    ScriptedBusMaster,
    TensorEngine,
    TensorOperation,
)
from socpuppet.i2c import PowerMeter, TemperatureSensor
from socpuppet.placed import (
    Placed,
    PlacedDspEngine,
    PlacedMemoryErrorLog,
    PlacedRouter,
    PlacedTensorEngine,
    Port,
)
from socpuppet.platform import Group, Platform
from socpuppet.tensor_operations import OPERATIONS

# ---- What the host sees: who made the card, and what it is.
#: socpuppet's vendor ID, which the SSD has too, and this card's own.
VENDOR_ID = 0x5350
DEVICE_ID = 0xACC0
#: A processing accelerator: class 0x12, subclass 0x00, no programming
#: interface. It is the class Qualcomm's Cloud AI 100 says it is.
ACCELERATOR_CLASS = 0x12_00_00

# ---- The card's own address map: what its CPU sees.
#: Which of the interrupt controller's sources each device's line goes to.
FRONTEND_SOURCE = 1
DMA_SOURCE = 2
ENGINE_SOURCE = 3
PORT_SOURCE = 4
#: The watchdog's is the same on every card, with the log of its memory's
#: errors or without: one firmware image runs on both, and is told of one
#: number.
WATCHDOG_SOURCE = 5
MEMORY_ERRORS_SOURCE = 6
#: Engine 1's, on a card with more than one. Those of the engines after it
#: follow, up to 21.
SECOND_ENGINE_SOURCE = 7
#: The I2C controller's for the bus its sensors are on, on a card with
#: telemetry: after the last engine's.
SENSORS_SOURCE = 22
#: The registers of the frontend, the DMA engine, the tensor engine and the
#: scale-up port.
FRONTEND_BASE = 0x1001_0000
DMA_BASE = 0x1002_0000
ENGINE_BASE = 0x1003_0000
PORT_BASE = 0x1004_0000
#: How far each tensor engine's registers are from the last one's, and the
#: most engines there is room for before the scale-up port's: 16.
ENGINE_STRIDE = 0x1000
MOST_ENGINES = (PORT_BASE - ENGINE_BASE) // ENGINE_STRIDE
#: The I2C controller for the bus its sensors are on, on a card with
#: telemetry.
SENSORS_BASE = 0x1005_0000
#: The log of its memory's errors, on a card that reports its errors.
MEMORY_ERRORS_BASE = 0x1006_0000
#: The card's memory, for its programs, their weights and their tensors:
#: 16 MiB unless the board says otherwise, and up to the top of the CPU's
#: 32-bit address map.
MEMORY_BASE = 0x4000_0000
MEMORY_SIZE = 16 * 1024 * 1024
MOST_MEMORY = (1 << 32) - MEMORY_BASE

# ---- Where each sensor is on the card's I2C bus. 🎓 A chip's maker fixes
# ---- most of its address, and pins on the chip the rest: these are the
# ---- first ones each kind of chip can have.
BOARD_SENSOR, ENGINES_SENSOR, MEMORY_SENSOR = 0x48, 0x49, 0x4A
POWER_SENSOR = 0x40


class CardSensors(NamedTuple):
    """🎭 A card's sensors, in the order of their numbers, from 0.

    🧵 Each says what it is told to: `sensors.engines.celsius = 96.0`, and
    the engines are hot. One whose `answers` is False is broken.
    """

    #: The temperature of the circuit board.
    board: TemperatureSensor
    #: The temperature of the chip, where its engines are.
    engines: TemperatureSensor
    #: The temperature of the memory chips.
    memory: TemperatureSensor
    #: The power the whole card draws.
    power: PowerMeter


class AcceleratorCard(NamedTuple):
    """An accelerator card at its place in a platform, part by part."""

    #: The card's CPU, or 🎭 the script that stands in for it. Firmware is
    #: loaded through it: `platform.load_elf(file, via=card.cpu.socket)`.
    cpu: Placed
    #: The bus the CPU reaches the three devices and the memory through.
    bus: PlacedRouter
    frontend: Placed
    dma: Placed
    #: Its tensor engines, all of one kind: 🎭 stand-ins, of which 🧵
    #: `engines[n].broken = True` breaks one, or DSP engines, which want
    #: their firmware (`load_engine_firmware`).
    engines: tuple[PlacedTensorEngine | PlacedDspEngine, ...]
    memory: Placed
    #: Its end of the scale-up link to other cards, which a board joins to
    #: a switch (`socpuppet.boards.scale_up`), or leaves alone. On a card
    #: with a forwarder it is joined to that.
    port: Placed
    #: Where the host's accesses to its BAR0 go in, and how many bytes of
    #: registers are there: the frontend's, and then its forwarder's.
    bar0: Port
    bar0_size: int
    #: What a real CPU has around it. None when a script is in its place.
    cpu_kit: CpuKit | None = None
    #: The flash the card's CPU boots from, which is its own. None when a
    #: script is in the CPU's place, or when the card boots from its host.
    boot_flash: Placed | None = None
    #: Its PCIe endpoint, if it has one (see
    #: `add_accelerator_behind_an_endpoint`).
    endpoint: Placed | None = None
    #: Its forwarder, whose ports 1 and up a board joins to its neighbours'
    #: (`socpuppet.boards.scale_up`). None for a card with no neighbours.
    forwarder: Placed | None = None
    #: How many data channels it has beside its control channel.
    channels: int = 0
    #: Whether it reports its errors to its host.
    errors: bool = False
    #: 🎭 The log of its memory's errors, on a card that reports them: 🧵
    #: `memory_errors.inject(address, corrected=...)` is how it has one.
    memory_errors: PlacedMemoryErrorLog | None = None
    #: 🎭 Its sensors, on a card with telemetry, and the controller of the I2C
    #: bus they are on.
    sensors: CardSensors | None = None
    i2c: Placed | None = None

    @property
    def engine(self) -> PlacedTensorEngine | PlacedDspEngine:
        """Its first tensor engine: the only one, unless it has more."""
        return self.engines[0]

    def load_engine_firmware(
        self, path: str | os.PathLike[str] | None = None
    ) -> None:
        """Give each of its DSP engines its program, once it is built.

        It is this build's own, or the ELF file at `path`. 🎭 A stand-in runs
        none, and a card with those is left as it is.
        """
        for engine in self.engines:
            if isinstance(engine, PlacedDspEngine):
                engine.load_firmware(path)


def engine_base(number: int) -> int:
    """Where the card's CPU finds the registers of engine `number`."""
    return ENGINE_BASE + number * ENGINE_STRIDE


def engine_source(number: int) -> int:
    """Which of the interrupt controller's sources engine `number`'s line is."""
    return SECOND_ENGINE_SOURCE + number - 1 if number else ENGINE_SOURCE


def scripted_firmware() -> AcceleratorFirmware:
    """🎭 The firmware stand-in, told where this board's devices are.

    Its `script` goes in the card's CPU slot:
    `add_accelerator(..., firmware=scripted_firmware().script)`.
    """
    return AcceleratorFirmware(
        frontend=FRONTEND_BASE,
        dma=DMA_BASE,
        engines=[engine_base(number) for number in range(MOST_ENGINES)],
        port=PORT_BASE,
        memory=MEMORY_BASE,
        memory_errors=MEMORY_ERRORS_BASE,
        sensors=SensorsAt(
            controller=SENSORS_BASE,
            board=BOARD_SENSOR,
            engines=ENGINES_SENSOR,
            memory=MEMORY_SENSOR,
            power=POWER_SENSOR,
        ),
    )


def scripted_images() -> CardImages:
    """🎭 What a host hands a card with `scripted_firmware`, to boot it.

    For a card described with `boot=from_host`:
    `bring_up_the_card(images=scripted_images())`.
    """
    return scripted_firmware().images()


def real_images(
    find: Callable[[str], os.PathLike[str]] | None = None,
) -> CardImages:
    """What a host hands a card with a CPU, to boot it: the real programs.

    For a card described with `boot=from_host`, whose ROM has been given
    `rom_accelerator.elf`: `bring_up_the_card(images=real_images())`. They
    are the loader of firmware/accelerator_boot and the Zephyr application
    of firmware/accelerator.

    `find` says where an image is, by its file's name. Unless told it is
    `socpuppet.images.find`: in the build directory, or fetched.
    """
    # ⚠️ Imported here: a QEMU guest's Python imports this module, and has no
    # zlib, which both of these need.
    from socpuppet import boot_image, images

    find = find or images.find
    return CardImages(
        loader=boot_image.wrap(find("loader_accelerator.elf")),
        firmware=boot_image.wrap(find("accelerator_socpuppet_accelerator.elf")),
    )


class CardPrograms(NamedTuple):
    """What a board's cards run, and where from, in what JSON can carry.

    It is what a board that is placed onto cores is told of its cards
    (`socpuppet.boards.blade`, `socpuppet.boards.grid`), for each card to
    be described and loaded by.
    """

    #: The Zephyr firmware's ELF file, or 🎭 None for the stand-in for it.
    image: str | None = None
    #: The boot ROM's ELF file, for cards with `image` in their flash. For
    #: those that boot from their host, the ROM to use in place of the one
    #: beside `image`.
    rom: str | None = None
    #: Whether the cards have no flash, and boot from their host.
    from_host: bool = False

    @property
    def script(self) -> Script | None:
        """🎭 What stands in for one card's firmware, if anything does."""
        return None if self.image else scripted_firmware().script

    @property
    def boot(self) -> Boot | None:
        """What each card's CPU starts in."""
        if self.from_host:
            return from_host
        return from_rom if self.image and self.rom else None

    def load(self, platform: Platform, card: AcceleratorCard) -> None:
        """Give `card`, which is built, what it has before it starts."""
        if self.image is None:
            return
        if self.from_host:
            rom = self.rom or self._beside_the_image("rom_accelerator.elf")
            platform.load_elf(rom, via=card.cpu.socket)
            return
        load_firmware(platform, self.image, via=card.cpu.socket, rom=self.rom)

    def images(self) -> CardImages | None:
        """What the cards' host boots them with: None if they boot alone."""
        if not self.from_host:
            return None
        if self.image is None:
            return scripted_images()
        # ⚠️ Imported here, as in `real_images`.
        from socpuppet import boot_image

        return CardImages(
            loader=boot_image.wrap(
                self._beside_the_image("loader_accelerator.elf")
            ),
            firmware=boot_image.wrap(self.image),
        )

    def _beside_the_image(self, name: str) -> pathlib.Path:
        """The program called `name`, from the directory `image` is in."""
        from socpuppet import images

        return images.find(name, pathlib.Path(self.image or "").parent)


def add_accelerator_function(
    platform: Platform,
    *,
    group: Group | None = None,
    firmware: Script | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
    memory_size: int = MEMORY_SIZE,
    serial_number: int = 0,
    neighbours: int = 0,
    channels: int = 0,
    errors: bool = False,
    engines: int = 1,
    engines_are_dsps: bool = False,
    telemetry: bool = False,
) -> AcceleratorCard:
    """Describe an accelerator card with no PCIe around it: a function.

    What is left to connect is what an endpoint would be connected to:
    `bar0` (the card's registers, which take `bar0_size`), `dma.host` (its
    way to the host's memory), and its `interrupt_lines`: `connect_the_card`.

    The card's parts go in `group`, or at the top of the platform if there
    is none. `operations` is its tensor engines' table: numpy's standard
    ones unless it says otherwise.

    With no `firmware`, the card has its own CPU, and real firmware is
    loaded into it: `platform.load_elf(file, via=card.cpu.socket)`. With a
    `gdb_port`, that CPU waits for a debugger on the TCP port. 🎭 Or
    `firmware` is a script that stands in for the firmware, in the CPU's
    place (see `scripted_firmware`).

    `boot` is what that CPU starts in: its SRAM with none, or with
    `socpuppet.boards.boot.from_rom` a boot ROM that loads the firmware
    from the card's own flash. With `from_host` the card has no flash, and
    its ROM waits for the host to hand it a loader, which 🎭 a script plays
    too.

    `memory_size` is how many bytes of memory the card has, up to
    `MOST_MEMORY`, and `serial_number` what it says its serial number is.
    Its firmware reads both from the frontend's straps.

    With `neighbours`, the card has a `ScaleUpForwarder` with a link to
    each of so many neighbours, between its scale-up port and them. Its
    registers are in BAR0 after the frontend's, which say where.

    With `channels`, the card has so many data channels beside its control
    channel, up to `AcceleratorFrontend.MOST_CHANNELS`: a pair of rings each,
    for as many users. Its firmware answers on every one, the real one and
    🎭 the stand-in alike.

    With `errors`, the card reports its errors to its host
    (docs/models/card-errors.md): it has an event ring, with an interrupt
    vector of its own, its frontend hears its watchdog bite, and beside its
    memory is 🎭 a log of that memory's errors, which 🧵 Python injects:
    `card.memory_errors.inject(0x1000, corrected=True)`. The card's firmware
    reports them, and so does 🎭 the stand-in for it.

    `engines` is how many tensor engines the card has, 1 to `MOST_ENGINES`,
    all on its one memory and its one scale-up port. The frontend tells its
    firmware how many. 🚧 No firmware uses any but the first yet
    (docs/models/card-engines.md).

    With `engines_are_dsps` each of them is a `DspEngine`, a processor with
    firmware of its own, in place of 🎭 the stand-in. Once the platform is
    built they are given that: `card.load_engine_firmware()`. What such an
    engine can do is its firmware's to say, so it takes no `operations`
    (docs/models/dsp-engine.md).

    With `telemetry`, the card has 🎭 sensors for three temperatures and for
    the power it draws (`card.sensors`), on an I2C bus of its CPU's, and its
    frontend has a page where the host reads what they say
    (docs/models/card-telemetry.md). Such a card reports its `errors` too.
    🎭 The stand-in looks at them. 🚧 The real firmware does not yet.
    """
    if not 1 <= engines <= MOST_ENGINES:
        raise ValueError(
            f"A card with {engines} engines was asked for, and a card has 1 "
            f"to {MOST_ENGINES}: that is how many its CPU's address map has "
            "room for."
        )
    if engines_are_dsps and operations is not OPERATIONS:
        raise ValueError(
            "A card with `engines_are_dsps` was given `operations`, a table of "
            "Python functions, and a DSP engine does its arithmetic in "
            "firmware of its own. Leave out `operations`, or leave out "
            "`engines_are_dsps` for 🎭 engines that work by the table."
        )
    if not 0 < memory_size <= MOST_MEMORY:
        raise ValueError(
            f"The card was given {memory_size:#x} bytes of memory, and its "
            f"CPU's address map has room for up to {MOST_MEMORY:#x} from "
            f"{MEMORY_BASE:#x}, where the memory starts, to 4 GiB. Give it "
            "no more than that."
        )
    if firmware is not None and boot not in (None, from_host):
        raise ValueError(
            "A `boot` was asked for, which is what a CPU starts in. With a "
            "script standing in for its firmware the card has no CPU. Leave "
            "out `firmware` for a card with a CPU, or leave out `boot`, or "
            "give it `from_host`, which a script plays."
        )
    if firmware is not None and gdb_port:
        raise ValueError(
            f"gdb_port={gdb_port} was asked for, and a debugger attaches to "
            "a CPU. With a script standing in for its firmware the card has "
            "none. Leave out `firmware` for a card with a CPU, or leave out "
            "`gdb_port`."
        )
    place = platform if group is None else group
    bus = place.add("bus", Router())
    # Where the frontend's registers end in BAR0, a forwarder's start.
    registers_end = AcceleratorFrontend.bar0_size_with(telemetry=telemetry)
    frontend = place.add(
        "frontend",
        AcceleratorFrontend(
            serial_number=serial_number,
            memory_size=memory_size,
            forwarder_offset=registers_end if neighbours else 0,
            boots_from_host=boot is from_host,
            channels=channels,
            errors=errors,
            engines=engines,
            telemetry=telemetry,
        ),
    )
    dma = place.add("dma", DmaEngine())
    placed_engines = tuple(
        _add_engine(
            place,
            f"engine{number or ''}",
            operations=operations,
            memory_size=memory_size,
            engines_are_dsps=engines_are_dsps,
        )
        for number in range(engines)
    )
    memory = place.add("memory", Memory(size=memory_size))
    port = place.add("port", ScaleUpPort())
    memory_errors = (
        place.add("memory_errors", MemoryErrorLog(memory_size=memory_size))
        if errors
        else None
    )
    sensors, i2c = _add_sensors(place) if telemetry else (None, None)
    cpu_kit = None
    boot_flash = None
    if firmware is None:
        if boot is not from_host:
            boot_flash = add_boot_flash(place, bus)
        sources = {
            FRONTEND_SOURCE: frontend.cpu_irq,
            DMA_SOURCE: dma.irq,
            PORT_SOURCE: port.irq,
        }
        for number, engine in enumerate(placed_engines):
            sources[engine_source(number)] = engine.irq
        if memory_errors is not None:
            sources[MEMORY_ERRORS_SOURCE] = memory_errors.irq
        if i2c is not None:
            sources[SENSORS_SOURCE] = i2c.irq
        cpu, cpu_kit = add_cpu_kit(
            platform,
            place,
            bus,
            sources=sources,
            gdb_port=gdb_port,
            # A card that boots from its host has a ROM like any other. The
            # program in it is what is different.
            boot=from_rom if boot is from_host else boot,
            watchdog_source=WATCHDOG_SOURCE,
        )
    else:
        # The frontend's line goes straight to the script, which has one
        # interrupt input and no interrupt controller: it polls the rest.
        cpu = place.add("cpu", ScriptedBusMaster(script=firmware))
        platform.connect(frontend.cpu_irq, cpu.irq)
    # The host's reset of the card starts its CPU again, from the top of
    # its firmware, and its engines and port as at power-on, and its
    # interrupt controller: a claim the CPU had not completed would hold
    # that interrupt back for ever.
    platform.connect(
        frontend.card_reset,
        cpu.reset if cpu_kit is None else cpu_kit.syscon.hold,
    )
    if cpu_kit is not None:
        platform.connect(frontend.card_reset, cpu_kit.plic.reset)
        if errors:
            platform.connect(cpu_kit.wdt.bite, frontend.bite)
    for engine in placed_engines:
        platform.connect(frontend.card_reset, engine.reset)
    platform.connect(frontend.card_reset, port.reset)
    if memory_errors is not None:
        platform.connect(frontend.card_reset, memory_errors.reset)
        bus.map(memory_errors.cpu, base=MEMORY_ERRORS_BASE)
    if i2c is not None:
        bus.map(i2c.cpu, base=SENSORS_BASE)
        # The controller is in the card's chip. Its sensors are chips of
        # their own, which the chip's reset does not reach.
        platform.connect(frontend.card_reset, i2c.reset)
    # Nothing the old firmware was still doing may reach a block that has
    # been reset already: the reset takes the CPU off its bus.
    isolator = place.add("isolator", BusIsolator())
    platform.connect(frontend.card_reset, isolator.isolate)
    # What the CPU sees: the devices' registers, and the memory.
    platform.connect(cpu.socket, isolator.target)
    platform.connect(isolator.initiator, bus.target)
    bus.map(frontend.cpu, base=FRONTEND_BASE)
    bus.map(dma.cpu, base=DMA_BASE)
    for number, engine in enumerate(placed_engines):
        bus.map(engine.cpu, base=engine_base(number))
    bus.map(port.cpu, base=PORT_BASE)
    bus.map(memory.socket, base=MEMORY_BASE)
    # The devices that move data reach the memory over the same bus: a
    # peer's access, through the port, among them.
    platform.connect(dma.local, bus.add_input())
    for engine in placed_engines:
        platform.connect(engine.local, bus.add_input())
    platform.connect(port.local, bus.add_input())
    _connect_engines_to_the_port(platform, place, placed_engines, port)
    forwarder = None
    bar0, bar0_size = frontend.bar0, registers_end
    if neighbours:
        # The port meets the forwarder's port 0 as it would a switch's.
        forwarder = place.add(
            "forwarder", ScaleUpForwarder(neighbours=neighbours)
        )
        platform.connect(port.link, forwarder.from_port0)
        platform.connect(forwarder.to_port0, port.from_link)
        platform.connect(frontend.card_reset, forwarder.reset)
        registers = place.add("bar0", Router())
        registers.map(frontend.bar0, base=0)
        registers.map(forwarder.host, base=registers_end)
        bar0 = registers.target
        bar0_size = registers_end + ScaleUpForwarder.mapped_size
    return AcceleratorCard(
        cpu=cpu,
        bus=bus,
        frontend=frontend,
        dma=dma,
        engines=placed_engines,
        memory=memory,
        port=port,
        bar0=bar0,
        bar0_size=bar0_size,
        cpu_kit=cpu_kit,
        boot_flash=boot_flash,
        forwarder=forwarder,
        channels=channels,
        errors=errors,
        memory_errors=memory_errors,
        sensors=sensors,
        i2c=i2c,
    )


def _add_engine(
    place: Platform | Group,
    name: str,
    *,
    operations: Mapping[int, TensorOperation],
    memory_size: int,
    engines_are_dsps: bool,
) -> PlacedTensorEngine | PlacedDspEngine:
    """One of a card's engines, of the kind that the card has."""
    if engines_are_dsps:
        return place.add(
            name, DspEngine(memory_base=MEMORY_BASE, memory_size=memory_size)
        )
    return place.add(name, TensorEngine(operations=operations))


def _add_sensors(place: Platform | Group) -> tuple[CardSensors, Placed]:
    """🎭 A card's sensors, and the controller of the I2C bus they are on."""
    sensors = CardSensors(
        board=TemperatureSensor(),
        engines=TemperatureSensor(),
        memory=TemperatureSensor(),
        power=PowerMeter(),
    )
    addresses = (BOARD_SENSOR, ENGINES_SENSOR, MEMORY_SENSOR, POWER_SENSOR)
    controller = I2cController(
        devices=dict(zip(addresses, sensors, strict=True))
    )
    return sensors, place.add("i2c", controller)


def _connect_engines_to_the_port(
    platform: Platform,
    place: Platform | Group,
    engines: Sequence[Placed],
    port: Placed,
) -> None:
    """Let a card's engines reach other cards, through its one port.

    The port takes the accesses of one, so an only engine is wired to it.
    Several meet at a router with nothing to choose between, which sends each
    access on as it is, one at a time.
    """
    if len(engines) == 1:
        platform.connect(engines[0].remote, port.engine)
        return
    to_the_port = place.add("engines_to_port", Router())
    # An address there counts from the start of the peer's window, and the
    # peer's port says whether it is in it.
    to_the_port.map(port.engine, base=0, size=1 << 32)
    first, *others = engines
    platform.connect(first.remote, to_the_port.target)
    for engine in others:
        platform.connect(engine.remote, to_the_port.add_input())


def interrupt_lines(card: AcceleratorCard) -> list[Port]:
    """The lines a card's PCIe function interrupts its host for, by vector.

    Vector 0's says there are responses on the control channel, and vector
    n's that there are on data channel n. A card with a forwarder has one
    more after those, whose line says a link to a neighbour has changed. A
    card that reports its errors has one for its events, the last.
    """
    lines = [
        getattr(card.frontend, f"irq{channel}")
        for channel in range(1 + card.channels)
    ]
    if card.forwarder is not None:
        lines.append(card.forwarder.irq0)
    if card.errors:
        lines.append(card.frontend.event_irq)
    return lines


def connect_the_card(
    platform: Platform, card: AcceleratorCard, front: Placed
) -> None:
    """Connect a card to the PCIe function in `front` of it.

    `front` is an endpoint, or a real host's end of one, with a vector for
    each of the card's `interrupt_lines`.
    """
    platform.connect(front.bar0, card.bar0)
    platform.connect(card.dma.host, front.dma)
    for vector, line in enumerate(interrupt_lines(card)):
        platform.connect(line, getattr(front, f"irq{vector}"))


def add_accelerator_behind_an_endpoint(
    platform: Platform,
    *,
    group: Group | None = None,
    firmware: Script | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
    memory_size: int = MEMORY_SIZE,
    serial_number: int = 0,
    neighbours: int = 0,
    channels: int = 0,
    errors: bool = False,
    engines: int = 1,
    engines_are_dsps: bool = False,
    telemetry: bool = False,
) -> AcceleratorCard:
    """`add_accelerator_function` with a PCIe endpoint around it, on no link.

    🧵 It is the card as a SoC of a board of its own (`sp.Board`): a
    board's link joins its endpoint to a host's root complex
    (`socpuppet.boards.drive`'s `endpoint_ports` and `pcie_link`), in one
    kernel or across a process bridge.
    """
    card = add_accelerator_function(
        platform,
        group=group,
        firmware=firmware,
        operations=operations,
        gdb_port=gdb_port,
        boot=boot,
        memory_size=memory_size,
        serial_number=serial_number,
        neighbours=neighbours,
        channels=channels,
        errors=errors,
        engines=engines,
        engines_are_dsps=engines_are_dsps,
        telemetry=telemetry,
    )
    place = platform if group is None else group
    endpoint = place.add(
        "endpoint",
        PcieEndpoint(
            vendor_id=VENDOR_ID,
            device_id=DEVICE_ID,
            class_code=ACCELERATOR_CLASS,
            function_size=card.bar0_size,
            vectors=len(interrupt_lines(card)),
        ),
    )
    connect_the_card(platform, card, endpoint)
    return card._replace(endpoint=endpoint)


def add_accelerator(
    platform: Platform,
    root_complex: Placed,
    *,
    group: Group | None = None,
    firmware: Script | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    gdb_port: int = 0,
    boot: Boot | None = None,
    memory_size: int = MEMORY_SIZE,
    device: int = 0,
    neighbours: int = 0,
    channels: int = 0,
    errors: bool = False,
    engines: int = 1,
    engines_are_dsps: bool = False,
    telemetry: bool = False,
) -> AcceleratorCard:
    """Describe an accelerator card on a PCIe link of `root_complex`.

    It is `add_accelerator_behind_an_endpoint` on a link, so that a host
    finds the card by scanning its bus. It is device `device` on the root
    complex's bus, on that device's link (or, if `root_complex` is a
    `PcieSwitch`, beneath its downstream port `device`), and its serial number
    is its device number, so that no two cards on one host share one, as no two
    real cards do.
    """
    card = add_accelerator_behind_an_endpoint(
        platform,
        group=group,
        firmware=firmware,
        operations=operations,
        gdb_port=gdb_port,
        boot=boot,
        memory_size=memory_size,
        serial_number=device,
        neighbours=neighbours,
        channels=channels,
        errors=errors,
        engines=engines,
        engines_are_dsps=engines_are_dsps,
        telemetry=telemetry,
    )
    assert card.endpoint is not None
    connect_the_link(platform, root_complex, card.endpoint, device=device)
    return card


def add_scripted_accelerator(
    platform: Platform,
    root_complex: Placed,
    *,
    group: Group | None = None,
    device: int = 0,
) -> AcceleratorCard:
    """`add_accelerator` with 🎭 the stand-in for the card's firmware.

    It is what a host board carries in its slots unless it is told
    otherwise (`host(cards=4, root_ports=True)`): a card that answers its
    host, with no image to load.
    """
    return add_accelerator(
        platform,
        root_complex,
        group=group,
        firmware=scripted_firmware().script,
        device=device,
    )


def card_name(number: int) -> str:
    """What a host's card `number` is called.

    Card 0 is `card`, as it was when there could be one, and each after it
    is named for its number: `card1`, `card2`.
    """
    return f"card{number or ''}"


def card_group(platform: Platform, number: int) -> Group:
    """The group a host's card `number` is described in, by its name."""
    return platform.group(card_name(number))
