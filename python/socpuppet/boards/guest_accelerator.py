"""🐧 The accelerator cards, with a QEMU guest of this machine's as their host.

    QEMU's guest ══ socket ══ host ── bar0 ──▶ frontend ◀─ ... card
       (Linux)                     ◀── dma ─── dma
                                   ◀── irq0 ── frontend
                                   ◀── irq1 ── forwarder, on a grid

Each card is `socpuppet.boards.accelerator`'s, a function with no PCIe
around it (`add_accelerator_function`), and in front of each is an
`sp.VfioUserHost`, which serves it to a QEMU virtual machine over a UNIX
socket of its own. Linux in the guest finds each card on its PCI bus, as
vendor 0x5350's device 0xACC0, and reaches it as it would a card in a slot:
its registers, its DMA into the guest's memory and its interrupts all cross
to the simulation and back. The guest is QEMU's, built by
tools/build_guest.py, and QEMU 10.1 or later is its client.

    board = guest_accelerator(cards=4)
    board.platform.build()
    sockets = listen(board, directory)
    # qemu-system-x86_64 ... *qemu_arguments(sockets, memory_mib=512)
    pump(board.platform, far_ends=board.hosts, until=...)

With `scale_up=True`, the cards' scale-up ports are joined by 🎭 the
switch, as on the blade (docs/blade.md), and the switch's management
function is served at a socket of its own too: a client finds four cards
and the switch, and its fabric manager brings the fabric up through it.
`guest_grid(rows=..., columns=...)` joins them in rows and columns instead,
with no switch, as the grid's chips are (docs/grid.md).

💡 It is a board of its own rather than an option of `accelerator`'s:
that board's host is a script in the simulation, with a root complex and
root ports, and this one's host is outside it, with none of those. The
cards are split as `accelerator`'s are, card n in the group `card`, then
`card1`, `card2` and on, each with its host in its group.

🧵 `guest_cards` describes the same cards as SoCs, to place onto cores
(`sp.run_on_cores`, docs/placement.md): each keeps its host beside it, so
the process a card is in serves it to the guest, and only the scale-up
links cross between processes. Given `rows` and `columns` it does the same
for a grid's, whose links are card to card.

🧵 A program in this machine's own Python can be the cards' client as
QEMU is (socpuppet.vfio_user), and then the simulation runs in a process
of its own beside it, which `serve_in_a_process` starts, or which is run
by hand:

    python -m socpuppet.boards.guest_accelerator /tmp/sp --cards 4 --scale-up

It builds the board, serves each card (and the switch) at a socket in the
directory, says where, as a JSON list, and runs until its standard
input ends (Ctrl-D, or the program that started it going), or it is sent
SIGTERM or SIGINT (Ctrl-C) (`socpuppet.serving`). Until then it does what a
line on its standard input says, and whoever has the card open is not told:

    reset 2           resets card 2, as a hand on the card would
    break 2 0         breaks card 2's engine 0 for good: its next run crashes
    celsius 2 100     has card 2's engines so hot, if it has --telemetry

With `--cores 5`, the switch and each of four
cards has a process of its own. With `--rows 4 --columns 4` in place of
`--cards` and `--scale-up`, the cards are a grid's, and `--cores 16` gives
each a process of its own.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    MEMORY_SIZE,
    VENDOR_ID,
    AcceleratorCard,
    CardPrograms,
    add_accelerator_function,
    card_group,
    card_name,
    connect_the_card,
    interrupt_lines,
)
from socpuppet.boards.boot import Boot
from socpuppet.boards.grid import links_of, refuse_unless_a_grid
from socpuppet.boards.scale_up import (
    SWITCH_CLASS,
    SWITCH_DEVICE_ID,
    connect_neighbours,
    connect_the_ports,
    forwarder_ports,
    neighbours_link,
    scale_up_ports,
    switch_link,
    switch_ports,
)
from socpuppet.components import (
    ScaleUpSwitch,
    Script,
    TensorOperation,
    VfioUserHost,
)
from socpuppet.i2c import TemperatureSensor
from socpuppet.placed import (
    Placed,
    PlacedTensorEngine,
    PlacedVfioUserHost,
)
from socpuppet.placement import Board, Soc, Tell, run_on_cores
from socpuppet.platform import Platform
from socpuppet.regs import accelerator_rings, scale_up_switch
from socpuppet.serving import ServingProcess, UntilToldToStop, tell_where
from socpuppet.tensor_operations import OPERATIONS

#: How many cards a guest can be given. Each takes a slot of QEMU's one PCI
#: bus, which has 32: its q35 machine takes 2, and a guest wants some for its
#: disks and shares. 🎓 More would go beneath PCIe root ports or a switch, as
#: they do on a real machine (docs/models/vfio-user-host.md).
MOST_CARDS = 16
#: How many milliseconds QEMU waits for a card to answer, a register's read
#: say. ⚠️ A simulated card answers when its process gets to it, and that is
#: after the arithmetic it is in the middle of: seconds, for a language model
#: on a busy machine. QEMU's own 5 s is a real card's, and once they are up
#: QEMU hangs up on the card for good.
ANSWERS_WITHIN_MS = 60_000


class GuestSwitch(NamedTuple):
    """🎭 The scale-up switch, and the host that serves it to a QEMU guest.

    The host serves the switch's management function, which is how the
    fabric manager reaches the switch.
    """

    switch: Placed
    host: PlacedVfioUserHost


class GuestAcceleratorBoard(NamedTuple):
    """The cards, each with the host that serves it to a QEMU guest."""

    platform: Platform
    #: The first card: the only one, unless the board was given more.
    card: AcceleratorCard
    #: Every card, in the order of their groups.
    cards: tuple[AcceleratorCard, ...]
    #: Each card's host, in the same order.
    hosts: tuple[PlacedVfioUserHost, ...]
    #: The switch the cards' scale-up ports are joined by, if the board
    #: has the link.
    switch: GuestSwitch | None = None

    @property
    def far_ends(self) -> tuple[PlacedVfioUserHost, ...]:
        """Every host, the cards' and then the switch's: what to pump."""
        if self.switch is None:
            return self.hosts
        return (*self.hosts, self.switch.host)


def guest_accelerator(
    *,
    cards: int = 1,
    firmware: Sequence[Script] | None = None,
    operations: Mapping[int, TensorOperation] = OPERATIONS,
    boot: Boot | None = None,
    memory_size: int = MEMORY_SIZE,
    scale_up: bool = False,
    neighbours: int = 0,
    channels: int = 0,
    errors: bool = False,
    telemetry: bool = False,
    engines: int = 1,
) -> GuestAcceleratorBoard:
    """Describe the cards, each served to a QEMU guest by a host of its own.

    Nothing is simulated until `platform.build()`, and nothing is served
    until `listen`. Each card has its own CPU, and firmware is loaded into
    each with `platform.load_elf(file, via=card.cpu.socket)`; 🎭 or
    `firmware` is a script for each card that stands in for it
    (`scripted_firmware`). `boot`, `memory_size` and `operations` are as
    `add_accelerator_function` has them: with `boot=from_host`
    (`socpuppet.boards.boot`) the cards have no flash. Each is given its
    ROM's program alone, and the guest boots it, with files of its own
    (docs/models/card-linux-driver.md#a-card-that-boots-from-its-host).

    With `scale_up`, card n's scale-up port is joined to port n of 🎭 a
    switch in the group `switch`, whose management function is served by
    a host of its own, as each card's is: the fabric manager's way to the
    switch.

    Or with `neighbours`, each card has a forwarder with a port for each of
    so many, for a board that joins them with no switch to join by
    `connect_neighbours`, as `guest_grid` does.

    With `channels`, each card has so many data channels, one for each of
    several users (docs/models/accelerator-frontend.md#channels): in the
    guest, for each program that has the card's device open.

    With `errors`, each card reports its errors to its host
    (docs/models/card-errors.md), and has `memory_errors` for 🧵 Python to give
    it some by. With `telemetry` besides, it has sensors, and its host can read
    how hot it is (docs/models/card-telemetry.md): `card.sensors` is how 🧵
    Python has it hot.

    `engines` is how many tensor engines each card has, 1 to 16, for as many
    programs at once (docs/models/card-engines.md).
    """
    _refuse_cards_a_guest_has_no_room_for(cards)
    scripts: Sequence[Script | None] = (
        [None] * cards if firmware is None else firmware
    )
    if len(scripts) != cards:
        raise ValueError(
            f"The board was given {len(scripts)} scripts for the firmware "
            f"of {cards} cards. Give it one for each card."
        )
    platform = Platform()
    placed = []
    hosts = []
    for number, script in enumerate(scripts):
        card, host = _add_a_card_and_its_host(
            platform,
            number,
            firmware=script,
            operations=operations,
            boot=boot,
            memory_size=memory_size,
            neighbours=neighbours,
            channels=channels,
            errors=errors,
            telemetry=telemetry,
            engines=engines,
        )
        placed.append(card)
        hosts.append(host)
    return GuestAcceleratorBoard(
        platform,
        placed[0],
        tuple(placed),
        tuple(hosts),
        _switch_for(platform, placed) if scale_up else None,
    )


def guest_grid(
    *,
    rows: int,
    columns: int,
    firmware: Sequence[Script] | None = None,
    boot: Boot | None = None,
    memory_size: int = MEMORY_SIZE,
    channels: int = 0,
    engines: int = 1,
) -> GuestAcceleratorBoard:
    """🧦 Describe a grid of `rows` by `columns` cards, served to a QEMU guest.

    The cards come row by row, each with a forwarder, joined to every card
    of its row and of its column by the grid's one rule
    (`socpuppet.boards.grid.links_of`), and served by a host of its own as
    `guest_accelerator`'s are. `firmware`, `boot`, `memory_size`, `channels`
    and `engines` are as it has them. The guest is the grid's head node: its
    fabric manager reaches each forwarder in its own card's BAR0. A grid need
    not be square, and has at most `MOST_CARDS`.
    """
    refuse_unless_a_grid(rows, columns)
    board = guest_accelerator(
        cards=rows * columns,
        firmware=firmware,
        boot=boot,
        memory_size=memory_size,
        neighbours=rows + columns - 2,
        channels=channels,
        engines=engines,
    )
    for (card, port), (other, far_port) in links_of(rows=rows, columns=columns):
        connect_neighbours(
            board.platform,
            (board.cards[card], port),
            (board.cards[other], far_port),
        )
    return board


def guest_cards(
    board: Board,
    *,
    directory: str,
    cards: int = 1,
    card_image: str | None = None,
    card_rom: str | None = None,
    boots_from_host: bool = False,
    scale_up: bool = False,
    rows: int | None = None,
    columns: int | None = None,
    memory_size: int = MEMORY_SIZE,
    channels: int = 0,
    engines: int = 1,
    errors: bool = False,
    telemetry: bool = False,
) -> None:
    """🧵 Describe the same cards as SoCs, to place onto cores.

    It is `guest_accelerator`'s board for `sp.run_on_cores`: each card is a
    SoC with the host that serves it in it, and so is the switch, which is
    listed first. 💡 So whichever process a card is placed in serves that
    card to the guest itself: the guest's register accesses, the card's DMA
    and its interrupt stay there, and only the scale-up links cross from
    one process to another.

    Or, with `rows` and `columns` in place of `cards` and `scale_up`, it is
    `guest_grid`'s: the cards row by row, each with its forwarder, and
    each of the grid's links (`socpuppet.boards.grid.links_of`) joining
    two of them.

    Once its process has loaded it, each is served at its socket in
    `directory` (`sockets_in`). Each card runs `card_image`, the Zephyr
    firmware's ELF file, or 🎭 with None the stand-in for it, and with
    `card_rom` boots it from its flash. With `boots_from_host` the cards
    have no flash, and whoever opens one boots it: `card_image` then says
    only that they have CPUs to run it, and where their ROM's program is,
    beside it, unless `card_rom` is another to use in its place. `channels`,
    `engines`, `errors` and `telemetry` are as `guest_accelerator` has them.
    """
    neighbours = 0
    links: list[tuple[tuple[int, int], tuple[int, int]]] = []
    if rows is not None and columns is not None:
        refuse_unless_a_grid(rows, columns)
        cards = rows * columns
        neighbours = rows + columns - 2
        links = list(links_of(rows=rows, columns=columns))
    _refuse_cards_a_guest_has_no_room_for(cards)
    sockets = sockets_in(directory, cards=cards, scale_up=scale_up)
    if scale_up:
        board.soc(
            "switch",
            functools.partial(_the_switch, cards=cards, socket=sockets[-1]),
        )
    for number in range(cards):
        name = card_name(number)
        board.soc(
            name,
            functools.partial(
                _a_card,
                number=number,
                socket=sockets[number],
                programs=CardPrograms(
                    card_image, card_rom, from_host=boots_from_host
                ),
                memory_size=memory_size,
                neighbours=neighbours,
                channels=channels,
                engines=engines,
                errors=errors,
                telemetry=telemetry,
            ),
        )
        if scale_up:
            switch_link(
                board, f"scale_up{number or ''}", name, "switch", port=number
            )
    for (card, port), (other, far_port) in links:
        neighbours_link(
            board,
            f"link{card}_{other}",
            (card_name(card), port),
            (card_name(other), far_port),
        )


def _the_switch(platform: Platform, *, cards: int, socket: Path) -> Soc:
    switch, host = _add_a_switch_and_its_host(platform, ports=cards)
    return Soc(
        ports=switch_ports(switch),
        load=lambda: host.listen(socket),
        far_ends=[host],
    )


def _a_card(
    platform: Platform,
    *,
    number: int,
    socket: Path,
    programs: CardPrograms,
    memory_size: int,
    neighbours: int = 0,
    channels: int = 0,
    engines: int = 1,
    errors: bool = False,
    telemetry: bool = False,
) -> Soc:
    """Card `number` and its host as a SoC, served at `socket` once loaded.

    What it offers the board's links is its scale-up port's ports, for a
    link to a switch, or with `neighbours` its forwarder's, for a link to
    each of so many.
    """
    card, host = _add_a_card_and_its_host(
        platform,
        number,
        firmware=programs.script,
        operations=OPERATIONS,
        boot=programs.boot,
        memory_size=memory_size,
        neighbours=neighbours,
        channels=channels,
        errors=errors,
        telemetry=telemetry,
        engines=engines,
    )

    def load() -> None:
        programs.load(platform, card)
        host.listen(socket)

    def hear(line: str) -> None:
        """Do to the card what `line` says, if it can be done.

        💡 The write to the card's RESET register is a debugger's, which
        lands at once, and the card's CPU and its link hear of it at the next
        real access to the card's registers, from whoever has the card open.
        """
        engines = [str(each) for each in range(len(card.engines))]
        match line.split():
            case ["reset", _]:
                platform.poke32(
                    accelerator_rings.RESET,
                    accelerator_rings.RESET_CARD,
                    via=host.bar0,
                )
            case ["break", _, engine] if engine in engines:
                broken = card.engines[int(engine)]
                assert isinstance(broken, PlacedTensorEngine)
                broken.broken = True
            case ["celsius", _, celsius] if card.sensors and _can_be_measured(
                celsius
            ):
                card.sensors.engines.celsius = float(celsius)
            case _:
                _say_what_can_be_told(
                    line,
                    f"Card {number} has the engines 0 to {len(engines) - 1}, "
                    f"and {'sensors' if card.sensors else 'no sensors'}.",
                )

    return Soc(
        ports=scale_up_ports(card)
        if card.forwarder is None
        else forwarder_ports(card.forwarder),
        load=load,
        far_ends=[host],
        hear=hear,
    )


def _refuse_cards_a_guest_has_no_room_for(cards: int) -> None:
    if not 1 <= cards <= MOST_CARDS:
        raise ValueError(
            f"The board was asked for {cards} cards, and a guest has room "
            f"for 1 to {MOST_CARDS}. Give it 1 to {MOST_CARDS}."
        )


def _add_a_card_and_its_host(
    platform: Platform,
    number: int,
    *,
    firmware: Script | None,
    operations: Mapping[int, TensorOperation],
    boot: Boot | None,
    memory_size: int,
    neighbours: int = 0,
    channels: int = 0,
    errors: bool = False,
    telemetry: bool = False,
    engines: int = 1,
) -> tuple[AcceleratorCard, PlacedVfioUserHost]:
    """Card `number`, and the host that serves it to the guest.

    With `neighbours`, it has a forwarder with a port for each of so many, and
    with `channels` so many data channels. With `errors` it reports them, and
    with `telemetry` too it has sensors. It has so many `engines`.
    """
    group = card_group(platform, number)
    card = add_accelerator_function(
        platform,
        group=group,
        firmware=firmware,
        operations=operations,
        boot=boot,
        memory_size=memory_size,
        serial_number=number,
        neighbours=neighbours,
        channels=channels,
        errors=errors,
        telemetry=telemetry,
        engines=engines,
    )
    host = group.add(
        "host",
        VfioUserHost(
            vendor_id=VENDOR_ID,
            device_id=DEVICE_ID,
            class_code=ACCELERATOR_CLASS,
            function_size=card.bar0_size,
            vectors=len(interrupt_lines(card)),
        ),
    )
    connect_the_card(platform, card, host)
    return card, host


def _switch_for(
    platform: Platform, cards: Sequence[AcceleratorCard]
) -> GuestSwitch:
    """🎭 A switch that joins `cards`, served to the guest by a host."""
    served = _add_a_switch_and_its_host(platform, ports=len(cards))
    connect_the_ports(platform, served.switch, cards)
    return served


def _add_a_switch_and_its_host(
    platform: Platform, *, ports: int
) -> GuestSwitch:
    """🎭 A switch of `ports` ports, and the host that serves it."""
    group = platform.group("switch")
    switch = group.add("switch", ScaleUpSwitch(port_count=ports))
    host = group.add(
        "host",
        VfioUserHost(
            vendor_id=VENDOR_ID,
            device_id=SWITCH_DEVICE_ID,
            class_code=SWITCH_CLASS,
            function_size=scale_up_switch.SIZE,
            # For the switch's `irq0`: a port's link has changed.
            vectors=1,
        ),
    )
    platform.connect(host.bar0, switch.host)
    platform.connect(switch.irq0, host.irq0)
    return GuestSwitch(switch, host)


def listen(
    board: GuestAcceleratorBoard, directory: str | os.PathLike[str]
) -> list[Path]:
    """Serve each card at a socket in `directory`, and say where.

    The board is built. Card n's socket is `card<n>.sock`, in the order of
    `board.cards`, and the switch's, last, `switch.sock`, if the board has
    one. ⚠️ A socket's path is at most 107 bytes, so keep `directory`
    short.
    """
    sockets = sockets_in(
        directory, cards=len(board.cards), scale_up=board.switch is not None
    )
    for host, socket in zip(board.far_ends, sockets, strict=True):
        host.listen(socket)
    return sockets


def sockets_in(
    directory: str | os.PathLike[str], *, cards: int, scale_up: bool
) -> list[Path]:
    """Where in `directory` the cards are served: card n at `card<n>.sock`.

    With `scale_up` the switch is served too, last, at `switch.sock`.
    """
    names = [f"card{number}" for number in range(cards)]
    if scale_up:
        names.append("switch")
    return [Path(directory) / f"{name}.sock" for name in names]


def qemu_arguments(sockets: Sequence[Path], *, memory_mib: int) -> list[str]:
    """What QEMU is given for a guest of `memory_mib` MiB with these cards.

    ⚠️ The guest's memory is a memfd that QEMU shares with each card's
    host (`share=on`): the card's DMA reaches it there, and reaches nothing
    of a guest whose memory is not shared. Each card is a `vfio-user-pci`
    device at its socket, given `ANSWERS_WITHIN_MS` to answer.
    """
    return [
        *(
            "-object",
            f"memory-backend-memfd,id=mem,size={memory_mib}M,share=on",
        ),
        *("-m", f"{memory_mib}M"),
        *("-machine", "memory-backend=mem"),
        *(
            argument
            for socket in sockets
            for argument in (
                "-device",
                json.dumps(
                    {
                        "driver": "vfio-user-pci",
                        "socket": {"path": str(socket), "type": "unix"},
                        "x-msg-timeout": ANSWERS_WITHIN_MS,
                    }
                ),
            )
        ),
    ]


def _hear(tell: Tell, cards: int, line: str) -> None:
    """Hand a line of the process's standard input, `reset 2`, to its card.

    `tell` tells one of the board's SoCs, whichever process it is in, and
    the card does what the line says, or says that it cannot.
    """
    match line.split():
        case [_, card, *_] if card in map(str, range(cards)):
            tell(card_name(int(card)), line)
        case _:
            _say_what_can_be_told(line, f"It has the cards 0 to {cards - 1}.")


def _say_what_can_be_told(line: str, what_there_is: str) -> None:
    """Say that nothing is done about `line`, and what would have been."""
    print(
        f"The simulation was told {line!r}, and does nothing about it. It "
        "knows `reset CARD`, `break CARD ENGINE` and, for cards with sensors "
        "(--telemetry), `celsius CARD DEGREES`, from "
        f"{TemperatureSensor.LOWEST:.0f} to {TemperatureSensor.HIGHEST:.0f}. "
        f"{what_there_is}",
        file=sys.stderr,
    )


def _can_be_measured(celsius: str) -> bool:
    """Whether a card's temperature sensor can be as hot as `celsius` says."""
    try:
        degrees = float(celsius)
    except ValueError:
        return False
    return TemperatureSensor.LOWEST <= degrees <= TemperatureSensor.HIGHEST


def serve_in_a_process(
    directory: str | os.PathLike[str],
    *,
    cards: int = 1,
    card_image: str | os.PathLike[str] | None = None,
    card_rom: str | os.PathLike[str] | None = None,
    boots_from_host: bool = False,
    scale_up: bool = False,
    rows: int | None = None,
    columns: int | None = None,
    memory_size: int = MEMORY_SIZE,
    channels: int = 0,
    engines: int = 1,
    errors: bool = False,
    telemetry: bool = False,
    cores: int = 1,
) -> ServingProcess:
    """Start the cards' simulation in a process of its own, serving them.

    It serves `cards` cards at sockets in `directory`, with the Zephyr
    firmware `card_image` on each, or 🎭 with None the stand-in for it,
    each with `memory_size` bytes of memory, and with `scale_up` the
    switch too (`guest_accelerator`). With `card_rom`, the boot ROM's ELF
    file, each card boots from its ROM, with `card_image` in its flash, as
    a card that is reset needs. With `boots_from_host` the cards have no
    flash, and wait for whoever opens them to boot them, and `card_rom` is
    the ROM to use in place of the one beside `card_image` (`guest_cards`).

    For several programs at once, each card has so many data `channels`, one
    for each user (`sp.Card.open_channel`), and so many `engines`, one for
    each program that is activated (docs/models/card-engines.md). ⚠️ They are
    for the users of one client: a card's socket takes one at a time.

    With `errors` each card reports its errors, and with `telemetry` besides it
    has sensors (`guest_accelerator`).

    It returns once they are served. Told `reset 2` (`ServingProcess.tell`),
    it resets card 2 behind the back of whoever has it open. Told `break 2 0`,
    it breaks that card's engine 0 for good, which the next run on it finds
    out, and told `celsius 2 100`, it has the card's engines so hot. ⚠️ A
    socket's path is at most 107 bytes, so keep `directory` short.

    Or with `rows` and `columns` in place of `cards` and `scale_up`, it
    serves a grid's cards, so many by so many, row by row, joined with no
    switch (`guest_grid`).

    🧵 With `cores`, the cards and the switch are placed onto so many
    (`sp.run_on_cores`), each process but the first started by the one this
    starts, and ended with it. More than one needs `scale_up` or a grid,
    whose links are what joins the processes.
    """
    return ServingProcess.start(
        __name__,
        [
            os.fspath(directory),
            *(
                ("--cards", str(cards))
                if rows is None
                else ("--rows", str(rows), "--columns", str(columns))
            ),
            *(
                ("--card-image", os.fspath(card_image))
                if card_image is not None
                else ()
            ),
            *(
                ("--card-rom", os.fspath(card_rom))
                if card_rom is not None
                else ()
            ),
            *(("--boots-from-host",) if boots_from_host else ()),
            *(("--scale-up",) if scale_up else ()),
            *("--card-memory", str(memory_size)),
            *("--channels", str(channels)),
            *("--engines", str(engines)),
            *(("--errors",) if errors else ()),
            *(("--telemetry",) if telemetry else ()),
            *("--cores", str(cores)),
        ],
    )


def main(arguments: Sequence[str]) -> int:
    """Serve the cards until told to stop, as the module's docstring says."""
    parser = argparse.ArgumentParser(
        prog="python -m socpuppet.boards.guest_accelerator",
        description="Serve the accelerator cards, each at a socket of its "
        "own, to a client of vfio-user: QEMU, or a program of this "
        "machine's.",
    )
    parser.add_argument("directory", help="where the sockets are made")
    parser.add_argument("--cards", type=int, default=1)
    parser.add_argument(
        "--rows",
        type=int,
        help="serve a grid's cards, so many rows of --columns, joined with "
        "no switch, in place of --cards and --scale-up",
    )
    parser.add_argument("--columns", type=int)
    parser.add_argument(
        "--card-image",
        help="the Zephyr firmware's ELF file for every card; the stand-in "
        "for it if none",
    )
    parser.add_argument(
        "--card-rom",
        help="the boot ROM's ELF file: each card boots from it, with the "
        "firmware in its flash, so that a card that is reset starts afresh",
    )
    parser.add_argument(
        "--boots-from-host",
        action="store_true",
        help="give the cards no flash: whoever opens a card boots it",
    )
    parser.add_argument(
        "--scale-up",
        action="store_true",
        help="join the cards by the switch, and serve its management "
        "function too",
    )
    parser.add_argument(
        "--card-memory",
        type=int,
        default=MEMORY_SIZE,
        help="each card's memory, in bytes",
    )
    parser.add_argument(
        "--channels",
        type=int,
        default=0,
        help="how many data channels each card has, one for each user of it",
    )
    parser.add_argument(
        "--engines",
        type=int,
        default=1,
        help="how many tensor engines each card has, 1 to 16",
    )
    parser.add_argument(
        "--errors",
        action="store_true",
        help="have each card report its errors to whoever opens it",
    )
    parser.add_argument(
        "--telemetry",
        action="store_true",
        help="give each card sensors, for how hot it is; needs --errors",
    )
    parser.add_argument(
        "--tell",
        type=int,
        help="the descriptor to say where the sockets are on; standard "
        "output if none",
    )
    parser.add_argument(
        "--cores",
        type=int,
        default=1,
        help="how many cores to place the cards and the switch onto, a "
        "process each; more than one needs --scale-up",
    )
    given = parser.parse_args(arguments)
    grid = given.rows is not None
    if grid != (given.columns is not None) or (grid and given.scale_up):
        parser.error(
            "A grid's cards are --rows and --columns, both, and have no "
            "switch: give both and leave --scale-up out, or give --cards."
        )
    until = UntilToldToStop()
    cards = given.rows * given.columns if grid else given.cards

    def serve(tell: Tell) -> None:
        until.hear = functools.partial(_hear, tell, cards)
        tell_where(sockets, given.tell)

    sockets = sockets_in(given.directory, cards=cards, scale_up=given.scale_up)
    run_on_cores(
        guest_cards,
        cores=given.cores,
        until=lambda _: until.told,
        far_ends=[until],
        once_loaded=serve,
        directory=given.directory,
        cards=given.cards,
        card_image=given.card_image,
        card_rom=given.card_rom,
        boots_from_host=given.boots_from_host,
        scale_up=given.scale_up,
        rows=given.rows,
        columns=given.columns,
        memory_size=given.card_memory,
        channels=given.channels,
        engines=given.engines,
        errors=given.errors,
        telemetry=given.telemetry,
    )
    return 0


if __name__ == "__main__":
    # ⚠️ Run as a program this module is `__main__`, which a process it starts
    # cannot import the board's function from: so `main` is its module's.
    from socpuppet.boards import guest_accelerator as this_module

    sys.exit(this_module.main(sys.argv[1:]))
