"""The grid: accelerator chips in rows and columns, and one head node.

                          head node
                 script ─ root port ══ PCIe switch
                               ║ (a PCIe link to each chip)
      ┌────────┬────────┬──────┴─┬────────┬────────┐
    card ═══ card1 ═══ card2    card3 ═══ card4 ═══ card5
    row 0: each joined to       row 1: the same, and each to
    the other two               the chip above it, in row 0

🎓 A grid is the other way to join accelerators, beside the blade's switch
(`socpuppet.boards.blade`): every chip has a scale-up link to every other
chip of its row and of its column, and none stands in the middle. A chip in
another row and another column is two links away, through a chip that shares
a row with one and a column with the other and forwards what is not for it,
in hardware (docs/models/scale-up-forwarder.md). docs/grid.md has the whole
picture.

A chip of the grid is an accelerator card, `card` to `cardN` in the code:
the blade's, with a forwarder. It is a board of a SoC for each chip and one
for the head node (`sp.Board`), described once for any number of rows and
columns, and placed onto any number of cores (`sp.run_on_cores`,
docs/placement.md):

- **head**: the head node, a 🎭 scripted host with the PCIe switches the
  chips are beneath: one for every 32 chips, each on a root port of its
  own. It is the grid's fabric manager.
- **card** and on: the chips, row by row, with the Zephyr firmware
  (`card_image`) or 🎭 the Python stand-in for it.

What the head node does with the chips is a script (`HeadNodeScript`): it
brings the fabric up, and gives them work. Unless the board is given
another it is `try_every_pair`, in which every chip reads a word of every
other's memory and writes one there. After any script the head node says
on its console, "head", a line each:

- `sent ...`: what each chip sent each neighbour, as its forwarder counted
  it, and how much of that it forwarded for another chip.
- `done`, at the end.
"""

import functools
from collections.abc import Callable, Iterator, Sequence
from typing import NamedTuple

from socpuppet import tensor_operations
from socpuppet.accelerator_host import Card, CardUser, Handle, InterruptWait
from socpuppet.accelerator_messages import WORD
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    bring_up_the_cards,
    card_registers,
    wait_for_an_interrupt,
)
from socpuppet.boards.accelerator_card import CardPrograms, card_name
from socpuppet.boards.drive import connect_the_link, pcie_link
from socpuppet.boards.scale_up import (
    PlacedCards,
    add_card_soc,
    neighbours_link,
)
from socpuppet.boards.scripted_host import (
    WINDOWS_FOR_EVERY_BUS,
    add_console,
    add_scripted_host,
    say,
)
from socpuppet.collectives import load_together
from socpuppet.components import PcieRootComplex, PcieSwitch, ScaleUpForwarder
from socpuppet.fabric_manager import FabricRegisters
from socpuppet.grid_fabric_manager import GridFabricManager, forwarder_of
from socpuppet.grid_routing import GridShape
from socpuppet.ops import Steps
from socpuppet.placed import Port
from socpuppet.placement import Board, Soc
from socpuppet.platform import Platform

#: How many chips are beneath each PCIe switch: as many as it has ports for.
CHIPS_A_SWITCH = PcieSwitch.MOST_DEVICES
#: The most chips a grid has: a root complex has 256 buses, of which its own
#: is one, each of the eight switches takes two, and each chip one.
MOST_CHIPS = 239
#: The first accelerator ID the head node gives: chip n's is this and n.
FIRST_ID = 0x100
#: How much of the head node's memory its driver for each chip has.
MEMORY_A_CHIP = 256 * 1024

#: What the head node does, once it has opened the chips: steps, given the
#: chips row by row, the grid's fabric manager, which has not brought the
#: fabric up yet, and the accelerator IDs for it to give the chips.
type HeadNodeScript = Callable[
    [Sequence[Card], GridFabricManager, Sequence[int]], Steps[None]
]
#: How a head node says a line: on the scripted host's console, or wherever
#: a host outside the simulation keeps what it said.
type Say = Callable[[str], Steps[None]]


def try_every_pair(
    cards: Sequence[Card],
    fabric: GridFabricManager,
    ids: Sequence[int],
    *,
    say: Say = say,
) -> Steps[None]:
    """A `HeadNodeScript`: every chip reaches every other, once it can.

    It says how many of the pairs of chips read and wrote each other's word
    right, `reached ...`, and `wrong ...` for each that did not.
    """
    yield from fabric.bring_up(ids)
    wrong = yield from pairs_that_do_not_reach(
        cards, ids, (yield from load_every_pair(cards, ids))
    )
    pairs = len(cards) * (len(cards) - 1)
    yield from say(f"reached {pairs - len(wrong)} of {pairs} pairs")
    for one, other in wrong:
        yield from say(f"wrong {card_name(one)} to {card_name(other)}")


def grid(
    board: Board,
    *,
    rows: int,
    columns: int,
    card_image: str | None = None,
    card_rom: str | None = None,
    boots_from_host: bool = False,
    channels: int = 0,
    errors: bool = False,
    telemetry: bool = False,
    engines: int = 1,
    script: HeadNodeScript = try_every_pair,
) -> PlacedCards:
    """Describe a grid of `rows` by `columns` chips and its head node.

    Each chip runs `card_image`, the Zephyr firmware's ELF file, or 🎭 with
    None the Python stand-in for it. With `card_rom`, the boot ROM's ELF
    file, each boots from its ROM, with `card_image` in its flash: ⚠️ a chip
    that is reset has to, to start afresh. With `boots_from_host` the chips
    have no flash, and the head node boots each one, 🎭 the stand-ins too:
    `card_image` is then what it hands them, and the ROM and the loader are
    found beside that file, or `card_rom` is the ROM in place of the one
    there. With `channels`, each chip has so many data channels, one for each
    of several users of it (`sp.Card.open_channel`). Each chip has `engines`
    tensor engines, for as many programs to be activated on
    (docs/models/card-engines.md). A grid need not be square.

    With `errors`, each chip reports its errors to its host
    (docs/models/card-errors.md): `card.errors()` has them, and a workload that
    crashes leaves a dump in `card.crash_dumps`. With `telemetry` besides, it
    has sensors, and `card.telemetry()` says how hot it is
    (docs/models/card-telemetry.md). 🧵 What is returned has the chips
    themselves, by number, for Python to do to them what their host cannot:
    `placed[1].sensors` has one hot, and `placed[1].memory_errors` gives its
    memory some errors.

    The head node runs `script`. 💡 `sp.run_on_cores` hands a board what
    JSON can carry, which a script is not: a board of its own, which calls
    this one with it, is how to run another.
    """
    _refuse_a_grid_there_is_no_room_for(rows, columns)
    chips = range(rows * columns)
    placed = PlacedCards()
    card_programs = CardPrograms(
        card_image, card_rom, from_host=boots_from_host
    )
    board.soc(
        "head",
        functools.partial(
            _the_head,
            card_programs=card_programs,
            rows=rows,
            columns=columns,
            script=script,
        ),
    )
    for chip in chips:
        neighbours = neighbours_of(chip, rows=rows, columns=columns)
        board.soc(
            card_name(chip),
            functools.partial(
                add_card_soc,
                number=chip,
                programs=card_programs,
                placed=placed,
                neighbours=len(neighbours),
                channels=channels,
                errors=errors,
                telemetry=telemetry,
                engines=engines,
            ),
        )
        pcie_link(
            board, f"pcie{chip or ''}", "head", card_name(chip), device=chip
        )
    for (chip, port), (other, far_port) in links_of(rows=rows, columns=columns):
        neighbours_link(
            board,
            f"{card_name(chip)}_{card_name(other)}",
            (card_name(chip), port),
            (card_name(other), far_port),
        )
    return placed


def neighbours_of(chip: int, *, rows: int, columns: int) -> list[int]:
    """The chips `chip` is joined to, in the order of its ports from 1.

    The board's rule: the others of its row from left to right, then the
    others of its column from top to bottom. 💡 The fabric manager does not
    know it, and finds the wiring out.
    """
    return GridShape(rows * columns, columns).neighbours(chip)


def links_of(
    *, rows: int, columns: int
) -> Iterator[tuple[tuple[int, int], tuple[int, int]]]:
    """Every link of a grid, once each, as its two ends.

    An end is a chip and which of its forwarder's ports the link is on, by
    the board's rule (`neighbours_of`). Any board of a grid is wired by it,
    whatever its chips are beneath.
    """
    shape = GridShape(rows * columns, columns)
    for chip, other in shape.links():
        port = shape.neighbours(chip).index(other) + 1
        far_port = shape.neighbours(other).index(chip) + 1
        yield (chip, port), (other, far_port)


def refuse_unless_a_grid(rows: int, columns: int) -> None:
    """Raise ValueError unless so many rows and columns make a grid."""
    if rows < 1 or columns < 1 or rows * columns < 2:
        raise ValueError(
            f"A grid of {rows} by {columns} chips was asked for, and a grid "
            "has at least two chips, in at least one row and one column. Try "
            "rows=2, columns=2."
        )


def _refuse_a_grid_there_is_no_room_for(rows: int, columns: int) -> None:
    refuse_unless_a_grid(rows, columns)
    if rows * columns > MOST_CHIPS:
        raise ValueError(
            f"A grid of {rows} by {columns} is {rows * columns} chips, and "
            f"the head node has room for up to {MOST_CHIPS}: each takes a "
            "PCIe bus, each switch two, and there are 256."
        )
    if rows + columns - 2 > ScaleUpForwarder.MOST_NEIGHBOURS:
        raise ValueError(
            f"Each chip of a grid of {rows} by {columns} has "
            f"{rows + columns - 2} neighbours, and its forwarder has ports "
            f"for {ScaleUpForwarder.MOST_NEIGHBOURS}. Give the grid fewer "
            "rows or columns: nearer square is fewer neighbours for as many "
            "chips."
        )


def _the_head(
    platform: Platform,
    *,
    card_programs: CardPrograms,
    rows: int,
    columns: int,
    script: HeadNodeScript,
) -> Soc:
    """The head node: the scripted host, and the PCIe switches.

    🎓 In a server of many accelerators the switches are chips of the main
    board's, or of a board between. They are in the head node's SoC here,
    so that a board placed onto many cores has one process bridge to a chip
    and not two.
    """
    chips = rows * columns
    group = platform.group("head")
    first_chips = range(0, chips, CHIPS_A_SWITCH)
    host = add_scripted_host(
        platform,
        functools.partial(
            _open_and_run,
            script,
            card_programs=card_programs,
            chips=chips,
            columns=columns,
        ),
        group=group,
        root_ports=True,
        devices=len(first_chips),
        windows=WINDOWS_FOR_EVERY_BUS,
        ram_size=chips * MEMORY_A_CHIP,
    )
    ports: dict[str, Port] = {}
    for number, first in enumerate(first_chips):
        beneath = min(CHIPS_A_SWITCH, chips - first)
        switch = group.add(
            f"pcie_switch{number or ''}", PcieSwitch(devices=beneath)
        )
        connect_the_link(platform, host.root_complex, switch, device=number)
        for port in range(beneath):
            # To the board's links the head node has a device for each chip,
            # whichever switch it is beneath.
            for named, own in zip(
                PcieRootComplex.link_ports(first + port),
                PcieSwitch.link_ports(port),
                strict=True,
            ):
                ports[named] = getattr(switch, own)
    return Soc(consoles={"head": add_console(host, group)}, ports=ports)


def _open_and_run(
    script: HeadNodeScript,
    *,
    card_programs: CardPrograms,
    chips: int,
    columns: int,
) -> Steps[None]:
    """The chips opened, and `script` run on them."""
    window = WINDOWS_FOR_EVERY_BUS.memory
    cards = yield from bring_up_the_cards(
        ecam=WINDOWS_FOR_EVERY_BUS.ecam,
        window=window,
        memory_size=chips * MEMORY_A_CHIP,
        images=card_programs.images(),
    )
    forwarders = []
    for number in range(chips):
        forwarders.append(
            (yield from forwarder_of(card_registers(number, window=window)))
        )
    yield from run_script(
        script,
        forwarders,
        cards,
        columns=columns,
        interrupt=wait_for_an_interrupt,
    )


def run_script(
    script: HeadNodeScript,
    forwarders: Sequence[FabricRegisters],
    cards: Sequence[Card],
    *,
    columns: int,
    say: Say = say,
    interrupt: InterruptWait | None = None,
) -> Steps[None]:
    """🧵 Run a grid's `script`, on any host that is its head node.

    The cards are enabled, and come row by row, `columns` to a row, with
    each one's forwarder's registers in the same order. `interrupt` is steps
    that wait for the host's interrupt, for the fabric manager to watch with:
    without it, the manager looks every so often. Then `say` says what
    crossed each link, and `done`, as the module's docstring has them.
    """
    fabric = GridFabricManager(
        forwarders, cards, columns=columns, interrupt=interrupt
    )
    yield from script(cards, fabric, [FIRST_ID + n for n in range(len(cards))])
    for sent in (yield from fabric.traffic()):
        yield from say(
            f"sent {card_name(sent.card)} to {card_name(sent.neighbour)}: "
            f"{sent.reads + sent.writes + sent.atomics} accesses, "
            f"{sent.bytes} bytes, of which forwarded {sent.forwarded} "
            f"accesses, {sent.forwarded_bytes} bytes"
        )
    yield from say("done")


class EveryPair(NamedTuple):
    """The programs with which every chip reaches every other, once loaded.

    A handle for each chip, in their order: of the program that lets the
    others in, and of the one that reaches them.
    """

    letting_in: list[Handle]
    reaching: list[Handle]


def load_every_pair(
    cards: Sequence[CardUser], ids: Sequence[int]
) -> Steps[EveryPair]:
    """Load what `pairs_that_do_not_reach` runs, and let every chip in.

    Each chip lets the others into a word of its own, with its ID in it,
    and a slot for each of them to write their ID to. The chips load
    each of their two programs at the same time (`load_together`).
    """
    letting_in = _letting_in(len(cards))
    opened = yield from load_together(cards, [letting_in.image()] * len(cards))
    for card, handle, id_ in zip(cards, opened, ids, strict=True):
        yield from card.run(handle, _word(id_), letting_in.output_length)
    reaching = yield from load_together(
        cards,
        [_reaching(number, ids).image() for number in range(len(cards))],
    )
    return EveryPair(letting_in=opened, reaching=reaching)


def pairs_that_do_not_reach(
    cards: Sequence[CardUser], ids: Sequence[int], loaded: EveryPair
) -> Steps[list[tuple[int, int]]]:
    """Have every chip read a word of every other's memory, and write one.

    Returns the pairs for which either word came out wrong: the chip that
    read and wrote, and the other. It can be asked as often as you like.
    """
    read = []
    for card, handle, id_ in zip(cards, loaded.reaching, ids, strict=True):
        seen = yield from card.run(handle, _word(id_), WORD.size * len(ids))
        read.append(_words(seen))
    written = []
    slots = _letting_in(len(cards)).output_length
    for card, handle, id_ in zip(cards, loaded.letting_in, ids, strict=True):
        seen = yield from card.run(handle, _word(id_), slots)
        written.append(_words(seen)[1:])
    return [
        (one, other)
        for one in range(len(cards))
        for other in range(len(cards))
        if one != other
        and (read[one][other] != ids[other] or written[other][one] != ids[one])
    ]


def _word(id_: int) -> bytes:
    """`id_` as the 32-bit word a chip has it in."""
    return id_.to_bytes(WORD.size, "little")


def _words(data: bytes) -> list[int]:
    """The 32-bit words in `data`."""
    return [word for (word,) in WORD.iter_unpack(data)]


def _letting_in(chips: int) -> Program:
    """A program that opens a word of its chip's memory and a slot a chip.

    It puts its input in the word. Its output is all of it, the word and
    then the slots, as they are by then.
    """
    program = Program()
    own = program.input(WORD.size)
    opened = program.export(WORD.size * (1 + chips))
    program.step(
        tensor_operations.COPY, [own], program.part(opened, 0, WORD.size)
    )
    program.output(opened)
    return program


def _reaching(number: int, ids: Sequence[int]) -> Program:
    """Chip `number`'s program that reaches every other of `ids`.

    It reads each one's word, and writes its input to its own slot there.
    Its output is the words it read, one for each chip, and nothing of its
    own.
    """
    program = Program()
    own = program.input(WORD.size)
    read = program.scratch(WORD.size * len(ids))
    for other, id_ in enumerate(ids):
        if other == number:
            continue
        program.step(
            tensor_operations.COPY,
            [program.peer(id_, 0, WORD.size)],
            program.part(read, WORD.size * other, WORD.size),
        )
        program.step(
            tensor_operations.COPY,
            [own],
            program.peer(id_, WORD.size * (1 + number), WORD.size),
        )
    program.output(read)
    return program
