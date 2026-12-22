"""🐧 The accelerator cards, with a QEMU guest of this machine's as their host.

    QEMU's guest ══ socket ══ host ── bar0 ──▶ frontend ◀─ ... card
       (Linux)                     ◀── dma ─── dma
                                   ◀── irq0 ── frontend

Each card is `socpuppet.boards.accelerator`'s, a function with no PCIe
around it (`add_accelerator_function`), and in front of each is an
`sp.VfioUserHost`, which serves it to a QEMU virtual machine over a UNIX
socket of its own. Linux in the guest finds each card on its PCI bus, as
vendor 0x5350's device 0xACC0, and reaches it as it would a card in a slot:
its registers, its DMA into the guest's memory and its interrupt all cross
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
`card1`, `card2` and on, each with its host in its group, so that a run
that places each card on a core of its own keeps its host beside it.

🧵 A program in this machine's own Python can be the cards' client as
QEMU is (socpuppet.vfio_user), and then the simulation runs in a process
of its own beside it, which `serve_in_a_process` starts, or which is run
by hand:

    python -m socpuppet.boards.guest_accelerator /tmp/sp --cards 4 --scale-up

It builds the board, serves each card (and the switch) at a socket in the
directory, says where, as a JSON list, and is pumped until its standard
input ends (Ctrl-D, or the program that started it going), or it is sent
SIGTERM or SIGINT (Ctrl-C) (`socpuppet.serving`). Until then a line `reset 2`
on its standard input resets card 2, as a hand on the card would: whoever
has the card open is not told.
"""

from __future__ import annotations

import argparse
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
    VECTORS,
    VENDOR_ID,
    AcceleratorCard,
    add_accelerator_function,
    card_group,
    scripted_firmware,
)
from socpuppet.boards.boot import Boot, from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.grid import links_of, refuse_unless_a_grid
from socpuppet.boards.scale_up import (
    SWITCH_CLASS,
    SWITCH_DEVICE_ID,
    connect_neighbours,
    connect_the_ports,
)
from socpuppet.components import (
    ScaleUpSwitch,
    Script,
    TensorOperation,
    VfioUserHost,
)
from socpuppet.placed import Placed, PlacedVfioUserHost
from socpuppet.platform import Platform
from socpuppet.pump import pump
from socpuppet.regs import accelerator_rings, scale_up_switch
from socpuppet.serving import ServingProcess, UntilToldToStop, tell_where
from socpuppet.tensor_operations import OPERATIONS

#: How many cards a guest can be given. Each takes a slot of QEMU's one PCI
#: bus, which has 32: its q35 machine takes 2, and a guest wants some for its
#: disks and shares. 🎓 More would go beneath PCIe root ports or a switch, as
#: they do on a real machine (docs/models/vfio-user-host.md).
MOST_CARDS = 16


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
) -> GuestAcceleratorBoard:
    """Describe the cards, each served to a QEMU guest by a host of its own.

    Nothing is simulated until `platform.build()`, and nothing is served
    until `listen`. Each card has its own CPU, and firmware is loaded into
    each with `platform.load_elf(file, via=card.cpu.socket)`; 🎭 or
    `firmware` is a script for each card that stands in for it
    (`scripted_firmware`). `boot`, `memory_size` and `operations` are as
    `add_accelerator_function` has them.

    With `scale_up`, card n's scale-up port is joined to port n of 🎭 a
    switch in the group `switch`, whose management function is served by
    a host of its own, as each card's is: the fabric manager's way to the
    switch.

    Or with `neighbours`, each card has a forwarder with a port for each of
    so many, for a board that joins them with no switch to join by
    `connect_neighbours`, as `guest_grid` does.
    """
    if not 1 <= cards <= MOST_CARDS:
        raise ValueError(
            f"The board was asked for {cards} cards, and a guest has room "
            f"for 1 to {MOST_CARDS}. Give it 1 to {MOST_CARDS}."
        )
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
        group = card_group(platform, number)
        card = add_accelerator_function(
            platform,
            group=group,
            firmware=script,
            operations=operations,
            boot=boot,
            memory_size=memory_size,
            serial_number=number,
            neighbours=neighbours,
        )
        host = group.add(
            "host",
            VfioUserHost(
                vendor_id=VENDOR_ID,
                device_id=DEVICE_ID,
                class_code=ACCELERATOR_CLASS,
                function_size=card.bar0_size,
                vectors=VECTORS,
            ),
        )
        platform.connect(host.bar0, card.bar0)
        platform.connect(card.dma.host, host.dma)
        platform.connect(card.frontend.irq0, host.irq0)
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
) -> GuestAcceleratorBoard:
    """🧦 Describe a grid of `rows` by `columns` cards, served to a QEMU guest.

    The cards come row by row, each with a forwarder, joined to every card
    of its row and of its column by the grid's one rule
    (`socpuppet.boards.grid.links_of`), and served by a host of its own as
    `guest_accelerator`'s are. `firmware` is as it has it. The guest is the
    grid's head node: its fabric manager reaches each forwarder in its own
    card's BAR0. A grid need not be square, and has at most `MOST_CARDS`.
    """
    refuse_unless_a_grid(rows, columns)
    board = guest_accelerator(
        cards=rows * columns,
        firmware=firmware,
        neighbours=rows + columns - 2,
    )
    for (card, port), (other, far_port) in links_of(rows=rows, columns=columns):
        connect_neighbours(
            board.platform,
            (board.cards[card], port),
            (board.cards[other], far_port),
        )
    return board


def _switch_for(
    platform: Platform, cards: Sequence[AcceleratorCard]
) -> GuestSwitch:
    """🎭 A switch that joins `cards`, served to the guest by a host."""
    group = platform.group("switch")
    switch = group.add("switch", ScaleUpSwitch(port_count=len(cards)))
    host = group.add(
        "host",
        VfioUserHost(
            vendor_id=VENDOR_ID,
            device_id=SWITCH_DEVICE_ID,
            class_code=SWITCH_CLASS,
            function_size=scale_up_switch.SIZE,
            # The switch interrupts nobody: the manager asks.
            vectors=1,
        ),
    )
    platform.connect(host.bar0, switch.host)
    connect_the_ports(platform, switch, cards)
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
    sockets = [
        Path(directory) / f"card{n}.sock" for n in range(len(board.hosts))
    ]
    if board.switch is not None:
        sockets.append(Path(directory) / "switch.sock")
    for host, socket in zip(board.far_ends, sockets, strict=True):
        host.listen(socket)
    return sockets


def qemu_arguments(sockets: Sequence[Path], *, memory_mib: int) -> list[str]:
    """What QEMU is given for a guest of `memory_mib` MiB with these cards.

    ⚠️ The guest's memory is a memfd that QEMU shares with each card's
    host (`share=on`): the card's DMA reaches it there, and reaches nothing
    of a guest whose memory is not shared. Each card is a `vfio-user-pci`
    device at its socket.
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
                    }
                ),
            )
        ),
    ]


def _hear(board: GuestAcceleratorBoard, line: str) -> None:
    """Do what a line of the process's standard input says: `reset 2`.

    💡 The write to the card's RESET register is a debugger's, which lands
    at once, and the card's CPU and its link hear of it at the next real
    access to the card's registers, from whoever has the card open.
    """
    asked, _, number = line.partition(" ")
    if asked == "reset" and number in map(str, range(len(board.hosts))):
        board.platform.poke32(
            accelerator_rings.RESET,
            accelerator_rings.RESET_CARD,
            via=board.hosts[int(number)].bar0,
        )
        return
    print(
        f"The simulation was told {line!r}, and does nothing about it. It "
        f"knows `reset N`, for a card from 0 to {len(board.hosts) - 1}.",
        file=sys.stderr,
    )


def serve_in_a_process(
    directory: str | os.PathLike[str],
    *,
    cards: int = 1,
    card_image: str | os.PathLike[str] | None = None,
    card_rom: str | os.PathLike[str] | None = None,
    scale_up: bool = False,
    memory_size: int = MEMORY_SIZE,
) -> ServingProcess:
    """Start the cards' simulation in a process of its own, serving them.

    It serves `cards` cards at sockets in `directory`, with the Zephyr
    firmware `card_image` on each, or 🎭 with None the stand-in for it,
    each with `memory_size` bytes of memory, and with `scale_up` the
    switch too (`guest_accelerator`). With `card_rom`, the boot ROM's ELF
    file, each card boots from its ROM, with `card_image` in its flash, as
    a card that is reset needs. It returns
    once they are served. Told `reset 2` (`ServingProcess.tell`), it resets
    card 2 behind the back of whoever has it open. ⚠️ A socket's path is at
    most 107 bytes, so keep `directory` short.
    """
    return ServingProcess.start(
        __name__,
        [
            os.fspath(directory),
            *("--cards", str(cards)),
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
            *(("--scale-up",) if scale_up else ()),
            *("--card-memory", str(memory_size)),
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
        "--tell",
        type=int,
        help="the descriptor to say where the sockets are on; standard "
        "output if none",
    )
    given = parser.parse_args(arguments)
    image, rom = given.card_image, given.card_rom
    board = guest_accelerator(
        cards=given.cards,
        firmware=(
            None
            if image
            else [scripted_firmware().script for _ in range(given.cards)]
        ),
        boot=from_rom if image and rom else None,
        scale_up=given.scale_up,
        memory_size=given.card_memory,
    )
    board.platform.build()
    if image:
        for card in board.cards:
            load_firmware(board.platform, image, via=card.cpu.socket, rom=rom)
    until = UntilToldToStop(lambda line: _hear(board, line))
    tell_where(listen(board, given.directory), given.tell)
    pump(
        board.platform,
        far_ends=[*board.far_ends, until],
        until=lambda: until.told,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
